"""
Model Import Lambda functions
Implements BYOM (Bring Your Own Model) functionality
Allows importing pre-trained models that conform to DDA format
"""
import copy
import json
import os
import re
import logging
from dataclasses import asdict
from decimal import Decimal
from typing import Dict, Any, List, Tuple
from typing import Optional
from datetime import datetime
import boto3
from botocore.exceptions import ClientError
import uuid
import tarfile
import tempfile
import shutil
import time
import urllib.error
import urllib.request
from urllib.parse import quote
import yaml

# Import shared utilities
import sys
sys.path.append('/opt/python')
from shared_utils import (
    create_response, get_user_from_event, log_audit_event,
    check_user_access, validate_required_fields, get_usecase_client,
    get_s3_client_for_bucket, parse_s3_uri, assert_bucket_allowed,
    BucketConfigError, bucket_config_error_response,
    INTERNAL_MARKER_KEY, internal_marker,
)

# Safe-extraction primitive shared with the detector-conversion path: reuse the
# in-repo hostile-member screen (symlink / hard-link / absolute / '..') rather
# than a second extractor (CWE-59; Req 2.5).
import detector_conversion as dconv

# Preflight Fit_Check (pure sizing module bundled in this functions dir)
from vllm_fit_check import estimate_weights, evaluate_fit

# llama.cpp registration (llamacpp-engine-support): the GGUF header reader
# and the fit check, which import the standard library alone, and the
# transform that gives the name a model is served under.
import llamacpp_fit_check
from model_naming import safe_model_name

# Vocabulary of the fine-tunable checkpoint kinds Smart Import may declare
# (rfdetr-training-and-transfer-learning Requirement 7).
from checkpoint_probe import FINE_TUNABLE_KINDS

# Configure logging
logger = logging.getLogger()
logger.setLevel(logging.INFO)

# AWS clients
dynamodb = boto3.resource('dynamodb')

# Environment variables
TRAINING_JOBS_TABLE = os.environ.get('TRAINING_JOBS_TABLE')
USECASES_TABLE = os.environ.get('USECASES_TABLE')

# Required files for DDA-compatible model
REQUIRED_FILES = {
    'config.yaml': 'Configuration file with image dimensions',
    'mochi.json': 'Model graph definition with input shape',
    'export_artifacts/manifest.json': 'Model metadata and compilable models info'
}

# ---------------------------------------------------------------------------
# vLLM model registration — pure validation and defaults
# ---------------------------------------------------------------------------

# Hugging Face model identifier: {org}/{name} (e.g. "facebook/opt-125m")
HF_MODEL_ID_RE = re.compile(r'^[A-Za-z0-9](?:[A-Za-z0-9._-]*)/[A-Za-z0-9._-]+$')

# vLLM_Engine_Configuration settings, defaults, and accepted ranges.
# The stored/serialized configuration always contains every key below;
# unknown supplied keys are rejected (fail closed).
ENGINE_DEFAULTS = {
    'dtype': 'auto',
    'gpu_memory_utilization': 0.5,
    'max_model_len': 2048,
    'tensor_parallel_size': 1,
    'enforce_eager': True,
    # Multimodal items the engine may accept per prompt. Authored and SIZED
    # here (jp6-vllm-kv-cache-oom-regression, Decision 1) rather than
    # defaulted on the device: the value drives vLLM's multimodal profiling
    # peak, so an unbudgeted device-side default is invisible to every
    # sizing surface by construction (defect 1.4). Named exactly as vLLM's
    # EngineArgs field so it propagates verbatim into model.json with no
    # translation anywhere (Requirement 3.3).
    #
    # `video: 0` is part of the DEFAULT deliberately. Video is never an input
    # in this product (inputs are camera frames and folder images), but vLLM
    # sizes its worst case from the multimodal limits it is given and its own
    # per-modality default is 1 — verbatim from the engine's warning on
    # `ryanorinagxdevkithomelabjp622` (LocalServer.arm64JP6 1.0.62,
    # 2026-08-19): "worst-case total number of multimodal tokens (32768) ...
    # out of which {'image': 16384, 'video': 16384} are reserved for
    # multi-modal embeddings". Half that worst case is video the product
    # never sends. Measured on that device, same model, same
    # `gpu_memory_utilization = 0.55`:
    #   * {'image': 1, 'video': 0} -> activation peak 2.47 GiB, KV 6.43 GiB,
    #     Maximum concurrency 29.41x, READY.
    #   * {'image': 1} (video UNBOUND) -> activation peak 4.93 GiB, KV
    #     0.20 GiB, concurrency 0.89x, FAILED ("max seq len (4096) is larger
    #     than the maximum number of tokens that can be stored in KV cache
    #     (3664)").
    # Bounding video to 0 HALVES the measured activation peak (4.93 -> 2.47
    # GiB) and was the only schema-expressible configuration measured to
    # serve `qwen2-5-vl-7b-instruct-awq` on JP6 with real headroom, so it is
    # what a newly authored record gets by default. A model that genuinely
    # takes video authors its own count explicitly.
    'limit_mm_per_prompt': {'image': 1, 'video': 0}
}

ENGINE_DTYPE_VALUES = ('auto', 'float16', 'bfloat16', 'float32')

# limit_mm_per_prompt accepts the modality keys below, each mapped to an
# integer in its own inclusive range; every OTHER sub-key is rejected
# fail-closed with a per-field finding.
#
# `image` keeps its 1..8 range: two-image reference generation
# (vlm-anomaly-reference-parity Requirement 6.6) needs {'image': 2}, and a
# vision-language model that accepts no image at all is not a configuration
# this portal authors.
#
# `video` accepts **0**, and that is the whole point of its range starting
# there. MEASURED on `ryanorinagxdevkithomelabjp622` (LocalServer.arm64JP6
# 1.0.62, MemTotal 29.96 GiB), from vLLM's own profiling output:
#   * `gpu_memory_utilization=0.55` + {'image': 1, 'video': 0} →
#     weights 6.59 | non_torch 0.98 | activation peak 2.47 | KV 6.43 GiB,
#     Maximum concurrency 29.41x, READY.
#   * `gpu_memory_utilization=0.55` + {'image': 1} (video UNBOUND) →
#     weights 6.59 | non_torch 4.76 | activation peak 4.93 | KV 0.20 GiB,
#     concurrency 0.89x, FAILED ("max seq len (4096) is larger than the
#     maximum number of tokens that can be stored in KV cache (3664)").
# vLLM's own warning explains why: the worst-case multimodal budget is 32768
# tokens, {'image': 16384, 'video': 16384} — HALF of it reserved for video on
# a model only ever asked for images. Bounding video to 0 halves the
# activation peak (4.93 → 2.47 GiB) and is the ONLY configuration measured to
# serve this model with real headroom, so the authored schema must be able to
# express it.
LIMIT_MM_PER_PROMPT_KEY = 'image'
LIMIT_MM_VIDEO_KEY = 'video'
LIMIT_MM_ACCEPTED_KEYS = (LIMIT_MM_PER_PROMPT_KEY, LIMIT_MM_VIDEO_KEY)
LIMIT_MM_IMAGE_MIN = 1
LIMIT_MM_IMAGE_MAX = 8
LIMIT_MM_VIDEO_MIN = 0
LIMIT_MM_VIDEO_MAX = 8
#: Per-modality inclusive ranges, keyed by sub-key.
LIMIT_MM_RANGES = {
    LIMIT_MM_PER_PROMPT_KEY: (LIMIT_MM_IMAGE_MIN, LIMIT_MM_IMAGE_MAX),
    LIMIT_MM_VIDEO_KEY: (LIMIT_MM_VIDEO_MIN, LIMIT_MM_VIDEO_MAX),
}


def _validate_engine_setting(key: str, value: Any) -> str:
    """Validate one known engine setting. Returns a reason string when the
    value is outside its accepted range, or '' when the value is valid."""
    if key == 'dtype':
        if value not in ENGINE_DTYPE_VALUES:
            return f"dtype must be one of {'|'.join(ENGINE_DTYPE_VALUES)}"
    elif key == 'gpu_memory_utilization':
        # bool is an int subclass — reject explicitly
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 'gpu_memory_utilization must be a number in (0.0, 1.0]'
        if not (0.0 < float(value) <= 1.0):
            return 'gpu_memory_utilization must be in (0.0, 1.0]'
    elif key == 'max_model_len':
        if isinstance(value, bool) or not isinstance(value, int):
            return 'max_model_len must be an integer >= 1'
        if value < 1:
            return 'max_model_len must be an integer >= 1'
    elif key == 'tensor_parallel_size':
        if isinstance(value, bool) or not isinstance(value, int):
            return 'tensor_parallel_size must be an integer >= 1'
        if value < 1:
            return 'tensor_parallel_size must be an integer >= 1'
    elif key == 'enforce_eager':
        if not isinstance(value, bool):
            return 'enforce_eager must be a boolean'
    elif key == 'limit_mm_per_prompt':
        # Accept an optional "image" (1..8) and an optional "video" (0..8),
        # at least one of them; every other sub-key is rejected fail-closed
        # (jp6-vllm-kv-cache-oom-regression Decision 1). Bounding "video" to
        # 0 is what stops vLLM reserving half of its 32768-token worst-case
        # multimodal budget for a modality the model is never asked for.
        shape = (f'limit_mm_per_prompt must be an object with an optional '
                 f'"{LIMIT_MM_PER_PROMPT_KEY}" (integer {LIMIT_MM_IMAGE_MIN}..'
                 f'{LIMIT_MM_IMAGE_MAX}) and an optional '
                 f'"{LIMIT_MM_VIDEO_KEY}" (integer {LIMIT_MM_VIDEO_MIN}..'
                 f'{LIMIT_MM_VIDEO_MAX}) key')
        if isinstance(value, bool) or not isinstance(value, dict):
            return shape
        unknown = sorted(str(k) for k in value if k not in LIMIT_MM_RANGES)
        if unknown:
            return (f'{shape}; the accepted keys are '
                    f'"{LIMIT_MM_PER_PROMPT_KEY}" and '
                    f'"{LIMIT_MM_VIDEO_KEY}" (rejected: '
                    f'{", ".join(unknown)})')
        if not value:
            return (f'{shape}; at least one of '
                    f'"{LIMIT_MM_PER_PROMPT_KEY}", "{LIMIT_MM_VIDEO_KEY}" '
                    f'is required')
        for sub_key in LIMIT_MM_ACCEPTED_KEYS:
            if sub_key not in value:
                continue
            minimum, maximum = LIMIT_MM_RANGES[sub_key]
            count = value[sub_key]
            # bool is an int subclass — reject explicitly
            if isinstance(count, bool) or not isinstance(count, int):
                return (f'limit_mm_per_prompt.{sub_key} must be an integer '
                        f'in {minimum}..{maximum}')
            if not (minimum <= count <= maximum):
                return (f'limit_mm_per_prompt.{sub_key} must be an integer '
                        f'in {minimum}..{maximum}')
    return ''


def validate_vllm_registration(body: Dict) -> List[Dict]:
    """Validate a vLLM model registration request body.

    Returns the complete list of validation findings; [] means valid.
    - exactly one of huggingface_model_id / s3_model_artifact (1.1, 1.6, 1.9)
    - huggingface_model_id matches HF_MODEL_ID_RE when present (1.11)
    - s3_model_artifact is an s3:// URI ending in .tar.gz when present
    - every supplied engine setting is a known key within its accepted
      range (1.10) — unknown keys rejected (fail closed)
    Each finding carries {field, value, reason}.
    """
    findings = []

    hf_model_id = body.get('huggingface_model_id')
    s3_artifact = body.get('s3_model_artifact')

    # Source XOR: exactly one of huggingface_model_id / s3_model_artifact
    if not hf_model_id and not s3_artifact:
        findings.append({
            'field': 'huggingface_model_id | s3_model_artifact',
            'value': None,
            'reason': 'exactly one source is required: provide either '
                      'huggingface_model_id or s3_model_artifact'
        })
    elif hf_model_id and s3_artifact:
        findings.append({
            'field': 'huggingface_model_id | s3_model_artifact',
            'value': {'huggingface_model_id': hf_model_id,
                      's3_model_artifact': s3_artifact},
            'reason': 'exactly one source must be provided, not both'
        })

    # Malformed Hugging Face model ID
    if hf_model_id:
        if not isinstance(hf_model_id, str) or not HF_MODEL_ID_RE.match(hf_model_id):
            findings.append({
                'field': 'huggingface_model_id',
                'value': hf_model_id,
                'reason': 'malformed Hugging Face model ID: expected '
                          '{organization}/{model_name} (e.g. facebook/opt-125m)'
            })

    # S3 artifact must be an s3:// URI ending in .tar.gz
    if s3_artifact:
        if not isinstance(s3_artifact, str) or \
                not s3_artifact.startswith('s3://') or \
                not s3_artifact.endswith('.tar.gz'):
            findings.append({
                'field': 's3_model_artifact',
                'value': s3_artifact,
                'reason': 's3_model_artifact must be an s3:// URI ending in .tar.gz'
            })

    # Engine configuration: unknown keys rejected fail-closed,
    # known keys validated against their accepted ranges
    engine_configuration = body.get('engine_configuration') or {}
    if not isinstance(engine_configuration, dict):
        findings.append({
            'field': 'engine_configuration',
            'value': engine_configuration,
            'reason': 'engine_configuration must be an object'
        })
    else:
        for key, value in engine_configuration.items():
            if key not in ENGINE_DEFAULTS:
                findings.append({
                    'field': f'engine_configuration.{key}',
                    'value': value,
                    'reason': f'unknown engine setting: {key}'
                })
                continue
            reason = _validate_engine_setting(key, value)
            if reason:
                findings.append({
                    'field': f'engine_configuration.{key}',
                    'value': value,
                    'reason': reason
                })

    return findings


def resolve_engine_configuration(supplied: Dict) -> Dict:
    """Overlay supplied engine settings on ENGINE_DEFAULTS.

    The result contains every defined setting: supplied values keep their
    values, omitted settings get their documented defaults (1.2, 1.3).

    The copy is deep so a nested default (``limit_mm_per_prompt``) can never
    be aliased into a caller's resolved configuration.
    """
    resolved = copy.deepcopy(ENGINE_DEFAULTS)
    for key, value in (supplied or {}).items():
        if key in ENGINE_DEFAULTS:
            resolved[key] = value
    return resolved


def _to_dynamo_compatible(value: Any) -> Any:
    """Recursively convert floats to Decimal for DynamoDB storage."""
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: _to_dynamo_compatible(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_dynamo_compatible(v) for v in value]
    return value


def _decimal_to_native(value: Any) -> Any:
    """Recursively convert DynamoDB Decimals back to native numbers."""
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, dict):
        return {k: _decimal_to_native(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_decimal_to_native(v) for v in value]
    return value


# JP5 vLLM support flag: off by default (JP5 vLLM support is not shipped;
# the env var exists so a future JP5 enablement is a deploy-time flag flip,
# never a code change here). Mirrors packaging.py / greengrass_publish.py.
JP5_VLLM_ENABLED = os.environ.get('JP5_VLLM_ENABLED', 'false').lower() == 'true'


def vllm_supported_architectures() -> List[str]:
    """Supported Target_Architecture set for vLLM_Model_Components:
    always arm64_jp6, arm64_jp7 and arm64_nvidia, arm64_jp5 only when JP5
    support is flagged on, never a CPU-only architecture. Mirrors
    packaging.vllm_supported_architectures."""
    archs = ['arm64_jp6', 'arm64_jp7', 'arm64_nvidia']
    if JP5_VLLM_ENABLED:
        archs.append('arm64_jp5')
    return archs


def evaluate_fit_check(record: Dict) -> Dict:
    """Evaluate the non-blocking preflight Fit_Check for a vLLM_Model_Record.

    Estimates the on-GPU weight size (Hugging Face metadata or S3 artifact
    size) and evaluates the fit against every supported Target_Architecture
    (Requirements 3.1, 3.5). Never raises and never blocks: any estimation
    failure degrades to status 'unverified' (Requirement 3.4).

    Returns {status: 'passed'|'warnings'|'unverified',
             estimate: {total_bytes, method, detail} | None,
             findings: [{arch, fits, budget_bytes, required_bytes, message}]}.
    """
    try:
        s3_head = None
        model_source = record.get('model_source') or {}
        if isinstance(model_source, dict) and model_source.get('s3_model_artifact'):
            # S3-sourced records need a Use_Case-account client for HEAD.
            # The artifact's bucket is bound to the use case's configured
            # buckets first; a refusal (BucketNotAllowed) is one more
            # estimation failure -> 'unverified' below.
            usecase = get_usecase_details(record['usecase_id'])
            artifact_bucket, _artifact_key = parse_s3_uri(
                model_source['s3_model_artifact'])
            assert_bucket_allowed(usecase, artifact_bucket, 'vllm-fit-check')
            s3_head = get_usecase_client('s3', usecase).head_object

        estimate = estimate_weights(record, s3_head=s3_head)
        if estimate is None:
            return {
                'status': 'unverified',
                'estimate': None,
                'findings': [],
                'message': 'Model weight size could not be estimated; '
                           'the fit could not be verified.'
            }

        findings = evaluate_fit(
            record.get('engine_configuration') or {},
            estimate,
            vllm_supported_architectures()
        )
        status = 'warnings' if any(not f.fits for f in findings) else 'passed'
        return {
            'status': status,
            'estimate': {
                'total_bytes': estimate.total_bytes,
                'method': estimate.method,
                'detail': estimate.detail
            },
            'findings': [asdict(f) for f in findings]
        }
    except Exception as e:  # noqa: BLE001 — the fit check never blocks (3.4)
        logger.warning(f"Fit check evaluation failed, reporting unverified: {e}")
        return {
            'status': 'unverified',
            'estimate': None,
            'findings': [],
            'message': 'Model weight size could not be estimated; '
                       'the fit could not be verified.'
        }


def register_vllm_model(event: Dict, context: Any) -> Dict:
    """
    Register a vLLM model record (no labeling, no training)
    POST /api/v1/models/vllm

    Request body:
    {
        "usecase_id": "string",
        "model_name": "string",
        "model_version": "string",
        "huggingface_model_id": "org/name",              // XOR
        "s3_model_artifact": "s3://bucket/path.tar.gz",  // XOR
        "engine_configuration": { ... },  // optional, partial
        "description": "string"  // optional
    }
    """
    try:
        # Extract user info
        user = get_user_from_event(event)
        user_id = user['user_id']

        # Parse request body
        body = json.loads(event.get('body', '{}'))

        # Validate required fields
        required_fields = ['usecase_id', 'model_name', 'model_version']
        error = validate_required_fields(body, required_fields)
        if error:
            return create_response(400, {'error': error})

        usecase_id = body['usecase_id']
        model_name = body['model_name'].strip()
        model_version = body['model_version'].strip()
        description = body.get('description', '')

        # Check user access (DataScientist role required), matching import_model
        if not check_user_access(user_id, usecase_id, 'DataScientist'):
            return create_response(403, {'error': 'Insufficient permissions'})

        # Validate the registration request — any finding means no record
        # is written and nothing is marked publish-eligible (1.5)
        findings = validate_vllm_registration(body)
        if findings:
            return create_response(400, {
                'error': 'vLLM model registration validation failed',
                'findings': findings
            })

        hf_model_id = body.get('huggingface_model_id')
        s3_artifact = body.get('s3_model_artifact')

        # Get use case details
        usecase = get_usecase_details(usecase_id)

        # For S3-sourced registrations, verify the artifact is readable from
        # the Use_Case account BEFORE any write (1.7). The bucket is bound
        # to the use case's configured buckets before the client is built
        # (use-case bucket configuration, design §3); require_key is
        # intended — the field must already end in .tar.gz.
        if s3_artifact:
            bucket, key = parse_s3_uri(s3_artifact, require_key=True)
            assert_bucket_allowed(usecase, bucket, 'vllm-register',
                                  actor=user, event=event)
            try:
                s3_client = get_usecase_client('s3', usecase)
                s3_client.head_object(Bucket=bucket, Key=key)
            except ClientError as e:
                logger.error(f"S3 model artifact not readable: {s3_artifact}: {str(e)}")
                return create_response(400, {
                    'error': f'S3 model artifact is not readable from the '
                             f'use case account: {s3_artifact}',
                    's3_model_artifact': s3_artifact
                })

        # Complete engine configuration: supplied values overlaid on defaults (1.2)
        engine_configuration = resolve_engine_configuration(
            body.get('engine_configuration') or {})

        # Exactly one source (already validated)
        model_source = ({'huggingface_model_id': hf_model_id} if hf_model_id
                        else {'s3_model_artifact': s3_artifact})

        # DynamoDB-compatible copy (floats as Decimal) used for both the
        # record write and the audit event details
        engine_configuration_ddb = _to_dynamo_compatible(engine_configuration)

        # Store the vLLM_Model_Record in the training-jobs table (1.3)
        training_id = str(uuid.uuid4())
        table = dynamodb.Table(TRAINING_JOBS_TABLE)
        timestamp = int(datetime.utcnow().timestamp() * 1000)

        training_item = {
            'training_id': training_id,
            'usecase_id': usecase_id,
            'model_name': model_name,
            'model_version': model_version,
            'model_type': 'vllm',
            'source': 'vllm',
            'description': description,
            'status': 'Completed',  # publish-eligible immediately, like BYOM
            'publish_eligible': True,
            'model_source': model_source,
            'engine_configuration': engine_configuration_ddb,
            'created_by': user['email'],
            'created_at': timestamp,
            'updated_at': timestamp
        }

        table.put_item(Item=training_item)

        # Log audit event
        log_audit_event(
            user_id=user_id,
            action='register_vllm_model',
            resource_type='training_job',
            resource_id=training_id,
            result='success',
            details={
                'model_name': model_name,
                'model_version': model_version,
                'model_source': model_source,
                'engine_configuration': engine_configuration_ddb
            }
        )

        logger.info(f"vLLM model registered successfully: {training_id}")

        # Non-blocking preflight fit check over the just-written record
        # against every supported Target_Architecture (Requirements 3.4,
        # 3.5). evaluate_fit_check never raises and never blocks —
        # registration has already succeeded regardless of the outcome.
        fit_record = dict(training_item)
        fit_record['engine_configuration'] = engine_configuration
        fit_check = evaluate_fit_check(fit_record)

        # Publish-eligible with zero labeling and zero training steps (1.4)
        return create_response(201, {
            'training_id': training_id,
            'publish_eligible': True,
            'labeling_steps': 0,
            'training_steps': 0,
            'fit_check': fit_check
        })

    except BucketConfigError as e:
        return bucket_config_error_response(e)
    except ValueError as e:
        logger.error(f"Validation error: {str(e)}")
        return create_response(400, {'error': str(e)})
    except Exception as e:
        logger.error(f"Unexpected error: {str(e)}")
        return create_response(500, {'error': 'Internal server error'})


def get_vllm_engine_spec(event: Dict, context: Any) -> Dict:
    """
    Get the vLLM engine configuration specification
    GET /api/v1/models/vllm/engine-spec
    """
    spec = {
        'description': 'vLLM engine configuration settings, defaults, and '
                       'accepted ranges. Omitted settings receive their '
                       'documented default values at registration time.',
        'settings': {
            'dtype': {
                'default': ENGINE_DEFAULTS['dtype'],
                'type': 'string',
                'accepted_values': list(ENGINE_DTYPE_VALUES),
                'description': 'Data type for model weights and activations.'
            },
            'gpu_memory_utilization': {
                'default': ENGINE_DEFAULTS['gpu_memory_utilization'],
                'type': 'number',
                'range': '(0.0, 1.0]',
                'description': 'Fraction of GPU memory the vLLM engine may '
                               'use. Defaults conservatively because the GPU '
                               'is shared with vision model inference.'
            },
            'max_model_len': {
                'default': ENGINE_DEFAULTS['max_model_len'],
                'type': 'integer',
                'range': '>= 1',
                'description': 'Maximum model context length (prompt plus '
                               'generated tokens).'
            },
            'tensor_parallel_size': {
                'default': ENGINE_DEFAULTS['tensor_parallel_size'],
                'type': 'integer',
                'range': '>= 1',
                'description': 'Number of GPUs for tensor-parallel execution.'
            },
            'enforce_eager': {
                'default': ENGINE_DEFAULTS['enforce_eager'],
                'type': 'boolean',
                'range': 'true | false',
                'description': 'Disable CUDA graph capture and always execute '
                               'the model in eager mode.'
            },
            'limit_mm_per_prompt': {
                'default': ENGINE_DEFAULTS['limit_mm_per_prompt'],
                'type': 'object',
                'range': f'{{"{LIMIT_MM_PER_PROMPT_KEY}": '
                         f'<integer {LIMIT_MM_IMAGE_MIN}..'
                         f'{LIMIT_MM_IMAGE_MAX}>, '
                         f'"{LIMIT_MM_VIDEO_KEY}": <integer '
                         f'{LIMIT_MM_VIDEO_MIN}..{LIMIT_MM_VIDEO_MAX}>}} '
                         f'(both keys optional, at least one required)',
                'accepted_keys': list(LIMIT_MM_ACCEPTED_KEYS),
                'description': 'Multimodal items the engine may accept per '
                               'prompt. Raising a count increases the '
                               'engine\'s profiling peak (more GPU memory is '
                               'reserved for activations, leaving less for '
                               'the KV cache), so size it deliberately. '
                               'Two-image reference generation '
                               '(vlm-anomaly-reference-parity Requirement '
                               '6.6) requires {"image": 2}; text-only and '
                               'single-image models should stay at '
                               '{"image": 1}. Set "video": 0 on a model that '
                               'is only ever asked for images: vLLM '
                               'otherwise reserves half of its worst-case '
                               'multimodal token budget for video, and '
                               'bounding it to 0 was measured on JP6 to '
                               'halve the activation peak (4.93 GiB -> 2.47 '
                               'GiB) and to turn a failing load into one '
                               'serving with 6.43 GiB of KV cache.'
            }
        },
        'source': {
            'description': 'Exactly one source must be provided.',
            'huggingface_model_id': {
                'type': 'string',
                'format': '{organization}/{model_name}',
                'example': 'facebook/opt-125m'
            },
            's3_model_artifact': {
                'type': 'string',
                'format': 's3:// URI ending in .tar.gz',
                'example': 's3://bucket/path/llm.tar.gz'
            }
        }
    }

    return create_response(200, spec)


# Path shape for the engine-configuration update endpoint (routing + fallback
# training_id extraction when pathParameters is absent).
VLLM_ENGINE_CONFIG_PATH_RE = re.compile(
    r'/models/vllm/([^/]+)/engine-configuration/?$')


def update_vllm_engine_configuration(event: Dict, context: Any) -> Dict:
    """
    Update the stored Engine_Configuration of a registered vLLM model
    PUT /api/v1/models/vllm/{training_id}/engine-configuration

    Request body: either the partial engine settings object directly, or
    wrapped as {"engine_configuration": {...}}. Every supplied setting is
    validated with the registration rules (unknown keys rejected fail
    closed, Requirement 2.2); valid settings are overlaid onto the stored
    configuration and written back (Requirement 2.1). The response carries
    the complete updated configuration, a re-package/publish notice, and a
    non-blocking fit-check result (Requirements 2.4, 3.5).
    """
    try:
        user = get_user_from_event(event)
        user_id = user['user_id']

        # training_id from the path
        path_params = event.get('pathParameters') or {}
        training_id = path_params.get('training_id')
        if not training_id:
            match = VLLM_ENGINE_CONFIG_PATH_RE.search(event.get('path', ''))
            training_id = match.group(1) if match else None
        if not training_id:
            return create_response(400, {
                'error': 'training_id path parameter is required'})

        # Supplied settings: accept the settings object directly or wrapped
        # under an engine_configuration key
        body = json.loads(event.get('body') or '{}')
        if not isinstance(body, dict):
            return create_response(400, {
                'error': 'Request body must be a JSON object of engine settings'})
        supplied = body.get('engine_configuration') \
            if isinstance(body.get('engine_configuration'), dict) else body

        # Load the record
        table = dynamodb.Table(TRAINING_JOBS_TABLE)
        response = table.get_item(Key={'training_id': training_id})
        if 'Item' not in response:
            return create_response(404, {
                'error': f'Model {training_id} not found'})
        record = response['Item']

        # Reject non-vLLM records (Requirement 2.3)
        if record.get('model_type') != 'vllm' and record.get('source') != 'vllm':
            return create_response(400, {
                'error': f'Model {training_id} is not a vLLM model record; '
                         f'an engine configuration can only be updated on '
                         f'vLLM models'})

        # RBAC: DataScientist on the use case, mirroring registration
        if not check_user_access(user_id, record.get('usecase_id'), 'DataScientist'):
            return create_response(403, {'error': 'Insufficient permissions'})

        # Validate every supplied setting with the registration rules —
        # unknown keys rejected fail closed (Requirement 2.2); any finding
        # leaves the stored configuration unchanged
        findings = []
        if not supplied:
            findings.append({
                'field': 'engine_configuration',
                'value': supplied,
                'reason': 'at least one engine setting must be supplied'
            })
        else:
            for key, value in supplied.items():
                if key not in ENGINE_DEFAULTS:
                    findings.append({
                        'field': f'engine_configuration.{key}',
                        'value': value,
                        'reason': f'unknown engine setting: {key}'
                    })
                    continue
                reason = _validate_engine_setting(key, value)
                if reason:
                    findings.append({
                        'field': f'engine_configuration.{key}',
                        'value': value,
                        'reason': reason
                    })
        if findings:
            return create_response(400, {
                'error': 'Engine configuration update validation failed',
                'findings': findings
            })

        # Overlay the supplied settings onto the stored configuration
        # (Requirement 2.1). resolve_engine_configuration backfills any
        # missing setting with its documented default, so the result is
        # always the complete configuration.
        previous = resolve_engine_configuration(
            _decimal_to_native(record.get('engine_configuration') or {}))
        updated = dict(previous)
        updated.update(supplied)

        updated_ddb = _to_dynamo_compatible(updated)
        timestamp = int(datetime.utcnow().timestamp() * 1000)
        table.update_item(
            Key={'training_id': training_id},
            UpdateExpression='SET engine_configuration = :cfg, updated_at = :ts',
            ExpressionAttributeValues={':cfg': updated_ddb, ':ts': timestamp}
        )

        # Audit with before/after values (Requirement 2.6)
        log_audit_event(
            user_id=user_id,
            action='update_vllm_engine_configuration',
            resource_type='training_job',
            resource_id=training_id,
            result='success',
            details={
                'model_name': record.get('model_name'),
                'model_version': record.get('model_version'),
                'previous_engine_configuration': _to_dynamo_compatible(previous),
                'updated_engine_configuration': updated_ddb
            }
        )

        logger.info(f"vLLM engine configuration updated: {training_id}")

        # Non-blocking fit check against the updated configuration (3.5)
        updated_record = dict(record)
        updated_record['engine_configuration'] = updated
        fit_check = evaluate_fit_check(updated_record)

        return create_response(200, {
            'training_id': training_id,
            'engine_configuration': updated,
            'notice': 'Engine configuration updated. The change takes '
                      'effect only after the model is packaged and '
                      'published again.',
            'fit_check': fit_check
        })

    except ValueError as e:
        logger.error(f"Validation error: {str(e)}")
        return create_response(400, {'error': str(e)})
    except Exception as e:
        logger.error(f"Unexpected error: {str(e)}")
        return create_response(500, {'error': 'Internal server error'})


# ---------------------------------------------------------------------------
# llama.cpp model registration (llamacpp-engine-support)
#
# A llama.cpp model is a set of GGUF files in a public Hugging Face
# repository: one model file, or every shard of a split model, and an
# optional vision projector. A registration resolves the revision to a commit
# and stores each file's size and SHA-256 as Hugging Face publishes them, so
# that every later publish and device download gets the same file contents.
# The Portal downloads no file: it reads the headers of the model files for
# the fit check (llamacpp_fit_check) and nothing else.
# ---------------------------------------------------------------------------

# Engine_Configuration of a llama.cpp model: (default, minimum, maximum,
# nullable) for each setting. Every setting is an integer within its
# inclusive range, and a nullable one may be null instead. The stored
# configuration always holds every key; unknown supplied keys are rejected
# (fail closed). A device repeats these ranges when it validates the model
# it is given (src/backend/llamacpp_runtime/repository.py), and it holds no
# default.
LLAMACPP_ENGINE_SETTINGS = {
    'ctx_size': (32768, 2048, 1048576, False),
    'image_min_tokens': (1024, 64, 8192, False),
    # Null keeps the model's own value. A value is also at least the
    # configuration's image_min_tokens, which is a rule across settings.
    'image_max_tokens': (None, 64, 16384, True),
    'cache_ram_mib': (2048, 0, 65536, False),
    # Used by the fit check alone. Null leaves the fit check unverified.
    'target_gpu_memory_mib': (None, 1024, 1048576, True),
}
LLAMACPP_ENGINE_DEFAULTS = {
    key: setting[0] for key, setting in LLAMACPP_ENGINE_SETTINGS.items()}

# With a vision projector, the context must hold the smallest image and this
# many tokens more.
LLAMACPP_IMAGE_CONTEXT_HEADROOM_TOKENS = 1024

# What a registration may name. A device applies the same patterns to the
# repository ID and the file paths of the model it is given.
LLAMACPP_REPO_MAX_LENGTH = 200
LLAMACPP_REVISION_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')
LLAMACPP_FILE_MAX_LENGTH = 255
LLAMACPP_FILE_RE = re.compile(
    r'^(?:[A-Za-z0-9][A-Za-z0-9._-]*/)*[A-Za-z0-9][A-Za-z0-9._-]*\.gguf$')
# One shard of a split model: {prefix}-00001-of-00003.gguf
LLAMACPP_SPLIT_FILE_RE = re.compile(r'^(.*)-([0-9]{5})-of-([0-9]{5})\.gguf$')
LLAMACPP_SPLIT_MIN_SHARDS = 2
LLAMACPP_SPLIT_MAX_SHARDS = 99
# The name derived from model_name (model_naming.safe_model_name) is the
# directory a device serves the model from and a part of its Greengrass
# component name, model-llamacpp-{name}-x86-64-cuda, which may have 128
# characters at most.
LLAMACPP_SAFE_NAME_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,100}$')

# What Hugging Face answers is read as data.
LLAMACPP_COMMIT_RE = re.compile(r'^[0-9a-f]{40}$')
LLAMACPP_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
# The largest file a device accepts.
LLAMACPP_MAX_FILE_SIZE = 2 ** 50

HF_API_MODELS_URL = 'https://huggingface.co/api/models/'
# A status that says the repository or the revision is not there, or is not
# public.
LLAMACPP_HF_ABSENT_STATUSES = (401, 403, 404)
# Each call to Hugging Face gets this long, and all calls of a registration
# together the budget: API Gateway ends a request after 29 seconds.
LLAMACPP_HF_CALL_TIMEOUT_SECONDS = 5
LLAMACPP_HF_BUDGET_SECONDS = 10
# The file listing of a repository comes in pages.
LLAMACPP_HF_MAX_PAGES = 10
LLAMACPP_HF_MAX_ANSWER_BYTES = 16 * 1024 * 1024
# The time for reading the GGUF headers of the model files.
LLAMACPP_SUMMARY_BUDGET_SECONDS = 12

_LLAMACPP_PUBLIC_ONLY = ('a llama.cpp model is registered only from a public '
                         'repository that is not gated')
# One link of a Link header: <url>; rel="next"
_LLAMACPP_LINK_RE = re.compile(r'<([^<>]*)>([^,]*)')


def _llamacpp_finding(field: str, value: Any, reason: str) -> Dict:
    """One validation finding, in the shape of a vLLM registration finding."""
    return {'field': field, 'value': value, 'reason': reason}


def _llamacpp_setting_range(key: str) -> str:
    """The accepted values of one setting, in words."""
    _default, minimum, maximum, nullable = LLAMACPP_ENGINE_SETTINGS[key]
    lowest = 'image_min_tokens' if key == 'image_max_tokens' else minimum
    return f"{'null, or ' if nullable else ''}{lowest} to {maximum}"


def _validate_llamacpp_engine_setting(key: str, value: Any) -> str:
    """Validate one known setting against its type and its own range.
    Returns a reason string, or '' when the value is valid."""
    _default, minimum, maximum, nullable = LLAMACPP_ENGINE_SETTINGS[key]
    if value is None and nullable:
        return ''
    # bool is an int subclass — reject explicitly
    if isinstance(value, bool) or not isinstance(value, int) \
            or not (minimum <= value <= maximum):
        lowest = 'image_min_tokens' if key == 'image_max_tokens' else minimum
        return (f"{key} must be {'null or ' if nullable else ''}an integer "
                f"from {lowest} to {maximum}")
    return ''


def _llamacpp_unknown_setting_findings(supplied: Dict) -> List[Dict]:
    """One finding for each supplied key that is not a defined setting."""
    return [
        _llamacpp_finding(f'engine_configuration.{key}', value,
                          f'unknown engine setting: {key}')
        for key, value in supplied.items()
        if key not in LLAMACPP_ENGINE_SETTINGS]


def resolve_llamacpp_engine_configuration(
        supplied: Optional[Dict], stored: Optional[Dict] = None) -> Dict:
    """Overlay supplied settings on the stored configuration of a record,
    and both on LLAMACPP_ENGINE_DEFAULTS.

    The result holds every defined setting and no other key: a supplied
    value wins over a stored one, and a setting that neither holds gets its
    documented default (Requirement 10.6).
    """
    resolved = dict(LLAMACPP_ENGINE_DEFAULTS)
    for settings in (stored, supplied):
        for key, value in (settings or {}).items():
            if key in LLAMACPP_ENGINE_DEFAULTS:
                resolved[key] = value
    return resolved


def validate_llamacpp_engine_configuration(configuration: Dict,
                                           has_projector: bool) -> List[Dict]:
    """Validate a complete llama.cpp Engine_Configuration.

    Every setting against its type and its own range, with one finding for
    each that breaks it. When every setting holds, the rules that span
    settings: image_max_tokens, when it is set, is at least
    image_min_tokens; and with a vision projector ctx_size is at least
    image_min_tokens plus LLAMACPP_IMAGE_CONTEXT_HEADROOM_TOKENS.
    """
    findings = []
    for key in LLAMACPP_ENGINE_SETTINGS:
        value = configuration.get(key)
        reason = _validate_llamacpp_engine_setting(key, value)
        if reason:
            findings.append(_llamacpp_finding(
                f'engine_configuration.{key}', value, reason))
    if findings:
        return findings

    ctx_size = configuration['ctx_size']
    image_min_tokens = configuration['image_min_tokens']
    image_max_tokens = configuration['image_max_tokens']
    if image_max_tokens is not None and image_max_tokens < image_min_tokens:
        findings.append(_llamacpp_finding(
            'engine_configuration.image_max_tokens', image_max_tokens,
            f'image_max_tokens must be null or at least image_min_tokens, '
            f'which is {image_min_tokens}'))
    least_context = image_min_tokens + LLAMACPP_IMAGE_CONTEXT_HEADROOM_TOKENS
    if has_projector and ctx_size < least_context:
        findings.append(_llamacpp_finding(
            'engine_configuration.ctx_size', ctx_size,
            f'with a vision projector, ctx_size must be at least '
            f'image_min_tokens plus '
            f'{LLAMACPP_IMAGE_CONTEXT_HEADROOM_TOKENS}, which is '
            f'{least_context}'))
    return findings


def llamacpp_trained_context_findings(configuration: Dict,
                                      summary: Any) -> List[Dict]:
    """ctx_size may not exceed the context length the model was trained
    with, when the summary of its GGUF headers names one (Requirement 11.7).
    The finding names both values. ``configuration`` is complete and valid.
    """
    trained_context = (summary.get('trained_context')
                       if isinstance(summary, dict) else None)
    if isinstance(trained_context, bool) \
            or not isinstance(trained_context, int) or trained_context < 1:
        return []
    ctx_size = configuration['ctx_size']
    if ctx_size <= trained_context:
        return []
    return [_llamacpp_finding(
        'engine_configuration.ctx_size', ctx_size,
        f"ctx_size {ctx_size} is more than the model's trained context of "
        f"{trained_context} tokens")]


def _llamacpp_repository_problem(huggingface_repo: Any) -> str:
    """Why a value is not a Hugging Face repository ID, or ''."""
    if huggingface_repo is None:
        return ('huggingface_repo is required: the Hugging Face repository '
                'of the model, {organization}/{name}')
    if not isinstance(huggingface_repo, str):
        return 'huggingface_repo must be a string: {organization}/{name}'
    if len(huggingface_repo) > LLAMACPP_REPO_MAX_LENGTH:
        return (f'huggingface_repo must be at most '
                f'{LLAMACPP_REPO_MAX_LENGTH} characters long')
    if '..' in huggingface_repo:
        return 'huggingface_repo must not contain ".."'
    if HF_MODEL_ID_RE.fullmatch(huggingface_repo) is None:
        return ('malformed Hugging Face repository ID: expected '
                '{organization}/{name}')
    return ''


def _llamacpp_revision_problem(revision: Any) -> str:
    """Why a value is not a revision of a repository, or ''."""
    if not isinstance(revision, str):
        return 'revision must be a string: a branch, a tag or a commit id'
    if '..' in revision:
        return 'revision must not contain ".."'
    if LLAMACPP_REVISION_RE.fullmatch(revision) is None:
        return ('malformed revision: expected a branch, a tag or a commit '
                'id of at most 128 letters, digits, ".", "_" and "-", '
                'starting with a letter or a digit')
    return ''


def _llamacpp_file_problem(field: str, path: Any) -> str:
    """Why a value is not the path of a GGUF file in a repository, or ''."""
    if not isinstance(path, str):
        return (f'{field} must be a string: the path of a .gguf file in '
                f'the repository')
    if len(path) > LLAMACPP_FILE_MAX_LENGTH:
        return (f'{field} must be at most {LLAMACPP_FILE_MAX_LENGTH} '
                f'characters long')
    if '..' in path:
        return f'{field} must not contain ".."'
    if not path.endswith('.gguf'):
        return f'{field} must end in .gguf'
    if LLAMACPP_FILE_RE.fullmatch(path) is None:
        return (f'malformed {field}: expected the path of a file in the '
                f'repository, made of letters, digits, ".", "_" and "-", '
                f'with "/" between directories and each part starting with '
                f'a letter or a digit')
    return ''


def validate_llamacpp_registration(body: Dict) -> List[Dict]:
    """Validate a llama.cpp model registration request body.

    Pure: no call to Hugging Face and none to AWS. Returns the complete
    list of findings, each {field, value, reason}; [] means valid. A field
    gets one finding at most, for the first rule its value breaks:

    - usecase_id, model_name and model_version are non-empty strings, and
      the name derived from model_name for component and directory names
      matches LLAMACPP_SAFE_NAME_RE (Requirement 10.13)
    - huggingface_repo is {organization}/{name}, at most 200 characters
    - revision, when given, names a branch, a tag or a commit
    - model_file is the path of a .gguf file, at most 255 characters; a
      split name must be shard 00001 of 2 to 99
    - mmproj_file, when given, is such a path, not a split name and not
      model_file
    - no repository ID, revision or file path contains ".." (17.4)
    - description, when given, is a string
    - engine_configuration, when given, is an object of defined settings,
      and the complete configuration it gives is valid
      (validate_llamacpp_engine_configuration)
    """
    findings = []

    for field in ('usecase_id', 'model_name', 'model_version'):
        value = body.get(field)
        if not isinstance(value, str) or not value.strip():
            findings.append(_llamacpp_finding(
                field, value, f'{field} must be a non-empty string'))

    model_name = body.get('model_name')
    if isinstance(model_name, str) and model_name.strip() \
            and LLAMACPP_SAFE_NAME_RE.fullmatch(
                safe_model_name(model_name.strip())) is None:
        findings.append(_llamacpp_finding(
            'model_name', model_name,
            'the name derived from model_name for component and directory '
            'names must start with a letter or a digit and be at most 101 '
            'characters long; it is model_name in lower case, with a '
            'hyphen in place of every character that is not a letter, a '
            'digit or a hyphen'))

    description = body.get('description')
    if description is not None and not isinstance(description, str):
        findings.append(_llamacpp_finding(
            'description', description, 'description must be a string'))

    huggingface_repo = body.get('huggingface_repo')
    reason = _llamacpp_repository_problem(huggingface_repo)
    if reason:
        findings.append(_llamacpp_finding(
            'huggingface_repo', huggingface_repo, reason))

    revision = body.get('revision')
    if revision is not None:
        reason = _llamacpp_revision_problem(revision)
        if reason:
            findings.append(_llamacpp_finding('revision', revision, reason))

    model_file = body.get('model_file')
    if model_file is None:
        reason = ('model_file is required: the path of the .gguf file in '
                  'the repository, or of the first shard of a split model')
    else:
        reason = _llamacpp_file_problem('model_file', model_file)
    if not reason:
        split = LLAMACPP_SPLIT_FILE_RE.fullmatch(model_file)
        if split is not None:
            index, total = int(split.group(2)), int(split.group(3))
            if index != 1:
                reason = (f'model_file names shard {split.group(2)} of a '
                          f'split model: name its first shard, which ends '
                          f'in -00001-of-{split.group(3)}.gguf')
            elif not (LLAMACPP_SPLIT_MIN_SHARDS <= total
                      <= LLAMACPP_SPLIT_MAX_SHARDS):
                reason = (f'model_file names a split model of {total} '
                          f'shards: a split model has '
                          f'{LLAMACPP_SPLIT_MIN_SHARDS} to '
                          f'{LLAMACPP_SPLIT_MAX_SHARDS} shards')
    if reason:
        findings.append(_llamacpp_finding('model_file', model_file, reason))

    mmproj_file = body.get('mmproj_file')
    if mmproj_file is not None:
        reason = _llamacpp_file_problem('mmproj_file', mmproj_file)
        if not reason and LLAMACPP_SPLIT_FILE_RE.fullmatch(mmproj_file):
            reason = ('mmproj_file must be one file, not a shard of a '
                      'split model')
        elif not reason and mmproj_file == model_file:
            reason = 'mmproj_file must differ from model_file'
        if reason:
            findings.append(_llamacpp_finding(
                'mmproj_file', mmproj_file, reason))

    # Engine configuration: unknown keys rejected fail-closed, and the
    # complete configuration validated, the rules across settings included
    engine_configuration = body.get('engine_configuration')
    if engine_configuration is None:
        engine_configuration = {}
    if not isinstance(engine_configuration, dict):
        findings.append(_llamacpp_finding(
            'engine_configuration', engine_configuration,
            'engine_configuration must be an object'))
    else:
        findings.extend(
            _llamacpp_unknown_setting_findings(engine_configuration))
        findings.extend(validate_llamacpp_engine_configuration(
            resolve_llamacpp_engine_configuration(engine_configuration),
            has_projector=mmproj_file is not None))

    return findings


class LlamaCppSourceUnavailable(Exception):
    """Hugging Face could not be asked in the time a registration has. The
    request is answered 503 and no record is written: a record without a
    resolved commit and digests could not be published."""


class _HuggingFaceApiRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to another URL of the Hugging Face models
    API, as a repository that was renamed gives."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not str(newurl).startswith(HF_API_MODELS_URL):
            raise urllib.error.HTTPError(
                req.full_url, code,
                'a redirect that leaves the Hugging Face models API is not '
                'followed', headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def llamacpp_hf_fetch(url: str, timeout: float) -> Tuple[Any, Any]:
    """GET one URL of the Hugging Face models API.

    Returns (decoded JSON, response headers). Raises urllib.error.HTTPError
    for a status of 400 or more, and another exception for an answer that
    cannot be read. No credential is sent: a llama.cpp model is registered
    from a public repository.

    The handlers call this through the module attribute, so that a test
    replaces it.
    """
    if not str(url).startswith(HF_API_MODELS_URL):
        raise ValueError(
            'only a URL of the Hugging Face models API is fetched')
    request = urllib.request.Request(
        url, headers={'Accept': 'application/json'})
    opener = urllib.request.build_opener(_HuggingFaceApiRedirectHandler)
    with opener.open(request, timeout=timeout) as response:
        raw = response.read(LLAMACPP_HF_MAX_ANSWER_BYTES + 1)
        if len(raw) > LLAMACPP_HF_MAX_ANSWER_BYTES:
            raise ValueError(
                'the answer of Hugging Face is larger than is read')
        return json.loads(raw.decode('utf-8')), response.headers


# The range reads of the GGUF headers. The handlers pass this module
# attribute on, so that a test replaces it.
llamacpp_fetch_range = llamacpp_fit_check.default_fetch_range


def _llamacpp_hf_call(fetch: Any, url: str,
                      deadline: float) -> Optional[Tuple[Any, Any]]:
    """One call to Hugging Face within the budget of a registration.

    Returns (decoded JSON, response headers), or None for a status that
    says the repository or the revision is not there or is not public.
    Raises LlamaCppSourceUnavailable for everything else that is no answer:
    no connection, a timeout, another error status, an answer that cannot
    be decoded, or a budget that is used up.
    """
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise LlamaCppSourceUnavailable(
            'Hugging Face did not answer in the time a registration has')
    try:
        answer, headers = fetch(
            url, min(LLAMACPP_HF_CALL_TIMEOUT_SECONDS, remaining))
    except urllib.error.HTTPError as error:
        if error.code in LLAMACPP_HF_ABSENT_STATUSES:
            return None
        raise LlamaCppSourceUnavailable(
            f'Hugging Face answered with the status {error.code}') from error
    except Exception as error:  # noqa: BLE001 — no answer, whatever the cause
        raise LlamaCppSourceUnavailable(
            f'Hugging Face could not be reached '
            f'({type(error).__name__})') from error
    return answer, headers


def _llamacpp_next_page(headers: Any) -> Optional[str]:
    """The rel="next" URL of the Link header of a listing page, or None
    when the page is the last one."""
    get_all = getattr(headers, 'get_all', None)
    if callable(get_all):
        values = get_all('Link') or []
    elif isinstance(headers, dict):
        values = [value for name, value in headers.items()
                  if str(name).lower() == 'link']
    else:
        values = []
    for value in values:
        for link in _LLAMACPP_LINK_RE.finditer(str(value)):
            for parameter in link.group(2).split(';'):
                name, _, relation = parameter.partition('=')
                if name.strip().lower() == 'rel' and 'next' in \
                        relation.strip().strip('"').lower().split():
                    return link.group(1).strip()
    return None


def _llamacpp_split_shards(model_file: str) -> Optional[List[str]]:
    """The path of every shard of a split model, in order, or None for a
    model of one file."""
    split = LLAMACPP_SPLIT_FILE_RE.fullmatch(model_file)
    if split is None:
        return None
    prefix, _index, total = split.groups()
    return [f'{prefix}-{index:05d}-of-{total}.gguf'
            for index in range(1, int(total) + 1)]


def resolve_llamacpp_source(
        huggingface_repo: str, revision: Optional[str], model_file: str,
        mmproj_file: Optional[str] = None, hf_fetch: Any = None,
        budget_seconds: float = LLAMACPP_HF_BUDGET_SECONDS
) -> Tuple[Optional[Dict], List[Dict]]:
    """Resolve the source of a validated registration on Hugging Face.

    Two kinds of call, each with LLAMACPP_HF_CALL_TIMEOUT_SECONDS at most
    and all of them within ``budget_seconds``:

    - GET /api/models/{repo}/revision/{revision} gives the commit id of the
      revision (``main`` when none is named), and whether the repository is
      private or gated (Requirements 10.2, 10.5).
    - GET /api/models/{repo}/tree/{commit}?recursive=true lists the files
      with their sizes and, for a file in LFS, its SHA-256 (10.4). The
      listing comes in pages: the rel="next" URL of the Link header is
      followed while it stays under the Hugging Face models API, for
      LLAMACPP_HF_MAX_PAGES pages at most.

    A split model (-00001-of-000NN.gguf) is expanded to all its shards, and
    a shard that the repository does not hold is named (10.3).

    Returns (model_source, []) or (None, findings). ``model_source`` is what
    a record stores: huggingface_repo, requested_revision, revision (the
    commit id) and files, each {role, path, size, sha256}, the model files
    in shard order and then the projector.

    The answers are read as data. A commit id is 40 hexadecimal digits, a
    size a whole number of bytes from 1 to LLAMACPP_MAX_FILE_SIZE, a
    SHA-256 64 hexadecimal digits, and a file is taken only under exactly
    the path that was asked for. A listing that is still incomplete after
    the last page gives one finding on huggingface_repo and none on a file,
    because a file that was not listed cannot be told from one that does
    not exist.

    Raises LlamaCppSourceUnavailable when Hugging Face cannot be asked. The
    caller then answers 503 and writes no record.

    ``hf_fetch(url, timeout)`` returns (decoded JSON, response headers) and
    raises urllib.error.HTTPError for an error status. By default it is the
    module attribute ``llamacpp_hf_fetch``.
    """
    fetch = hf_fetch or llamacpp_hf_fetch
    requested_revision = revision or 'main'
    deadline = time.monotonic() + budget_seconds
    repository_url = HF_API_MODELS_URL + quote(huggingface_repo, safe='/')
    # The answer does not say which of the two is missing.
    absent = [_llamacpp_finding(
        'huggingface_repo', huggingface_repo,
        f'Hugging Face has no public repository {huggingface_repo} with '
        f'the revision {requested_revision}')]

    # The commit of the revision, and the visibility of the repository
    answer = _llamacpp_hf_call(
        fetch,
        repository_url + '/revision/' + quote(requested_revision, safe=''),
        deadline)
    if answer is None:
        return None, absent
    info = answer[0]
    commit = info.get('sha') if isinstance(info, dict) else None
    if not isinstance(commit, str) \
            or LLAMACPP_COMMIT_RE.fullmatch(commit) is None:
        return None, [_llamacpp_finding(
            'revision', requested_revision,
            f'Hugging Face did not answer the revision {requested_revision} '
            f'of {huggingface_repo} with a commit id of 40 hexadecimal '
            f'digits')]
    findings = []
    for flag in ('private', 'gated'):
        if info.get(flag) is False:
            continue
        findings.append(_llamacpp_finding(
            'huggingface_repo', huggingface_repo,
            (f'the repository {huggingface_repo} is {flag} on Hugging Face'
             if info.get(flag) else
             f'Hugging Face did not say whether the repository '
             f'{huggingface_repo} is {flag}') + '; ' + _LLAMACPP_PUBLIC_ONLY))
    if findings:
        return None, findings

    # The files to find: every shard of the model, then the projector
    shards = _llamacpp_split_shards(model_file)
    wanted = [('model', 'model_file', path)
              for path in (shards or [model_file])]
    if mmproj_file is not None:
        wanted.append(('mmproj', 'mmproj_file', mmproj_file))
    wanted_paths = {path for _role, _field, path in wanted}

    # The file listing at the commit, page by page
    listed = {}
    complete = False
    page_url = f'{repository_url}/tree/{commit}?recursive=true'
    for _page in range(LLAMACPP_HF_MAX_PAGES):
        answer = _llamacpp_hf_call(fetch, page_url, deadline)
        if answer is None:
            return None, absent
        entries, headers = answer
        if not isinstance(entries, list):
            return None, [_llamacpp_finding(
                'huggingface_repo', huggingface_repo,
                f'Hugging Face did not answer with the list of the files '
                f'of {huggingface_repo} at the commit {commit}')]
        for entry in entries:
            # The first entry of a path is the one that is taken.
            if isinstance(entry, dict) \
                    and isinstance(entry.get('path'), str) \
                    and entry['path'] in wanted_paths:
                listed.setdefault(entry['path'], entry)
        page_url = _llamacpp_next_page(headers)
        if page_url is None:
            complete = True
            break
        if not page_url.startswith(HF_API_MODELS_URL):
            break
    if not complete:
        return None, [_llamacpp_finding(
            'huggingface_repo', huggingface_repo,
            f'the list of the files of {huggingface_repo} at the commit '
            f'{commit} is still incomplete after {LLAMACPP_HF_MAX_PAGES} '
            f'pages, or its next page is not on Hugging Face, so a file '
            f'that was not listed cannot be told from one that does not '
            f'exist')]

    # Each file with its size and its SHA-256, as Hugging Face publishes them
    files = []
    for role, field, path in wanted:
        entry = listed.get(path)
        if entry is None:
            named = (f'the shard {path} of the split model'
                     if shards and role == 'model' else path)
            findings.append(_llamacpp_finding(
                field, path,
                f'{named} is not in {huggingface_repo} at the revision '
                f'{requested_revision} (commit {commit})'))
            continue
        size = entry.get('size')
        if isinstance(size, bool) or not isinstance(size, int) \
                or not (1 <= size <= LLAMACPP_MAX_FILE_SIZE):
            findings.append(_llamacpp_finding(
                field, path,
                f'Hugging Face publishes no usable size for {path}: a '
                f'whole number of bytes from 1 to {LLAMACPP_MAX_FILE_SIZE}'))
            continue
        lfs = entry.get('lfs')
        sha256 = lfs.get('oid') if isinstance(lfs, dict) else None
        if not isinstance(sha256, str) \
                or LLAMACPP_SHA256_RE.fullmatch(sha256) is None:
            findings.append(_llamacpp_finding(
                field, path,
                f'Hugging Face publishes no SHA-256 for {path}, so a '
                f'device could not verify the file'))
            continue
        files.append({'role': role, 'path': path, 'size': size,
                      'sha256': sha256})
    if findings:
        return None, findings

    return {
        'huggingface_repo': huggingface_repo,
        'requested_revision': requested_revision,
        'revision': commit,
        'files': files
    }, []


def _llamacpp_file_paths(model_source: Any, role: str) -> List[str]:
    """The paths of the files of one role in a stored source, in order."""
    files = (model_source.get('files')
             if isinstance(model_source, dict) else None)
    return [entry['path'] for entry in (files or [])
            if isinstance(entry, dict) and entry.get('role') == role
            and isinstance(entry.get('path'), str)]


def register_llamacpp_model(event: Dict, context: Any) -> Dict:
    """
    Register a llama.cpp model record (no labeling, no training)
    POST /api/v1/models/llamacpp

    Request body:
    {
        "usecase_id": "string",
        "model_name": "string",
        "model_version": "string",
        "huggingface_repo": "org/name",
        "revision": "string",             // optional, default "main"
        "model_file": "path.gguf",        // the first shard of a split model
        "mmproj_file": "path.gguf",       // optional vision projector
        "engine_configuration": { ... },  // optional, partial
        "description": "string"  // optional
    }
    """
    try:
        # Extract user info
        user = get_user_from_event(event)
        user_id = user['user_id']

        # Parse request body
        body = json.loads(event.get('body') or '{}')
        if not isinstance(body, dict):
            return create_response(400, {
                'error': 'Request body must be a JSON object'})

        # Validate required fields
        required_fields = ['usecase_id', 'model_name', 'model_version']
        error = validate_required_fields(body, required_fields)
        if error:
            return create_response(400, {'error': error})

        usecase_id = body['usecase_id']

        # Check user access (DataScientist role required), matching
        # register_vllm_model
        if not check_user_access(user_id, usecase_id, 'DataScientist'):
            return create_response(403, {'error': 'Insufficient permissions'})

        # Validate the registration request before Hugging Face is asked —
        # any finding means no record is written and nothing is marked
        # publish-eligible (Requirement 10.5)
        findings = validate_llamacpp_registration(body)
        if findings:
            return create_response(400, {
                'error': 'llama.cpp model registration validation failed',
                'findings': findings
            })

        model_name = body['model_name'].strip()
        model_version = body['model_version'].strip()
        description = body.get('description') or ''

        # The use case must exist, as for a vLLM registration
        get_usecase_details(usecase_id)

        # Resolve the source on Hugging Face: the commit of the revision,
        # every shard of a split model, and each file's size and SHA-256
        # (Requirements 10.2, 10.3, 10.4). Any finding means no record.
        model_source, findings = resolve_llamacpp_source(
            body.get('huggingface_repo'), body.get('revision'),
            body.get('model_file'), body.get('mmproj_file'))
        if findings:
            return create_response(400, {
                'error': 'llama.cpp model registration validation failed',
                'findings': findings
            })

        # Complete engine configuration: supplied values overlaid on
        # defaults (10.6)
        engine_configuration = resolve_llamacpp_engine_configuration(
            body.get('engine_configuration'))

        # Read the summary of the GGUF headers of the model files within
        # its budget (11.1). A summary that cannot be read leaves the fit
        # check unverified and never fails the registration (11.4).
        summary, files_read, reason = llamacpp_fit_check.read_gguf_summary(
            model_source, fetch_range=llamacpp_fetch_range,
            deadline=time.monotonic() + LLAMACPP_SUMMARY_BUDGET_SECONDS)

        # ctx_size may not exceed the model's trained context (11.7)
        findings = llamacpp_trained_context_findings(
            engine_configuration, summary)
        if findings:
            return create_response(400, {
                'error': 'llama.cpp model registration validation failed',
                'findings': findings
            })

        # Non-blocking preflight fit check: no network call, never raises
        fit_check = llamacpp_fit_check.evaluate_llamacpp_fit(
            engine_configuration, summary, files=files_read, reason=reason)

        # Store the LlamaCpp_Model_Record in the training-jobs table
        training_id = str(uuid.uuid4())
        table = dynamodb.Table(TRAINING_JOBS_TABLE)
        timestamp = int(datetime.utcnow().timestamp() * 1000)

        # DynamoDB-compatible copies used for both the record write and
        # the audit event details
        model_source_ddb = _to_dynamo_compatible(model_source)
        engine_configuration_ddb = _to_dynamo_compatible(engine_configuration)

        training_item = {
            'training_id': training_id,
            'usecase_id': usecase_id,
            'model_name': model_name,
            'model_version': model_version,
            'model_type': 'llamacpp',
            'source': 'llamacpp',
            'description': description,
            'status': 'Completed',  # publish-eligible immediately, like vLLM
            'publish_eligible': True,
            'model_source': model_source_ddb,
            'engine_configuration': engine_configuration_ddb,
            'created_by': user['email'],
            'created_at': timestamp,
            'updated_at': timestamp
        }
        # The summary is absent from a record whose headers were not read
        if summary is not None:
            training_item['gguf_summary'] = _to_dynamo_compatible(summary)

        table.put_item(Item=training_item)

        # Log audit event with the model source and the configuration
        # (10.11). Neither holds a credential: none is used.
        log_audit_event(
            user_id=user_id,
            action='register_llamacpp_model',
            resource_type='training_job',
            resource_id=training_id,
            result='success',
            details={
                'model_name': model_name,
                'model_version': model_version,
                'model_source': model_source_ddb,
                'engine_configuration': engine_configuration_ddb
            }
        )

        logger.info(f"llama.cpp model registered successfully: {training_id}")

        return create_response(201, {
            'training_id': training_id,
            'publish_eligible': True,
            'model_source': model_source,
            'fit_check': fit_check
        })

    except LlamaCppSourceUnavailable as e:
        logger.warning(f"llama.cpp registration without Hugging Face: {str(e)}")
        return create_response(503, {
            'error': f'{str(e)}. No model was registered; try again later.'})
    except ValueError as e:
        logger.error(f"Validation error: {str(e)}")
        return create_response(400, {'error': str(e)})
    except Exception as e:
        logger.error(f"Unexpected error: {str(e)}")
        return create_response(500, {'error': 'Internal server error'})


def get_llamacpp_engine_spec(event: Dict, context: Any) -> Dict:
    """
    Get the llama.cpp engine configuration specification
    GET /api/v1/models/llamacpp/engine-spec
    """
    spec = {
        'description': 'llama.cpp engine configuration settings, defaults, '
                       'and accepted ranges. Omitted settings receive their '
                       'documented default values at registration time.',
        'settings': {
            'ctx_size': {
                'default': LLAMACPP_ENGINE_DEFAULTS['ctx_size'],
                'type': 'integer',
                'range': _llamacpp_setting_range('ctx_size'),
                'description': 'Context length the engine serves, in '
                               'tokens: the prompt, its images and the '
                               'answer together. The KV cache for the whole '
                               'context is allocated when the model loads, '
                               'so a larger value needs more GPU memory. It '
                               'may not exceed the context length the model '
                               'was trained with, and with a vision '
                               'projector it is at least image_min_tokens '
                               f'plus {LLAMACPP_IMAGE_CONTEXT_HEADROOM_TOKENS}.'
            },
            'image_min_tokens': {
                'default': LLAMACPP_ENGINE_DEFAULTS['image_min_tokens'],
                'type': 'integer',
                'range': _llamacpp_setting_range('image_min_tokens'),
                'description': 'Fewest tokens an image is given. Used only '
                               'by a model with a vision projector. Small '
                               'text in an image needs enough of them to be '
                               'read.'
            },
            'image_max_tokens': {
                'default': LLAMACPP_ENGINE_DEFAULTS['image_max_tokens'],
                'type': 'integer',
                'nullable': True,
                'range': _llamacpp_setting_range('image_max_tokens'),
                'description': 'Most tokens an image is given. Used only by '
                               'a model with a vision projector. Null keeps '
                               'the model\'s own value.'
            },
            'cache_ram_mib': {
                'default': LLAMACPP_ENGINE_DEFAULTS['cache_ram_mib'],
                'type': 'integer',
                'range': _llamacpp_setting_range('cache_ram_mib'),
                'description': 'Host memory the engine\'s prompt cache may '
                               'use, in MiB. 0 disables the cache.'
            },
            'target_gpu_memory_mib': {
                'default': LLAMACPP_ENGINE_DEFAULTS['target_gpu_memory_mib'],
                'type': 'integer',
                'nullable': True,
                'range': _llamacpp_setting_range('target_gpu_memory_mib'),
                'description': 'Memory of the GPU the model is sized for, in '
                               'MiB. The fit check compares the model\'s GPU '
                               'requirement with it; the engine is never '
                               'given it. Null leaves the fit check '
                               'unverified.'
            }
        },
        'source': {
            'description': 'GGUF files in a public Hugging Face repository '
                           'that is not gated.',
            'huggingface_repo': {
                'type': 'string',
                'format': '{organization}/{name}',
                'example': 'example-org/example-model-GGUF'
            },
            'revision': {
                'type': 'string',
                'format': 'a branch, a tag or a commit id; resolved to a '
                          'commit id at registration',
                'default': 'main'
            },
            'model_file': {
                'type': 'string',
                'format': 'the path of a .gguf file; for a split model, the '
                          'path of its first shard',
                'example': 'example-model-Q4_K_M-00001-of-00003.gguf'
            },
            'mmproj_file': {
                'type': 'string',
                'format': 'the path of the .gguf file of the vision '
                          'projector; optional',
                'example': 'mmproj-example-model-Q8_0.gguf'
            }
        }
    }

    return create_response(200, spec)


# Path shape for the engine-configuration update endpoint (routing + fallback
# training_id extraction when pathParameters is absent).
LLAMACPP_ENGINE_CONFIG_PATH_RE = re.compile(
    r'/models/llamacpp/([^/]+)/engine-configuration/?$')


def update_llamacpp_engine_configuration(event: Dict, context: Any) -> Dict:
    """
    Update the stored Engine_Configuration of a registered llama.cpp model
    PUT /api/v1/models/llamacpp/{training_id}/engine-configuration

    Request body: either the partial engine settings object directly, or
    wrapped as {"engine_configuration": {...}}. Every supplied setting is
    validated with the registration rules (unknown keys rejected fail
    closed); valid settings are overlaid onto the stored configuration, the
    rules across settings are applied to the result, and it is written back
    (Requirement 10.7). A stored summary of the GGUF headers is reused,
    because the files are fixed by their digests, and an absent one is read
    again and stored with the configuration. The response carries the
    complete updated configuration, a re-package/publish notice, and the
    fit-check result (10.9, 11.1).
    """
    try:
        user = get_user_from_event(event)
        user_id = user['user_id']

        # training_id from the path
        path_params = event.get('pathParameters') or {}
        training_id = path_params.get('training_id')
        if not training_id:
            match = LLAMACPP_ENGINE_CONFIG_PATH_RE.search(event.get('path', ''))
            training_id = match.group(1) if match else None
        if not training_id:
            return create_response(400, {
                'error': 'training_id path parameter is required'})

        # Supplied settings: accept the settings object directly or wrapped
        # under an engine_configuration key
        body = json.loads(event.get('body') or '{}')
        if not isinstance(body, dict):
            return create_response(400, {
                'error': 'Request body must be a JSON object of engine settings'})
        supplied = body.get('engine_configuration') \
            if isinstance(body.get('engine_configuration'), dict) else body

        # Load the record
        table = dynamodb.Table(TRAINING_JOBS_TABLE)
        response = table.get_item(Key={'training_id': training_id})
        if 'Item' not in response:
            return create_response(404, {
                'error': f'Model {training_id} not found'})
        record = response['Item']

        # Reject records that are not llama.cpp records
        if record.get('model_type') != 'llamacpp' \
                and record.get('source') != 'llamacpp':
            return create_response(400, {
                'error': f'Model {training_id} is not a llama.cpp model '
                         f'record; an engine configuration can only be '
                         f'updated on llama.cpp models'})

        # RBAC: DataScientist on the use case, mirroring registration
        if not check_user_access(user_id, record.get('usecase_id'), 'DataScientist'):
            return create_response(403, {'error': 'Insufficient permissions'})

        model_source = _decimal_to_native(record.get('model_source'))
        stored = _decimal_to_native(record.get('engine_configuration'))
        if not isinstance(stored, dict):
            stored = {}

        # Validate every supplied setting with the registration rules —
        # unknown keys rejected fail closed, and the rules across settings
        # applied to the supplied settings overlaid onto the stored
        # configuration; any finding leaves the stored configuration
        # unchanged
        previous = resolve_llamacpp_engine_configuration(None, stored)
        updated = resolve_llamacpp_engine_configuration(supplied, stored)
        if not supplied:
            findings = [_llamacpp_finding(
                'engine_configuration', supplied,
                'at least one engine setting must be supplied')]
        else:
            findings = _llamacpp_unknown_setting_findings(supplied)
            findings.extend(validate_llamacpp_engine_configuration(
                updated,
                has_projector=bool(
                    _llamacpp_file_paths(model_source, 'mmproj'))))
        if findings:
            return create_response(400, {
                'error': 'Engine configuration update validation failed',
                'findings': findings
            })

        # The summary of the GGUF headers: the stored one, or a new reading
        # for a record that has none
        summary = _decimal_to_native(record.get('gguf_summary'))
        if not isinstance(summary, dict) or not summary:
            summary = None
        files_read, reason = _llamacpp_file_paths(model_source, 'model'), None
        summary_was_read = False
        if summary is None:
            summary, files_read, reason = \
                llamacpp_fit_check.read_gguf_summary(
                    model_source, fetch_range=llamacpp_fetch_range,
                    deadline=time.monotonic()
                    + LLAMACPP_SUMMARY_BUDGET_SECONDS)
            summary_was_read = summary is not None

        # ctx_size may not exceed the model's trained context (11.7)
        findings = llamacpp_trained_context_findings(updated, summary)
        if findings:
            return create_response(400, {
                'error': 'Engine configuration update validation failed',
                'findings': findings
            })

        # Write the configuration, with a summary that was read just now
        updated_ddb = _to_dynamo_compatible(updated)
        timestamp = int(datetime.utcnow().timestamp() * 1000)
        update_expression = 'SET engine_configuration = :cfg, updated_at = :ts'
        expression_values = {':cfg': updated_ddb, ':ts': timestamp}
        if summary_was_read:
            update_expression += ', gguf_summary = :summary'
            expression_values[':summary'] = _to_dynamo_compatible(summary)
        table.update_item(
            Key={'training_id': training_id},
            UpdateExpression=update_expression,
            ExpressionAttributeValues=expression_values
        )

        # Audit with the model source and the before/after values (10.11)
        log_audit_event(
            user_id=user_id,
            action='update_llamacpp_engine_configuration',
            resource_type='training_job',
            resource_id=training_id,
            result='success',
            details={
                'model_name': record.get('model_name'),
                'model_version': record.get('model_version'),
                'model_source': record.get('model_source'),
                'previous_engine_configuration': _to_dynamo_compatible(previous),
                'updated_engine_configuration': updated_ddb
            }
        )

        logger.info(f"llama.cpp engine configuration updated: {training_id}")

        # Non-blocking fit check against the updated configuration
        fit_check = llamacpp_fit_check.evaluate_llamacpp_fit(
            updated, summary, files=files_read, reason=reason)

        return create_response(200, {
            'training_id': training_id,
            'engine_configuration': updated,
            'notice': 'Engine configuration updated. The change takes '
                      'effect only after the model is packaged and '
                      'published again.',
            'fit_check': fit_check
        })

    except ValueError as e:
        logger.error(f"Validation error: {str(e)}")
        return create_response(400, {'error': str(e)})
    except Exception as e:
        logger.error(f"Unexpected error: {str(e)}")
        return create_response(500, {'error': 'Internal server error'})


def get_usecase_details(usecase_id: str) -> Dict:
    """Get use case details from DynamoDB"""
    try:
        table = dynamodb.Table(USECASES_TABLE)
        response = table.get_item(Key={'usecase_id': usecase_id})
        
        if 'Item' not in response:
            raise ValueError(f"Use case {usecase_id} not found")
        
        return response['Item']
    except Exception as e:
        logger.error(f"Error getting use case details: {str(e)}")
        raise


class ModelValidationError(Exception):
    """Custom exception for model validation errors"""
    def __init__(self, message: str, details: List[str] = None):
        self.message = message
        self.details = details or []
        super().__init__(self.message)


def validate_config_yaml(config_path: str) -> Tuple[int, int]:
    """
    Validate config.yaml structure and extract image dimensions
    Returns: (image_width, image_height)
    """
    try:
        with open(config_path, 'r') as f:
            config = yaml.safe_load(f)
        
        if not config:
            raise ModelValidationError("config.yaml is empty")
        
        if 'dataset' not in config:
            raise ModelValidationError("config.yaml missing 'dataset' section")
        
        dataset = config['dataset']
        
        if 'image_width' not in dataset:
            raise ModelValidationError("config.yaml missing 'dataset.image_width'")
        
        if 'image_height' not in dataset:
            raise ModelValidationError("config.yaml missing 'dataset.image_height'")
        
        image_width = dataset['image_width']
        image_height = dataset['image_height']
        
        # Validate dimensions are positive integers
        if not isinstance(image_width, int) or image_width <= 0:
            raise ModelValidationError(f"Invalid image_width: {image_width}. Must be positive integer.")
        
        if not isinstance(image_height, int) or image_height <= 0:
            raise ModelValidationError(f"Invalid image_height: {image_height}. Must be positive integer.")
        
        logger.info(f"Validated config.yaml: {image_width}x{image_height}")
        return image_width, image_height
        
    except yaml.YAMLError as e:
        raise ModelValidationError(f"Invalid YAML in config.yaml: {str(e)}")


def validate_mochi_json(mochi_path: str) -> Tuple[List[int], str]:
    """
    Validate mochi.json structure and extract input shape
    Returns: (input_shape, model_type)
    """
    try:
        with open(mochi_path, 'r') as f:
            mochi = json.load(f)
        
        if not mochi:
            raise ModelValidationError("mochi.json is empty")
        
        if 'stages' not in mochi:
            raise ModelValidationError("mochi.json missing 'stages' array")
        
        stages = mochi['stages']
        if not stages or not isinstance(stages, list):
            raise ModelValidationError("mochi.json 'stages' must be a non-empty array")
        
        first_stage = stages[0]
        
        if 'input_shape' not in first_stage:
            raise ModelValidationError("mochi.json missing 'stages[0].input_shape'")
        
        if 'type' not in first_stage:
            raise ModelValidationError("mochi.json missing 'stages[0].type'")
        
        input_shape = first_stage['input_shape']
        model_type = first_stage['type']
        
        # Validate input_shape format [N, C, H, W]
        if not isinstance(input_shape, list) or len(input_shape) != 4:
            raise ModelValidationError(
                f"Invalid input_shape: {input_shape}. Must be [batch, channels, height, width]"
            )
        
        for i, dim in enumerate(input_shape):
            if not isinstance(dim, int) or dim <= 0:
                raise ModelValidationError(
                    f"Invalid input_shape dimension at index {i}: {dim}. Must be positive integer."
                )
        
        logger.info(f"Validated mochi.json: input_shape={input_shape}, type={model_type}")
        return input_shape, model_type
        
    except json.JSONDecodeError as e:
        raise ModelValidationError(f"Invalid JSON in mochi.json: {str(e)}")


def validate_manifest_json(manifest_path: str) -> Dict:
    """
    Validate export_artifacts/manifest.json structure
    Returns: manifest data
    """
    try:
        with open(manifest_path, 'r') as f:
            manifest = json.load(f)
        
        if not manifest:
            raise ModelValidationError("manifest.json is empty")
        
        if 'model_graph' not in manifest:
            raise ModelValidationError("manifest.json missing 'model_graph'")
        
        # Check for input_shape in manifest or model_graph
        input_shape = manifest.get('input_shape')
        if not input_shape:
            # Try to get from model_graph stages
            stages = manifest.get('model_graph', {}).get('stages', [])
            if stages:
                input_shape = stages[0].get('input_shape')
        
        if not input_shape:
            raise ModelValidationError(
                "manifest.json missing 'input_shape'. Must be in root or model_graph.stages[0]"
            )
        
        logger.info(f"Validated manifest.json: input_shape={input_shape}")
        return manifest
        
    except json.JSONDecodeError as e:
        raise ModelValidationError(f"Invalid JSON in manifest.json: {str(e)}")


def find_model_artifact_file(export_artifacts_dir: str) -> Tuple[str, str]:
    """
    Find the model weight file in export_artifacts. Accepts a PyTorch model
    (.pt, legacy DLR/Neo path) or an ONNX model (.onnx, pluggable ONNX Runtime
    engine — used for BYO detection/segmentation models).

    Returns: (filename, framework) where framework is 'PYTORCH' or 'ONNX'.
    """
    pt_files = []
    onnx_files = []

    for file in os.listdir(export_artifacts_dir):
        # Defence in depth (CWE-59, G2): a model weight is only
        # ever a real regular file. safe_extractall already rejects link members
        # at extraction, so this never fires for a vetted archive, but it
        # guarantees the located model is a regular file and never a symlink
        # whose target's bytes a later shutil.copy would follow.
        full_path = os.path.join(export_artifacts_dir, file)
        if os.path.islink(full_path) or not os.path.isfile(full_path):
            continue
        if file.endswith('.pt'):
            pt_files.append(file)
        elif file.endswith('.onnx'):
            onnx_files.append(file)

    # Prefer .pt (legacy path); fall back to .onnx.
    if pt_files:
        if len(pt_files) > 1:
            logger.warning(f"Multiple .pt files found: {pt_files}. Using first: {pt_files[0]}")
        return pt_files[0], 'PYTORCH'
    if onnx_files:
        if len(onnx_files) > 1:
            logger.warning(f"Multiple .onnx files found: {onnx_files}. Using first: {onnx_files[0]}")
        return onnx_files[0], 'ONNX'

    raise ModelValidationError(
        "No model weight file found in export_artifacts/. "
        "Model must include a PyTorch (.pt) or ONNX (.onnx) model file."
    )


def validate_dimensions_match(
    config_width: int, 
    config_height: int, 
    input_shape: List[int]
) -> None:
    """
    Validate that config.yaml dimensions match input_shape
    input_shape format: [batch, channels, height, width]
    """
    shape_height = input_shape[2]
    shape_width = input_shape[3]
    
    if config_width != shape_width or config_height != shape_height:
        raise ModelValidationError(
            f"Dimension mismatch: config.yaml has {config_width}x{config_height}, "
            f"but input_shape is [_, _, {shape_height}, {shape_width}]. "
            "Image dimensions must match."
        )


def validate_model_artifact(model_s3_uri: str, usecase: Dict, *, purpose: str) -> Dict:
    """
    Download and validate model artifact structure
    Returns: validation result with extracted metadata

    The S3 client comes from `get_s3_client_for_bucket`, which binds the
    artifact's bucket to the use case's configured buckets before any STS
    call and selects the role the portal uses for that bucket (the Data
    Account role for `data_s3_bucket` on a separate-Data-Account use case).
    A refused bucket raises BucketConfigError here, before any download,
    even for a caller that skipped the handler's own pre-check.
    """
    temp_dir = None
    validation_errors = []
    validation_warnings = []
    
    try:
        # Parse S3 URI and obtain the bucket-bound client
        bucket, key = parse_s3_uri(model_s3_uri)
        s3_client = get_s3_client_for_bucket(
            usecase, bucket, f"{purpose}-{int(time.time())}"[:64])
        
        # Create temp directory
        temp_dir = tempfile.mkdtemp(prefix="model_validation_")
        
        # Download model artifact
        local_tar = os.path.join(temp_dir, 'model.tar.gz')
        logger.info(f"Downloading model from {model_s3_uri}")
        
        try:
            s3_client.download_file(bucket, key, local_tar)
        except ClientError as e:
            error_code = e.response.get('Error', {}).get('Code', '')
            if error_code == '404' or error_code == 'NoSuchKey':
                raise ModelValidationError(f"Model artifact not found at {model_s3_uri}")
            elif error_code == 'AccessDenied':
                raise ModelValidationError(
                    f"Access denied to {model_s3_uri}. "
                    "Ensure the UseCase role has permission to read from this bucket."
                )
            raise
        
        # Verify it's a valid tar.gz
        if not tarfile.is_tarfile(local_tar):
            raise ModelValidationError(
                "Model artifact is not a valid tar.gz file. "
                "Please provide a gzipped tar archive."
            )
        
        # Extract tar.gz
        extract_dir = os.path.join(temp_dir, 'extracted')
        os.makedirs(extract_dir, exist_ok=True)
        
        logger.info("Extracting model archive")
        # Safe extraction (CWE-59): reject any symlink /
        # hard-link / device / absolute-path / '..' member before anything is
        # read, so a crafted export_artifacts/model.onnx -> <secret> (or a linked
        # required file) is rejected here instead of being accepted by the
        # existence / location checks below. Shares the detector-conversion
        # screen; never uses a 3.12-only tarfile extraction filter.
        dconv.safe_extractall(local_tar, extract_dir)
        
        # Check required files exist
        missing_files = []
        for required_file, description in REQUIRED_FILES.items():
            file_path = os.path.join(extract_dir, required_file)
            if not os.path.exists(file_path):
                missing_files.append(f"  - {required_file}: {description}")
        
        if missing_files:
            raise ModelValidationError(
                "Missing required files in model artifact:\n" + "\n".join(missing_files),
                details=missing_files
            )
        
        # Validate each file and extract metadata
        config_path = os.path.join(extract_dir, 'config.yaml')
        mochi_path = os.path.join(extract_dir, 'mochi.json')
        manifest_path = os.path.join(extract_dir, 'export_artifacts', 'manifest.json')
        export_artifacts_dir = os.path.join(extract_dir, 'export_artifacts')
        
        # Validate config.yaml
        image_width, image_height = validate_config_yaml(config_path)
        
        # Validate mochi.json
        input_shape, model_type = validate_mochi_json(mochi_path)
        
        # Validate manifest.json
        manifest = validate_manifest_json(manifest_path)
        
        # Find the model weight file (.pt PyTorch or .onnx ONNX Runtime)
        model_file, framework = find_model_artifact_file(export_artifacts_dir)
        
        # Validate dimensions match
        validate_dimensions_match(image_width, image_height, input_shape)
        
        # Build validation result
        result = {
            'valid': True,
            'model_s3_uri': model_s3_uri,
            'metadata': {
                'image_width': image_width,
                'image_height': image_height,
                'input_shape': input_shape,
                'model_type': model_type,
                'pt_file': model_file,
                'model_file': model_file,
                'framework': framework,
                'framework_version': '1.8' if framework == 'PYTORCH' else 'onnx'
            },
            'files_found': list(REQUIRED_FILES.keys()) + [f'export_artifacts/{model_file}'],
            'warnings': validation_warnings
        }
        
        logger.info(f"Model validation successful: {result['metadata']}")
        return result
        
    except ModelValidationError:
        raise
    except BucketConfigError:
        # A refused or malformed bucket is the caller's 400 body, not a
        # validation failure of the artifact.
        raise
    except Exception as e:
        # safe_extractall's ConversionValidationError('tar-member', ...) for a
        # hostile archive lands here and is re-raised as the import endpoint's
        # own ModelValidationError -> HTTP 400 with 'tar-member' inside the
        # message (str(e) carries it). This is intentionally the import path's
        # long-standing fail-closed contract: `details` is a List[str] rendered
        # verbatim by the UI, and no caller keys on a structured `rule` field at
        # this endpoint (the structured 422 + rule belongs to the packaging
        # path), so the rejection is not reshaped here.
        logger.error(f"Unexpected error during validation: {str(e)}")
        raise ModelValidationError(f"Validation failed: {str(e)}")
    finally:
        # Cleanup temp directory
        if temp_dir and os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


def validate_model(event: Dict, context: Any) -> Dict:
    """
    Validate a model artifact without importing
    POST /api/v1/models/validate
    
    Request body:
    {
        "usecase_id": "string",
        "model_s3_uri": "s3://bucket/path/model.tar.gz"
    }
    """
    try:
        # Extract user info
        user = get_user_from_event(event)
        user_id = user['user_id']
        
        # Parse request body
        body = json.loads(event.get('body', '{}'))
        
        # Validate required fields
        required_fields = ['usecase_id', 'model_s3_uri']
        error = validate_required_fields(body, required_fields)
        if error:
            return create_response(400, {'error': error})
        
        usecase_id = body['usecase_id']
        model_s3_uri = body['model_s3_uri'].strip()
        
        # Check user access (DataScientist role required, the same gate as
        # import_model: validation performs the same privileged download)
        if not check_user_access(user_id, usecase_id, 'DataScientist'):
            return create_response(403, {'error': 'Insufficient permissions'})
        
        # Validate S3 URI format
        if not model_s3_uri.startswith('s3://'):
            return create_response(400, {
                'error': 'Invalid model_s3_uri. Must be an S3 URI (s3://bucket/path/model.tar.gz)'
            })
        
        if not model_s3_uri.endswith('.tar.gz'):
            return create_response(400, {
                'error': 'Model artifact must be a .tar.gz file'
            })
        
        # Get use case details
        usecase = get_usecase_details(usecase_id)
        
        # Bind the artifact's bucket to the use case's configured buckets
        # before any credential step (use-case bucket configuration, §3)
        bucket, _key = parse_s3_uri(model_s3_uri)
        assert_bucket_allowed(usecase, bucket, 'model-validate',
                              actor=user, event=event)
        
        # Validate model artifact (the client is bucket-bound inside)
        validation_result = validate_model_artifact(
            model_s3_uri, usecase, purpose='model-validate')
        
        return create_response(200, validation_result)
        
    except ModelValidationError as e:
        logger.error(f"Model validation failed: {e.message}")
        return create_response(400, {
            'valid': False,
            'error': e.message,
            'details': e.details
        })
    except BucketConfigError as e:
        return bucket_config_error_response(e)
    except ValueError as e:
        logger.error(f"Validation error: {str(e)}")
        return create_response(400, {'error': str(e)})
    except Exception as e:
        logger.error(f"Unexpected error: {str(e)}")
        return create_response(500, {'error': 'Internal server error'})


# Arch each fine-tunable checkpoint kind belongs to (mirrors checkpoint_probe.
# ARCHES minus its trailing None; rfdetr-seg-support C25 adds rf_detr_seg, the
# arch the probe assigns a Seg checkpoint, so its sidecar descriptor imports).
FINE_TUNABLE_ARCHES = ('yolo', 'rf_detr', 'rf_detr_seg')


def validate_fine_tunable(raw: Any, usecase_bucket: str) -> Tuple[Any, str]:
    """Validate the optional ``fine_tunable`` field of an import body.

    Smart Import (model_converter.convert_model) sends it when it kept the
    original ``.pt``/``.pth`` as a sidecar object; a direct POST never does.
    Returns ``(value, error)``: ``(None, '')`` when the field is absent/null,
    ``(dict, '')`` for a well-formed descriptor, else ``(None, <reason>)``.

    The record is what later feeds ``resolve_base_model('imported', ...)`` and
    therefore ``BASE_WEIGHTS_S3`` for a SageMaker job, so ``checkpoint_s3`` is
    pinned to THIS use case's bucket under the converter's prefix — a caller
    cannot point a base model at an arbitrary object.
    """
    if raw is None:
        return None, ''
    if not isinstance(raw, dict):
        return None, 'fine_tunable must be an object or null'

    arch = raw.get('arch')
    if arch not in FINE_TUNABLE_ARCHES:
        return None, (
            f"fine_tunable.arch must be one of: {', '.join(FINE_TUNABLE_ARCHES)}")

    kind = raw.get('kind')
    if kind not in FINE_TUNABLE_KINDS:
        return None, (
            f"fine_tunable.kind must be one of: {', '.join(FINE_TUNABLE_KINDS)}")

    checkpoint_s3 = raw.get('checkpoint_s3')
    expected_prefix = f"s3://{usecase_bucket}/converted-models/"
    if (not isinstance(checkpoint_s3, str)
            or not checkpoint_s3.startswith(expected_prefix)
            or len(checkpoint_s3) <= len(expected_prefix)):
        return None, (
            f"fine_tunable.checkpoint_s3 must be an S3 URI under {expected_prefix}")

    class_names = raw.get('class_names')
    if class_names is not None and (
            not isinstance(class_names, list)
            or not all(isinstance(n, str) for n in class_names)):
        return None, 'fine_tunable.class_names must be a list of strings or null'

    num_classes = raw.get('num_classes')
    if num_classes is not None and (
            isinstance(num_classes, bool) or not isinstance(num_classes, int)):
        return None, 'fine_tunable.num_classes must be an integer or null'

    return {
        'arch': arch,
        'kind': kind,
        'checkpoint_s3': checkpoint_s3,
        'class_names': class_names,
        'num_classes': num_classes,
    }, ''


def import_model(event: Dict, context: Any) -> Dict:
    """
    Import a pre-trained model (BYOM)
    POST /api/v1/models/import
    
    Request body:
    {
        "usecase_id": "string",
        "model_name": "string",
        "model_version": "string",
        "model_s3_uri": "s3://bucket/path/model.tar.gz",
        "description": "string",  // optional
        "auto_compile": true,  // optional, default false
        "compilation_targets": ["x86_64-cpu", "jetson-xavier-jp5"],  // optional
        "fine_tunable": {  // optional; set by Smart Import when it kept the checkpoint
            "arch": "yolo" | "rf_detr" | "rf_detr_seg",
            "kind": "ultralytics_checkpoint" | "rfdetr_checkpoint",
            "checkpoint_s3": "s3://<usecase bucket>/converted-models/.../checkpoint.pt",
            "class_names": ["..."] | null,
            "num_classes": 1 | null
        },
        "model_type": "instance_segmentation",  // optional override of the artifact's type
        "detection": { ... }  // optional; the record block Smart Import sends for an
                              // RF-DETR-Seg ONNX import (rfdetr-seg-support Req 8.3)
    }

    `model_type` and `detection` cross the same trust boundary `fine_tunable`
    does (the Internal_Invocation body of model_converter.convert_model, or a
    direct POST by a DataScientist) and are written on the record as given:
    `detection.{detection_arch, num_classes, class_names, score_threshold,
    mask_threshold, top_k, network_input_*, preserve_aspect, output_mode}` so
    Model Detail and the Base model control read a Seg import like a Seg
    training. Absent, the record is exactly what it was before.
    """
    try:
        # Extract user info
        user = get_user_from_event(event)
        user_id = user['user_id']
        
        # Parse request body
        body = json.loads(event.get('body', '{}'))
        
        # Validate required fields
        required_fields = ['usecase_id', 'model_name', 'model_version', 'model_s3_uri']
        error = validate_required_fields(body, required_fields)
        if error:
            return create_response(400, {'error': error})
        
        usecase_id = body['usecase_id']
        model_name = body['model_name'].strip()
        model_version = body['model_version'].strip()
        model_s3_uri = body['model_s3_uri'].strip()
        description = body.get('description', '')
        auto_compile = body.get('auto_compile', False)
        compilation_targets = body.get('compilation_targets', [])
        raw_fine_tunable = body.get('fine_tunable')
        
        # Check user access (DataScientist role required)
        if not check_user_access(user_id, usecase_id, 'DataScientist'):
            return create_response(403, {'error': 'Insufficient permissions'})
        
        # Validate S3 URI format
        if not model_s3_uri.startswith('s3://'):
            return create_response(400, {
                'error': 'Invalid model_s3_uri. Must be an S3 URI (s3://bucket/path/model.tar.gz)'
            })
        
        if not model_s3_uri.endswith('.tar.gz'):
            return create_response(400, {
                'error': 'Model artifact must be a .tar.gz file'
            })
        
        # Get use case details
        usecase = get_usecase_details(usecase_id)

        # Optional fine-tunable checkpoint descriptor (Requirement 7). Checked
        # before any S3 work so a malformed descriptor costs nothing.
        fine_tunable, ft_error = validate_fine_tunable(
            raw_fine_tunable, usecase.get('s3_bucket', ''))
        if ft_error:
            return create_response(400, {'error': ft_error})

        # Optional record block and model_type override of an RF-DETR-Seg ONNX
        # Smart Import (rfdetr-seg-support Req 8.3; same boundary as above).
        detection_block = body.get('detection')
        if detection_block is not None and not isinstance(detection_block, dict):
            return create_response(400, {'error': 'detection must be an object or null'})
        model_type_override = body.get('model_type')
        if model_type_override is not None and (
                not isinstance(model_type_override, str) or not model_type_override.strip()):
            return create_response(400, {'error': 'model_type must be a non-empty string or null'})
        
        # Bind the artifact's bucket to the use case's configured buckets
        # before any credential step (use-case bucket configuration, §3);
        # the persisted artifact_s3 is therefore always inside that set.
        bucket, _key = parse_s3_uri(model_s3_uri)
        assert_bucket_allowed(usecase, bucket, 'model-import',
                              actor=user, event=event)
        
        # Validate model artifact (the client is bucket-bound inside)
        logger.info(f"Validating model artifact: {model_s3_uri}")
        validation_result = validate_model_artifact(
            model_s3_uri, usecase, purpose='model-import')
        
        if not validation_result.get('valid'):
            return create_response(400, {
                'error': 'Model validation failed',
                'validation_result': validation_result
            })
        
        # Generate unique training ID (we reuse training_jobs table for imported models)
        training_id = str(uuid.uuid4())
        
        # Determine model type from validation
        # Shallow copy so validation_result (also persisted and echoed in the
        # response) keeps its original shape.
        metadata = dict(validation_result['metadata'])
        # The caller's override (Smart Import's Seg import) wins over the
        # artifact's stages[0].type; absent, the type is read as before.
        model_type = (model_type_override.strip() if model_type_override is not None
                      else metadata.get('model_type', 'imported'))
        # Always explicit (null when Smart Import kept nothing / direct import)
        # so Model Detail and resolve_base_model never have to guess.
        metadata['fine_tunable'] = fine_tunable
        
        # Map model type to standard types if possible. validate_mochi_json
        # returns stages[0].type, which for an RF-DETR-Seg package is the
        # Seg_Stage_Type of its Output_Mode (rfdetr-seg-support Req 8.3, 8.5).
        model_type_mapping = {
            'anomaly_detection': 'classification',
            'segmentation': 'segmentation',
            'classification': 'classification',
            'instance_segmentation': 'instance_segmentation',
            'rf_detr_instance_segmentation': 'instance_segmentation',
            'rf_detr_semantic_segmentation': 'instance_segmentation',
        }
        normalized_model_type = model_type_mapping.get(model_type.lower(), model_type)
        
        # Store imported model in training jobs table
        table = dynamodb.Table(TRAINING_JOBS_TABLE)
        timestamp = int(datetime.utcnow().timestamp() * 1000)
        
        training_item = {
            'training_id': training_id,
            'usecase_id': usecase_id,
            'model_name': model_name,
            'model_version': model_version,
            'model_type': normalized_model_type,
            'description': description,
            'source': 'imported',  # Mark as imported model
            'artifact_s3': model_s3_uri,
            'status': 'Completed',  # Imported models are already "trained"
            'progress': 100,
            'validation_result': validation_result,
            'metadata': metadata,
            'created_by': user['email'],
            'created_at': timestamp,
            'updated_at': timestamp,
            'completed_at': timestamp,
            'auto_compile': auto_compile,
            'compilation_targets': compilation_targets
        }
        if detection_block is not None:
            # The Seg import's record block (Req 8.3), floats as Decimal for
            # DynamoDB; no key on every other import (Req 17.1).
            training_item['detection'] = _to_dynamo_compatible(detection_block)
        
        table.put_item(Item=training_item)
        
        # Log audit event
        log_audit_event(
            user_id=user_id,
            action='import_model',
            resource_type='training_job',
            resource_id=training_id,
            result='success',
            details={
                'model_name': model_name,
                'model_version': model_version,
                'model_s3_uri': model_s3_uri,
                'model_type': normalized_model_type,
                'auto_compile': auto_compile
            }
        )
        
        logger.info(f"Model imported successfully: {training_id}")
        
        # If auto_compile is enabled, trigger compilation
        if auto_compile and compilation_targets:
            try:
                logger.info(f"Auto-compile enabled, triggering compilation for targets: {compilation_targets}")
                
                # Invoke compilation Lambda
                lambda_client = boto3.client('lambda')
                compilation_function_name = os.environ.get('COMPILATION_FUNCTION_NAME')
                
                if compilation_function_name:
                    compilation_event = {
                        'httpMethod': 'POST',
                        'path': f'/api/v1/training/{training_id}/compile',
                        'pathParameters': {'id': training_id},
                        'body': json.dumps({
                            'targets': compilation_targets,
                            'auto_triggered': True
                        }),
                        'requestContext': {
                            'authorizer': {
                                'claims': {
                                    'sub': user_id,
                                    'email': user['email'],
                                    'cognito:username': user.get('username', user_id)
                                }
                            }
                        },
                        # A direct invoke: the compilation handler skips its
                        # role check and attributes the compile to the importer.
                        INTERNAL_MARKER_KEY: internal_marker('model_import', 'auto_compile', user_id),
                    }
                    
                    lambda_client.invoke(
                        FunctionName=compilation_function_name,
                        InvocationType='Event',  # Async
                        Payload=json.dumps(compilation_event)
                    )
                    
                    logger.info(f"Triggered compilation for imported model {training_id}")
                else:
                    logger.warning("COMPILATION_FUNCTION_NAME not set, skipping auto-compile")
                    
            except Exception as e:
                logger.error(f"Error triggering auto-compile: {str(e)}")
                # Don't fail the import if compilation trigger fails
        
        return create_response(201, {
            'training_id': training_id,
            'model_name': model_name,
            'model_version': model_version,
            'status': 'Completed',
            'source': 'imported',
            'validation_result': validation_result,
            'message': 'Model imported successfully',
            'auto_compile_triggered': auto_compile and bool(compilation_targets)
        })
        
    except ModelValidationError as e:
        logger.error(f"Model validation failed: {e.message}")
        return create_response(400, {
            'error': f'Model validation failed: {e.message}',
            'details': e.details
        })
    except BucketConfigError as e:
        return bucket_config_error_response(e)
    except ValueError as e:
        logger.error(f"Validation error: {str(e)}")
        return create_response(400, {'error': str(e)})
    except Exception as e:
        logger.error(f"Unexpected error: {str(e)}")
        return create_response(500, {'error': 'Internal server error'})


def get_model_format_spec(event: Dict, context: Any) -> Dict:
    """
    Get the required model format specification
    GET /api/v1/models/format-spec
    """
    spec = {
        'description': 'DDA-compatible model artifact format specification',
        'format': 'tar.gz',
        'framework': 'PyTorch 1.8',
        'required_structure': {
            'config.yaml': {
                'description': 'Configuration file with image dimensions',
                'required_fields': {
                    'dataset.image_width': 'Positive integer - input image width',
                    'dataset.image_height': 'Positive integer - input image height'
                },
                'example': '''dataset:
  image_width: 224
  image_height: 224'''
            },
            'mochi.json': {
                'description': 'Model graph definition with input shape',
                'required_fields': {
                    'stages[0].type': 'Model type (e.g., "anomaly_detection")',
                    'stages[0].input_shape': 'Array [batch, channels, height, width]'
                },
                'example': '''{
  "stages": [{
    "type": "anomaly_detection",
    "input_shape": [1, 3, 224, 224]
  }]
}'''
            },
            'export_artifacts/manifest.json': {
                'description': 'Model metadata and compilable models info',
                'required_fields': {
                    'model_graph': 'Model graph structure',
                    'input_shape': 'Input shape array (can be in root or model_graph.stages[0])'
                }
            },
            'export_artifacts/*.pt': {
                'description': 'PyTorch model file',
                'notes': 'Single .pt file containing the trained model weights'
            }
        },
        'validation_rules': [
            'Image dimensions in config.yaml must match input_shape[2] (height) and input_shape[3] (width)',
            'input_shape must be [batch, channels, height, width] format',
            'All dimension values must be positive integers',
            'Model file must be PyTorch 1.8 compatible'
        ],
        'supported_compilation_targets': [
            'jetson-xavier-jp5',
            'jetson-xavier-jp6',
            'x86_64-cpu',
            'x86_64-cuda',
            'arm64-cpu',
            'onnx'
        ]
    }
    
    return create_response(200, spec)


def handler(event: Dict, context: Any) -> Dict:
    """Main Lambda handler - routes to appropriate function"""
    try:
        http_method = event.get('httpMethod')
        path = event.get('path', '')
        
        # Handle CORS preflight requests
        if http_method == 'OPTIONS':
            return {
                'statusCode': 200,
                'headers': {
                    'Access-Control-Allow-Origin': '*',
                    'Access-Control-Allow-Headers': 'Content-Type,Authorization,X-Amz-Date,X-Api-Key,X-Amz-Security-Token',
                    'Access-Control-Allow-Methods': 'GET,POST,PUT,DELETE,OPTIONS',
                    'Access-Control-Max-Age': '86400'
                },
                'body': ''
            }
        
        # Route to appropriate handler
        if http_method == 'POST' and '/models/validate' in path:
            return validate_model(event, context)
        elif http_method == 'POST' and '/models/import' in path:
            return import_model(event, context)
        elif http_method == 'POST' and '/models/vllm' in path:
            return register_vllm_model(event, context)
        elif http_method == 'GET' and '/models/vllm/engine-spec' in path:
            return get_vllm_engine_spec(event, context)
        elif http_method == 'PUT' and VLLM_ENGINE_CONFIG_PATH_RE.search(path):
            return update_vllm_engine_configuration(event, context)
        elif http_method == 'POST' and '/models/llamacpp' in path:
            return register_llamacpp_model(event, context)
        elif http_method == 'GET' and '/models/llamacpp/engine-spec' in path:
            return get_llamacpp_engine_spec(event, context)
        elif http_method == 'PUT' and LLAMACPP_ENGINE_CONFIG_PATH_RE.search(path):
            return update_llamacpp_engine_configuration(event, context)
        elif http_method == 'GET' and '/models/format-spec' in path:
            return get_model_format_spec(event, context)
        else:
            return create_response(404, {'error': 'Not found'})
            
    except Exception as e:
        logger.error(f"Handler error: {str(e)}")
        return create_response(500, {'error': 'Internal server error'})
