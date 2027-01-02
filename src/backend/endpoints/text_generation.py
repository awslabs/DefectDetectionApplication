#
#  Copyright 2025 Amazon Web Services, Inc.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
#   Unless required by applicable law or agreed to in writing, software
#   distributed under the License is distributed on an "AS IS" BASIS,
#   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
"""Text_Generation_API request handling for vLLM models.

The module has two layers:

- a pure request-normalization core (validation and default
  application) shared by the generate and generate-stream endpoints and
  property-tested without FastAPI or the vLLM runtime;
- the FastAPI router (state check, bounded retry, wall-clock timeout,
  SSE streaming) registered by app.py beside the other endpoint routers
  only on vLLM-capable images (task 12.2).

Like every other device router, route paths carry no ``/api`` prefix —
the externally visible ``/api/text-generation/...`` form is produced by
the frontend proxy, exactly as for ``/workflows`` and friends.

The runtime dependency is injectable: app.py provides the started
``VllmRuntimeManager`` through :func:`set_runtime`, and tests override
the FastAPI dependency :func:`get_runtime` with a fake exposing the
same surface (``state``, ``list_models``, ``engine_args``, ``generate``,
``generate_stream``). ``generate_with_breakdown`` is optional on that
surface: when the runtime exposes it, the non-streaming handler uses it
to add the additive ``generation_metrics`` response field; fakes
without it keep working and simply produce no metrics
(vllm-workflow-latency-optimization Requirements 1.1, 9.2).

Two more methods are optional on that surface, and the llama.cpp
runtime manager has both (llamacpp-engine-support Requirements 4.6,
4.12): ``validate_request_text``, the control-token check both handlers
make before they generate, and ``generate_with_details``, which the
non-streaming handler calls in place of ``generate_with_breakdown`` and
whose reasoning text becomes the ``reasoning_text`` response field. A
runtime without them, which the vLLM manager is, is served exactly as
before.

A request can carry two more optional fields, ``video`` and
``reasoning_effort`` (llamacpp-engine-support Requirements 4.17, 9.1).
Each has an optional method on that surface, ``video_supported`` and
``reasoning_supported``, and the llama.cpp runtime manager has both. A
request that carries one of the fields is generated only when the
runtime has the field's method and the method returns true for the
model. Otherwise it is answered 422 with a finding on the field, so a
video is never dropped and a level never ignored. The vLLM manager has
neither method and never receives the fields, and a request without
them is validated, invoked and answered exactly as before.

On a station that runs the GPU_Power_Watch, app.py installs the watch
through :func:`set_gpu_power_watch` (rainier-vl-engine-support, design
DD19, DD20). While the watch reports a Standstill, a power transition
of the GPU that does not end, a generate request would wait on a GPU
that does not answer. Both generate handlers then answer 503 with the
watch's text, which tells the operator to reboot the device, before
anything of the request reaches the runtime, and the list reports
every model as ``unavailable`` with that text. With no watch installed,
which is every other station, and outside a Standstill, the three
routes answer exactly as before.
"""

# System Modules
import asyncio
import base64
import json
import logging
import os
from typing import Any, AsyncIterator, Dict, List, Optional, Union

# Fast api
from fastapi import Body, Depends, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

from endpoints.route.access_log_router import get_api_router
# Importing vllm_runtime never imports vllm itself (the manager defers
# that to engine construction), so this module is safe on every image.
from vllm_runtime.manager import (
    GenerationError,
    ModelState,
    ModelUnavailableError,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Pure request-normalization core
# ---------------------------------------------------------------------------

# Documented default values applied to omitted generation parameters
# (Requirement 5.8).
GENERATION_DEFAULTS = {"max_tokens": 256, "temperature": 0.7, "top_p": 1.0}

# The values an optional ``reasoning_effort`` field can have
# (llamacpp-engine-support Requirement 4.17). They are the levels of
# ``llamacpp_runtime.constants.REASONING_EFFORT_LEVELS``, written out
# here because this module does not import that package; a test holds
# the two equal.
REASONING_EFFORT_VALUES = ("off", "low", "high", "xhigh")


def _is_int(value: Any) -> bool:
    """True for ints, excluding bools (bool is a subclass of int)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    """True for ints and floats, excluding bools."""
    return (isinstance(value, (int, float))
            and not isinstance(value, bool))


def _validate_image_field(
    body: Dict[str, Any],
    field_name: str,
    findings: List[Dict[str, str]],
) -> Optional[bytes]:
    """Validate one optional base64 image field of a generate request.

    One rule set for both ``image`` and ``reference_image``
    (vlm-anomaly-reference-parity Requirement 5.1): the field must be a
    string of valid base64 decoding to 1..MAX_IMAGE_BYTES bytes. Returns
    the decoded bytes when the field is present and valid; ``None`` when
    the field is absent or invalid — an invalid value appends a finding
    naming ``field_name``.
    """
    if field_name not in body:
        return None
    value = body[field_name]
    if not isinstance(value, str):
        findings.append({
            "field": field_name,
            "reason": "{} must be a base64-encoded string".format(
                field_name),
        })
        return None
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        findings.append({
            "field": field_name,
            "reason": "{} is not valid base64".format(field_name),
        })
        return None
    max_image_bytes = get_max_image_bytes()
    if len(decoded) == 0:
        findings.append({
            "field": field_name,
            "reason": "{} decodes to zero bytes".format(field_name),
        })
        return None
    if len(decoded) > max_image_bytes:
        findings.append({
            "field": field_name,
            "reason": "{} decodes to {} bytes, exceeding "
                      "the maximum of {} bytes".format(
                          field_name, len(decoded), max_image_bytes),
        })
        return None
    return decoded


def _validate_video_field(
    body: Dict[str, Any],
    findings: List[Dict[str, str]],
) -> Optional[bytes]:
    """Validate the optional base64 ``video`` field of a generate request
    (llamacpp-engine-support Requirement 9.2).

    The rules are those of :func:`_validate_image_field` with the
    field's own maximum: the field must be a string of valid base64
    decoding to 1..MAX_VIDEO_BYTES bytes. Returns the decoded bytes when
    the field is present and valid; ``None`` when the field is absent or
    invalid — an invalid value appends one finding naming ``video``.
    """
    if "video" not in body:
        return None
    value = body["video"]
    if not isinstance(value, str):
        findings.append({
            "field": "video",
            "reason": "video must be a base64-encoded string",
        })
        return None
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        findings.append({
            "field": "video",
            "reason": "video is not valid base64",
        })
        return None
    max_video_bytes = get_max_video_bytes()
    if len(decoded) == 0:
        findings.append({
            "field": "video",
            "reason": "video decodes to zero bytes",
        })
        return None
    if len(decoded) > max_video_bytes:
        findings.append({
            "field": "video",
            "reason": "video decodes to {} bytes, exceeding "
                      "the maximum of {} bytes".format(
                          len(decoded), max_video_bytes),
        })
        return None
    return decoded


def _validate_reasoning_effort_field(
    body: Dict[str, Any],
    findings: List[Dict[str, str]],
) -> Optional[str]:
    """Validate the optional ``reasoning_effort`` field of a generate
    request (llamacpp-engine-support Requirement 4.17).

    The field must be exactly one of the strings of
    :data:`REASONING_EFFORT_VALUES`. Returns the value when the field is
    present and valid; ``None`` when the field is absent or invalid — an
    invalid value appends one finding naming ``reasoning_effort``.
    """
    if "reasoning_effort" not in body:
        return None
    value = body["reasoning_effort"]
    if not isinstance(value, str) or value not in REASONING_EFFORT_VALUES:
        findings.append({
            "field": "reasoning_effort",
            "reason": "reasoning_effort must be one of {}".format(
                ", ".join(REASONING_EFFORT_VALUES)),
        })
        return None
    return value


def normalize_generation_request(
    model_name: Any,
    body: Dict[str, Any],
    model_max_len: int,
) -> Union[Dict[str, Any], List[Dict[str, str]]]:
    """Validate a text-generation request and apply parameter defaults.

    Returns the effective (normalized) request as a dict when the request
    is valid: supplied values overlaid on GENERATION_DEFAULTS for exactly
    the omitted parameters (Requirements 5.1, 5.8).

    Returns a non-empty list of findings, each naming the offending field
    and the reason, when the request is invalid (Requirement 5.9):
      - prompt empty or missing
      - model_name empty or missing
      - supplied max_tokens < 1 or > model_max_len (the loaded model's
        configured max_model_len)
      - supplied temperature outside [0.0, 2.0]
      - supplied top_p outside (0.0, 1.0] (exclusive lower bound)
      - supplied image not a string, not valid base64, decoding to zero
        bytes, or decoding to more than the configured maximum image
        size (edge-vlm-image-inference Requirements 3.4, 3.5)
      - supplied reference_image failing the same image rules
        (vlm-anomaly-reference-parity Requirement 5.1), or supplied
        without a valid image (Requirement 5.4)
      - supplied system_prompt not a string
        (json-trigger-metadata-pipeline Requirement 8.6); JSON null and
        the empty string are treated as absent, not findings
        (Requirement 8.8)
      - supplied video not a string, not valid base64, decoding to zero
        bytes, or decoding to more than the configured maximum video
        size (llamacpp-engine-support Requirement 9.2), or supplied in
        a request that also has an image or reference_image field
        (Requirement 9.3)
      - supplied reasoning_effort not exactly one of the strings off,
        low, high and xhigh (llamacpp-engine-support Requirement 4.17)

    Omitted generation parameters are never findings: their defaults are
    applied and the request is processed (Requirement 5.8). An omitted
    ``image`` leaves the normalized result identical to pre-feature
    behavior (Requirements 3.3, 6.2); a valid ``image`` is decoded once
    here, at the validation boundary, and stored as
    ``effective["image_bytes"]`` (Requirement 3.1). Likewise an omitted
    ``reference_image`` leaves the result identical to pre-feature
    behavior and a valid one is stored as
    ``effective["reference_image_bytes"]`` (Requirements 5.2, 5.3).

    An omitted ``video`` and an omitted ``reasoning_effort`` each leave
    the result identical to the one the same body had before the field
    existed. A valid ``video`` is decoded once here and stored as
    ``effective["video_bytes"]``, and a valid ``reasoning_effort`` is
    stored as ``effective["reasoning_effort"]``
    (llamacpp-engine-support Requirements 4.17, 9.1, 9.7).

    Callers distinguish the outcomes with isinstance(result, list).
    """
    findings: List[Dict[str, str]] = []

    prompt = body.get("prompt")
    if not isinstance(prompt, str) or len(prompt) < 1:
        findings.append({
            "field": "prompt",
            "reason": "prompt is missing or empty; it must contain at "
                      "least 1 character",
        })

    if not isinstance(model_name, str) or len(model_name) < 1:
        findings.append({
            "field": "model_name",
            "reason": "model_name is missing or empty",
        })

    if "max_tokens" in body:
        max_tokens = body["max_tokens"]
        if not _is_int(max_tokens):
            findings.append({
                "field": "max_tokens",
                "reason": "max_tokens must be an integer",
            })
        elif max_tokens < 1 or max_tokens > model_max_len:
            findings.append({
                "field": "max_tokens",
                "reason": "max_tokens must be at least 1 and no greater "
                          "than the model's max_model_len "
                          "({})".format(model_max_len),
            })

    if "temperature" in body:
        temperature = body["temperature"]
        if not _is_number(temperature):
            findings.append({
                "field": "temperature",
                "reason": "temperature must be a number",
            })
        elif temperature < 0.0 or temperature > 2.0:
            findings.append({
                "field": "temperature",
                "reason": "temperature must be between 0.0 and 2.0 "
                          "inclusive",
            })

    if "top_p" in body:
        top_p = body["top_p"]
        if not _is_number(top_p):
            findings.append({
                "field": "top_p",
                "reason": "top_p must be a number",
            })
        elif top_p <= 0.0 or top_p > 1.0:
            findings.append({
                "field": "top_p",
                "reason": "top_p must be greater than 0.0 and no greater "
                          "than 1.0",
            })

    image_bytes = _validate_image_field(body, "image", findings)
    reference_image_bytes = _validate_image_field(
        body, "reference_image", findings)

    # A reference image only makes sense beside a primary image
    # (vlm-anomaly-reference-parity Requirement 5.4): reject a valid
    # reference_image whose request carries no valid image.
    if reference_image_bytes is not None and image_bytes is None:
        findings.append({
            "field": "reference_image",
            "reason": "reference_image requires a valid image field; a "
                      "reference image cannot be sent without the "
                      "primary image",
        })

    # A video is sent without an image (llamacpp-engine-support
    # Requirement 9.3): a valid video whose request also has an image
    # or a reference_image field, whatever that field holds, is a
    # finding on video. An invalid video has its own finding already,
    # so the field never gets two.
    video_bytes = _validate_video_field(body, findings)
    if video_bytes is not None and (
            "image" in body or "reference_image" in body):
        findings.append({
            "field": "video",
            "reason": "video cannot be sent together with image or "
                      "reference_image",
        })

    reasoning_effort = _validate_reasoning_effort_field(body, findings)

    # A supplied system_prompt must be a string
    # (json-trigger-metadata-pipeline Requirement 8.6). A JSON null
    # arrives as Python None and is treated as absent, and an empty
    # string is processed as absent (Requirement 8.8) — neither is a
    # finding.
    system_prompt = body.get("system_prompt")
    if system_prompt is not None and not isinstance(system_prompt, str):
        findings.append({
            "field": "system_prompt",
            "reason": "system_prompt must be a string when supplied",
        })

    if findings:
        return findings

    effective = dict(GENERATION_DEFAULTS)
    for key in GENERATION_DEFAULTS:
        if key in body:
            effective[key] = body[key]
    effective["model_name"] = model_name
    effective["prompt"] = prompt
    if image_bytes is not None:
        effective["image_bytes"] = image_bytes
    if reference_image_bytes is not None:
        effective["reference_image_bytes"] = reference_image_bytes
    if isinstance(system_prompt, str) and system_prompt:
        effective["system_prompt"] = system_prompt
    if video_bytes is not None:
        effective["video_bytes"] = video_bytes
    if reasoning_effort is not None:
        effective["reasoning_effort"] = reasoning_effort
    return effective


# ---------------------------------------------------------------------------
# Configuration (environment-overridable, read per request so tests and
# operators can change them without a restart)
# ---------------------------------------------------------------------------

#: Default number of retries after a transient generate failure
#: (Requirement 5.6).
DEFAULT_TEXT_GEN_RETRY_LIMIT = 2

#: Default wall-clock timeout over a whole non-streaming generate call,
#: retries included (Requirement 5.11).
DEFAULT_TEXT_GEN_TIMEOUT_SECONDS = 120.0

#: Default maximum decoded size of an ``image`` payload
#: (edge-vlm-image-inference Requirement 3.5): 16 MiB.
DEFAULT_MAX_IMAGE_BYTES = 16 * 1024 * 1024

#: Default maximum decoded size of a ``video`` payload
#: (llamacpp-engine-support Requirement 9.2): 32 MiB.
DEFAULT_MAX_VIDEO_BYTES = 32 * 1024 * 1024

#: max_tokens upper bound applied when the model's max_model_len is not
#: known to the manager (e.g. the model is not loaded — such requests are
#: rejected 409 by the state check anyway, Requirement 5.5).
FALLBACK_MAX_MODEL_LEN = 2 ** 31 - 1


def get_retry_limit() -> int:
    """The transient-error retry limit: ``TEXT_GEN_RETRY_LIMIT`` when set
    to a parseable non-negative integer, else the default of 2."""
    raw = os.environ.get("TEXT_GEN_RETRY_LIMIT")
    if raw is not None:
        try:
            value = int(raw)
            if value >= 0:
                return value
        except ValueError:
            pass
        logger.warning("Ignoring invalid TEXT_GEN_RETRY_LIMIT=%r", raw)
    return DEFAULT_TEXT_GEN_RETRY_LIMIT


def get_timeout_seconds() -> float:
    """The non-streaming wall-clock timeout: ``TEXT_GEN_TIMEOUT_SECONDS``
    when set to a parseable positive number, else the default of 120."""
    raw = os.environ.get("TEXT_GEN_TIMEOUT_SECONDS")
    if raw is not None:
        try:
            value = float(raw)
            if value > 0:
                return value
        except ValueError:
            pass
        logger.warning("Ignoring invalid TEXT_GEN_TIMEOUT_SECONDS=%r", raw)
    return DEFAULT_TEXT_GEN_TIMEOUT_SECONDS


def get_max_image_bytes() -> int:
    """The maximum decoded ``image`` payload size in bytes:
    ``TEXT_GEN_MAX_IMAGE_BYTES`` when set to a parseable positive
    integer, else the default of 16 MiB."""
    raw = os.environ.get("TEXT_GEN_MAX_IMAGE_BYTES")
    if raw is not None:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
        logger.warning("Ignoring invalid TEXT_GEN_MAX_IMAGE_BYTES=%r", raw)
    return DEFAULT_MAX_IMAGE_BYTES


def get_max_video_bytes() -> int:
    """The maximum decoded ``video`` payload size in bytes:
    ``TEXT_GEN_MAX_VIDEO_BYTES`` when set to a parseable positive
    integer, else the default of 32 MiB."""
    raw = os.environ.get("TEXT_GEN_MAX_VIDEO_BYTES")
    if raw is not None:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
        logger.warning("Ignoring invalid TEXT_GEN_MAX_VIDEO_BYTES=%r", raw)
    return DEFAULT_MAX_VIDEO_BYTES


# ---------------------------------------------------------------------------
# Injectable runtime dependency
# ---------------------------------------------------------------------------

_runtime: Optional[Any] = None


def set_runtime(runtime: Optional[Any]) -> None:
    """Install the runtime the router serves (app.py calls this with the
    started ``VllmRuntimeManager``; ``None`` uninstalls it)."""
    global _runtime
    _runtime = runtime


def get_runtime() -> Any:
    """FastAPI dependency resolving the installed runtime. Tests override
    this dependency with a fake; 503 when no runtime is installed (the
    router should only be registered on vLLM-capable images)."""
    if _runtime is None:
        raise HTTPException(
            status_code=503,
            detail="The vLLM runtime is not available on this device.",
        )
    return _runtime


# ---------------------------------------------------------------------------
# The GPU_Power_Watch: a Standstill (rainier-vl-engine-support, design DD19)
# ---------------------------------------------------------------------------

_gpu_power_watch: Optional[Any] = None

#: The start of the Standstill for which a refused request was logged last.
_standstill_logged_since: Optional[str] = None


def set_gpu_power_watch(watch: Optional[Any]) -> None:
    """Install the started GPU_Power_Watch whose Standstill the routes
    show (app.py calls this on a station whose recipe names a Rainier-VL
    target, where this router is registered; ``None`` uninstalls it).
    With no watch installed the routes answer as before."""
    global _gpu_power_watch
    _gpu_power_watch = watch


def _standstill_reason() -> Optional[str]:
    """What an operator is told while the installed GPU_Power_Watch
    reports a Standstill: the GPU's power status, how long it has lasted,
    and that a reboot of the device ends it. None outside a Standstill
    and where no watch is installed."""
    watch = _gpu_power_watch
    return watch.reason() if watch is not None else None


def _standstill_response(model_name: str) -> Optional[JSONResponse]:
    """503 with the model's name and the Standstill's text while the
    installed GPU_Power_Watch reports a Standstill, None otherwise.
    Evaluated before anything else of a generate request, so that no
    request reaches a runtime whose GPU does not answer (DD20). The first
    request that each Standstill refuses is logged at WARNING."""
    global _standstill_logged_since
    watch = _gpu_power_watch
    # The watch's text is None outside a Standstill: asked once, it says
    # both whether one lasts and what to answer, as for the list.
    reason = watch.reason() if watch is not None else None
    if reason is None:
        return None
    # A Standstill is told from the one before it by its start.
    standstill = watch.standstill()
    if standstill is not None and standstill["since"] != _standstill_logged_since:
        _standstill_logged_since = standstill["since"]
        logger.warning(
            "Text generation is refused while the GPU's power management "
            "stands still; the requests are answered 503. %s", reason)
    return JSONResponse(
        status_code=503,
        content={"model_name": model_name, "reason": reason},
    )


# ---------------------------------------------------------------------------
# Small pure helpers
# ---------------------------------------------------------------------------

#: Manager state -> the category the API reports (Requirement 5.5
#: distinguishes loading / failed / unknown; STAGED is known to the
#: device and on its way to serving, so it reports as loading).
#: UNLOADED (staged but explicitly unloaded — tombstoned) reports its own
#: "unloaded" category so a generate against it fails fast and truthfully:
#: the workflow binding polls ONLY on "loading", so it must not burn its
#: 240 s budget on a model no load will follow
#: (vllm-model-reload-after-backend-restart Decision 3).
_STATE_CATEGORY = {
    ModelState.READY.value: "ready",
    ModelState.STAGED.value: "loading",
    ModelState.LOADING.value: "loading",
    ModelState.FAILED.value: "failed",
    ModelState.UNKNOWN.value: "unknown",
    ModelState.UNLOADED.value: "unloaded",
}


def state_category(state: Any) -> str:
    """The reported category of a manager model state (tolerant of fakes
    passing plain strings)."""
    name = getattr(state, "value", state)
    return _STATE_CATEGORY.get(str(name).upper(), "unknown")


def is_transient_error(error: BaseException) -> bool:
    """Whether a generate failure is transient and therefore retryable
    (Requirement 5.6): temporary runtime unavailability (connection
    refused/reset while the runtime restarts) or a runtime-flagged
    retryable failure (a truthy ``retryable`` attribute on the error or,
    for wrapped ``GenerationError``, on its cause)."""
    if getattr(error, "retryable", False):
        return True
    if isinstance(error, ConnectionError):
        return True
    cause = error.__cause__
    if isinstance(error, GenerationError) and cause is not None:
        return bool(getattr(cause, "retryable", False)) or isinstance(
            cause, ConnectionError
        )
    return False


def _failure_reason(error: BaseException) -> str:
    """The backend failure reason of a generate error (Requirement 5.7)."""
    if isinstance(error, GenerationError) and error.reason:
        return error.reason
    logger.error("Unexpected text generation failure", exc_info=error)
    return "internal error; see the LocalServer log"


def _model_max_len(runtime: Any, model_name: str) -> int:
    """The loaded model's configured max_model_len for request validation
    (Requirement 5.1), falling back to a permissive bound when the
    manager does not know the model (the state check rejects those
    requests with the precise 409 instead of a misleading 422)."""
    getter = getattr(runtime, "engine_args", None)
    if callable(getter):
        try:
            engine_args = getter(model_name) or {}
        except Exception:  # noqa: BLE001 - validation must never 500
            engine_args = {}
        value = engine_args.get("max_model_len")
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return FALLBACK_MAX_MODEL_LEN


def _status_content(model_name: str, status: Any) -> Dict[str, Any]:
    """The 409 body for a non-READY model: ``{model_name, state, reason?}``
    with state one of loading / failed / unknown (Requirement 5.5)."""
    content: Dict[str, Any] = {
        "model_name": model_name,
        "state": state_category(getattr(status, "state", status)),
    }
    reason = getattr(status, "reason", None)
    if reason:
        content["reason"] = reason
    return content


def _stream_state_reason(model_name: str, status: Any) -> str:
    """The reason of a stream's error event for a model that left READY
    during the stream: ``model <name> is <state>``, followed by
    ``: <reason>`` when the status has a reason. The state and the
    reason are those of the 409 body (:func:`_status_content`), and
    nothing is taken from an exception's text (llamacpp-engine-support
    Requirement 4.9)."""
    content = _status_content(model_name, status)
    reason = "model {} is {}".format(model_name, content["state"])
    if "reason" in content:
        reason += ": {}".format(content["reason"])
    return reason


def _not_ready_response(
    runtime: Any, model_name: str
) -> Optional[JSONResponse]:
    """409 with the model's state category when the model is not READY,
    None when it is — evaluated before any generate invocation
    (Requirement 5.5)."""
    status = runtime.state(model_name)
    state = getattr(status, "state", status)
    if state_category(state) == "ready":
        return None
    return JSONResponse(
        status_code=409, content=_status_content(model_name, status)
    )


def _validate(
    runtime: Any, model_name: str, body: Dict[str, Any]
) -> Union[Dict[str, Any], JSONResponse]:
    """The normalized effective request, or the 422 response carrying the
    complete finding list — in which case the runtime's generate interface
    is never invoked (Requirement 5.9)."""
    result = normalize_generation_request(
        model_name, body, _model_max_len(runtime, model_name)
    )
    if isinstance(result, list):
        return JSONResponse(status_code=422, content={"findings": result})
    return result


def _field_supported(runtime: Any, method_name: str, model_name: str) -> bool:
    """Whether the runtime says that the model takes a request field
    that only some runtimes and models take: the runtime has a callable
    ``method_name`` and it returns a true value for the model. A runtime
    without the method, which the vLLM manager is, takes no such field.
    A call that raises counts as a refusal, so that the request is
    answered with a finding and never with a 500."""
    supported = getattr(runtime, method_name, None)
    if not callable(supported):
        return False
    try:
        return bool(supported(model_name))
    except Exception:  # noqa: BLE001 - a refusal, never a 500
        return False


def _unsupported_field_response(
    runtime: Any, model_name: str, effective: Dict[str, Any]
) -> Optional[JSONResponse]:
    """The 422 response that ends a request whose ``video`` or
    ``reasoning_effort`` the serving runtime or model cannot take, or
    None when the request may go on (llamacpp-engine-support
    Requirements 4.17, 9.4).

    ``video`` needs a runtime whose ``video_supported`` is true for the
    model, and ``reasoning_effort`` one whose ``reasoning_supported``
    is. The findings come in the form of :func:`_validate`, the one on
    ``video`` first. Such a request is refused whole: it is not
    generated from what is left of it without the field. A request with
    neither field is not looked at, and no method of the runtime is
    called for it.
    """
    findings: List[Dict[str, str]] = []
    if "video_bytes" in effective and not _field_supported(
            runtime, "video_supported", model_name):
        findings.append({
            "field": "video",
            "reason": "video input is not supported by this model",
        })
    if "reasoning_effort" in effective and not _field_supported(
            runtime, "reasoning_supported", model_name):
        findings.append({
            "field": "reasoning_effort",
            "reason": "reasoning_effort is not supported by this model",
        })
    if findings:
        return JSONResponse(status_code=422, content={"findings": findings})
    return None


async def _control_token_response(
    runtime: Any, model_name: str, effective: Dict[str, Any]
) -> Optional[JSONResponse]:
    """The response that ends a request at the runtime's control-token
    check, or None when the request may be generated
    (llamacpp-engine-support Requirement 4.6).

    A runtime with a callable ``validate_request_text`` is asked whether
    its tokenizer reads part of the request's ``prompt`` or
    ``system_prompt`` as a control token. Findings answer 422 in the
    form of :func:`_validate`. A check that cannot be made answers as a
    failed generation does, 409 with the model's state when the model is
    no longer READY and 502 with the reason otherwise, so that no
    request is generated unchecked. A runtime without the method, which
    the vLLM manager is, has no such check.
    """
    validate_request_text = getattr(runtime, "validate_request_text", None)
    if not callable(validate_request_text):
        return None
    try:
        findings = await validate_request_text(model_name, {
            "prompt": effective["prompt"],
            "system_prompt": effective.get("system_prompt"),
        })
    except ModelUnavailableError as err:
        return JSONResponse(
            status_code=409,
            content=_status_content(model_name, err.status),
        )
    except Exception as err:  # noqa: BLE001 - mapped, never a 500
        return JSONResponse(
            status_code=502,
            content={
                "model_name": model_name,
                "reason": _failure_reason(err),
            },
        )
    if findings:
        return JSONResponse(status_code=422, content={"findings": findings})
    return None


def _sampling_params(effective: Dict[str, Any]) -> Dict[str, Any]:
    """The vLLM sampling parameters of a normalized request."""
    return {key: effective[key] for key in GENERATION_DEFAULTS}


def _sse_event(payload: Dict[str, Any]) -> str:
    """One server-sent event carrying a JSON payload."""
    return "data: {}\n\n".format(json.dumps(payload))


def _generate_kwargs(effective: Dict[str, Any]) -> Dict[str, Any]:
    """Extra keyword arguments for the runtime generate invocation:
    ``image=`` only when the normalized request carries decoded image
    bytes (edge-vlm-image-inference Requirement 3.2), and
    ``reference_image=`` only when it additionally carries decoded
    reference bytes (vlm-anomaly-reference-parity Requirement 5.2), and
    ``system_prompt=`` only when the normalized request carries a
    non-empty system prompt (json-trigger-metadata-pipeline
    Requirement 8.8). Requests without those fields produce an empty
    dict so the runtime invocation stays byte-identical to pre-feature
    behavior — and fakes without an ``image``/``reference_image``/
    ``system_prompt`` parameter keep working for tests that do not
    exercise those fields (Requirements 3.3, 5.3). ``video=`` and
    ``reasoning_effort=`` are added the same way, each only when the
    normalized request carries the field, so a request without them
    invokes the runtime as before (llamacpp-engine-support
    Requirements 4.17, 9.5, 9.7)."""
    kwargs: Dict[str, Any] = {}
    image_bytes = effective.get("image_bytes")
    if image_bytes is not None:
        kwargs["image"] = image_bytes
    reference_image_bytes = effective.get("reference_image_bytes")
    if reference_image_bytes is not None:
        kwargs["reference_image"] = reference_image_bytes
    system_prompt = effective.get("system_prompt")
    if system_prompt is not None:
        kwargs["system_prompt"] = system_prompt
    video_bytes = effective.get("video_bytes")
    if video_bytes is not None:
        kwargs["video"] = video_bytes
    reasoning_effort = effective.get("reasoning_effort")
    if reasoning_effort is not None:
        kwargs["reasoning_effort"] = reasoning_effort
    return kwargs


#: The generate arguments that add ``image_used`` to a non-streaming
#: response: the ones a request could carry before ``video`` and
#: ``reasoning_effort`` existed. Those two never add the key
#: (llamacpp-engine-support Requirements 4.17, 9.5, 9.7).
_IMAGE_USED_ARGUMENTS = ("image", "reference_image", "system_prompt")


def _image_used(runtime: Any, model_name: str) -> bool:
    """Whether the serving model consumed the request's image, sourced
    from the manager's multimodal capability (edge-vlm-image-inference
    Requirement 3.6). Tolerant of fakes lacking ``image_supported`` —
    a runtime that cannot report capability reports no consumption."""
    supported = getattr(runtime, "image_supported", None)
    if not callable(supported):
        return False
    try:
        return bool(supported(model_name))
    except Exception:  # noqa: BLE001 - reporting must never fail a response
        return False


# ---------------------------------------------------------------------------
# FastAPI router (design section 11)
# ---------------------------------------------------------------------------

router = get_api_router()


@router.get("/text-generation/models")
def list_text_generation_models(
    runtime: Any = Depends(get_runtime),
) -> List[Dict[str, Any]]:
    """Every vLLM model known to the device with its serving state
    (name + state list, design section 11).

    While the GPU_Power_Watch reports a Standstill, no model can serve:
    every entry reads ``unavailable``, with the Standstill's text as its
    reason (rainier-vl-engine-support, design DD19)."""
    standstill_reason = _standstill_reason()
    if standstill_reason is not None:
        return [
            {"model_name": name, "state": "unavailable",
             "reason": standstill_reason}
            for name in sorted(runtime.list_models())
        ]
    return [
        _status_content(name, status)
        for name, status in sorted(runtime.list_models().items())
    ]


@router.post("/text-generation/{model_name}/generate")
async def generate_text(
    model_name: str,
    body: Dict[str, Any] = Body(default={}),
    runtime: Any = Depends(get_runtime),
):
    """Non-streaming text generation (Requirements 5.1, 5.2, 5.5-5.11).

    Validation failures return 422 with the complete finding list and
    never invoke the runtime; non-READY models return 409 with the state
    category; READY requests invoke generate with transient-error retry
    up to the configured limit under one wall-clock timeout. All request
    state is function-local, so concurrent requests are independent
    (Requirement 5.10).

    When the runtime exposes ``generate_with_breakdown`` it is invoked
    instead of ``generate`` — same arguments, same text, same error
    surface — and a captured Generation_Phase_Breakdown adds the single
    additive 200-response field ``generation_metrics``
    (vllm-workflow-latency-optimization Requirements 1.1, 9.2).
    Runtimes without the method (injected pre-feature fakes) are served
    through ``generate`` exactly as before and produce no metrics, so
    their response bodies stay byte-identical to pre-feature behavior.

    A runtime with ``validate_request_text`` makes its control-token
    check after the READY check, and a request the check refuses is not
    generated (:func:`_control_token_response`). A runtime with
    ``generate_with_details`` is invoked through it in place of
    ``generate_with_breakdown``, with the same arguments and under the
    same timeout and retry rule, and a non-empty reasoning text in its
    result adds the 200-response field ``reasoning_text``
    (llamacpp-engine-support Requirements 4.6, 4.12). A runtime without
    these methods, which the vLLM manager is, takes the path above
    unchanged.

    A request with ``video`` or ``reasoning_effort`` is refused with 422
    after the READY check, and before the control-token check, unless
    the runtime says that the model takes the field
    (:func:`_unsupported_field_response`). An accepted request with a
    video answers ``video_used: true`` and has no ``image_used`` key. A
    request without a video has ``image_used`` exactly when it carries
    ``image``, ``reference_image`` or ``system_prompt``, as before, so
    one whose only optional argument is ``reasoning_effort`` gains no
    key (llamacpp-engine-support Requirements 4.17, 9.4, 9.5, 9.7).

    While the GPU_Power_Watch reports a Standstill, the request is
    answered 503 with the model's name and the Standstill's text, before
    it is validated and before anything of it reaches the runtime
    (:func:`_standstill_response`; rainier-vl-engine-support, design
    DD19, DD20).
    """
    standstill = _standstill_response(model_name)
    if standstill is not None:
        return standstill

    effective = _validate(runtime, model_name, body)
    if isinstance(effective, JSONResponse):
        return effective

    not_ready = _not_ready_response(runtime, model_name)
    if not_ready is not None:
        return not_ready

    unsupported = _unsupported_field_response(runtime, model_name, effective)
    if unsupported is not None:
        return unsupported

    refused = await _control_token_response(runtime, model_name, effective)
    if refused is not None:
        return refused

    prompt = effective["prompt"]
    sampling_params = _sampling_params(effective)
    generate_kwargs = _generate_kwargs(effective)
    generate_with_details = getattr(runtime, "generate_with_details", None)
    generate_with_breakdown = getattr(
        runtime, "generate_with_breakdown", None)
    retry_limit = get_retry_limit()
    timeout_seconds = get_timeout_seconds()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    retries = 0

    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            return _timeout_response(model_name, timeout_seconds)
        try:
            breakdown = None
            reasoning_text = None
            if callable(generate_with_details):
                details = await asyncio.wait_for(
                    generate_with_details(
                        model_name, prompt, sampling_params,
                        **generate_kwargs
                    ),
                    timeout=remaining,
                )
                text, breakdown = details.text, details.breakdown
                reasoning_text = getattr(details, "reasoning_text", None)
            elif callable(generate_with_breakdown):
                text, breakdown = await asyncio.wait_for(
                    generate_with_breakdown(
                        model_name, prompt, sampling_params,
                        **generate_kwargs
                    ),
                    timeout=remaining,
                )
            else:
                text = await asyncio.wait_for(
                    runtime.generate(
                        model_name, prompt, sampling_params,
                        **generate_kwargs
                    ),
                    timeout=remaining,
                )
            response = {"model_name": model_name, "generated_text": text}
            if "video" in generate_kwargs:
                # The video went to the model with the prompt. A video
                # request carries no image, so it has no image_used
                # (llamacpp-engine-support Requirement 9.5).
                response["video_used"] = True
            elif any(name in generate_kwargs
                     for name in _IMAGE_USED_ARGUMENTS):
                # Image-carrying requests report whether the model
                # consumed the image (edge-vlm-image-inference
                # Requirement 3.6); text-only responses stay
                # byte-identical (no new keys). A reasoning_effort
                # alone is such a text-only request.
                response["image_used"] = _image_used(runtime, model_name)
            if breakdown is not None:
                # Single additive metrics field; requests served without
                # a breakdown return the pre-feature body byte-identically
                # (vllm-workflow-latency-optimization Requirements 1.1,
                # 9.2).
                response["generation_metrics"] = breakdown.to_payload()
            if isinstance(reasoning_text, str) and reasoning_text:
                # The reasoning text the engine returned beside the
                # answer; an answer without one, and every answer of a
                # runtime without generate_with_details, keeps its keys
                # (llamacpp-engine-support Requirement 4.12).
                response["reasoning_text"] = reasoning_text
            return response
        except asyncio.TimeoutError:
            # Wall-clock expiry over the whole call, retries included
            # (Requirement 5.11).
            return _timeout_response(model_name, timeout_seconds)
        except ModelUnavailableError as err:
            # The model left READY mid-request (e.g. a dead engine was
            # marked FAILED): report the state, not a backend error.
            return JSONResponse(
                status_code=409,
                content=_status_content(model_name, err.status),
            )
        except Exception as err:  # noqa: BLE001 - mapped, never a 500
            if is_transient_error(err) and retries < retry_limit:
                retries += 1
                logger.warning(
                    "Transient error generating with model '%s' "
                    "(retry %d/%d): %s",
                    model_name, retries, retry_limit, err,
                )
                continue
            # Exhausted retries or a non-transient failure: 502 with the
            # model name and the backend reason (Requirements 5.6, 5.7).
            return JSONResponse(
                status_code=502,
                content={
                    "model_name": model_name,
                    "reason": _failure_reason(err),
                },
            )


def _timeout_response(model_name: str, timeout_seconds: float) -> JSONResponse:
    """504 identifying the model and the timeout (Requirement 5.11)."""
    return JSONResponse(
        status_code=504,
        content={"model_name": model_name, "timeout_seconds": timeout_seconds},
    )


@router.post("/text-generation/{model_name}/generate-stream")
async def generate_text_stream(
    model_name: str,
    body: Dict[str, Any] = Body(default={}),
    runtime: Any = Depends(get_runtime),
):
    """SSE streaming text generation (Requirements 5.3, 5.4).

    Validation and the READY check run before the stream starts (so they
    keep their 422/409 mappings); the stream then forwards one
    ``{"token": ...}`` event per generated token in generation order and
    a terminal ``{"done": true}``. A mid-stream error stops delivery and
    emits exactly one ``{"error": {"reason": ...}}`` event — no retry,
    no retraction of already-delivered tokens.

    A runtime with ``validate_request_text`` makes its control-token
    check before the stream starts, as in :func:`generate_text`, so a
    refused request keeps its 422, 409 or 502 answer and no stream is
    opened (llamacpp-engine-support Requirement 4.6).

    A request with ``video`` or ``reasoning_effort`` is refused with 422
    before the stream starts, as in :func:`generate_text`, unless the
    runtime says that the model takes the field. The stream of an
    accepted request has the events above and no others: a stream has
    no response body, so nothing in it carries ``video_used`` or
    ``image_used`` (llamacpp-engine-support Requirements 4.17, 9.4,
    9.5).

    When a runtime with ``validate_request_text`` raises
    ``ModelUnavailableError`` in the stream, as the llama.cpp manager
    does when its engine exits, the error event's reason names the
    model's state and its reason, as the 409 of :func:`generate_text`
    does, and the log line is a WARNING without a traceback
    (llamacpp-engine-support Requirement 4.9). Every other error, and
    every error of a runtime without that method, which the vLLM
    manager is, gives the event and the log lines it gave before.

    While the GPU_Power_Watch reports a Standstill, the request is
    answered 503 as in :func:`generate_text`, and no stream is opened
    (rainier-vl-engine-support, design DD19, DD20).
    """
    standstill = _standstill_response(model_name)
    if standstill is not None:
        return standstill

    effective = _validate(runtime, model_name, body)
    if isinstance(effective, JSONResponse):
        return effective

    not_ready = _not_ready_response(runtime, model_name)
    if not_ready is not None:
        return not_ready

    unsupported = _unsupported_field_response(runtime, model_name, effective)
    if unsupported is not None:
        return unsupported

    refused = await _control_token_response(runtime, model_name, effective)
    if refused is not None:
        return refused

    prompt = effective["prompt"]
    sampling_params = _sampling_params(effective)
    generate_kwargs = _generate_kwargs(effective)

    async def events() -> AsyncIterator[str]:
        try:
            async for token in runtime.generate_stream(
                model_name, prompt, sampling_params, **generate_kwargs
            ):
                yield _sse_event({"token": token})
        except Exception as err:  # noqa: BLE001 - one in-stream error event
            if isinstance(err, ModelUnavailableError) and callable(
                    getattr(runtime, "validate_request_text", None)):
                # The model left READY during the stream, as it does
                # when its engine exits: the event says so, with the
                # model's state and reason, and nothing went wrong in
                # this process that a traceback could explain
                # (llamacpp-engine-support Requirement 4.9).
                reason = _stream_state_reason(model_name, err.status)
                logger.warning("Streaming generation stopped: %s", reason)
                yield _sse_event({"error": {"reason": reason}})
                return
            logger.error(
                "Streaming generation failed for model '%s': %s",
                model_name, err,
            )
            yield _sse_event({"error": {"reason": _failure_reason(err)}})
            return
        yield _sse_event({"done": True})

    return StreamingResponse(events(), media_type="text/event-stream")
