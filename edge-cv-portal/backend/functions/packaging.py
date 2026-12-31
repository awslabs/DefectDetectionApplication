"""
Model packaging Lambda functions
Implements component packaging for Greengrass deployment
Based on DDA_Greengrass_Component_Creator.ipynb Phases 1-2

Simplified version that uses basic Python file operations instead of
complex storage management utilities.

Version: 2.0.0 - Simplified packaging without storage management utilities
"""
import json
import os
import logging
from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime
from decimal import Decimal
import boto3
from botocore.exceptions import ClientError
import uuid
import tempfile
import shutil
import zipfile
from urllib.parse import urlparse
import yaml
import re

# Import shared utilities
import sys
sys.path.append('/opt/python')
from shared_utils import (
    create_response, get_user_from_event, log_audit_event,
    check_user_access, validate_required_fields,
    is_cross_account_setup, get_usecase_client, assume_usecase_role, get_usecase,
    INTERNAL_MARKER_KEY, internal_marker, is_internal_invocation,
)

# Shared model-name sanitization transform (same functions bundle):
# single source of truth for the packaged/served name alignment
# (vllm-model-name-mismatch Requirement 2.2).
from model_naming import safe_model_name

# Portal-trained Object Detection (YOLO / RF-DETR) and RF-DETR-Seg: record
# predicates + the device manifest builder shared with training.py
# (portal-detection-training, rfdetr-training-and-transfer-learning,
# rfdetr-seg-support).
from detection_training import (
    DEFAULT_OUTPUT_MODE,
    MODEL_TYPE_INSTANCE_SEGMENTATION,
    OUTPUT_MODES,
    RFDETR_TOP_K,
    build_detection_device_manifest,
    is_detr_family,
    is_trained_detection_record,
    normalize_detection_arch,
    rfdetr_seg_enabled,
    stage_type_for,
)

# Imported-detector conversions (detector-checkpoint-import): the record
# predicate, the untrusted-artifact validator and the Finalizing transitions.
import detector_conversion as dconv
# Fleet-floor IR header fix for trained detection graphs (onnxruntime 1.16.3
# on JP5 and the CPU / x86 images loads IR <= 9).
from onnx_fleet_ir import FLEET_MAX_IR, normalize_fleet_ir_version

# Configure logging
logger = logging.getLogger()
logger.setLevel(logging.INFO)

# AWS clients
dynamodb = boto3.resource('dynamodb')
sts = boto3.client('sts')
s3 = boto3.client('s3')

# Environment variables
TRAINING_JOBS_TABLE = os.environ.get('TRAINING_JOBS_TABLE')
USECASES_TABLE = os.environ.get('USECASES_TABLE')


def get_training_job_details(training_id: str) -> Dict:
    """Get training job details from DynamoDB"""
    try:
        table = dynamodb.Table(TRAINING_JOBS_TABLE)
        response = table.get_item(Key={'training_id': training_id})
        
        if 'Item' not in response:
            raise ValueError(f"Training job {training_id} not found")
        
        return response['Item']
    except Exception as e:
        logger.error(f"Error getting training job details: {str(e)}")
        raise


def create_dda_manifest(trained_model_s3: str, model_type: str, s3_client) -> Tuple[Dict, str]:
    """
    Phase 1: Model Artifact Preparation
    Download trained model, extract config and manifest, create DDA-compatible manifest
    
    Args:
        trained_model_s3: S3 URI of the trained model
        model_type: Type of model (classification, segmentation, etc.)
        s3_client: boto3 S3 client (already configured with appropriate credentials)
    
    Returns:
        (dda_manifest_dict, model_filename)
    """
    temp_dir = None
    try:
        # Parse S3 URI
        parsed = urlparse(trained_model_s3)
        bucket = parsed.netloc
        key = parsed.path.lstrip('/')
        
        # Use the provided S3 client
        s3_usecase = s3_client
        
        # Create temp directory
        temp_dir = tempfile.mkdtemp(prefix="dda_manifest_")
        
        # Download trained model artifact
        local_tar = os.path.join(temp_dir, 'model.tar.gz')
        logger.info(f"Downloading trained model from {trained_model_s3}")
        s3_usecase.download_file(bucket, key, local_tar)
        
        # Extract tar.gz
        extract_dir = os.path.join(temp_dir, 'extracted')
        os.makedirs(extract_dir, exist_ok=True)
        
        logger.info("Extracting trained model archive")
        # Every member is checked before anything is written: the archive may
        # hold directories and regular files only, at relative paths without
        # '..' (dconv.safe_extractall).
        dconv.safe_extractall(local_tar, extract_dir)
        
        # Clean up the downloaded tar file
        os.remove(local_tar)
        
        # Read config.yaml for image dimensions
        config_path = os.path.join(extract_dir, 'config.yaml')
        if not os.path.exists(config_path):
            raise FileNotFoundError("config.yaml not found in trained model")
        
        with open(config_path, 'r') as f:
            config_data = yaml.safe_load(f)
        
        image_width = config_data['dataset']['image_width']
        image_height = config_data['dataset']['image_height']
        logger.info(f"Image dimensions: {image_width}x{image_height}")
        
        # Read export_artifacts/manifest.json
        manifest_path = os.path.join(extract_dir, 'export_artifacts', 'manifest.json')
        if not os.path.exists(manifest_path):
            raise FileNotFoundError("export_artifacts/manifest.json not found")
        
        with open(manifest_path, 'r') as f:
            original_manifest = json.load(f)
        
        # Find .pt model file
        export_artifacts_dir = os.path.join(extract_dir, 'export_artifacts')
        pt_file = None
        for file in os.listdir(export_artifacts_dir):
            if file.endswith('.pt'):
                pt_file = file
                break
        
        if not pt_file:
            raise FileNotFoundError("No .pt model file found in export_artifacts")
        
        logger.info(f"Found model file: {pt_file}")
        
        # Extract input_shape from original manifest
        input_shape = original_manifest.get('input_shape')
        if not input_shape:
            # Try to get from model_graph
            input_shape = original_manifest.get('model_graph', {}).get('stages', [{}])[0].get('input_shape')
        
        if not input_shape:
            raise ValueError("Could not find input_shape in manifest")
        
        # Create DDA-compatible manifest
        dda_manifest = {
            'model_graph': original_manifest['model_graph'],
            'compilable_models': [{
                'filename': pt_file,
                'data_input_config': {
                    'input': input_shape
                },
                'framework': 'PYTORCH'
            }],
            'dataset': {
                'image_width': image_width,
                'image_height': image_height
            }
        }
        
        logger.info("Created DDA-compatible manifest")
        
        return dda_manifest, pt_file
        
    except Exception as e:
        logger.error(f"Error creating DDA manifest: {str(e)}")
        raise
    finally:
        # Cleanup temp directory
        if temp_dir and os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


def is_onnx_import(training_job: Dict) -> bool:
    """True if this is an imported BYO ONNX model (no Neo compilation needed).

    ONNX models run on the pluggable ONNX Runtime engine and are
    architecture-agnostic (the engine auto-selects TensorRT/CUDA/CPU at load),
    so they skip SageMaker Neo compilation and the per-target compiled-artifact
    packaging entirely — the imported package already IS the device layout.
    """
    if training_job.get('source') != 'imported':
        return False
    meta = training_job.get('metadata') or {}
    if str(meta.get('framework', '')).upper() == 'ONNX':
        return True
    vr = (training_job.get('validation_result') or {}).get('metadata') or {}
    if str(vr.get('framework', '')).upper() == 'ONNX':
        return True
    # Fall back to the artifact filename.
    mf = meta.get('model_file') or meta.get('pt_file') or ''
    return str(mf).lower().endswith('.onnx')


def package_onnx_component(trained_model_s3: str, s3_client, usecase: Dict) -> str:
    """Build a Greengrass model-component ZIP directly from an imported ONNX
    package — no Neo compilation, one architecture-agnostic artifact.

    The imported Smart-Import package already carries the device-correct
    manifest (runtime="onnx") + model.onnx. On device the recipe runs
    model_convertor.py against the unarchived package, which reads manifest.json
    at the package root and symlinks each top-level entry (files AND dirs) next
    to the Triton python model. lfv_model_template.py then loads the stage's
    ONNX artifact from <version_dir>/<stage_type>/<runtime_artifact>, mirroring
    the DLR/Neo layout where per-stage artifacts live in a stage subdir. So the
    component ZIP must contain manifest.json at the root and the ONNX artifact
    NESTED under the stage_type dir (<stage_type>/model.onnx). A flat model.onnx
    lands in the version root and OnnxRunner raises
    "FileNotFoundError: ONNX artifact not found: .../<stage_type>/model.onnx".

    The device manifest also needs a top-level ``dataset`` block (image
    width/height) for anomaly-localization / semantic-segmentation input sizing;
    the Smart-Import manifest keeps that in config.yaml, so we merge it in here.
    """
    temp_dir = None
    try:
        parsed = urlparse(trained_model_s3)
        bucket = parsed.netloc
        key = parsed.path.lstrip('/')

        temp_dir = tempfile.mkdtemp(prefix="dda_onnx_pkg_")
        local_tar = os.path.join(temp_dir, 'model.tar.gz')
        logger.info(f"Downloading imported ONNX package from {trained_model_s3}")
        s3_client.download_file(bucket, key, local_tar)

        extract_dir = os.path.join(temp_dir, 'extracted')
        os.makedirs(extract_dir, exist_ok=True)
        # Safe extraction (CWE-59): reject any symlink /
        # hard-link / device / absolute-path / '..' member BEFORE anything is
        # written, so no hostile member is ever materialised or followed into
        # the staged payload. Shares the detector-conversion screen and never
        # uses a 3.12-only tarfile extraction filter (Python 3.11 runtime).
        dconv.safe_extractall(local_tar, extract_dir)
        os.remove(local_tar)

        # Device manifest lives at export_artifacts/manifest.json.
        manifest_path = os.path.join(extract_dir, 'export_artifacts', 'manifest.json')
        if not os.path.exists(manifest_path):
            raise FileNotFoundError("export_artifacts/manifest.json not found in ONNX package")
        with open(manifest_path, 'r') as f:
            manifest = json.load(f)

        if str(manifest.get('runtime', '')).lower() != 'onnx':
            raise ValueError(
                f"ONNX packaging invoked but manifest runtime is '{manifest.get('runtime')}'")

        # Locate the .onnx artifact. Scan recursively so we find it whether the
        # imported package keeps it flat (export_artifacts/model.onnx) or nested.
        export_artifacts_dir = os.path.join(extract_dir, 'export_artifacts')
        onnx_src = None
        for root, _dirs, files in os.walk(export_artifacts_dir):
            for f in files:
                if f.endswith('.onnx'):
                    onnx_src = os.path.join(root, f)
                    break
            if onnx_src:
                break
        if not onnx_src:
            raise FileNotFoundError("No .onnx model file found in export_artifacts/")
        # Stage bytes only from a real regular file (CWE-59,
        # G2): safe_extractall above already rejected link members, so a vetted
        # archive never reaches here with a linked model.onnx. This guard refuses
        # to shutil.copy THROUGH a link (which would copy the link target's bytes
        # into the uploaded component ZIP) should one ever slip past extraction.
        if os.path.islink(onnx_src) or not os.path.isfile(onnx_src):
            raise dconv.ConversionValidationError(
                'tar-member',
                f'model artifact {os.path.basename(onnx_src)!r} is not a regular file')
        onnx_file = os.path.basename(onnx_src)

        # Merge dataset (image dims) from config.yaml into the manifest so the
        # on-device model_convertor can size anomaly/segmentation inputs.
        if 'dataset' not in manifest:
            config_path = os.path.join(extract_dir, 'config.yaml')
            if os.path.exists(config_path):
                with open(config_path, 'r') as f:
                    cfg = yaml.safe_load(f) or {}
                ds = cfg.get('dataset', {}) if isinstance(cfg, dict) else {}
                if ds.get('image_width') and ds.get('image_height'):
                    manifest['dataset'] = {
                        'image_width': ds['image_width'],
                        'image_height': ds['image_height'],
                    }

        # Assemble the component payload: manifest.json at the root and the ONNX
        # artifact NESTED under the stage_type dir so the on-device OnnxRunner
        # finds it at <version_dir>/<stage_type>/<runtime_artifact>. The
        # stage_type is the first model_graph stage's "type" (e.g.
        # rf_detr_semantic_segmentation, yolo_object_detection, classification).
        payload_dir = os.path.join(temp_dir, 'payload')
        os.makedirs(payload_dir, exist_ok=True)
        with open(os.path.join(payload_dir, 'manifest.json'), 'w') as f:
            json.dump(manifest, f, indent=2)

        stages = (manifest.get('model_graph') or {}).get('stages') or []
        stage_type = stages[0].get('type') if stages and isinstance(stages[0], dict) else None
        if stage_type:
            stage_dir = os.path.join(payload_dir, stage_type)
            os.makedirs(stage_dir, exist_ok=True)
            onnx_dest = os.path.join(stage_dir, onnx_file)
        else:
            # No stage type in the manifest — fall back to flat (should not
            # happen for a well-formed ONNX manifest).
            logger.warning("ONNX manifest has no model_graph stage type; placing model.onnx flat")
            onnx_dest = os.path.join(payload_dir, onnx_file)
        shutil.copy(onnx_src, onnx_dest)

        component_uuid = str(uuid.uuid4()).split('-')[-1]
        zip_filename = f"{component_uuid}_greengrass_model_component.zip"
        zip_path = os.path.join(temp_dir, zip_filename)
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            for root, _dirs, files in os.walk(payload_dir):
                for file in files:
                    fp = os.path.join(root, file)
                    zipf.write(fp, os.path.relpath(fp, payload_dir))

        s3_key = f"model_artifacts/model-{component_uuid}/{zip_filename}"
        s3_uri = f"s3://{usecase['s3_bucket']}/{s3_key}"
        logger.info(f"Uploading ONNX component package to {s3_uri}")
        s3_client.upload_file(zip_path, usecase['s3_bucket'], s3_key)
        return s3_uri
    except Exception as e:
        logger.error(f"Error packaging ONNX component: {str(e)}")
        raise
    finally:
        if temp_dir and os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


def _decimal_plain(value, default):
    """Decimal/str/int -> float or int for manifest JSON; `default` on None."""
    if value is None:
        return default
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    return value


def _is_3d_int_shape(shape) -> bool:
    """True for a trainer-recorded ONNX tensor shape like [1, 5, 33600]."""
    return isinstance(shape, list) and len(shape) == 3 \
        and all(isinstance(d, int) for d in shape)


def _is_int_shape(shape, rank: int) -> bool:
    """_is_3d_int_shape for any rank: a trainer-recorded shape of exactly
    `rank` int dims (the Seg artifact's rank-4 mask tensor; Seg spec C29)."""
    return isinstance(shape, list) and len(shape) == rank \
        and all(isinstance(d, int) for d in shape)


class DetectionPackagingError(ValueError):
    """A record / artifact disagreement the packager can name (an RF-DETR-Seg
    record whose onnx_output_shapes are not the three-output Seg contract).
    The callers answer it with HTTP 400 and leave the record untouched; every
    other failure stays the generic 500 (Seg spec Req 6.3)."""


def is_rfdetr_seg_record(training_job: Dict) -> bool:
    """True for an RF-DETR-Seg record of any source — trained, Conversion_Record
    or imported ONNX (Seg spec Req 1.1: `model_type = 'instance_segmentation'`
    with `detection.detection_arch = 'rf_detr_seg'`; either suffices here so a
    record missing one of the two is still handled as Seg, never as YOLO)."""
    if not isinstance(training_job, dict):
        return False
    det = training_job.get('detection') or {}
    return (training_job.get('model_type') == MODEL_TYPE_INSTANCE_SEGMENTATION
            or (isinstance(det, dict) and det.get('detection_arch') == 'rf_detr_seg'))


def effective_output_mode(det: Optional[Dict], hints: Optional[Dict] = None,
                          override: Optional[str] = None) -> str:
    """The Output_Mode an RF-DETR-Seg package is built in (pure; Seg spec §6,
    C32): the Package body's `output_mode` override, else the record's
    `detection.output_mode`, else the artifact's
    `device_manifest_hints.output_mode`, else DEFAULT_OUTPUT_MODE. The callers
    resolve it ONCE, pass it down to package_trained_detection_component and
    persist the same value as `packaged_output_mode`, so the manifest's
    `detection.output_mode` and the record cannot disagree."""
    mode = (override
            or (det or {}).get('output_mode')
            or (hints or {}).get('output_mode')
            or DEFAULT_OUTPUT_MODE)
    return str(mode).strip().lower()


def _seg_output_shapes(real_shapes, output_names) -> Tuple[List[int], List[int], List[int]]:
    """(boxes, logits, masks) of an RF-DETR-Seg artifact's `onnx_output_shapes`,
    identified BY SHAPE, never by position (Seg spec 6.2, C29 / C33): boxes is
    the rank-3 entry ending in 4, logits the other rank-3 entry
    ([1, Q, num_classes + 1]), masks the rank-4 entry. When both rank-3 entries
    end in 4 (three classes: C + 1 == 4) they are settled by the aligned
    `onnx_output_names` (`dets` / `labels`, written in graph order by the
    trainer and the conversion job) and, without names, taken in list order —
    the two shapes are equal, so the result is the same either way and a
    three-class record is never refused. Anything else — a two-entry list, a
    wrong-rank entry, a non-int dim, no list at all — raises
    DetectionPackagingError quoting the shapes (Req 6.3: never a silent skip).
    """
    if isinstance(real_shapes, list) and len(real_shapes) == 2:
        raise DetectionPackagingError(
            f"Seg record has a two-output artifact: {real_shapes}")
    if not isinstance(real_shapes, list) or len(real_shapes) != 3:
        raise DetectionPackagingError(
            f"Seg record needs three onnx_output_shapes [1, Q, 4] + [1, Q, C+1] + [1, Q, H, W]; "
            f"got {real_shapes}")
    rank3 = [i for i, s in enumerate(real_shapes) if _is_int_shape(s, 3)]
    rank4 = [i for i, s in enumerate(real_shapes) if _is_int_shape(s, 4)]
    if len(rank3) != 2 or len(rank4) != 1:
        raise DetectionPackagingError(
            f"Seg record's onnx_output_shapes are not two rank-3 and one rank-4 int shapes: "
            f"{real_shapes}")
    masks = list(real_shapes[rank4[0]])
    a, b = rank3
    if real_shapes[a][2] == 4 and real_shapes[b][2] == 4:
        # Three classes: both rank-3 tensors are [1, Q, 4]. Names decide
        # (`dets` is the box tensor); nameless, keep the list order.
        names = output_names if isinstance(output_names, list) and len(output_names) == 3 else None
        if names is not None and str(names[b]) == 'dets' and str(names[a]) != 'dets':
            a, b = b, a
    elif real_shapes[b][2] == 4:
        a, b = b, a
    elif real_shapes[a][2] != 4:
        raise DetectionPackagingError(
            f"Seg record's onnx_output_shapes have no [1, Q, 4] boxes entry: {real_shapes}")
    return list(real_shapes[a]), list(real_shapes[b]), masks


def package_trained_detection_component(trained_model_s3: str, training_job: Dict,
                                        s3_client, usecase: Dict,
                                        output_mode: Optional[str] = None) -> str:
    """Build the Greengrass model-component ZIP for a portal-trained Object
    Detection (YOLO or RF-DETR) or RF-DETR-Seg job — no Neo, one
    architecture-agnostic artifact.

    The training job (datasets/detection_training/train.py or
    train_rfdetr.py) writes a FLAT artifact: model.onnx + the fine-tunable
    checkpoint (best.pt / checkpoint_best_total.pth) + training_metadata.json
    at the tar root, with no manifest of its own. The device manifest is
    therefore synthesized here from the Detection_Record_Fields training.py
    persisted on the record (`detection.{detection_arch, network_input_width,
    class_names, num_classes, score_threshold, iou_threshold | top_k,
    preserve_aspect}`), through the same builder Smart Import's manifest is
    pinned to (detection_training.build_detection_device_manifest), and laid
    out exactly like package_onnx_component's payload: manifest.json at the
    ZIP root and model.onnx NESTED under the stage_type dir
    (yolo_object_detection/ or rf_detr_object_detection/). Only model.onnx
    ships; the checkpoint stays in the training artifact.

    `detection_arch` comes from the record, falling back to
    training_metadata.json, then 'yolo' (legacy records predate the field).
    training_metadata.json's `imgsz` (YOLO) / `resolution` (RF-DETR family) is
    the size the ONNX graph was actually exported at, so it wins over the
    record when both exist (portal-detection-training Req 5.5).

    RF-DETR-Seg (`detection_arch == 'rf_detr_seg'`; Seg spec §6, Req 6.3): the
    DETR-family branch additionally carries `mask_threshold`, the graph's
    `output_names` and the Output_Mode into the manifest, replaces the nominal
    output shape with the real THREE shapes (boxes / logits / masks, identified
    by shape — `_seg_output_shapes`; anything else is a DetectionPackagingError
    the callers answer with 400) and nests model.onnx under
    `stage_type_for('rf_detr_seg', output_mode)`. `output_mode`, the one
    trailing keyword, is what the callers resolved once through
    effective_output_mode (and persist as `packaged_output_mode`); only an
    absent one falls back to record -> device_manifest_hints -> default here.
    For yolo / rf_detr the keyword is never passed and nothing changes.
    """
    temp_dir = None
    try:
        parsed = urlparse(trained_model_s3)
        bucket = parsed.netloc
        key = parsed.path.lstrip('/')

        temp_dir = tempfile.mkdtemp(prefix="dda_det_pkg_")
        local_tar = os.path.join(temp_dir, 'model.tar.gz')
        logger.info(f"Downloading trained detection artifact from {trained_model_s3}")
        s3_client.download_file(bucket, key, local_tar)

        extract_dir = os.path.join(temp_dir, 'extracted')
        os.makedirs(extract_dir, exist_ok=True)
        # Every member is checked before anything is written, as in
        # package_onnx_component (dconv.safe_extractall).
        dconv.safe_extractall(local_tar, extract_dir)
        os.remove(local_tar)

        onnx_src = None
        meta_path = None
        for root, _dirs, files in os.walk(extract_dir):
            for f in files:
                if f.endswith('.onnx') and onnx_src is None:
                    onnx_src = os.path.join(root, f)
                elif f == 'training_metadata.json' and meta_path is None:
                    meta_path = os.path.join(root, f)
        if not onnx_src:
            raise FileNotFoundError(
                "No .onnx model file found in trained detection artifact")
        # The model file must be a regular file, as in package_onnx_component.
        if os.path.islink(onnx_src) or not os.path.isfile(onnx_src):
            raise dconv.ConversionValidationError(
                'tar-member',
                f'model artifact {os.path.basename(onnx_src)!r} is not a regular file')
        # The YOLO trainer's onnx 1.17 re-serialization stamps ir_version 10
        # on an opset-17 graph, which onnxruntime 1.16.3 (JP5, CPU / x86
        # images) refuses to load. Lower the header to what the graph needs
        # (only the ir_version varint changes); a no-op for IR <= 9.
        ir_fix = normalize_fleet_ir_version(onnx_src)
        if ir_fix.changed:
            logger.info(f"Trained detection model.onnx: {ir_fix.reason}")
        elif ir_fix.before is not None and ir_fix.before > FLEET_MAX_IR:
            logger.warning(f"Trained detection model.onnx IR {ir_fix.before} left as is "
                           f"({ir_fix.reason}); it will not load on JP5 / CPU images")

        meta = {}
        if meta_path:
            try:
                with open(meta_path, 'r') as fh:
                    meta = json.load(fh) or {}
            except (OSError, ValueError) as e:
                logger.warning(f"training_metadata.json unreadable, using record fields only: {e}")

        det = training_job.get('detection') or {}
        # Arch: record -> training_metadata.json -> 'yolo' (legacy records).
        detection_arch = normalize_detection_arch(
            det.get('detection_arch') or meta.get('detection_arch') or 'yolo')
        # The DETR family (rf_detr, rf_detr_seg) shares every branch below;
        # `is_seg` adds the Seg-only keys inside it.
        is_detr = is_detr_family(detection_arch)
        is_seg = detection_arch == 'rf_detr_seg'

        record_input = _decimal_plain(det.get('network_input_width'), None)
        # train_rfdetr.py / train_rfdetr_seg.py record the export size as
        # `resolution`; train.py as `imgsz`. Either wins over the record (it is
        # what the graph was exported at); fall back to the other key for
        # robustness.
        artifact_input = meta.get('resolution') if is_detr else meta.get('imgsz')
        if artifact_input is None:
            artifact_input = meta.get('imgsz') if is_detr else meta.get('resolution')
        if artifact_input is not None and record_input is not None \
                and int(artifact_input) != int(record_input):
            logger.warning(
                f"Detection network input mismatch: artifact exported at {artifact_input}, "
                f"record says {record_input}; using the artifact's size")
        network_input = int(artifact_input if artifact_input is not None else (record_input or 1280))

        class_names = [str(c) for c in (det.get('class_names') or [])]
        num_classes = int(_decimal_plain(det.get('num_classes'), None) or len(class_names) or 1)
        hints = meta.get('device_manifest_hints') or {}
        score_threshold = float(_decimal_plain(
            det.get('score_threshold'), hints.get('score_threshold', 0.25)))
        # preserve_aspect: record -> hints -> arch default (YOLO letterboxes,
        # the DETR family square-resizes — see build_detection_device_manifest).
        preserve_aspect = det.get('preserve_aspect', hints.get('preserve_aspect', not is_detr))

        if is_detr:
            # NMS-free decoding: `top_k` query slots, no iou_threshold. The
            # trainer's recorded Q is the graph's real query count and wins.
            top_k = int(_decimal_plain(
                meta.get('top_k', det.get('top_k')), hints.get('top_k', RFDETR_TOP_K)))
            seg_kwargs: Dict[str, Any] = {}
            if is_seg:
                # Seg-only manifest inputs (Req 6.3): the Output_Mode the
                # caller resolved (or, on a direct call, record -> hints ->
                # default), the mask binarisation threshold and the graph's
                # output order. Resolved ONLY for Seg so an rf_detr record
                # never sees an output_mode (C32).
                if output_mode is None:
                    output_mode = effective_output_mode(det, hints)
                mask_threshold = float(_decimal_plain(
                    det.get('mask_threshold'), hints.get('mask_threshold', 0.5)))
                output_names = meta.get('onnx_output_names') or det.get('output_names')
                seg_kwargs = {
                    'output_mode': output_mode,
                    'mask_threshold': mask_threshold,
                    'output_names': [str(n) for n in output_names] if output_names else None,
                }
            manifest = build_detection_device_manifest(
                image_width=network_input,
                image_height=network_input,
                num_classes=num_classes,
                class_names=class_names or None,
                score_threshold=score_threshold,
                preserve_aspect=bool(preserve_aspect),
                detection_arch=detection_arch,
                top_k=top_k,
                **seg_kwargs,
            )
        else:
            iou_threshold = float(_decimal_plain(
                det.get('iou_threshold'), hints.get('iou_threshold', 0.45)))
            manifest = build_detection_device_manifest(
                image_width=network_input,
                image_height=network_input,
                num_classes=num_classes,
                class_names=class_names or None,
                score_threshold=score_threshold,
                iou_threshold=iou_threshold,
                preserve_aspect=bool(preserve_aspect),
            )
        # The exported graph's real output shape replaces the nominal
        # [1, C+4, 8400] the builder emits (parity with generate_dda_package)
        # when the trainer recorded it. The device never reads it (the
        # RF-DETR postprocessor identifies boxes/logits by runtime tensor
        # shape and ModelConfig ignores unknown stage keys), so it is
        # informational:
        #  - yolo:    `onnx_output_shape` [1, C+4, N] (e.g. [1, 5, 33600] at 1280).
        #  - rf_detr: `onnx_output_shapes` [[1, Q, 4], [1, Q, C]] — the manifest
        #    schema carries ONE `output_shape`, so it gets the logits tensor
        #    [1, Q, C] (encodes both Q and C) and both tensors are kept under
        #    `output_shapes` for anyone inspecting the package.
        #  - rf_detr_seg: `onnx_output_shapes` [[1, Q, 4], [1, Q, C+1],
        #    [1, Q, H, W]] — REQUIRED (Req 6.3): `output_shape` gets the logits
        #    tensor, `output_shapes` all three as [boxes, logits, masks]; a
        #    two-output artifact (a detection graph mislabelled as Seg), a
        #    wrong-rank or non-int entry or a missing list is refused, never
        #    skipped silently.
        stage0 = manifest['model_graph']['stages'][0]
        if is_seg:
            boxes_shape, logits_shape, masks_shape = _seg_output_shapes(
                meta.get('onnx_output_shapes'), meta.get('onnx_output_names'))
            stage0['output_shape'] = logits_shape
            stage0['output_shapes'] = [boxes_shape, logits_shape, masks_shape]
        elif is_detr:
            real_shapes = meta.get('onnx_output_shapes')
            if isinstance(real_shapes, list) and len(real_shapes) == 2 \
                    and all(_is_3d_int_shape(s) for s in real_shapes):
                logits_shape = next(
                    (s for s in real_shapes if s[-1] == num_classes),
                    next((s for s in real_shapes if s[-1] != 4), real_shapes[-1]))
                stage0['output_shape'] = list(logits_shape)
                stage0['output_shapes'] = [list(s) for s in real_shapes]
        else:
            real_shape = meta.get('onnx_output_shape')
            if _is_3d_int_shape(real_shape):
                stage0['output_shape'] = real_shape

        payload_dir = os.path.join(temp_dir, 'payload')
        # The stage dir is the stage type: for Seg the Output_Mode selects it
        # (rf_detr_instance_segmentation / rf_detr_semantic_segmentation); for
        # yolo / rf_detr stage_type_for ignores output_mode and returns
        # STAGE_TYPE_FOR_ARCH[arch] exactly as before.
        stage_dir = os.path.join(payload_dir, stage_type_for(detection_arch, output_mode))
        os.makedirs(stage_dir, exist_ok=True)
        with open(os.path.join(payload_dir, 'manifest.json'), 'w') as f:
            json.dump(manifest, f, indent=2)
        shutil.copy(onnx_src, os.path.join(stage_dir, manifest['runtime_artifact']))

        component_uuid = str(uuid.uuid4()).split('-')[-1]
        zip_filename = f"{component_uuid}_greengrass_model_component.zip"
        zip_path = os.path.join(temp_dir, zip_filename)
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            for root, _dirs, files in os.walk(payload_dir):
                for file in files:
                    fp = os.path.join(root, file)
                    zipf.write(fp, os.path.relpath(fp, payload_dir))

        s3_key = f"model_artifacts/model-{component_uuid}/{zip_filename}"
        s3_uri = f"s3://{usecase['s3_bucket']}/{s3_key}"
        logger.info(f"Uploading trained detection component package to {s3_uri} "
                    f"(arch {detection_arch}, input {network_input}, classes {class_names}, "
                    f"preserve_aspect={bool(preserve_aspect)})")
        s3_client.upload_file(zip_path, usecase['s3_bucket'], s3_key)
        return s3_uri
    except Exception as e:
        logger.error(f"Error packaging trained detection component: {str(e)}")
        raise
    finally:
        if temp_dir and os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


# ── vLLM bypass — pure pieces ───────────────────────────────────────────────
# JetPack 5 vLLM support is feature-flagged (design: JP5_VLLM_ENABLED, default
# off). This Lambda is bundled with the shared layer only (compute-stack.ts
# gives PackagingHandler `layers: [sharedLayer]` — no workflow_core layer), so
# the flag is read from the environment here; the catalog's module-level flag
# in workflow_core.catalog.models is the source of truth mirrored by this
# env var at deploy time.
JP5_VLLM_ENABLED = os.environ.get('JP5_VLLM_ENABLED', 'false').lower() == 'true'


class VllmPackagingError(Exception):
    """Triton_vLLM_Repository generation / engine-configuration serialization
    failure. Raised before any artifact upload so the record's published
    state is never touched (Requirement 2.8)."""


def is_vllm_record(training_job: Dict) -> bool:
    """True if this model record is a vLLM_Model_Record (LLM served through
    the Triton vLLM backend) rather than a vision model."""
    return training_job.get('source') == 'vllm' or \
        str(training_job.get('model_type', '')).lower() == 'vllm'


def _decimal_to_native(obj):
    """Convert Decimal objects from DynamoDB to native Python types"""
    if isinstance(obj, Decimal):
        return float(obj) if obj % 1 else int(obj)
    elif isinstance(obj, dict):
        return {k: _decimal_to_native(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_decimal_to_native(i) for i in obj]
    return obj


def _safe_model_name(model_name: str) -> str:
    """Sanitized model name — same transform _trigger_component_creation uses
    to derive `model-{safe_model_name}` component names, reused here so the
    repository directory matches the eventual `model-vllm-{safe_model_name}`
    component naming. Delegates to the shared single source of truth
    (model_naming.safe_model_name, vllm-model-name-mismatch 2.2)."""
    return safe_model_name(model_name)


# Repository-relative sentinel written as the vLLM "model" reference for
# S3-sourced records; vllm_model_prep.py rewrites it to the absolute
# device-local weights path after Greengrass unpacks the artifact (2.2).
VLLM_S3_MODEL_SENTINEL = './weights'

# config.pbtxt for the Triton vLLM backend: backend declaration plus the
# decoupled model transaction policy stanza the vllm_backend samples use.
VLLM_CONFIG_PBTXT = (
    'backend: "vllm"\n'
    '\n'
    'model_transaction_policy {\n'
    '  decoupled: True\n'
    '}\n'
)


def generate_vllm_repository(record: Dict) -> Dict[str, str]:
    """Pure: vLLM_Model_Record -> {relative_path: file_content}.

    Emits exactly the two files of a Triton_vLLM_Repository:
      {model_name}/1/model.json   — the record's complete resolved
                                    vLLM_Engine_Configuration, with "model"
                                    set to the HF ID (HF source) or the
                                    repository-relative './weights' sentinel
                                    (S3 source)  (2.1-2.3)
      {model_name}/config.pbtxt   — 'backend: "vllm"' plus the decoupled
                                    model transaction policy stanza

    Raises VllmPackagingError on any serialization failure (2.8).
    """
    try:
        model_name = _safe_model_name(record.get('model_name') or '')
        if not model_name:
            raise ValueError('vLLM_Model_Record has no usable model_name')

        engine_configuration = record.get('engine_configuration')
        if not isinstance(engine_configuration, dict) or not engine_configuration:
            raise ValueError(
                'vLLM_Model_Record has no resolved engine_configuration')

        model_source = record.get('model_source') or {}
        hf_model_id = model_source.get('huggingface_model_id')
        s3_artifact = model_source.get('s3_model_artifact')
        if hf_model_id:
            model_reference = hf_model_id
        elif s3_artifact:
            model_reference = VLLM_S3_MODEL_SENTINEL
        else:
            raise ValueError(
                'vLLM_Model_Record has neither a huggingface_model_id nor '
                'an s3_model_artifact source reference')

        # DynamoDB returns numbers as Decimal — serialize them as JSON numbers.
        model_json = dict(_decimal_to_native(engine_configuration))
        model_json['model'] = model_reference

        return {
            f'{model_name}/1/model.json': json.dumps(model_json, indent=2),
            f'{model_name}/config.pbtxt': VLLM_CONFIG_PBTXT,
        }
    except VllmPackagingError:
        raise
    except Exception as e:
        raise VllmPackagingError(
            f'Triton vLLM repository generation failed: {e}') from e


def vllm_supported_architectures() -> List[str]:
    """Supported Target_Architecture set for vLLM_Model_Components:
    always arm64_jp6, arm64_jp7 and arm64_nvidia, arm64_jp5 only when JP5
    support is flagged on, never a CPU-only architecture (2.5)."""
    archs = ['arm64_jp6', 'arm64_jp7', 'arm64_nvidia']
    if JP5_VLLM_ENABLED:
        archs.append('arm64_jp5')
    return archs


# Target_Architecture -> packaging target name (the `packaged_components`
# `target` key publish and deployment consume). vLLM only ever packages
# the GPU targets vllm_supported_architectures() allows (the Jetson ones and
# the arm64 NVIDIA one) — never a CPU-only arch.
VLLM_ARCH_TO_TARGET = {
    'arm64_jp6': 'jetson-xavier-jp6',
    'arm64_jp7': 'jetson-xavier-jp7',   # id reserved by workflow_packaging.py
    'arm64_nvidia': 'arm64-cuda',       # the id workflow_packaging.py resolves
    'arm64_jp5': 'jetson-xavier-jp5',
}


# Target_Architecture -> compiled-ONNX packaging target id. One compiled
# ONNX artifact packages one entry per supported JetPack and one for
# arm64_nvidia, which runs the JetPack 7 image (per-JetPack
# components: Greengrass ComponentDependencies is top-level, so each
# JetPack needs its own component with its own LocalServer HARD dep).
# KEEP IN SYNC with greengrass_publish.py TARGET_TO_LOCAL_SERVER /
# TARGET_TO_PLATFORM and workflow_packaging.py's arm64_jp7 and
# arm64_nvidia acceptance.
ONNX_ARCH_TO_TARGET = {
    'arm64_jp5': 'onnx-jetson-xavier-jp5',
    'arm64_jp6': 'onnx-jetson-xavier-jp6',
    'arm64_jp7': 'onnx-jetson-xavier-jp7',
    'arm64_nvidia': 'onnx-arm64-cuda',
}
ONNX_COMPILED_TARGETS = list(ONNX_ARCH_TO_TARGET.values())


def package_vllm_component(record: Dict, s3_client, usecase: Dict) -> str:
    """Assemble and upload the vLLM_Model_Component ZIP for one record.

    Strict ordering (2.6, 2.8): the Triton_vLLM_Repository is generated
    first — a VllmPackagingError raised here propagates before anything
    is uploaded — then the tree is written to a temp dir, zipped, and
    uploaded to `model_artifacts/model-{uuid}/…zip` in the Use_Case
    bucket (same key scheme as the other packagers).

    Returns the component package S3 URI.
    """
    # Generation before any upload (2.8).
    repository_files = generate_vllm_repository(record)

    temp_dir = None
    try:
        temp_dir = tempfile.mkdtemp(prefix="dda_vllm_pkg_")
        payload_dir = os.path.join(temp_dir, 'payload')
        for relative_path, content in repository_files.items():
            file_path = os.path.join(payload_dir, relative_path)
            os.makedirs(os.path.dirname(file_path), exist_ok=True)
            with open(file_path, 'w') as f:
                f.write(content)

        component_uuid = str(uuid.uuid4()).split('-')[-1]
        zip_filename = f"{component_uuid}_greengrass_model_component.zip"
        zip_path = os.path.join(temp_dir, zip_filename)
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            for root, _dirs, files in os.walk(payload_dir):
                for file in files:
                    fp = os.path.join(root, file)
                    zipf.write(fp, os.path.relpath(fp, payload_dir))

        s3_key = f"model_artifacts/model-{component_uuid}/{zip_filename}"
        s3_uri = f"s3://{usecase['s3_bucket']}/{s3_key}"
        logger.info(f"Uploading vLLM component package to {s3_uri}")
        s3_client.upload_file(zip_path, usecase['s3_bucket'], s3_key)
        return s3_uri
    finally:
        if temp_dir and os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


def package_component(training_id: str, target: str, compiled_model_s3: str, 
                     dda_manifest: Dict, s3_client, usecase: Dict) -> str:
    """
    Phase 2: Directory Structure Setup
    Download compiled model, organize directory structure, package as ZIP, upload to S3
    
    Args:
        training_id: Training job ID
        target: Compilation target (e.g., 'jetson-xavier-jp5')
        compiled_model_s3: S3 URI of the compiled model
        dda_manifest: DDA-compatible manifest dict
        s3_client: boto3 S3 client (already configured with appropriate credentials)
        usecase: Use case details dict
    
    Returns:
        S3 URI of packaged component
    """
    temp_dir = None
    try:
        # Parse compiled model S3 URI
        parsed = urlparse(compiled_model_s3)
        bucket = parsed.netloc
        key = parsed.path.lstrip('/')
        
        # Use the provided S3 client
        s3_usecase = s3_client
        
        # Create temp directory
        temp_dir = tempfile.mkdtemp(prefix=f"dda_package_{target}_")
        
        # Download compiled model artifact
        compiled_tar = os.path.join(temp_dir, 'compiled_model.tar.gz')
        logger.info(f"Downloading compiled model from {compiled_model_s3}")
        s3_usecase.download_file(bucket, key, compiled_tar)
        
        # Create directory structure
        model_artifacts_dir = os.path.join(temp_dir, 'model_artifacts')
        os.makedirs(model_artifacts_dir, exist_ok=True)
        
        # Determine model name from manifest
        model_name = dda_manifest['model_graph']['stages'][0]['type']
        compiled_model_dir = os.path.join(model_artifacts_dir, model_name)
        os.makedirs(compiled_model_dir, exist_ok=True)
        
        # Extract compiled model
        logger.info(f"Extracting compiled model for {target}")
        # Every member is checked before anything is written, as in
        # package_onnx_component (dconv.safe_extractall).
        dconv.safe_extractall(compiled_tar, compiled_model_dir)
        
        # Clean up the downloaded tar file
        os.remove(compiled_tar)
        
        # Write DDA manifest to model_artifacts/manifest.json
        manifest_path = os.path.join(model_artifacts_dir, 'manifest.json')
        with open(manifest_path, 'w') as f:
            json.dump(dda_manifest, f, indent=2)
        
        logger.info("Wrote DDA manifest to model_artifacts/manifest.json")
        
        # Generate unique UUID for component
        component_uuid = str(uuid.uuid4()).split('-')[-1]
        zip_filename = f"{component_uuid}_greengrass_model_component.zip"
        
        # Create ZIP archive
        zip_path = os.path.join(temp_dir, zip_filename)
        logger.info(f"Creating ZIP archive: {zip_filename}")
        
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            for root, dirs, files in os.walk(model_artifacts_dir):
                for file in files:
                    file_path = os.path.join(root, file)
                    # Only regular files go into the package.
                    if os.path.islink(file_path) or not os.path.isfile(file_path):
                        raise dconv.ConversionValidationError(
                            'tar-member',
                            f'model artifact {file!r} is not a regular file')
                    arcname = os.path.relpath(file_path, model_artifacts_dir)
                    zipf.write(file_path, arcname)
        
        # Upload ZIP to S3
        s3_key = f"model_artifacts/model-{component_uuid}/{zip_filename}"
        s3_uri = f"s3://{usecase['s3_bucket']}/{s3_key}"
        
        logger.info(f"Uploading component package to {s3_uri}")
        s3_usecase.upload_file(zip_path, usecase['s3_bucket'], s3_key)
        
        logger.info(f"Component package uploaded successfully")
        
        return s3_uri
        
    except Exception as e:
        logger.error(f"Error packaging component: {str(e)}")
        raise
    finally:
        # Cleanup temp directory
        if temp_dir and os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


def package_compiled_onnx_component(compiled_model_s3: str, dda_manifest: Dict,
                                    s3_client, usecase: Dict) -> str:
    """Build the Greengrass model-component ZIP for a compiled (torch.onnx.export)
    ONNX artifact — ONE architecture-agnostic payload that packaging fans out
    into per-JetPack `packaged_components` entries (ONNX_COMPILED_TARGETS).

    Mirrors package_onnx_component's proven on-device payload shape:
    `manifest.json` at the ZIP root with top-level `runtime: 'onnx'` and
    `runtime_artifact`, and the .onnx artifact NESTED under the stage_type dir
    so the OnnxRunner resolves <version_dir>/<stage_type>/<runtime_artifact>.
    The manifest is derived from the Phase 1 create_dda_manifest output:
    `model_graph` and `dataset` are kept, `compilable_models` is DROPPED (it
    names the .pt input that is not in this ZIP; the device reader never
    consults it).

    Args:
        compiled_model_s3: S3 URI of the export training job's model.tar.gz
            (the export script writes model.onnx into /opt/ml/model, so the
            archive holds it at the root — but scan recursively for tolerance)
        dda_manifest: the Phase 1 create_dda_manifest output
        s3_client: boto3 S3 client (already configured with credentials)
        usecase: Use case details dict

    Returns:
        S3 URI of the uploaded component package ZIP
    """
    temp_dir = None
    try:
        parsed = urlparse(compiled_model_s3)
        bucket = parsed.netloc
        key = parsed.path.lstrip('/')

        temp_dir = tempfile.mkdtemp(prefix="dda_compiled_onnx_pkg_")
        local_tar = os.path.join(temp_dir, 'model.tar.gz')
        logger.info(f"Downloading compiled ONNX export from {compiled_model_s3}")
        s3_client.download_file(bucket, key, local_tar)

        extract_dir = os.path.join(temp_dir, 'extracted')
        os.makedirs(extract_dir, exist_ok=True)
        # Every member is checked before anything is written, as in
        # package_onnx_component (dconv.safe_extractall).
        dconv.safe_extractall(local_tar, extract_dir)
        os.remove(local_tar)

        # Locate the .onnx artifact by recursive scan (same tolerance as the
        # BYO-import path).
        onnx_src = None
        for root, _dirs, files in os.walk(extract_dir):
            for f in files:
                if f.endswith('.onnx'):
                    onnx_src = os.path.join(root, f)
                    break
            if onnx_src:
                break
        if not onnx_src:
            raise FileNotFoundError(
                "No .onnx model file found in compiled ONNX export archive")
        # The model file must be a regular file, as in package_onnx_component.
        if os.path.islink(onnx_src) or not os.path.isfile(onnx_src):
            raise dconv.ConversionValidationError(
                'tar-member',
                f'model artifact {os.path.basename(onnx_src)!r} is not a regular file')
        onnx_file = os.path.basename(onnx_src)

        # Compiled_ONNX_Manifest: model_graph + dataset from the Phase 1
        # manifest, plus the runtime keys the on-device __load_runtime_config
        # needs to select the OnnxRunner (absent runtime defaults to DLR —
        # wrong for ONNX artifacts, and JP7 ships no DLR at all).
        manifest = {
            'model_graph': dda_manifest['model_graph'],
            'dataset': dda_manifest.get('dataset'),
            'runtime': 'onnx',
            'runtime_artifact': onnx_file,
        }
        if manifest['dataset'] is None:
            del manifest['dataset']

        # Assemble the payload: manifest.json at the root and the ONNX
        # artifact nested under the stage_type dir.
        payload_dir = os.path.join(temp_dir, 'payload')
        os.makedirs(payload_dir, exist_ok=True)
        with open(os.path.join(payload_dir, 'manifest.json'), 'w') as f:
            json.dump(manifest, f, indent=2)

        stage_type = dda_manifest['model_graph']['stages'][0]['type']
        stage_dir = os.path.join(payload_dir, stage_type)
        os.makedirs(stage_dir, exist_ok=True)
        shutil.copy(onnx_src, os.path.join(stage_dir, onnx_file))

        component_uuid = str(uuid.uuid4()).split('-')[-1]
        zip_filename = f"{component_uuid}_greengrass_model_component.zip"
        zip_path = os.path.join(temp_dir, zip_filename)
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            for root, _dirs, files in os.walk(payload_dir):
                for file in files:
                    fp = os.path.join(root, file)
                    zipf.write(fp, os.path.relpath(fp, payload_dir))

        s3_key = f"model_artifacts/model-{component_uuid}/{zip_filename}"
        s3_uri = f"s3://{usecase['s3_bucket']}/{s3_key}"
        logger.info(f"Uploading compiled ONNX component package to {s3_uri}")
        s3_client.upload_file(zip_path, usecase['s3_bucket'], s3_key)
        return s3_uri
    except Exception as e:
        logger.error(f"Error packaging compiled ONNX component: {str(e)}")
        raise
    finally:
        if temp_dir and os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


def _trigger_component_creation(training_id: str, training_job: Dict) -> None:
    """Asynchronously invoke greengrass_publish to auto-create the component
    after successful packaging. Best-effort — never fails the caller."""
    try:
        logger.info("Packaging succeeded; triggering automatic component creation")
        lambda_client = boto3.client('lambda')
        greengrass_function_name = os.environ.get('GREENGRASS_PUBLISH_FUNCTION_NAME')
        if not greengrass_function_name:
            logger.warning("GREENGRASS_PUBLISH_FUNCTION_NAME not set, skipping auto component creation")
            return
        model_name = training_job.get('model_name', 'model')
        safe_model_name = re.sub(r'[^a-zA-Z0-9-]', '-', model_name.lower())
        component_name = f"model-{safe_model_name}"
        greengrass_event = {
            'httpMethod': 'POST',
            'path': f'/api/v1/training/{training_id}/publish',
            'pathParameters': {'id': training_id},
            'body': json.dumps({
                'component_name': component_name,
                'component_version': "1.0.0",
                'friendly_name': model_name,
                'auto_triggered': True
            }),
            'requestContext': {
                'authorizer': {'claims': {
                    'sub': 'system', 'email': 'system@example.com', 'cognito:username': 'system'
                }}
            },
            # A direct invoke: the publish handler skips its role check for it.
            INTERNAL_MARKER_KEY: internal_marker('packaging', 'publish_chain'),
        }
        lambda_client.invoke(
            FunctionName=greengrass_function_name,
            InvocationType='Event',
            Payload=json.dumps(greengrass_event)
        )
        logger.info(f"Triggered automatic component creation for training job {training_id}")
    except Exception as e:
        logger.error(f"Error triggering automatic component creation: {str(e)}")


DETECTOR_CONVERSION_TARGETS = ['jetson-xavier-jp5', 'jetson-xavier-jp6', 'jetson-xavier-jp7',
                               'arm64-cuda', 'x86_64-cpu']


def _fail_conversion(table, training_id: str, training_job: Dict, user_id: str,
                     error: 'dconv.ConversionValidationError', finalizing: bool) -> Dict:
    """Finalizing -> Failed (conditional) for an artifact that failed
    validation; nothing is packaged or published (Req 8.6)."""
    if finalizing:
        dconv.apply_conversion_transition(table, training_id, dconv.plan_finalize_transition(
            success=False, now_ms=int(datetime.utcnow().timestamp() * 1000),
            failure_reason=str(error)))
    log_audit_event(
        user_id=user_id, action='package_components', resource_type='training_job',
        resource_id=training_id, result='failure',
        details={'conversion': True, 'rule': error.rule, 'error': str(error)[:500]},
    )
    return create_response(422, {'error': str(error), 'rule': error.rule})


def _fail_imported_onnx_record(table, training_id: str, from_status: Optional[str],
                               reason: str, now_ms: int) -> bool:
    """Mark a rejected imported-ONNX record Failed (conditional) so a hostile
    archive never leaves it Completed, matching the detector-conversion
    fail-closed precedent (Req 2.6, task 6.1; CWE-59).

    The imported-ONNX record carries its status as a top-level attribute (there
    is no nested conversion map), so this writes `status`/`failure_reason`
    directly, guarded on the status we read so a concurrent writer is never
    clobbered. Returns False when another writer moved the record first (the
    lost race is a no-op, like dconv.apply_conversion_transition)."""
    try:
        table.update_item(
            Key={'training_id': training_id},
            UpdateExpression='SET #st = :failed, failure_reason = :reason, updated_at = :updated',
            ConditionExpression='#st = :from',
            ExpressionAttributeNames={'#st': 'status'},
            ExpressionAttributeValues={
                ':failed': 'Failed', ':reason': reason, ':updated': now_ms, ':from': from_status},
        )
        return True
    except ClientError as e:
        if e.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':
            return False
        raise


def package_detector_conversion(training_id: str, training_job: Dict, body: Dict, user_id: str,
                                requested_targets: Optional[List[str]],
                                output_mode: Optional[str] = None) -> Dict:
    """Package a Conversion_Record (detector-checkpoint-import Requirements
    7.9, 8 and 9).

    InProgress -> 400 (still converting); Failed -> 400 with its reason.
    Finalizing (the async finalize, or the Package action retrying a lost
    invoke) and Completed (a re-package) both: HeadObject cap -> download ->
    validate_conversion_artifact (the output is untrusted) ->
    package_trained_detection_component, unchanged -> a conditional
    Finalizing -> Completed with the validated ONNX facts. Component creation
    follows the finalize that won, or an auto-triggered re-package.

    `output_mode` is the Package body's validated Output_Mode override for an
    RF-DETR-Seg Conversion_Record (Seg spec Req 6.4, 6.6); None for every
    other record and for the finalize invoke.
    """
    usecase_id = training_job['usecase_id']
    conv_status = dconv.conversion_status(training_job)
    if conv_status == dconv.CONVERSION_IN_PROGRESS:
        return create_response(400, {'error': 'The checkpoint conversion is still running'})
    if conv_status == dconv.CONVERSION_FAILED:
        return create_response(400, {
            'error': training_job.get('failure_reason') or 'The checkpoint conversion failed'})
    if conv_status not in (dconv.CONVERSION_FINALIZING, dconv.CONVERSION_COMPLETED):
        return create_response(400, {'error': f"Unknown conversion status {conv_status!r}"})
    if conv_status == dconv.CONVERSION_COMPLETED and body.get('finalize_conversion'):
        # A repeated finalize (e.g. an async-invoke retry) never re-packages
        # or re-publishes; an explicit Package action still re-packages.
        return create_response(200, {
            'training_id': training_id,
            'packaged_components': training_job.get('packaged_components') or [],
            'message': 'Conversion already finalized',
            'component_creation_triggered': False,
        })
    finalizing = conv_status == dconv.CONVERSION_FINALIZING
    table = dynamodb.Table(TRAINING_JOBS_TABLE)

    artifact_s3 = training_job.get('artifact_s3')
    if not artifact_s3:
        return _fail_conversion(table, training_id, training_job, user_id,
                                dconv.ConversionValidationError('artifact', 'the record has no artifact_s3'),
                                finalizing)
    usecase = get_usecase(usecase_id)
    s3_usecase = get_usecase_client(
        's3', usecase,
        session_name=f"pkg-{user_id[:20]}-{int(datetime.utcnow().timestamp())}"[:64])
    parsed = urlparse(artifact_s3)
    bucket, key = parsed.netloc, parsed.path.lstrip('/')

    # Req 8.1: size before bytes.
    try:
        head = s3_usecase.head_object(Bucket=bucket, Key=key)
    except ClientError as e:
        if str(e.response.get('Error', {}).get('Code')) in ('404', 'NoSuchKey', 'NotFound'):
            return _fail_conversion(table, training_id, training_job, user_id,
                                    dconv.ConversionValidationError('artifact', f'{artifact_s3} does not exist'),
                                    finalizing)
        raise
    size = int(head.get('ContentLength') or 0)
    if size > dconv.ARTIFACT_SIZE_CAP:
        return _fail_conversion(table, training_id, training_job, user_id,
                                dconv.ConversionValidationError(
                                    'size', f'artifact is {size} bytes; the limit is {dconv.ARTIFACT_SIZE_CAP}'),
                                finalizing)

    # Req 8.2-8.5: the artifact is attacker-controlled until validated.
    temp_dir = tempfile.mkdtemp(prefix="dda_conv_validate_")
    try:
        local_tar = os.path.join(temp_dir, 'model.tar.gz')
        s3_usecase.download_file(bucket, key, local_tar)
        work = os.path.join(temp_dir, 'members')
        os.makedirs(work)
        try:
            validated = dconv.validate_conversion_artifact(local_tar, training_job, work)
        except dconv.ConversionValidationError as e:
            logger.error(f"Conversion artifact for {training_id} rejected: {e}")
            return _fail_conversion(table, training_id, training_job, user_id, e, finalizing)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    # Req 9.2: exactly the trained-detection packager, which checks every
    # member of the tarball before it extracts it (dconv.safe_extractall).
    # RF-DETR-Seg Conversion_Records (Seg spec Req 6.6) take the same packager;
    # their Output_Mode is resolved once here (override -> record -> default)
    # and persisted as `packaged_output_mode` below. A detection record passes
    # no keyword and writes no such attribute (C32).
    targets = requested_targets or list(DETECTOR_CONVERSION_TARGETS)
    is_seg = is_rfdetr_seg_record(training_job)
    seg_mode = effective_output_mode(training_job.get('detection'), override=output_mode) \
        if is_seg else None
    try:
        component_s3_uri = package_trained_detection_component(
            artifact_s3, training_job, s3_usecase, usecase,
            **({'output_mode': seg_mode} if is_seg else {}))
    except DetectionPackagingError as e:
        # The record disagrees with its artifact (a Seg record without the
        # three-output shapes): named, not retried blindly; record untouched.
        logger.error(f"Conversion component packaging refused: {str(e)}")
        return create_response(400, {'error': str(e)})
    except Exception as e:
        # The record stays Finalizing / Completed: the Package action retries.
        logger.error(f"Conversion component packaging failed: {str(e)}")
        return create_response(500, {'error': f"Failed to package detection component: {str(e)}"})
    packaged_components = [
        {'target': t, 'component_package_s3': component_s3_uri, 'status': 'packaged'}
        for t in targets
    ]

    now_ms = int(datetime.utcnow().timestamp() * 1000)
    if finalizing:
        won = dconv.apply_conversion_transition(table, training_id, dconv.plan_finalize_transition(
            success=True, now_ms=now_ms, packaged_components=packaged_components,
            onnx_sha256=validated.onnx_sha256, onnx_summary=validated.summary,
            packaged_output_mode=seg_mode))
        if not won:
            # Another finalize completed (or failed) the record first; its
            # component is the published one.
            logger.info(f"Conversion {training_id} was finalized concurrently; not publishing again")
            return create_response(409, {
                'error': 'The conversion was finalized by another request',
                'training_id': training_id})
    else:
        update_expression = 'SET packaged_components = :components, updated_at = :updated'
        update_values: Dict[str, Any] = {':components': packaged_components, ':updated': now_ms}
        if is_seg:
            update_expression += ', packaged_output_mode = :mode'
            update_values[':mode'] = seg_mode
        table.update_item(
            Key={'training_id': training_id},
            UpdateExpression=update_expression,
            ExpressionAttributeValues=update_values,
        )
    log_audit_event(
        user_id=user_id, action='package_components', resource_type='training_job',
        resource_id=training_id, result='success',
        details={'targets': targets, 'packaged_count': len(targets), 'runtime': 'onnx',
                 'model_type': training_job.get('model_type') or 'object_detection',
                 'conversion': True,
                 'onnx_sha256': validated.onnx_sha256,
                 'source_sha256': (training_job.get('conversion') or {}).get('source_sha256')},
    )
    trigger = finalizing or bool(body.get('auto_triggered'))
    if trigger:
        _trigger_component_creation(training_id, training_job)
    return create_response(200, {
        'training_id': training_id,
        'packaged_components': packaged_components,
        'message': f'Packaged converted detection (ONNX) component for {len(targets)} target(s)',
        'component_creation_triggered': trigger,
        'conversion': {'status': dconv.CONVERSION_COMPLETED, 'onnx_sha256': validated.onnx_sha256},
    })


def package_components(event: Dict, context: Any) -> Dict:
    """
    Package compiled models as Greengrass components
    POST /api/v1/training/{training_id}/package
    
    Request body:
    {
        "targets": ["jetson-xavier-jp5", "x86_64-cpu"],  // Optional, defaults to all compiled targets
        "output_mode": "instance" | "semantic"           // Optional, RF-DETR-Seg records only (Seg spec Req 6.4)
    }
    """
    try:
        # Extract user info. The acting user (audit attribution) follows the
        # event source: the marker's user for an Internal_Invocation, the
        # gateway caller otherwise.
        user = get_user_from_event(event)
        internal = is_internal_invocation(event)
        user_id = event[INTERNAL_MARKER_KEY]['user_id'] if internal else user['user_id']
        
        # Get path parameters
        training_id = event.get('pathParameters', {}).get('id')
        if not training_id:
            return create_response(400, {'error': 'training_id is required'})
        
        # Parse request body
        body = json.loads(event.get('body', '{}'))
        requested_targets = body.get('targets')
        
        # Get training job details
        training_job = get_training_job_details(training_id)
        usecase_id = training_job['usecase_id']
        
        # DataScientist role required, except for a direct invoke by a portal
        # Lambda (Internal_Invocation: the compilation-events chain and the
        # conversion finalize)
        if not internal and not check_user_access(user_id, usecase_id, 'DataScientist'):
            return create_response(403, {'error': 'Insufficient permissions'})

        # ── RF-DETR-Seg Output_Mode override (Seg spec Req 6.4, 15.2) ──────
        # Parsed for Seg records only, before the routing blocks. A present
        # value is validated (400), then gated by the Seg_Switch (403 when
        # OFF); an absent one packages the record's stored mode even when OFF
        # (only the override is the Seg-specific action). Any other record
        # kind refuses the field (400) rather than ignoring it silently; the
        # imported-ONNX Seg record's refusal lives in its own branch below.
        output_mode_override = None
        if body.get('output_mode') is not None:
            if not is_rfdetr_seg_record(training_job):
                return create_response(400, {
                    'error': 'output_mode applies to instance_segmentation records only'})
            candidate = str(body['output_mode']).strip().lower()
            if candidate not in OUTPUT_MODES:
                return create_response(400, {
                    'error': f"Invalid output_mode '{body['output_mode']}': expected one of "
                             f"{', '.join(OUTPUT_MODES)}"})
            if not rfdetr_seg_enabled():
                return create_response(403, {'error': 'RF-DETR-Seg is disabled on this portal'})
            output_mode_override = candidate

        # ── vLLM bypass ────────────────────────────────────────────────────
        # vLLM_Model_Records need no Neo compilation and no trained-model
        # artifact: the component payload is the generated Triton vLLM
        # repository itself. Vision records (trained, imported PyTorch,
        # imported ONNX) never enter this branch (8.2). Strict ordering —
        # generation → upload → DynamoDB update — so a failure at any step
        # reports the failing step and leaves the record's packaged /
        # published state unchanged, keeping publish retryable (2.6, 2.8).
        if is_vllm_record(training_job):
            usecase = get_usecase(usecase_id)
            s3_usecase = get_usecase_client(
                's3', usecase,
                session_name=f"pkg-{user_id[:20]}-{int(datetime.utcnow().timestamp())}"[:64])

            supported_architectures = vllm_supported_architectures()
            vllm_targets = [VLLM_ARCH_TO_TARGET[a] for a in supported_architectures]
            logger.info(f"vLLM record: packaging one artifact for targets {vllm_targets}")
            try:
                component_s3_uri = package_vllm_component(training_job, s3_usecase, usecase)
            except VllmPackagingError as e:
                # Repository generation / engine-configuration serialization
                # failed: nothing was uploaded, the record is untouched (2.8).
                logger.error(f"vLLM repository generation failed: {str(e)}")
                return create_response(500, {
                    'error': str(e),
                    'failed_step': 'repository_generation',
                })
            except Exception as e:
                # Artifact assembly/upload failed after generation succeeded:
                # no packaged_components written, retryable (2.6).
                logger.error(f"vLLM component artifact upload failed: {str(e)}")
                return create_response(500, {
                    'error': f"Failed to upload vLLM component artifact: {str(e)}",
                    'failed_step': 'artifact_upload',
                })

            packaged_components = [
                {
                    'target': target,
                    'component_package_s3': component_s3_uri,
                    'status': 'packaged',
                    'supported_architectures': supported_architectures,
                }
                for target in vllm_targets
            ]
            try:
                table = dynamodb.Table(TRAINING_JOBS_TABLE)
                timestamp = int(datetime.utcnow().timestamp() * 1000)
                table.update_item(
                    Key={'training_id': training_id},
                    UpdateExpression='SET packaged_components = :components, updated_at = :updated',
                    ExpressionAttributeValues={
                        ':components': packaged_components, ':updated': timestamp},
                )
            except Exception as e:
                logger.error(f"vLLM packaged_components record update failed: {str(e)}")
                return create_response(500, {
                    'error': f"Failed to record packaged vLLM components: {str(e)}",
                    'failed_step': 'record_update',
                })
            log_audit_event(
                user_id=user_id, action='package_components', resource_type='training_job',
                resource_id=training_id, result='success',
                details={'targets': vllm_targets, 'packaged_count': len(vllm_targets),
                         'runtime': 'vllm'},
            )
            auto_triggered = body.get('auto_triggered', False)
            if auto_triggered:
                _trigger_component_creation(training_id, training_job)
            return create_response(200, {
                'training_id': training_id,
                'packaged_components': packaged_components,
                'message': f'Packaged vLLM component for {len(vllm_targets)} target(s)',
                'component_creation_triggered': auto_triggered,
            })

        # ── Imported detector conversion (detector-checkpoint-import) ─────
        # A Conversion_Record's model.onnx came out of an isolated job that
        # ran attacker-controllable code: it is validated before it is
        # packaged, by the trained-detection packager below. Routed before
        # both the trained-detection and imported-ONNX blocks, which a
        # Conversion_Record never matches (Req 9.1).
        if dconv.is_detector_conversion_record(training_job):
            return package_detector_conversion(training_id, training_job, body, user_id,
                                               requested_targets, output_mode=output_mode_override)

        # ── Trained detection (ONNX) bypass ────────────────────────────────
        # Portal-trained Object Detection jobs already exported model.onnx in
        # the training job, so like imported ONNX they need no Neo compilation
        # and one architecture-agnostic package serves every target. Kept as
        # its own block (not merged into the import branch below) so the
        # imported-ONNX code stays textually identical
        # (portal-detection-training Req 5.2, 5.8).
        if is_trained_detection_record(training_job):
            if training_job.get('status') != 'Completed':
                return create_response(400, {
                    'error': f"Training job must be completed. Current status: {training_job.get('status')}"
                })
            trained_model_s3 = training_job.get('artifact_s3')
            if not trained_model_s3:
                return create_response(400, {'error': 'Training job has no model artifact'})
            usecase = get_usecase(usecase_id)
            s3_usecase = get_usecase_client(
                's3', usecase,
                session_name=f"pkg-{user_id[:20]}-{int(datetime.utcnow().timestamp())}"[:64])

            detection_targets = requested_targets or [
                'jetson-xavier-jp5', 'jetson-xavier-jp6', 'jetson-xavier-jp7',
                'arm64-cuda', 'x86_64-cpu']
            logger.info(f"Trained detection: packaging one ONNX artifact for targets {detection_targets}")
            # RF-DETR-Seg (Seg spec Req 6.4): the Output_Mode is resolved ONCE
            # (override -> record -> default), passed down and persisted as
            # `packaged_output_mode`. YOLO / RF-DETR records pass no keyword
            # and write no such attribute (C32).
            is_seg = is_rfdetr_seg_record(training_job)
            seg_mode = effective_output_mode(training_job.get('detection'),
                                             override=output_mode_override) if is_seg else None
            try:
                component_s3_uri = package_trained_detection_component(
                    trained_model_s3, training_job, s3_usecase, usecase,
                    **({'output_mode': seg_mode} if is_seg else {}))
            except DetectionPackagingError as e:
                logger.error(f"Trained detection component packaging refused: {str(e)}")
                return create_response(400, {'error': str(e)})
            except Exception as e:
                logger.error(f"Trained detection component packaging failed: {str(e)}")
                return create_response(500, {
                    'error': f"Failed to package detection component: {str(e)}"})

            packaged_components = [
                {'target': t, 'component_package_s3': component_s3_uri, 'status': 'packaged'}
                for t in detection_targets
            ]
            table = dynamodb.Table(TRAINING_JOBS_TABLE)
            timestamp = int(datetime.utcnow().timestamp() * 1000)
            update_expression = 'SET packaged_components = :components, updated_at = :updated'
            update_values: Dict[str, Any] = {':components': packaged_components, ':updated': timestamp}
            if is_seg:
                update_expression += ', packaged_output_mode = :mode'
                update_values[':mode'] = seg_mode
            table.update_item(
                Key={'training_id': training_id},
                UpdateExpression=update_expression,
                ExpressionAttributeValues=update_values,
            )
            log_audit_event(
                user_id=user_id, action='package_components', resource_type='training_job',
                resource_id=training_id, result='success',
                details={'targets': detection_targets, 'packaged_count': len(detection_targets),
                         'runtime': 'onnx',
                         'model_type': training_job.get('model_type') or 'object_detection'},
            )
            auto_triggered = body.get('auto_triggered', False)
            if auto_triggered:
                _trigger_component_creation(training_id, training_job)
            return create_response(200, {
                'training_id': training_id,
                'packaged_components': packaged_components,
                'message': f'Packaged detection (ONNX) component for {len(detection_targets)} target(s)',
                'component_creation_triggered': auto_triggered,
            })

        # ── ONNX bypass ────────────────────────────────────────────────────
        # Imported ONNX models need no Neo compilation and no per-target
        # compiled artifact: one architecture-agnostic package deploys to every
        # target. Build the component ZIP directly and emit one packaged entry
        # per requested target (the recipe differs only by LocalServer
        # dependency / platform at publish time).
        if is_onnx_import(training_job):
            if output_mode_override is not None:
                # An imported ONNX Seg record's manifest was fixed at import:
                # this branch re-zips the import-time package and rebuilds no
                # manifest, so the mode cannot change here (Seg spec Req 8.6,
                # C34). An absent output_mode packages as today, below.
                return create_response(400, {
                    'error': 'output_mode cannot be changed for an imported ONNX model: its '
                             'manifest was fixed at import; re-import with the other output_mode'})
            trained_model_s3 = training_job.get('artifact_s3')
            if not trained_model_s3:
                return create_response(400, {'error': 'Training job has no model artifact'})
            usecase = get_usecase(usecase_id)
            s3_usecase = get_usecase_client(
                's3', usecase,
                session_name=f"pkg-{user_id[:20]}-{int(datetime.utcnow().timestamp())}"[:64])

            onnx_targets = requested_targets or [
                'jetson-xavier-jp5', 'jetson-xavier-jp6', 'jetson-xavier-jp7',
                'arm64-cuda', 'x86_64-cpu']
            logger.info(f"ONNX import: packaging one artifact for targets {onnx_targets}")
            try:
                component_s3_uri = package_onnx_component(trained_model_s3, s3_usecase, usecase)
            except dconv.ConversionValidationError as e:
                # A hostile imported archive (symlink / hard-link / device /
                # absolute / '..' member) fails closed before anything is
                # staged, zipped, or uploaded. Mirror the detector-conversion
                # precedent fully: HTTP 422 + rule tar-member, mark the record
                # Failed with the reason (so a rejected archive never leaves it
                # Completed), audit the refusal, and publish nothing (Req 2.6,
                # task 6.1; CWE-59).
                logger.error(f"ONNX component packaging refused: {str(e)}")
                table = dynamodb.Table(TRAINING_JOBS_TABLE)
                _fail_imported_onnx_record(
                    table, training_id, training_job.get('status'), str(e),
                    int(datetime.utcnow().timestamp() * 1000))
                log_audit_event(
                    user_id=user_id, action='package_components', resource_type='training_job',
                    resource_id=training_id, result='failure',
                    details={'runtime': 'onnx', 'rule': e.rule, 'error': str(e)[:500]},
                )
                return create_response(422, {'error': str(e), 'rule': e.rule})
            except Exception as e:
                logger.error(f"ONNX component packaging failed: {str(e)}")
                return create_response(500, {'error': f"Failed to package ONNX component: {str(e)}"})

            packaged_components = [
                {'target': t, 'component_package_s3': component_s3_uri, 'status': 'packaged'}
                for t in onnx_targets
            ]
            table = dynamodb.Table(TRAINING_JOBS_TABLE)
            timestamp = int(datetime.utcnow().timestamp() * 1000)
            table.update_item(
                Key={'training_id': training_id},
                UpdateExpression='SET packaged_components = :components, updated_at = :updated',
                ExpressionAttributeValues={':components': packaged_components, ':updated': timestamp},
            )
            log_audit_event(
                user_id=user_id, action='package_components', resource_type='training_job',
                resource_id=training_id, result='success',
                details={'targets': onnx_targets, 'packaged_count': len(onnx_targets), 'runtime': 'onnx'},
            )
            auto_triggered = body.get('auto_triggered', False)
            if auto_triggered:
                _trigger_component_creation(training_id, training_job)
            return create_response(200, {
                'training_id': training_id,
                'packaged_components': packaged_components,
                'message': f'Packaged ONNX component for {len(onnx_targets)} target(s)',
                'component_creation_triggered': auto_triggered,
            })

        # Check compilation jobs exist
        compilation_jobs = training_job.get('compilation_jobs', [])
        if not compilation_jobs:
            return create_response(400, {'error': 'No compilation jobs found. Run compilation first.'})
        
        # Filter to completed compilation jobs (case-insensitive check)
        completed_jobs = [j for j in compilation_jobs if j.get('status', '').upper() == 'COMPLETED']
        if not completed_jobs:
            return create_response(400, {'error': 'No completed compilation jobs found'})
        
        # Filter by requested targets if specified. The compiled-ONNX export
        # entry keeps its 'onnx' compile-target id here (the id the UI
        # requests); the per-JetPack fan-out below expands it.
        if requested_targets:
            completed_jobs = [j for j in completed_jobs if j['target'] in requested_targets]
            if not completed_jobs:
                return create_response(400, {
                    'error': f"No completed compilation jobs for requested targets: {requested_targets}"
                })

        # Partition the compiled-ONNX export entry (torch.onnx.export) from
        # the Neo-compiled jobs: the ONNX artifact is architecture-agnostic
        # and fans out into per-JetPack entries (ONNX_COMPILED_TARGETS)
        # instead of the generic per-device Neo Phase 2 packaging.
        onnx_export_jobs = [j for j in completed_jobs
                            if j.get('target') == 'onnx'
                            or j.get('export_format') == 'onnx']
        neo_jobs = [j for j in completed_jobs if j not in onnx_export_jobs]
        
        # Get use case details
        usecase = get_usecase(usecase_id)
        
        # Create S3 client (handles both single-account and multi-account scenarios)
        s3_usecase = get_usecase_client(
            's3',
            usecase,
            session_name=f"pkg-{user_id[:20]}-{int(datetime.utcnow().timestamp())}"[:64]
        )
        
        # Phase 1: Create DDA manifest (once for all targets)
        trained_model_s3 = training_job.get('artifact_s3')
        if not trained_model_s3:
            return create_response(400, {'error': 'Training job has no model artifact'})
        
        logger.info("Phase 1: Creating DDA-compatible manifest")
        dda_manifest, model_filename = create_dda_manifest(
            trained_model_s3,
            training_job.get('model_type', 'unknown'),
            s3_usecase
        )
        
        # Phase 2: Package each compiled model
        packaged_components = []
        
        for i, job in enumerate(neo_jobs):
            target = job['target']
            compiled_model_s3 = job.get('compiled_model_s3')
            
            if not compiled_model_s3:
                logger.warning(f"No compiled model S3 URI for target {target}, skipping")
                continue
            
            logger.info(f"Phase 2: Packaging component for target {target} ({i+1}/{len(neo_jobs)})")
            
            try:
                component_s3_uri = package_component(
                    training_id,
                    target,
                    compiled_model_s3,
                    dda_manifest,
                    s3_usecase,
                    usecase
                )
                
                packaged_components.append({
                    'target': target,
                    'component_package_s3': component_s3_uri,
                    'status': 'packaged'
                })
                
                logger.info(f"Successfully packaged component for {target}")
                
            except Exception as e:
                logger.error(f"Error packaging component for {target}: {str(e)}")
                packaged_components.append({
                    'target': target,
                    'status': 'failed',
                    'error': str(e)
                })

        # Compiled-ONNX fan-out: package the ONE exported artifact once and
        # emit one entry per per-JetPack ONNX target (at most one export
        # entry per record — COMPILATION_TARGETS has one 'onnx' key).
        for job in onnx_export_jobs:
            compiled_model_s3 = job.get('compiled_model_s3')
            if not compiled_model_s3:
                logger.warning("No compiled model S3 URI for ONNX export entry, skipping")
                continue

            logger.info(
                f"Phase 2: Packaging compiled ONNX component "
                f"(fan-out targets: {ONNX_COMPILED_TARGETS})")
            try:
                component_s3_uri = package_compiled_onnx_component(
                    compiled_model_s3,
                    dda_manifest,
                    s3_usecase,
                    usecase
                )
                packaged_components += [
                    {'target': t, 'component_package_s3': component_s3_uri,
                     'status': 'packaged'}
                    for t in ONNX_COMPILED_TARGETS
                ]
                logger.info(
                    f"Successfully packaged compiled ONNX component for "
                    f"{len(ONNX_COMPILED_TARGETS)} target(s)")
            except Exception as e:
                logger.error(f"Error packaging compiled ONNX component: {str(e)}")
                packaged_components += [
                    {'target': t, 'status': 'failed', 'error': str(e)}
                    for t in ONNX_COMPILED_TARGETS
                ]
        
        # Update training job with packaged components
        table = dynamodb.Table(TRAINING_JOBS_TABLE)
        timestamp = int(datetime.utcnow().timestamp() * 1000)
        
        table.update_item(
            Key={'training_id': training_id},
            UpdateExpression='SET packaged_components = :components, updated_at = :updated',
            ExpressionAttributeValues={
                ':components': packaged_components,
                ':updated': timestamp
            }
        )
        
        # Log audit event
        log_audit_event(
            user_id=user_id,
            action='package_components',
            resource_type='training_job',
            resource_id=training_id,
            result='success',
            details={
                'targets': [c['target'] for c in packaged_components],
                'packaged_count': len([c for c in packaged_components if c['status'] == 'packaged'])
            }
        )
        
        success_count = len([c for c in packaged_components if c['status'] == 'packaged'])
        failed_count = len([c for c in packaged_components if c['status'] == 'failed'])
        
        logger.info(f"Packaging completed. Results: {success_count} successful, {failed_count} failed")
        
        # Trigger automatic component creation if packaging was successful and auto-triggered
        auto_triggered = body.get('auto_triggered', False)
        if success_count > 0 and auto_triggered:
            _trigger_component_creation(training_id, training_job)
        
        return create_response(200, {
            'training_id': training_id,
            'packaged_components': packaged_components,
            'message': f'Packaged {success_count} component(s) successfully',
            'component_creation_triggered': success_count > 0 and auto_triggered
        })
        
    except ValueError as e:
        logger.error(f"Validation error: {str(e)}")
        return create_response(400, {'error': str(e)})
    except ClientError as e:
        logger.error(f"AWS error packaging components: {str(e)}")
        return create_response(500, {'error': f"Failed to package components: {str(e)}"})
    except Exception as e:
        logger.error(f"Unexpected error: {str(e)}")
        return create_response(500, {'error': 'Internal server error'})


def handler(event: Dict, context: Any) -> Dict:
    """Main Lambda handler"""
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
        if http_method == 'POST' and '/package' in path:
            return package_components(event, context)
        else:
            return create_response(404, {'error': 'Not found'})
            
    except Exception as e:
        logger.error(f"Handler error: {str(e)}")
        return create_response(500, {'error': 'Internal server error'})
