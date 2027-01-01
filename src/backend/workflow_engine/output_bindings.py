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

"""Executor output bindings (Requirements 9.4, 9.5, 9.6).

Post-pipeline processing of a compiled document's ``executorBindings``,
registered as the WorkflowExecutor's post-run handler (task 12.4 plugging
into the hook from ``pipeline_executor``). After a successful run the
processor receives the parsed inference tag values (``is_anomalous``,
``confidence``) and:

- evaluates ``inference_filter`` bindings — rule expressions such as
  ``"is_anomalous == true && confidence >= 0.8"`` over the inference
  metadata — whose outcomes gate the output bindings downstream of them
  (the same rule dialect and gating the cloud test sandbox records);
- evaluates ``conditional`` bindings — two-path routing over the same
  rule dialect: output bindings downstream of the "true" output port are
  gated by the configured condition, those downstream of the "false"
  port by its negation (the compiler's per-port ``portConditions``);
- actuates ``digital_output`` bindings through the existing
  ``utils.dio_utils`` GPIO helpers when the binding's condition evaluates
  true, honoring pin, signal type, and pulse width (Requirement 9.4);
- publishes ``mqtt_publish`` bindings' rendered payload to the configured
  broker/topic/qos through the LocalServer-bundled paho-mqtt client
  (Requirement 9.5); with ``aws_iot`` enabled the publish targets AWS IoT
  Core over mutual TLS using the configured thing name and device-local
  certificate paths;
- writes ``opcua_write`` bindings' rendered value to the configured
  server node through the ``asyncua`` synchronous client the LocalServer
  packages as a Python dependency (Requirement 9.6);
- writes ``modbus_write`` bindings' rendered value to the configured
  coil or holding register on a Modbus TCP server through the stdlib
  ``modbus_tcp`` client (modbus-tcp-output feature, Requirements
  4.1-4.9).

Input-side bindings (``digital_input``) and unknown binding kinds are
skipped. Every binding is processed independently: a failure is logged
and never propagates to other bindings, the executor, or the
Pipeline_Configuration path (Requirement 13.7). Hardware/network clients
are imported lazily so this module stays importable everywhere.
"""

import hashlib
import inspect
import json
import logging
import math
import os
import re
import string
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, urlparse

from workflow_engine import template_functions
from workflow_engine.branching import bedrock_branches
from workflow_engine.detections import METADATA_KEY_DETECTIONS
from workflow_engine.llm_inference import (
    UnresolvedPlaceholderError,
    render_prompt,
)
# The ``nibbler_inference`` binding kind. It is handled by
# NibblerInferenceProcessor (``workflow_engine.nibbler_inference``) BEFORE
# the output bindings run, as the Bedrock and LLM bindings are; skipped
# here. That module imports nothing from this one at module level.
from workflow_engine.nibbler_inference import BINDING_NIBBLER_INFERENCE
from workflow_engine.payload_fetch import (
    MAX_DOCUMENT_BYTES,
    MAX_REFERENCE_BYTES,
    PayloadReferenceError,
    _validate_document,
    _validate_image,
    describe_reference_source,
    fetch_reference_bytes,
    fetch_reference_document,
    read_packaged_reference,
    resolve_payload_path,
)
# Sample_Export (quality-prompt-tuning Requirement 2.2): after every
# Anomaly_Mode invocation that returned an answer, the exact bytes sent
# plus the recorded answer are handed to the device's tuning side
# channel. Both helpers are inert unless the LocalServer component
# configuration enables export and are totally contained, so an
# Execution's outcome, artifacts and Run_Metadata are identical to a run
# with export disabled (Requirements 11.1, 11.2, 11.3).
from workflow_engine.tuning.sample_export import (
    ExportContext,
    export_bedrock_sample,
    export_inspection_sample,
    export_llm_sample,
)
# The shared Invocation_Builder (quality-prompt-tuning Requirements 6.1,
# 6.2, 11.1): the request construction and the verdict parser this module
# used to carry inline now live in the vendored ``workflow_core``
# package, so the executor, the Portal's Bedrock_Scorer and the device's
# Device_Score_Job runner build byte-identical requests from one
# implementation. Everything else — image resolution, ``render_prompt``,
# the fail-closed rules, artifact persistence, metadata assembly and the
# transports themselves — stays here.
from workflow_engine import scene_analytics
# The inspection path's prompt renderer, field-path resolver and
# expected-count and box_scale rules moved to the same vendored package
# verbatim, so the Portal's replay of an inspection-format sample
# prepares the request exactly as this executor does. They are imported
# back under their historical names (``_JSON_TOKEN_RE`` included), so
# every existing importer keeps working. The attempt/budget policy's
# defaults, terminal error codes, integer rule (``_policy_int``) and its
# resolution moved there too, so the replay retries as this executor does.
from workflow_engine.vendor.workflow_core.anomaly_invocation import (
    ADDITIONAL_MODEL_REQUEST_FIELDS_PARAMETER,
    ANSWER_FORMAT_INSPECTION,
    BEDROCK_CONNECT_TIMEOUT_SEC,
    BEDROCK_DEFAULT_ATTEMPT_TIMEOUT_SEC,
    BEDROCK_DEFAULT_ATTEMPTS,
    BEDROCK_DEFAULT_BUDGET_SEC,
    BEDROCK_DEFAULT_MODEL,
    BEDROCK_IMAGE_FORMAT,
    BEDROCK_JSON_INSTRUCTION,
    BEDROCK_READ_TIMEOUT_SEC,
    BEDROCK_TERMINAL_ERROR_CODES,
    BOX_SCALE_NORMALIZED_1000,
    BOX_SCALE_PIXELS,
    DEFAULT_MAX_TOKENS,
    JSON_TOKEN_RE,
    KIND_DOCUMENT,
    KIND_IMAGE,
    LLM_GENERATION_PARAMETERS,
    MAX_IMAGE_SIDE_PX,
    MAX_SENT_IMAGE_BYTES,
    NORMALIZED_BOX_MAX,
    BedrockInvocation,
    InspectionRequestError,
    LlmInvocation,
    ReferenceFile,
    bedrock_error_code,
    build_bedrock_invocation,
    build_llm_invocation,
    inspection_expected_count,
    is_terminal_bedrock_error,
    parse_inspection_answer,
    parse_reference_list,
    parse_verdict,
    policy_int,
    reference_list_problems,
    render_inspection_parameters,
    render_prompt_text,
    resolve_additional_model_request_fields,
    resolve_attempt_policy,
    resolve_box_scale,
    resolve_expected_count,
    resolve_field_path,
    resolve_max_image_dimension,
    resolve_output_token_budget,
    sends_images,
    text_only_conflicts,
)

logger = logging.getLogger(__name__)

#: Binding kinds this processor knows about.
BINDING_INFERENCE_FILTER = "inference_filter"
BINDING_CONDITIONAL = "conditional"
BINDING_DIGITAL_OUTPUT = "digital_output"
BINDING_MQTT_PUBLISH = "mqtt_publish"
BINDING_OPCUA_WRITE = "opcua_write"
BINDING_MODBUS_WRITE = "modbus_write"
BINDING_DIGITAL_INPUT = "digital_input"
#: The s3_upload output node: uploads the JPEG the compiled pipeline
#: captured on the node's input branch (the binding's ``{work_dir}``-rooted
#: ``capturePaths["in"]``, the bedrock_inference capture mechanism) to an
#: ``s3://bucket/key`` destination with the device's credential chain or
#: by HTTP PUT to a presigned ``https://`` URL. Runs in the output loop
#: like every other output binding (gated, conditioned, contained per
#: Requirement 13.7); needs the run's ``work_dir`` (threaded by the
#: executor through ``process``/``process_subset``) to find the frame.
BINDING_S3_UPLOAD = "s3_upload"
#: Handled by BedrockInferenceProcessor BEFORE the output bindings run
#: (the pipeline executor merges its result into the tag values this
#: processor gates on); skipped here.
BINDING_BEDROCK_INFERENCE = "bedrock_inference"
#: Handled by LlmInferenceProcessor BEFORE the output bindings run (the
#: pipeline executor merges its result into the tag values this
#: processor gates on); skipped here. The simulation stub binding
#: ``sim_llm_inference`` never appears in device documents and falls
#: through the unknown-binding skip (a no-op on device).
BINDING_LLM_INFERENCE = "llm_inference"
#: Metadata_Node passthrough (workflow-manager-gaps Requirement 7): the
#: compiled entry carries ``metadataMappings`` (trigger-payload field
#: paths -> output metadata keys), ``staticJson`` (a user-supplied JSON
#: object), and ``attachTo`` (the output-category node ids transitively
#: reachable from the Metadata_Node). Resolved by the pure helpers below
#: (``resolve_metadata_binding`` / ``attached_metadata_by_output``); the
#: binding itself performs no action in the output loop.
BINDING_METADATA = "metadata"

#: The runner-backed output kinds ``process_subset`` dispatches. Among them
#: (and only among them) the loop honours ``upstreamNodeIds`` edges as a
#: run-order dependency (bedrock-inspection-chain: an ``mqtt_publish`` fed
#: by ``s3_upload.out`` runs after the upload and renders against its
#: outputs). No output node had an output port before, so every legacy
#: document has no such edge and keeps emission order.
OUTPUT_RUNNER_BINDINGS = frozenset({
    BINDING_DIGITAL_OUTPUT, BINDING_MQTT_PUBLISH, BINDING_OPCUA_WRITE,
    BINDING_MODBUS_WRITE, BINDING_S3_UPLOAD,
})

#: ``mqtt_publish`` ``payload_format`` values (bedrock-inspection-chain).
#: ``text`` is today's ``render_template`` path, byte-identical; ``json``
#: parses ``payload_template`` as JSON and renders it structurally with
#: :func:`render_json_template`.
MQTT_PAYLOAD_FORMAT_TEXT = "text"
MQTT_PAYLOAD_FORMAT_JSON = "json"

#: ``s3_upload`` ``source`` values (bedrock-inspection-chain). ``frame`` is
#: today's captured file; the other two name the direct upstream
#: ``bedrock_inference`` node's ``input_image_path`` / ``annotated_image_path``
#: in the run metadata.
S3_UPLOAD_SOURCE_FRAME = "frame"
S3_UPLOAD_SOURCE_INPUT_IMAGE = "input_image"
S3_UPLOAD_SOURCE_ANNOTATED_IMAGE = "annotated_image"
S3_UPLOAD_SOURCE_METADATA_KEYS = {
    S3_UPLOAD_SOURCE_INPUT_IMAGE: "input_image_path",
    S3_UPLOAD_SOURCE_ANNOTATED_IMAGE: "annotated_image_path",
}
#: Outputs an ``s3_upload`` binding exposes under ``s3_upload.<nodeId>``
#: after a successful ``s3://`` upload (``presigned_url`` and
#: ``presigned_url_expires_at`` only with ``presign_get_expiry_s`` > 0);
#: an ``https://`` destination exposes ``destination_kind``, ``masked_url``
#: and ``bytes`` only.
S3_UPLOAD_DESTINATION_KIND_S3 = "s3"
S3_UPLOAD_DESTINATION_KIND_HTTPS = "https"


# ---------------------------------------------------------------------------
# Condition evaluation ("is_anomalous == true && confidence >= 0.8")
#
# Same rule dialect the workflow catalog documents for inference_filter /
# conditional / digital_output conditions, mirroring the cloud test sandbox
# evaluator so a workflow behaves on-device exactly as its test run
# predicted. Unary '!' negation is supported (the compiler composes the
# conditional node's "false"-path gate as "!(condition)").
# ---------------------------------------------------------------------------

_TOKEN = re.compile(r"""
    \s*(?:
        (?P<op>&&|\|\||==|!=|>=|<=|>|<|\(|\)|!)
      | (?P<number>-?\d+(?:\.\d+)?)
      | (?P<string>"[^"]*"|'[^']*')
      | (?P<word>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)*)
    )""", re.VERBOSE)

_OPERATORS = ("==", "!=", ">=", "<=", ">", "<")


def _tokenize(condition: str) -> List[str]:
    tokens: List[str] = []
    position = 0
    while position < len(condition):
        match = _TOKEN.match(condition, position)
        if not match or match.end() == position:
            remainder = condition[position:].strip()
            if not remainder:
                break
            raise ValueError(
                "Unparseable condition near {0!r}".format(remainder[:20]))
        tokens.append(match.group(match.lastgroup))
        position = match.end()
    return tokens


class ConditionFieldError(ValueError):
    """``evaluate_condition`` met an identifier that is not a field of the
    metadata (bedrock-inspection-chain). A ``ValueError`` subclass, so
    every existing ``except ValueError`` keeps catching it unchanged;
    ``field`` is the offending identifier token, which lets the trigger
    runtime tell a field missing from THIS message (root segment is a key
    of the evaluation document) from a rule that can never resolve."""

    def __init__(self, field: str) -> None:
        super().__init__(
            "Unknown metadata field {0!r} in condition".format(field))
        self.field = field


class _Parser:
    """Tiny recursive-descent parser: or-expr / and-expr / comparison."""

    def __init__(self, tokens: List[str], metadata: Dict[str, Any]):
        self.tokens = tokens
        self.position = 0
        self.metadata = metadata

    def peek(self) -> Optional[str]:
        if self.position < len(self.tokens):
            return self.tokens[self.position]
        return None

    def take(self) -> str:
        token = self.peek()
        if token is None:
            raise ValueError("Unexpected end of condition")
        self.position += 1
        return token

    def parse(self) -> bool:
        value = self.or_expr()
        if self.peek() is not None:
            raise ValueError("Unexpected token {0!r}".format(self.peek()))
        return value

    def or_expr(self) -> bool:
        value = self.and_expr()
        while self.peek() == "||":
            self.take()
            right = self.and_expr()
            value = value or right
        return value

    def and_expr(self) -> bool:
        value = self.comparison()
        while self.peek() == "&&":
            self.take()
            right = self.comparison()
            value = value and right
        return value

    def comparison(self) -> bool:
        if self.peek() == "!":
            # Unary negation, e.g. "!(is_anomalous == true)" or "!flag".
            self.take()
            return not self.comparison()
        if self.peek() == "(":
            self.take()
            value = self.or_expr()
            if self.take() != ")":
                raise ValueError("Missing closing parenthesis")
            return value
        left = self.operand()
        operator = self.peek()
        if operator not in _OPERATORS:
            # Bare truthy operand, e.g. "is_anomalous".
            return bool(left)
        self.take()
        right = self.operand()
        return _compare(left, operator, right)

    def operand(self) -> Any:
        token = self.take()
        if token in ("(", ")", "&&", "||", "!") or token in _OPERATORS:
            raise ValueError("Expected a value, got {0!r}".format(token))
        if token[0] in "\"'":
            return token[1:-1]
        lowered = token.lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
        try:
            return float(token) if "." in token else int(token)
        except ValueError:
            pass
        # Identifier: resolve from the inference metadata. A dotted
        # identifier ("bedrock.bedrock_1.is_anomalous") resolves segment
        # by segment against nested dicts/lists, so conditionals and
        # inference filters can reference per-node verdict keys
        # (detection-guided-bedrock-inspection Requirement 4.4). Flat
        # identifiers keep today's exact lookup byte-identical.
        if token not in self.metadata:
            if "." in token:
                found, value = resolve_field_path(self.metadata, token)
                if found:
                    return _coerce(value)
            raise ConditionFieldError(token)
        return self.metadata[token]


def _coerce(value: Any) -> Any:
    """Normalize tag values ('true'/'false' strings, numeric strings)."""
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
        try:
            return float(value) if "." in value else int(value)
        except ValueError:
            return value
    return value


def _compare(left: Any, operator: str, right: Any) -> bool:
    left, right = _coerce(left), _coerce(right)
    if isinstance(left, bool) or isinstance(right, bool):
        left, right = bool(left), bool(right)
    if operator == "==":
        return left == right
    if operator == "!=":
        return left != right
    if operator == ">=":
        return left >= right
    if operator == "<=":
        return left <= right
    if operator == ">":
        return left > right
    return left < right


def evaluate_condition(condition: str, metadata: Dict[str, Any]) -> bool:
    """Evaluate a rule expression over inference metadata. Raises
    ``ValueError`` for malformed conditions or unknown fields."""
    tokens = _tokenize(condition)
    if not tokens:
        raise ValueError("Empty condition")
    return _Parser(
        tokens, {key: _coerce(value) for key, value in metadata.items()}
    ).parse()


# ---------------------------------------------------------------------------
# Template rendering ("{inference_json}", "{is_anomalous}", ...)
# ---------------------------------------------------------------------------

_SINGLE_PLACEHOLDER = re.compile(r"^\{(\w+)\}$")

#: A dotted placeholder ("{bedrock.bedrock_1.is_anomalous}") inside a
#: payload/value template: resolved segment by segment against the
#: nested run metadata (detection-guided-bedrock-inspection Requirement
#: 4.3). Requires at least one dot, so flat placeholders keep today's
#: rendering byte-identical.
_DOTTED_PLACEHOLDER = re.compile(
    r"\{([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+)\}")


class _LenientDict(dict):
    """Leaves unknown ``{placeholder}`` tokens intact instead of raising,
    so a template typo degrades to a literal rather than a failure."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _is_format_string(text: str) -> bool:
    """True when ``str.format`` can read ``text``: each of its braces is
    doubled or belongs to a complete ``{field}``."""
    try:
        for _ in string.Formatter().parse(text):
            pass
    except ValueError:
        return False
    return True


def _not_a_field_of_its_own(name: str) -> ValueError:
    """The error of a text template that holds the placeholder ``name``
    between doubled braces or inside another placeholder. The message
    names the placeholder and holds no value, so it is the same for
    every run."""
    return ValueError(
        "template placeholder {{{0}}} stands between doubled braces or "
        "inside another placeholder; write it in single braces, outside "
        "any other placeholder".format(name))


def _substituted_text(placeholder: "re.Match", value: Any) -> str:
    """The text that replaces a dotted placeholder of a mixed template.

    ``render_template`` formats the template with ``str.format`` after
    the dotted placeholders are replaced, for the flat placeholders and
    the template's own ``{{`` / ``}}``. That pass must not read the text
    of a value. So a value is put in only where ``str.format`` reads the
    placeholder as a field of its own, which is where the template text
    before it and the template text after it are format strings. The
    braces of the value are doubled there, and the pass renders them as
    written. Left single they were read as template text: a JSON object
    in the value (an anomaly-mode answer of a VLM/LLM node carries its
    verdict as one) raised ``Invalid format specifier``, and
    ``{confidence}`` in a value was replaced.

    Anywhere else the format pass would read the value as part of the
    template, whatever is done to its braces, so no value is put in:

    - ``{{llm.n1.generated_text}}`` and ``{count:{fmt.width}}`` are
      format strings in which the placeholder is no field of its own:
      it stands between doubled braces, or inside another placeholder.
      Such a template is refused (``_not_a_field_of_its_own``).
    - In a template that is not a format string, such as one with a
      stray brace, the placeholder stays as its own text, and the
      format pass fails for the text of the template.

    Both outcomes are the same for every value.
    """
    template = placeholder.string
    if _is_format_string(template[:placeholder.start()]) and \
            _is_format_string(template[placeholder.end():]):
        return str(value).replace("{", "{{").replace("}", "}}")
    if _is_format_string(template):
        raise _not_a_field_of_its_own(placeholder.group(1))
    return "{{" + placeholder.group(1) + "}}"


#: The first key of a ``str.format`` field name: ``fmt`` of ``fmt[width]``.
_FIELD_FIRST_KEY = re.compile(r"[^.\[]*")


def _nested_run_value(template: str, values: Dict[str, Any]) -> Optional[str]:
    """The name of the first placeholder that stands in the format
    specification of another one and names a run value, such as
    ``width`` in ``{count:{width}}``; ``None`` when there is none.

    ``str.format`` formats such a placeholder first and uses the result
    as the format specification of the outer one, so the value would be
    read as part of the template. A dotted placeholder in that position
    never gets here (``_substituted_text``); this finds the others,
    which the format pass resolves itself. A template that is not a
    format string is read up to its first error, which the format pass
    then raises.
    """
    try:
        for _, field, spec, _ in string.Formatter().parse(template):
            if field is None or not spec or "{" not in spec:
                continue
            for _, inner, _, _ in string.Formatter().parse(spec):
                if inner and _FIELD_FIRST_KEY.match(inner).group(0) in values:
                    return inner
    except ValueError:
        pass
    return None


def render_template(template: Any, metadata: Dict[str, Any]) -> Any:
    """Render a payload/value template over the inference metadata.

    Available placeholders are the parsed tag values (``is_anomalous``,
    ``confidence``) plus ``inference_json`` — the full metadata as JSON.
    A template that is exactly one known placeholder keeps the value's
    native type (so ``"{is_anomalous}"`` renders a boolean, not a
    string); mixed templates are formatted as strings, and the braces
    of a value put into one render as written (``_substituted_text``).

    The text of a value is never read as part of a mixed template. A
    dotted placeholder between doubled braces, and a placeholder inside
    another one, stand where the value would be read that way: such a
    template raises ``ValueError``, with the same message for every
    value (``_not_a_field_of_its_own``).
    """
    if not isinstance(template, str):
        return template
    values = dict(metadata)
    values.setdefault(
        "inference_json", json.dumps(metadata, sort_keys=True, default=str)
    )
    match = _SINGLE_PLACEHOLDER.match(template)
    if match and match.group(1) in values:
        return values[match.group(1)]
    # Dotted per-node keys (detection-guided-bedrock-inspection
    # Requirement 4.3): "{bedrock.bedrock_1.is_anomalous}" resolves
    # segment by segment against the nested metadata (an exact
    # dotted-named key wins over traversal). A template that is exactly
    # one dotted placeholder keeps the value's native type, mirroring
    # the flat single-placeholder rule; inside mixed templates dotted
    # placeholders substitute as strings; an unresolved dotted
    # placeholder degrades to a literal exactly like an unknown flat
    # one. Templates without dotted placeholders render byte-identical
    # to today.
    match = _DOTTED_PLACEHOLDER.fullmatch(template)
    if match:
        if match.group(1) in values:
            return values[match.group(1)]
        found, value = resolve_field_path(values, match.group(1))
        if found:
            return value

    def _resolve_dotted(placeholder: "re.Match") -> str:
        name = placeholder.group(1)
        if name in values:
            return _substituted_text(placeholder, values[name])
        found, resolved = resolve_field_path(values, name)
        if found:
            return _substituted_text(placeholder, resolved)
        return "{{" + name + "}}"

    template = _DOTTED_PLACEHOLDER.sub(_resolve_dotted, template)
    # The format pass would use the value of a placeholder inside
    # another one as a format specification: refuse the template.
    nested = _nested_run_value(template, values)
    if nested is not None:
        raise _not_a_field_of_its_own(nested)
    return template.format_map(_LenientDict(values))


#: A flat or dotted placeholder inside a JSON-mode template string
#: (bedrock-inspection-chain): ``{name}`` or ``{a.b.c}``.
_JSON_PLACEHOLDER = re.compile(
    r"\{([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)*)\}")

#: The three functions of ``payload_format: json`` (design 5.1): each maps
#: the render values to ``(found, value)``. ``latency_ms`` is unresolved
#: without a numeric ``trigger.timestamp`` (the trigger receipt time).
JSON_TEMPLATE_FUNCTIONS: Dict[str, Callable[[Dict[str, Any]], Tuple[bool, Any]]] = {
    "ulid": lambda values: (True, template_functions.ulid()),
    "now_iso": lambda values: (True, template_functions.now_iso()),
    "latency_ms": lambda values: _latency_ms_function(values),
}


def _latency_ms_function(values: Dict[str, Any]) -> Tuple[bool, Any]:
    found, timestamp = resolve_field_path(values, "trigger.timestamp")
    latency = template_functions.latency_ms(timestamp) if found else None
    return (latency is not None), latency


def _resolve_json_placeholder(
    name: str, values: Dict[str, Any]
) -> Tuple[bool, Any]:
    """One JSON-mode placeholder name -> ``(found, value)``: an exact key of
    ``values`` wins, then the dotted traversal (``resolve_field_path``),
    then one of the :data:`JSON_TEMPLATE_FUNCTIONS`."""
    if name in values:
        return True, values[name]
    found, value = resolve_field_path(values, name)
    if found:
        return True, value
    function = JSON_TEMPLATE_FUNCTIONS.get(name)
    if function is not None:
        return function(values)
    return False, None


def _render_json_string(text: str, values: Dict[str, Any]) -> Tuple[bool, Any]:
    """Render one template string of a JSON-mode template: a string that is
    exactly one placeholder yields the resolved value with its native type;
    embedded placeholders substitute as text (``str(value)``); a string
    without placeholders is returned verbatim. ``(False, None)`` when ANY
    placeholder did not resolve (the caller omits the enclosing key or list
    element -- nothing is ever published with a literal ``{...}``)."""
    whole = _JSON_PLACEHOLDER.fullmatch(text)
    if whole:
        return _resolve_json_placeholder(whole.group(1), values)
    unresolved = []

    def _substitute(match: "re.Match") -> str:
        found, value = _resolve_json_placeholder(match.group(1), values)
        if not found:
            unresolved.append(match.group(1))
            return ""
        return str(value)

    rendered = _JSON_PLACEHOLDER.sub(_substitute, text)
    if unresolved:
        return False, None
    return True, rendered


def render_json_template(obj: Any, values: Dict[str, Any]) -> Any:
    """Render a parsed JSON template structurally over ``values``
    (``mqtt_publish`` ``payload_format: json``, bedrock-inspection-chain).

    - a string that is exactly one placeholder (``{name}``, ``{a.b.c}`` or
      one of the functions ``{ulid}`` / ``{now_iso}`` / ``{latency_ms}``)
      becomes the resolved value with its native type (object, list,
      number, bool, string, null);
    - a string with embedded placeholders renders as text (every value
      substituted as ``str(value)``); other scalars pass through;
    - objects and lists recurse;
    - omission rule: when ANY placeholder of a string does not resolve, the
      enclosing object key (or list element) is OMITTED. A top-level string
      that does not resolve renders as ``None``.

    Substituted values are never re-scanned for placeholders.
    """
    if isinstance(obj, dict):
        rendered: Dict[Any, Any] = {}
        for key, value in obj.items():
            found, item = _render_json_item(value, values)
            if found:
                rendered[key] = item
        return rendered
    if isinstance(obj, list):
        items = []
        for value in obj:
            found, item = _render_json_item(value, values)
            if found:
                items.append(item)
        return items
    found, item = _render_json_item(obj, values)
    return item if found else None


def _render_json_item(value: Any, values: Dict[str, Any]) -> Tuple[bool, Any]:
    if isinstance(value, str):
        return _render_json_string(value, values)
    if isinstance(value, (dict, list)):
        return True, render_json_template(value, values)
    return True, value


#: Bound on the payload/value preview recorded into a node's sent-message
#: detail (output-node-sent-message feature). The record is a preview, not an
#: archive (Requirement 2.3).
DETAIL_PREVIEW_LIMIT = 512


def _preview(text: str, limit: int = DETAIL_PREVIEW_LIMIT) -> str:
    """Truncate ``text`` to ``limit`` chars, appending an ellipsis marker when
    it is longer. Returns the text unchanged when it fits."""
    if text is None:
        return ""
    if len(text) <= limit:
        return text
    return text[:limit] + "\u2026"


# ---------------------------------------------------------------------------
# Metadata passthrough resolution (metadata bindings)
#
# workflow-manager-gaps Requirements 7.2-7.6, 7.9. Pure functions: the
# compiled document's ``metadata`` executor bindings carry the mappings
# (trigger-payload field path -> output metadata key), the static JSON
# object, and the ``attachTo`` output-node fan-out; the run's
# Trigger_Context (as loaded by ``pipeline_executor.load_trigger_context``,
# with a pre-parsed ``payload_json``) supplies the resolution source.
# Resolution NEVER raises — a metadata problem degrades (static-only /
# omitted keys) and is logged, and the run always continues.
#
# ``resolve_field_path`` (the dotted-path resolver) is the shared
# workflow_core function, imported above under its historical name.
# ---------------------------------------------------------------------------


def resolve_metadata_binding(
    binding: dict, trigger: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """Build one metadata binding's attached map (Requirements 7.2-7.6,
    7.9). Never raises — the run always continues.

    Static JSON entries are attached first (Requirement 7.5). Mappings
    are resolved against ``trigger["payload_json"]`` only when it is a
    dict: a non-JSON trigger payload (``payload_json`` is ``None``), a
    non-object JSON payload, or an absent Trigger_Context (manual run)
    degrades to static-only with one log line (Requirements 7.4, 7.9).
    A resolved mapping (including a resolved ``null``) overrides a
    colliding static entry with a logged collision (Requirement 7.6);
    an unresolved field path omits its key and is logged (Requirement
    7.3).
    """
    attached: Dict[str, Any] = {}
    node_id = None
    try:
        if not isinstance(binding, dict):
            return attached
        node_id = binding.get("nodeId")
        static = binding.get("staticJson")
        static_keys = set()
        if isinstance(static, dict):
            attached.update(static)
            static_keys = set(static)
        mappings = binding.get("metadataMappings")
        if not isinstance(mappings, list) or not mappings:
            return attached
        payload = (
            trigger.get("payload_json") if isinstance(trigger, dict) else None
        )
        if not isinstance(payload, dict):
            # One log line for the whole binding: no JSON-object payload
            # to resolve against (non-JSON payload, non-object JSON, or a
            # run without a Trigger_Context) — static-only attachment.
            logger.info(
                "Metadata node %s: no JSON-object trigger payload to "
                "resolve %d mapping(s) against (non-JSON payload or run "
                "without a trigger context); attaching static JSON "
                "metadata only", node_id, len(mappings),
            )
            return attached
        for mapping in mappings:
            if not isinstance(mapping, dict):
                continue
            field_path = mapping.get("fieldPath")
            key = mapping.get("key")
            if not isinstance(key, str) or not key:
                continue
            found, value = resolve_field_path(payload, field_path)
            if not found:
                logger.info(
                    "Metadata node %s: field path %r did not resolve in "
                    "the trigger payload; omitting metadata key %r",
                    node_id, field_path, key,
                )
                continue
            if key in static_keys:
                logger.info(
                    "Metadata node %s: metadata key %r collision — the "
                    "resolved mapping value overrides the static JSON "
                    "entry", node_id, key,
                )
            attached[key] = value
        return attached
    except Exception:  # noqa: BLE001 - resolution never fails the run
        logger.exception(
            "Metadata node %s: metadata resolution failed; attaching "
            "what was resolved so far", node_id,
        )
        return attached


def attached_metadata_by_output(
    bindings: Optional[List[dict]], trigger: Optional[Dict[str, Any]]
) -> Dict[Any, Dict[str, Any]]:
    """Fan every ``metadata`` binding's attached map out to its
    ``attachTo`` output nodes (Requirements 7.7 scoping input).

    Each metadata binding is evaluated exactly once (via
    :func:`resolve_metadata_binding`) and its map is attached to every
    output node id in its ``attachTo`` list. When several Metadata_Nodes
    attach to the same output, the maps merge in ``executorBindings``
    emission order — a later binding wins a colliding key, logged.
    Never raises.
    """
    attached_by_output: Dict[Any, Dict[str, Any]] = {}
    for binding in bindings or []:
        if not isinstance(binding, dict):
            continue
        if binding.get("binding") != BINDING_METADATA:
            continue
        attached = resolve_metadata_binding(binding, trigger)
        attach_to = binding.get("attachTo")
        if not isinstance(attach_to, list):
            continue
        node_id = binding.get("nodeId")
        for output_node_id in attach_to:
            existing = attached_by_output.get(output_node_id)
            if existing is None:
                attached_by_output[output_node_id] = dict(attached)
                continue
            for key, value in attached.items():
                if key in existing:
                    logger.info(
                        "Metadata node %s: metadata key %r for output "
                        "node %s already attached by an earlier metadata "
                        "binding; the later binding wins",
                        node_id, key, output_node_id,
                    )
                existing[key] = value
    return attached_by_output


# ---------------------------------------------------------------------------
# Default clients (imported lazily; injectable for tests)
# ---------------------------------------------------------------------------

#: Catalog signal types for digital_output bindings.
SIGNAL_TYPE_HIGH = "high"
SIGNAL_TYPE_LOW = "low"
SIGNAL_TYPE_PULSE = "pulse"


def _default_dio_actuator(pin: Any, signal_type: str, pulse_width_ms: Any) -> None:
    """Actuate a GPIO pin through the existing ``utils.dio_utils``
    helpers (Requirement 9.4).

    ``high``/``low`` latch the pin; ``pulse`` sets it high, waits the
    pulse width, and resets it (a non-positive width latches, matching
    the existing emoutputevent dio script behavior).
    """
    from utils import dio_utils
    from utils.constants import GPIO_FALLING, GPIO_RISING

    pin = int(pin)
    if signal_type == SIGNAL_TYPE_HIGH:
        dio_utils.set_output_pin(pin, GPIO_RISING)
    elif signal_type == SIGNAL_TYPE_LOW:
        dio_utils.set_output_pin(pin, GPIO_FALLING)
    elif signal_type == SIGNAL_TYPE_PULSE:
        dio_utils.set_output_pin(pin, GPIO_RISING)
        width_ms = int(pulse_width_ms)
        if width_ms > 0:
            time.sleep(width_ms / 1000.0)
            dio_utils.reset_output_pin(pin, GPIO_RISING)
    else:
        raise ValueError(
            "Unknown digital output signal type {0!r}".format(signal_type))


#: The plain-MQTT catalog default for broker_port; when ``aws_iot`` is
#: enabled and the port was left at this default, the standard mutual-TLS
#: port (8883) is used instead.
DEFAULT_MQTT_PORT = 1883
AWS_IOT_TLS_PORT = 8883

#: AWS IoT Core does not support MQTT QoS 2; the executor clamps the
#: configured qos to this maximum when ``aws_iot`` is enabled.
AWS_IOT_MAX_QOS = 1

#: Parameters required for AWS IoT Core publishing (mutual TLS): the
#: thing name (MQTT client id) and the device-local certificate file
#: paths. All must be set; the binding fails with a per-node error
#: rather than publishing insecurely.
AWS_IOT_REQUIRED_PARAMETERS = (
    "iot_thing_name",
    "iot_ca_cert_path",
    "iot_client_cert_path",
    "iot_private_key_path",
)


def aws_iot_endpoint(parameters: Dict[str, Any], fallback_host: str) -> str:
    """The host an ``aws_iot`` node connects to (mqtt-iot-endpoint).

    An explicit, non-blank ``iot_endpoint`` (an AWS IoT Core data endpoint
    in any account/region, e.g. ``xxxx-ats.iot.eu-west-1.amazonaws.com``)
    wins; otherwise ``fallback_host`` (the node's ``broker_host``, which
    every pre-feature aws_iot workflow used as the endpoint) is returned
    unchanged. Whitespace around the endpoint is trimmed; nothing else is
    normalised — the value goes to paho as the hostname. Shared by the
    publish path here and the subscribe transport in
    ``trigger_runtime.AwsIotTlsSubscriber``.
    """
    endpoint = parameters.get("iot_endpoint")
    if isinstance(endpoint, str) and endpoint.strip():
        return endpoint.strip()
    return fallback_host


def _default_mqtt_publisher(
    host: str,
    port: int,
    topic: str,
    payload: str,
    qos: int,
    client_id: Optional[str] = None,
    tls: Optional[Dict[str, str]] = None,
    *,
    retain: bool = False,
) -> None:
    """Publish one message through the LocalServer-bundled paho-mqtt
    client (Requirement 9.5).

    ``tls`` (AWS IoT Core publishing) is a dict of ``tls_set`` keyword
    arguments — ``ca_certs``/``certfile``/``keyfile`` device file paths —
    that paho applies to the client via ``Client.tls_set`` for the
    mutual-TLS connection; ``client_id`` (the IoT thing name) becomes the
    MQTT client id.

    ``retain`` (keyword-only, mqtt-retained-publish) sets the MQTT retain
    bit so the broker keeps the message as the topic's last known value.
    It is forwarded to paho only when true, so a non-retained publish is
    the exact pre-feature ``publish.single`` call."""
    import paho.mqtt.publish as mqtt_publish

    retain_kwargs = {"retain": True} if retain else {}
    mqtt_publish.single(
        topic,
        payload=payload,
        qos=int(qos),
        hostname=host,
        port=int(port),
        client_id=client_id or "",
        tls=dict(tls) if tls else None,
        **retain_kwargs
    )


#: Greengrass IPC PublishToIoTCore supports only QoS 0 and 1; a
#: configured qos is clamped to this maximum (mirrors the AWS IoT Core
#: mutual-TLS path, which also caps at QoS 1).
GREENGRASS_MAX_QOS = 1


def _default_greengrass_publisher(
    topic: str, payload: str, qos: int, *, retain: bool = False
) -> None:
    """Publish one message through the device's Greengrass-managed MQTT
    via the Greengrass IPC ``PublishToIoTCore`` operation.

    Zero-configuration publishing: the on-device Greengrass nucleus owns
    the connection to AWS IoT Core, so only the topic/payload/qos are
    supplied (no broker host/port and no certificate file paths). The
    ``awsiot.greengrasscoreipc`` client is imported lazily so this module
    stays importable everywhere (matching the paho/opcua pattern);
    ``qos`` is mapped to the IPC ``QOS`` enum (clamped to 0/1).

    ``retain`` (keyword-only, mqtt-retained-publish) asks AWS IoT Core to
    keep the message as the topic's retained value. It is assigned on the
    IPC request only when true, so a non-retained publish sends the exact
    pre-feature request. Retained publishing needs an awsiotsdk whose
    ``PublishToIoTCoreRequest`` carries ``retain`` (>= 1.13) and a nucleus
    that forwards it (>= 2.10); an SDK without the field raises a
    ``RuntimeError`` before anything is sent instead of silently
    publishing non-retained.

    A nucleus denial (``UnauthorizedError``) is re-raised as a
    ``RuntimeError`` naming the denied topic and the LocalServer
    component's ``aws.greengrass.ipc.mqttproxy`` accessControl
    configuration (with the recipe location) so the run error is
    actionable instead of a bare ``UnauthorizedError``. For a retained
    publish the message additionally names ``iot:RetainPublish``, which
    AWS IoT Core evaluates separately from ``iot:Publish`` in the core
    device's IoT policy.

    The publish goes through the process-wide shared IPC client
    (``utils.ipc_client``), never a connection of its own. Found on
    hardware (rtsp-rtmp-stream-cameras task 25.3): the publisher used to
    call ``awsiot.greengrasscoreipc.connect()`` for every message and never
    close the client, and each connection kept its ``AwsEventLoop`` thread
    and buffers for the life of the process. A continuous workflow whose
    event gate publishes every few seconds left 2,700 such threads and
    about 175 KB per message behind in 12 hours on a JP5 device.

    The publish runs through ``utils.ipc_client.call_with_ipc_retry``, on
    the client it is handed (rtsp-rtmp-stream-cameras finding 24,
    Requirement 5.14): only a closed connection (``ConnectionClosedError``)
    is retried, once, after the shared reconnect, at most ``RETRY_WAIT_S``
    (10 s) from the loss. A denial is final and keeps its diagnosis. A
    timeout or any other error is final too, with no reconnect and no
    retry: it says nothing about the connection, and a reconnect moves
    every IPC user. A publish in flight when the connection drops fails
    with ``StreamClosedError`` and is not retried.

    The whole IPC body lives in :func:`publish_via_ipc` (shared with the
    telemetry agents' ``IpcPublisher``, workflow-telemetry-dashboards
    design §5.2); this function is the ``str``-payload delegate the
    ``mqtt_publish`` node is wired to."""
    publish_via_ipc(topic, payload.encode("utf-8"), qos, retain=retain)


def publish_via_ipc(
    topic: str, payload: bytes, qos: int, *, retain: bool = False
) -> None:
    """Publish one ``bytes`` payload through the Greengrass IPC
    ``PublishToIoTCore`` operation on the shared IPC client.

    The one IPC publish path of the LocalServer: the ``mqtt_publish``
    node's :func:`_default_greengrass_publisher` delegates here with its
    payload encoded, and the telemetry agents' ``IpcPublisher`` threads
    call it directly with their serialized messages (always with the
    default ``retain=False``). The QoS mapping, the ``retain`` assignment
    behind its SDK-field check, the ``call_with_ipc_retry`` call and the
    ``UnauthorizedError`` diagnosis (with its ``iot:RetainPublish``
    sentence for a retained publish) are exactly the ones
    :func:`_default_greengrass_publisher` documents; a nucleus denial is
    re-raised as a ``RuntimeError`` whose ``__cause__`` is the
    ``UnauthorizedError``, the shape the publisher threads recognise."""
    import awsiot.greengrasscoreipc.model as model

    from utils import ipc_client as shared_ipc

    qos_value = model.QOS.AT_LEAST_ONCE if int(qos) >= GREENGRASS_MAX_QOS \
        else model.QOS.AT_MOST_ONCE
    request = model.PublishToIoTCoreRequest()
    request.topic_name = topic
    request.payload = payload
    request.qos = qos_value
    if retain:
        if not hasattr(request, "retain"):
            raise RuntimeError(
                "Retained publishing to topic '{0}' requires awsiotsdk "
                ">= 1.13 (PublishToIoTCoreRequest.retain) and Greengrass "
                "nucleus >= 2.10; the installed SDK has no retain "
                "field".format(topic))
        request.retain = True

    def publish(client) -> None:
        operation = client.new_publish_to_iot_core()
        operation.activate(request)
        operation.get_response().result(timeout=10.0)

    try:
        shared_ipc.call_with_ipc_retry(publish)
    except model.UnauthorizedError as error:
        message = (
            "Greengrass IPC denied PublishToIoTCore for topic "
            "'{0}': the LocalServer component's "
            "aws.greengrass.ipc.mqttproxy accessControl configuration "
            "does not authorize publishing to this topic. Add (or fix) a "
            "policy entry authorizing 'aws.greengrass#PublishToIoTCore' "
            "on a resource covering the topic in the component recipe "
            "(recipe-arm64-jp6.yaml / recipe-arm64-jp5.yaml / "
            "recipe-arm64.yaml / recipe-amd64.yaml, "
            "ComponentConfiguration accessControl) and redeploy.".format(
                topic)
        )
        if retain:
            message += (
                " A retained publish additionally requires "
                "'iot:RetainPublish' on the topic in the core device's "
                "IoT policy (the Greengrass core certificate's policy), "
                "not only 'iot:Publish'.")
        raise RuntimeError(message) from error


def _opcua_coerce(value: Any, variant_type: Any) -> Any:
    """Coerce a rendered binding value to the target node's OPC UA type.

    A ``value_template`` such as ``"{is_anomalous}"`` renders the value's
    native Python type (e.g. the int ``1``), but the server node may be a
    Boolean/float/string tag. Writing a mismatched Python type makes the
    server reject the write with ``BadTypeMismatch`` (e.g. Int64 -> Boolean
    tag). Map the value to the node's declared variant type so an int/str
    writes cleanly to a Boolean/numeric/string tag. ``_coerce`` first
    normalizes numeric/boolean strings ("true"/"1" -> True/1). Unknown
    variant types pass the value through unchanged.
    """
    from asyncua import ua

    normalized = _coerce(value)
    vt = ua.VariantType
    boolean_types = {vt.Boolean}
    integer_types = {
        vt.SByte, vt.Byte, vt.Int16, vt.UInt16, vt.Int32, vt.UInt32,
        vt.Int64, vt.UInt64,
    }
    float_types = {vt.Float, vt.Double}
    try:
        if variant_type in boolean_types:
            return bool(normalized)
        if variant_type in integer_types:
            return int(normalized)
        if variant_type in float_types:
            return float(normalized)
        if variant_type == vt.String:
            return value if isinstance(value, str) else str(value)
    except (TypeError, ValueError):
        # Fall through to the raw value; the server will surface any real
        # incompatibility rather than us masking it with a bad cast.
        return value
    return value


#: opcua_write authentication/security parameters (all optional). Presence of
#: any switches the client off anonymous access.
OPCUA_SECURITY_PARAMS = (
    "username",
    "password",
    "security_policy",     # e.g. "Basic256Sha256"
    "security_mode",       # "Sign" | "SignAndEncrypt" (default when a policy set)
    "client_cert_path",    # application instance certificate (PEM/DER)
    "client_key_path",     # its private key
    "server_cert_path",    # optional pinned server certificate
)


def _opcua_security_from_params(parameters: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Extract OPC UA auth/security settings from a binding's parameters.

    Returns a dict of the configured settings, or None when none are set (the
    anonymous, no-security default). Supports user-token auth
    (``username``/``password``) and/or certificate-based security
    (``security_policy`` + ``client_cert_path`` + ``client_key_path``, with an
    optional ``security_mode`` and pinned ``server_cert_path``).
    """
    security = {
        key: parameters[key]
        for key in OPCUA_SECURITY_PARAMS
        if parameters.get(key) not in (None, "")
    }
    return security or None


#: The OPC UA client package. asyncua (FreeOpcUa's maintained successor to
#: python-opcua, whose final release carries an unfixed advisory) keeps
#: python-opcua's synchronous Client/Node API under ``asyncua.sync``.
OPCUA_PACKAGE = "asyncua"

#: asyncua's client logs "Requested session timeout to be ...ms, got ...ms
#: instead" at WARNING on EVERY connect to a server that revises the
#: requested session timeout (most do). ``opcua_write`` opens one session
#: per write, so on such servers every inspection would print a console
#: warning python-opcua never printed. The record is demoted to DEBUG
#: (DEBUG handlers still get it) rather than dropped.
ASYNCUA_CLIENT_LOGGER = "asyncua.client.client"
_ASYNCUA_SESSION_TIMEOUT_PREFIX = "Requested session timeout to be"


class _DemoteSessionTimeoutRevision(logging.Filter):
    """Logger filter demoting asyncua's per-connect session-timeout
    revision warning to DEBUG; every other record passes untouched."""

    def filter(self, record: logging.LogRecord) -> bool:
        if (record.levelno == logging.WARNING
                and isinstance(record.msg, str)
                and record.msg.startswith(_ASYNCUA_SESSION_TIMEOUT_PREFIX)):
            record.levelno = logging.DEBUG
            record.levelname = logging.getLevelName(logging.DEBUG)
        return True


_SESSION_TIMEOUT_REVISION_FILTER = _DemoteSessionTimeoutRevision()


def _install_asyncua_log_filter() -> None:
    """Attach the session-timeout demotion filter to asyncua's client
    logger once (idempotent)."""
    client_logger = logging.getLogger(ASYNCUA_CLIENT_LOGGER)
    if _SESSION_TIMEOUT_REVISION_FILTER not in client_logger.filters:
        client_logger.addFilter(_SESSION_TIMEOUT_REVISION_FILTER)


def _new_opcua_client(client_class: Any, endpoint: str) -> Any:
    """Construct an ``asyncua.sync`` client for ``endpoint``.

    ``asyncua.sync.Client`` starts its event-loop thread (a NON-daemon
    thread) in the constructor and only then parses the endpoint URL, so a
    malformed endpoint (e.g. an unclosed IPv6 bracket) would raise from the
    constructor and strand that thread for the life of the process. The
    endpoint is parsed the same way (``urllib.parse.urlparse``) first, so a
    bad endpoint fails before any thread exists."""
    try:
        urlparse(endpoint)
    except ValueError as error:
        raise ValueError(
            f"Invalid OPC UA endpoint '{endpoint}': {error}") from error
    _install_asyncua_log_filter()
    return client_class(endpoint)


def _disconnect_opcua_client(client: Any, connected: bool) -> None:
    """Disconnect an ``asyncua.sync`` client, always.

    The synchronous client runs its own event-loop thread (a NON-daemon
    thread) from construction on; ``disconnect()`` is what stops it, so it
    must run even when ``connect()`` failed — otherwise every failed
    attempt leaks a thread that also blocks interpreter shutdown. When the
    session never connected, a disconnect failure is swallowed so it cannot
    mask the connect error; after a successful connect it propagates as
    before."""
    try:
        client.disconnect()
    except Exception:
        if connected:
            raise
        logger.debug("Quiet disconnect of unconnected OPC UA client failed",
                     exc_info=True)


def _default_opcua_writer(
    endpoint: str, node_id: str, value: Any, security: Optional[Dict[str, Any]] = None
) -> None:
    """Write a value to an OPC UA server node through the ``asyncua``
    synchronous client the LocalServer packages (Requirement 9.6).

    The rendered value is coerced to the node's declared data type so a
    templated int/string (e.g. ``is_anomalous`` -> 1) writes cleanly to a
    Boolean/numeric/string tag instead of failing with ``BadTypeMismatch``.

    ``security`` (optional) authenticates the session: ``username``/``password``
    for user-token auth and/or ``security_policy`` + ``client_cert_path`` +
    ``client_key_path`` (with optional ``security_mode`` defaulting to
    ``SignAndEncrypt`` and an optional pinned ``server_cert_path``) for
    certificate-based signing/encryption. Absent => anonymous, no security.
    """
    try:
        from asyncua.sync import Client
    except ImportError as e:
        raise RuntimeError(
            f"The '{OPCUA_PACKAGE}' Python package is not available; it is "
            "delivered as a LocalServer dependency"
        ) from e
    # ``ua`` is only needed for the typed write; tolerate its absence and
    # fall back to a native write so the node data type can't wedge us.
    try:
        from asyncua import ua
    except ImportError:
        ua = None

    client = _new_opcua_client(Client, endpoint)
    connected = False
    try:
        if security:
            username = security.get("username")
            if username:
                client.set_user(str(username))
                password = security.get("password")
                if password is not None:
                    client.set_password(str(password))
            policy = security.get("security_policy")
            cert = security.get("client_cert_path")
            key = security.get("client_key_path")
            if policy and cert and key:
                # set_security_string format:
                # "<Policy>,<Mode>,<client_cert>,<client_key>[,<server_cert>]"
                mode = security.get("security_mode") or "SignAndEncrypt"
                parts = [str(policy), str(mode), str(cert), str(key)]
                server_cert = security.get("server_cert_path")
                if server_cert:
                    parts.append(str(server_cert))
                client.set_security_string(",".join(parts))
        client.connect()
        connected = True
        node = client.get_node(node_id)
        variant_type = None
        if ua is not None:
            try:
                variant_type = node.get_data_type_as_variant_type()
            except Exception:
                # Could not resolve the node's type; fall back below.
                variant_type = None
        if variant_type is not None:
            coerced = _opcua_coerce(value, variant_type)
            node.set_value(ua.DataValue(ua.Variant(coerced, variant_type)))
        else:
            # Prior behavior: native write (the server surfaces any real
            # incompatibility).
            node.set_value(value)
    finally:
        _disconnect_opcua_client(client, connected)


#: Catalog register types for modbus_write bindings.
REGISTER_TYPE_COIL = "coil"
REGISTER_TYPE_HOLDING_REGISTER = "holding_register"

#: The catalog default Modbus TCP port.
DEFAULT_MODBUS_PORT = 502

#: Permitted holding-register value range (16-bit, Requirement 4.4).
MODBUS_REGISTER_MIN = 0
MODBUS_REGISTER_MAX = 65535


def _default_modbus_writer(
    host: str,
    port: int,
    unit_id: int,
    register_type: str,
    address: int,
    value: Any,
    pulse_ms: int,
) -> None:
    """Write one coil or holding register on a Modbus TCP server through
    the stdlib ``modbus_tcp`` client (modbus-tcp-output feature,
    Requirements 4.1, 4.5, 4.8).

    Production default for the :class:`OutputBindingProcessor`
    ``modbus_writer`` seam (Requirement 4.6). ``modbus_tcp`` is imported
    lazily, matching the paho/opcua convention, so this module stays
    importable everywhere.

    - ``coil`` with ``pulse_ms == 0``: one Write Single Coil latching the
      boolean state (Requirement 4.1).
    - ``coil`` with ``pulse_ms > 0``: write the state, wait ``pulse_ms``,
      write the inverse — the same in-process ``time.sleep`` pattern
      ``_default_dio_actuator`` uses (Requirement 4.5). If the inverse
      write fails, the error says the coil may be left latched so the
      operator knows the physical state is indeterminate.
    - ``holding_register``: one Write Single Register with the validated
      integer (Requirement 4.1).

    Connection failures are wrapped with the ``host:port`` target so the
    run error is actionable (Requirement 4.8; ``modbus_tcp``'s own
    timeout errors already name the host and port).
    """
    from workflow_engine import modbus_tcp

    host = str(host)
    port = int(port)
    unit_id = int(unit_id)
    address = int(address)
    pulse_ms = int(pulse_ms or 0)

    def _write(function_code: int, wire_value: int, action: str) -> None:
        try:
            modbus_tcp.write_single(
                host, port, unit_id, function_code, address, wire_value
            )
        except modbus_tcp.ModbusError:
            # Already actionable (exception meaning / timeout with
            # host:port); the pulse inverse write adds its own context
            # below.
            raise
        except (ConnectionError, OSError) as exc:
            raise RuntimeError(
                "Modbus TCP {0} to {1}:{2} failed: {3}".format(
                    action, host, port, exc)
            ) from exc

    if register_type == REGISTER_TYPE_COIL:
        state = bool(value)
        wire_on = modbus_tcp.COIL_ON if state else modbus_tcp.COIL_OFF
        wire_off = modbus_tcp.COIL_OFF if state else modbus_tcp.COIL_ON
        _write(
            modbus_tcp.FUNCTION_WRITE_SINGLE_COIL, wire_on, "coil write"
        )
        if pulse_ms > 0:
            time.sleep(pulse_ms / 1000.0)
            try:
                _write(
                    modbus_tcp.FUNCTION_WRITE_SINGLE_COIL,
                    wire_off,
                    "coil pulse inverse write",
                )
            except (modbus_tcp.ModbusError, RuntimeError) as exc:
                raise RuntimeError(
                    "Modbus TCP coil pulse inverse write to {0}:{1} "
                    "failed (the coil at address {2} may be left "
                    "latched): {3}".format(host, port, address, exc)
                ) from exc
    elif register_type == REGISTER_TYPE_HOLDING_REGISTER:
        _write(
            modbus_tcp.FUNCTION_WRITE_SINGLE_REGISTER,
            int(value),
            "holding-register write",
        )
    else:
        raise ValueError(
            "Unknown Modbus register type {0!r}".format(register_type))


# ---------------------------------------------------------------------------
# S3 / presigned-URL upload (s3_upload bindings)
# ---------------------------------------------------------------------------

#: The placeholder the compiler leaves in capture paths for the executor
#: to resolve per run (mirrors ``WorkflowExecutor._WORK_DIR_TOKEN``).
S3_UPLOAD_WORK_DIR_TOKEN = "{work_dir}"
S3_UPLOAD_SCHEME_S3 = "s3://"
S3_UPLOAD_SCHEME_HTTPS = "https://"
S3_UPLOAD_DEFAULT_CONTENT_TYPE = "image/jpeg"


class UploadRejected(RuntimeError):
    """An upload attempt the destination rejected for good (an HTTP 4xx or
    an S3 client error below 500): retrying cannot succeed, so the default
    uploader raises it without consuming the remaining attempts."""


def _mask_destination(destination: Any) -> str:
    """The destination with every signed query value (``X-Amz-*``) masked,
    for details and log lines (Item 5 Layer A). Imported lazily: the
    trigger runtime imports this module inside its own functions."""
    from workflow_engine.trigger_runtime import redact_signed_query
    return str(redact_signed_query(str(destination)))


def _split_s3_destination(destination: str) -> Tuple[str, str]:
    """``s3://bucket/key`` -> ``(bucket, key)``; both parts required."""
    bucket, _, key = destination[len(S3_UPLOAD_SCHEME_S3):].partition("/")
    if not bucket or not key:
        raise ValueError(
            "s3_upload destination must be s3://<bucket>/<key>, got {0!r}".format(
                _mask_destination(destination)))
    return bucket, key


def _s3_client(region: Optional[str], timeout_s: int):
    """A boto3 S3 client with SDK retries off (the binding owns the retry
    budget) and both timeouts at ``timeout_s``; the device's credential
    chain (on Greengrass the token exchange role) authenticates. Imported
    lazily like the paho/opcua clients so this module stays importable
    everywhere."""
    import boto3
    from botocore.config import Config
    # max_attempts counts retries AFTER the initial request (botocore
    # normalizes it to total_max_attempts = max_attempts + 1), so 0 is
    # "exactly one request".
    return boto3.client(
        "s3",
        region_name=region or None,
        config=Config(
            connect_timeout=timeout_s,
            read_timeout=timeout_s,
            retries={"mode": "standard", "max_attempts": 0},
        ),
    )


def _s3_presign_client(region: Optional[str], timeout_s: int):
    """The client ``s3_upload`` reads its result endpoint/region from and
    signs presigned GET URLs with (bedrock-inspection-chain): built like
    :func:`_s3_client` (which stays the upload client, byte-identical) plus
    ``signature_version="s3v4"``. Signing is a local computation; the
    client makes no request."""
    import boto3
    from botocore.config import Config
    return boto3.client(
        "s3",
        region_name=region or None,
        config=Config(
            connect_timeout=timeout_s,
            read_timeout=timeout_s,
            retries={"mode": "standard", "max_attempts": 0},
            signature_version="s3v4",
        ),
    )


def _put_s3_object(client, bucket: str, key: str, body: bytes,
                   content_type: str,
                   expected_bucket_owner: Optional[str] = None) -> None:
    """One PutObject; a client error below HTTP 500 (AccessDenied,
    NoSuchBucket, ...) is final. ``expected_bucket_owner`` (the node's
    ``expected_bucket_owner`` parameter, bedrock-inspection-chain) is sent
    as ``ExpectedBucketOwner`` only when set, so the call for every other
    node is today's exactly."""
    from botocore.exceptions import ClientError
    owner_kwargs = (
        {"ExpectedBucketOwner": str(expected_bucket_owner)}
        if expected_bucket_owner else {}
    )
    try:
        client.put_object(
            Bucket=bucket, Key=key, Body=body, ContentType=content_type,
            **owner_kwargs)
    except ClientError as exc:
        status = int(
            (exc.response.get("ResponseMetadata") or {}).get("HTTPStatusCode") or 0)
        code = (exc.response.get("Error") or {}).get("Code") or "ClientError"
        message = "PutObject to s3://{0}/{1} failed: {2} (HTTP {3})".format(
            bucket, key, code, status)
        if 0 < status < 500:
            raise UploadRejected(message) from exc
        raise RuntimeError(message) from exc


def _put_presigned_url(url: str, body: bytes, content_type: str,
                       timeout_s: int) -> None:
    """One HTTP PUT of ``body`` to the presigned ``url`` with the standard
    library; 2xx succeeds, a 4xx is final, anything else may be retried.
    Error text carries the masked URL only (no ``X-Amz-*`` values)."""
    import urllib.error
    import urllib.request
    masked = _mask_destination(url)
    request = urllib.request.Request(
        url, data=body, method="PUT",
        headers={"Content-Type": content_type,
                 "Content-Length": str(len(body))},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        message = "HTTP PUT to {0} failed with status {1}".format(masked, exc.code)
        if 400 <= exc.code < 500:
            raise UploadRejected(message) from exc
        raise RuntimeError(message) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            "HTTP PUT to {0} failed: {1}".format(masked, exc.reason)) from exc
    if not 200 <= status < 300:
        raise RuntimeError(
            "HTTP PUT to {0} returned status {1}".format(masked, status))


def _default_s3_uploader(
    destination: str,
    body: bytes,
    content_type: str,
    timeout_s: int,
    retries: int,
    region: Optional[str] = None,
    expected_bucket_owner: Optional[str] = None,
) -> None:
    """Upload ``body`` to ``destination`` (production default for the
    :class:`OutputBindingProcessor` ``s3_uploader`` seam).

    ``s3://bucket/key`` is one PutObject with the device's credential chain;
    ``https://...`` is one HTTP PUT to the presigned URL, no credentials.
    A failed attempt is retried up to ``retries`` times (so ``retries + 1``
    attempts in all) unless the destination rejected it for good
    (:class:`UploadRejected`); the last error is raised. Log lines carry
    the masked destination only. ``expected_bucket_owner`` (passed as a
    keyword only when the node sets it) reaches PutObject as
    ``ExpectedBucketOwner``."""
    attempts = max(0, int(retries)) + 1
    masked = _mask_destination(destination)
    last_error: Optional[Exception] = None
    for attempt in range(1, attempts + 1):
        try:
            if destination.startswith(S3_UPLOAD_SCHEME_S3):
                bucket, key = _split_s3_destination(destination)
                _put_s3_object(
                    _s3_client(region, timeout_s), bucket, key, body,
                    content_type, expected_bucket_owner)
            else:
                _put_presigned_url(destination, body, content_type, timeout_s)
            return
        except UploadRejected:
            raise
        except Exception as exc:  # noqa: BLE001 - retried, then re-raised
            last_error = exc
            logger.warning(
                "s3_upload attempt %d/%d to %s failed: %s",
                attempt, attempts, masked, exc,
            )
    assert last_error is not None
    raise last_error


def s3_upload_source_path(
    parameters: Dict[str, Any], binding: dict, metadata: Dict[str, Any]
) -> Tuple[str, Optional[str]]:
    """``(source, path)`` for an ``s3_upload`` binding (bedrock-inspection-
    chain ``source`` parameter). ``frame`` -> ``(frame, None)``: the binding
    reads its captured file. ``input_image`` / ``annotated_image`` -> the
    direct upstream ``bedrock_inference`` node's ``input_image_path`` /
    ``annotated_image_path`` under ``bedrock.<upstream>`` of the metadata
    (``<upstream>`` = the binding's single ``upstreamNodeIds`` entry), or
    ``None`` when that node wrote no such image this run (its error path,
    nothing drawn): the caller SKIPS the upload, it is not a failure."""
    source = str(parameters.get("source") or S3_UPLOAD_SOURCE_FRAME)
    if source == S3_UPLOAD_SOURCE_FRAME:
        return source, None
    key = S3_UPLOAD_SOURCE_METADATA_KEYS.get(source)
    if key is None:
        raise ValueError(
            "s3_upload source must be one of frame, input_image, "
            "annotated_image, got {0!r}".format(source))
    upstream = [
        node_id for node_id in (binding.get("upstreamNodeIds") or [])
        if node_id is not None
    ]
    if len(upstream) != 1:
        raise ValueError(
            "s3_upload source {0!r} needs exactly one upstream "
            "bedrock_inference node, found {1}".format(source, len(upstream)))
    entry = (metadata.get("bedrock") or {}).get(upstream[0]) \
        if isinstance(metadata.get("bedrock"), dict) else None
    path = entry.get(key) if isinstance(entry, dict) else None
    if not isinstance(path, str) or not path:
        return source, None
    return source, path


def s3_upload_skip_detail(source: str) -> str:
    """The skipped-outcome detail of an ``s3_upload`` whose ``source`` image
    does not exist this run."""
    return "not uploaded: no {0} image for this run".format(source)


def _s3_upload_outputs(
    destination: str, body: bytes, content_type: str, timeout_s: int,
    region: Optional[str], presign_expiry_s: int,
) -> Dict[str, Any]:
    """The outputs an ``s3_upload`` exposes after a successful upload
    (bedrock-inspection-chain; design 4.1). ``https://`` destination:
    ``destination_kind``, ``masked_url``, ``bytes``. ``s3://``: ``bucket``,
    ``key``, ``uri``, ``bytes``, ``content_type``, ``destination_kind``,
    plus -- from a client built by :func:`_s3_presign_client` -- ``https_url``
    (``https://<bucket>.<endpoint host>/<key>``; the host is the client's
    endpoint, never a literal domain) and ``region`` (the client's effective
    region), and with ``presign_expiry_s`` > 0 ``presigned_url`` (a GET
    signed locally, SigV4) and ``presigned_url_expires_at`` (RFC 3339 =
    signing time + expiry). A client/presign failure is a WARNING and leaves
    those keys unset; the upload stands."""
    if not destination.startswith(S3_UPLOAD_SCHEME_S3):
        return {
            "destination_kind": S3_UPLOAD_DESTINATION_KIND_HTTPS,
            "masked_url": _mask_destination(destination),
            "bytes": len(body),
        }
    bucket, key = _split_s3_destination(destination)
    outputs: Dict[str, Any] = {
        "bucket": bucket,
        "key": key,
        "uri": destination,
        "bytes": len(body),
        "content_type": content_type,
        "destination_kind": S3_UPLOAD_DESTINATION_KIND_S3,
    }
    try:
        client = _s3_presign_client(region, timeout_s)
        host = urlparse(str(client.meta.endpoint_url)).netloc
        if host:
            outputs["https_url"] = "https://{0}.{1}/{2}".format(
                bucket, host, quote(key, safe="/"))
        if client.meta.region_name:
            outputs["region"] = str(client.meta.region_name)
        if presign_expiry_s > 0:
            signed_at = datetime.now(timezone.utc)
            outputs["presigned_url"] = client.generate_presigned_url(
                "get_object", Params={"Bucket": bucket, "Key": key},
                ExpiresIn=presign_expiry_s)
            outputs["presigned_url_expires_at"] = (
                signed_at + timedelta(seconds=presign_expiry_s)
            ).isoformat(timespec="seconds")
    except Exception as exc:  # noqa: BLE001 - the upload stands
        logger.warning(
            "s3_upload could not derive the result URL(s) for %s: %s",
            _mask_destination(destination), exc,
        )
    return outputs


def merge_binding_outputs(
    target: Dict[str, Any], outputs: Dict[str, Dict[Any, Any]]
) -> None:
    """Merge ``{"<binding kind>": {"<nodeId>": {...}}}`` (what
    ``OutputBindingProcessor.process_subset`` returns) into ``target`` so
    ``<kind>.<nodeId>.<output>`` resolves in templates and conditions. Each
    kind's map is REPLACED by a fresh merged dict (never mutated), so a
    shallow snapshot taken earlier stays stable."""
    for kind, by_node in (outputs or {}).items():
        if not isinstance(by_node, dict):
            continue
        current = target.get(kind)
        merged = dict(current) if isinstance(current, dict) else {}
        merged.update(by_node)
        target[kind] = merged


def order_output_bindings(bindings: List[dict]) -> List[dict]:
    """``bindings`` with the runner-backed output bindings
    (:data:`OUTPUT_RUNNER_BINDINGS`) permuted into dependency order
    (bedrock-inspection-chain; design 6.1): an ``upstreamNodeIds`` entry
    naming another output binding of the list is an edge "that one runs
    first". Kahn's algorithm seeded in emission order, ties broken by
    emission order; every other entry keeps its position. A list without
    such an edge (every legacy document) is returned in emission order,
    and so is one with a cycle (impossible for a validated graph), with a
    WARNING."""
    outputs = [
        binding for binding in bindings
        if binding.get("binding") in OUTPUT_RUNNER_BINDINGS
    ]
    position = {id(binding): index for index, binding in enumerate(outputs)}
    by_id: Dict[Any, dict] = {}
    for binding in outputs:
        by_id.setdefault(binding.get("nodeId"), binding)
    indegree = {id(binding): 0 for binding in outputs}
    dependants: Dict[int, List[dict]] = {id(binding): [] for binding in outputs}
    for binding in outputs:
        for upstream_id in binding.get("upstreamNodeIds") or []:
            upstream = by_id.get(upstream_id)
            if upstream is None or upstream is binding:
                continue
            indegree[id(binding)] += 1
            dependants[id(upstream)].append(binding)
    if not any(indegree.values()):
        return list(bindings)
    ready = [binding for binding in outputs if indegree[id(binding)] == 0]
    ordered: List[dict] = []
    while ready:
        ready.sort(key=lambda binding: position[id(binding)])
        current = ready.pop(0)
        ordered.append(current)
        for dependant in dependants[id(current)]:
            indegree[id(dependant)] -= 1
            if indegree[id(dependant)] == 0:
                ready.append(dependant)
    if len(ordered) != len(outputs):
        logger.warning(
            "Output bindings %s form a dependency cycle; running them in "
            "emission order",
            [binding.get("nodeId") for binding in outputs
             if binding not in ordered],
        )
        return list(bindings)
    queue = iter(ordered)
    return [
        next(queue) if binding.get("binding") in OUTPUT_RUNNER_BINDINGS
        else binding
        for binding in bindings
    ]


# ---------------------------------------------------------------------------
# Bedrock comparison inference (bedrock_inference bindings)
#
# Runs BEFORE the gating/output bindings evaluate: the pipeline executor
# reads the two frames the compiled pipeline captured (the binding's
# {work_dir}-rooted capturePaths), calls the Bedrock runtime converse
# API with the configured model/prompt, parses the model's JSON answer,
# and merges {is_anomalous, confidence} into the run's inference
# metadata so downstream filters/conditionals/outputs see the fields —
# exactly like emltriton tag values flow today. Failures (network,
# credentials, missing frames, unparseable answers) are contained per
# Requirement 13.7: the run is marked failed with the node identified,
# and nothing else (other bindings, other pipelines) is touched.
# ---------------------------------------------------------------------------

# Bedrock request constants now live in the shared Invocation_Builder and
# are imported above, so ``from workflow_engine.output_bindings import
# BEDROCK_JSON_INSTRUCTION`` (and friends) keeps resolving unchanged:
# - BEDROCK_READ_TIMEOUT_SEC: the fixed client-side read timeout of a
#   Bedrock runtime invocation, shared so the executor and the Portal's
#   Bedrock_Scorer configure the same timeout (quality-prompt-tuning
#   Requirement 6.3);
# - BEDROCK_DEFAULT_MODEL: the catalog default model when the binding
#   parameter is absent;
# - BEDROCK_JSON_INSTRUCTION: the Verdict_Instruction the shared builder
#   appends to every anomaly-mode USER prompt — the single source of
#   truth for the verdict answer contract, so a user-customized prompt
#   can no longer break the Verdict_Parser by omitting the JSON shape.


class BedrockInferenceError(Exception):
    """A bedrock_inference binding failed. Carries the workflow node id
    so the executor can mark the run failed with the node identified
    (Requirements 9.7, 13.7)."""

    def __init__(self, node_id: Optional[str], message: str) -> None:
        super().__init__(message)
        self.node_id = node_id


#: Fenced-code-block extraction used by :func:`extract_defect_objects`
#: below (the shared Verdict_Parser carries its own copy).
_FENCED_BLOCK = re.compile(r"```[A-Za-z0-9_-]*\s*(.*?)```", re.DOTALL)

#: The Verdict_Parser, moved verbatim to
#: ``workflow_core.anomaly_invocation.parse_verdict`` (quality-prompt-
#: tuning Requirement 6.2) and kept here under its historical name so
#: every existing importer — and every caller in this module — keeps
#: working unchanged. Same function object, same ``ValueError`` shape
#: with the answer excerpt.
parse_bedrock_answer = parse_verdict


def _default_bedrock_invoker(
    model: str, prompt: str, images: List, region: str, max_tokens: int,
    system_prompt: Optional[str] = None,
    timeouts: Optional[Tuple[int, int]] = None,
    retries: Optional[Dict[str, Any]] = None,
    additional_model_request_fields: Optional[str] = None,
    attachments: Optional[Tuple[Any, ...]] = None,
) -> str:
    """Invoke the Bedrock runtime converse API and return the model's
    text answer. ``images`` is a list of ``(label, image_bytes)`` pairs
    attached as image content blocks. ``system_prompt``, when non-empty,
    is sent as the Converse API top-level ``system`` parameter; when
    absent/empty the converse kwargs are byte-identical to the
    pre-feature invocation (json-trigger-metadata-pipeline Requirements
    7.2, 7.3). boto3 is imported lazily so this module stays importable
    everywhere (Requirement 13.7).

    ``timeouts`` / ``retries`` (bedrock-inspection-chain; both default
    None → today's client, byte-identical kwargs) are set together by
    the attempt/budget policy of an ``answer_format: inspection`` node:
    ``timeouts=(connect_timeout, read_timeout)`` seconds and the
    botocore ``retries`` mapping (``{"total_max_attempts": 1, "mode":
    "standard"}`` — SDK retries off, the node owns the budget).

    ``additional_model_request_fields`` (bedrock-additional-model-request-
    fields; default None → byte-identical kwargs) is the compact JSON text
    of the node's object, carried by
    :attr:`BedrockInvocation.additional_model_request_fields` and sent as
    the Converse ``additionalModelRequestFields``. The callers pass it
    only when the node sets it, so injected invokers that predate the
    keyword keep working.

    The kwargs themselves come from
    :meth:`BedrockInvocation.converse_kwargs` — the shared
    Invocation_Builder (quality-prompt-tuning Requirements 6.2, 6.3) —
    so this transport and the Portal's Bedrock_Scorer send the identical
    request for the identical invocation. The transport keeps owning the
    client construction (region, read timeout, no retries) and the
    answer extraction.

    ``attachments`` (default None → today's request) carries the list
    form of an inspection node's reference files: the input image, then
    every reference with its label, images and documents. The request is
    then built from them, so the document blocks reach Bedrock exactly
    as the Portal's replay sends them."""
    import boto3
    from botocore.config import Config as BotoConfig

    if timeouts is None and retries is None:
        config = BotoConfig(
            read_timeout=BEDROCK_READ_TIMEOUT_SEC,
            retries={"max_attempts": 1},
        )
    else:
        connect_timeout, read_timeout = (
            timeouts if timeouts is not None
            else (BEDROCK_CONNECT_TIMEOUT_SEC, BEDROCK_READ_TIMEOUT_SEC))
        config = BotoConfig(
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
            retries=retries if retries is not None else {"max_attempts": 1},
        )
    client = boto3.client(
        "bedrock-runtime",
        region_name=region,
        config=config,
    )
    invocation = BedrockInvocation(
        model=model,
        prompt=prompt,
        images=tuple((label, data) for label, data in images),
        region=region,
        max_tokens=max_tokens,
        system_prompt=system_prompt,
        additional_model_request_fields=additional_model_request_fields,
        attachments=tuple(attachments or ()),
    )
    response = client.converse(**invocation.converse_kwargs())
    parts = (response.get("output", {}).get("message", {}).get("content", []))
    return "".join(part.get("text", "") for part in parts
                   if isinstance(part, dict))


#: Magic-byte signatures of the image formats the Bedrock Converse API
#: accepts, mapped to the ``format`` string it expects.
_IMAGE_MAGIC = (
    (b"\xff\xd8\xff", "jpeg"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
)


def converse_image_format(data: bytes) -> str:
    """The Converse ``format`` string for ``data``, sniffed from its
    magic bytes and defaulting to ``jpeg``.

    Every image the binding sends used to be declared ``jpeg`` because
    every image WAS a JPEG — the captured frames and the Detection_Crop
    are encoded here. A Payload_Reference, however, is whatever the
    publisher's URI serves: the IMTS design references are PNG, and
    Bedrock rejected the whole request with "The detected file MIME type
    image/png does not match the expected type image/jpeg" (observed on
    adlink-dlap-701, 2026-09-14). Declaring the true format keeps the
    reference bytes intact — re-encoding a reference to JPEG would add a
    lossy generation to the very image the model compares against.

    Unrecognized bytes keep the historical ``jpeg`` declaration, so a
    JPEG variant this table does not cover behaves exactly as before.
    """
    prefix = bytes(data[:12]) if data else b""
    for magic, fmt in _IMAGE_MAGIC:
        if prefix.startswith(magic):
            return fmt
    # RIFF....WEBP
    if len(prefix) >= 12 and prefix[:4] == b"RIFF" and prefix[8:12] == b"WEBP":
        return "webp"
    return "jpeg"


def _request_fields_kwargs(invocation: BedrockInvocation) -> Dict[str, Any]:
    """The invoker keyword carrying the node's model request fields
    (bedrock-additional-model-request-fields): ``{}`` when the node sets
    none, so the invoker is called exactly as before the feature."""
    if invocation.additional_model_request_fields is None:
        return {}
    return {"additional_model_request_fields":
            invocation.additional_model_request_fields}


def _accepts_keyword(func: Callable, name: str) -> bool:
    """True when ``func`` accepts the keyword argument ``name``.

    Mirrors the executor's handler shim: tolerates un-inspectable
    callables by returning False, and treats a ``**kwargs`` parameter as
    accepting any keyword. Used so ``duration_sink`` is only forwarded to
    ``process()`` overrides that declare it (node-execution-timing R5.2
    backward compatibility)."""
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        return False
    parameters = signature.parameters
    if name in parameters:
        return True
    return any(
        p.kind == inspect.Parameter.VAR_KEYWORD
        for p in parameters.values()
    )


def _emit_duration(
    duration_sink: Optional[Callable[[Optional[str], float], None]],
    node_id: Optional[str],
    elapsed_ms: float,
) -> None:
    """Report a binding invocation's elapsed milliseconds to
    ``duration_sink`` (node_id, elapsed_ms), contained.

    Mirrors ``OutputBindingProcessor._emit_detail``: a None sink is a
    no-op (default behavior byte-identical to today); a raising sink is
    caught and logged at debug, never affecting the binding outcome
    (node-execution-timing Requirements 1.3, 1.7)."""
    if duration_sink is None:
        return
    try:
        duration_sink(node_id, elapsed_ms)
    except Exception:  # noqa: BLE001 - timing is best-effort
        logger.debug(
            "Binding duration_sink raised for node %s; ignored",
            node_id, exc_info=True,
        )


# ---------------------------------------------------------------------------
# Detection crops (detection-guided-bedrock-inspection Requirement 2)
#
# A Bedrock_Binding carrying ``crop_detection_index`` = k inspects entry k
# of the run's merged Detection_List instead of the whole captured frame:
# the captured 'in' JPEG is sliced to the entry's source-pixel bounding
# box (expanded by ``crop_margin_percent`` per side, clamped to the frame
# bounds, defensively scaled when captured and source dimensions differ),
# re-encoded, persisted as a run artifact, and sent as the Converse
# request's "Input image" content block. Every crop-path failure is a
# RECORDED error outcome at ``bedrock.{nodeId}.error`` — the run and the
# sibling bindings proceed (Requirement 2.4), unlike the legacy
# whole-frame path whose failures raise ``BedrockInferenceError``.
# ---------------------------------------------------------------------------

#: JPEG re-encode quality of a Detection_Crop (design Decision 2).
CROP_JPEG_QUALITY = 95

#: Run-artifact filename of a persisted Detection_Crop, named to include
#: the selected entry's Detection_ID (Requirement 2.5).
CROP_ARTIFACT_TEMPLATE = "{capture_id}.crop.{detection_id}.jpg"

#: ADDITIVE (imts-triple-inspection-hmi Requirement 4.4): run-artifact
#: filename of an Inspection's Original_Image — the exact crop bytes sent
#: to Bedrock, written in the port-generic node-frame naming
#: ``{capture_id}.node.{sanitizedNodeId}.{port}.jpg`` that
#: ``run_artifacts.list_node_images`` keys on, so the new ``original``
#: port is listed by ``GET .../results`` and served by
#: ``GET .../node-image`` with zero LocalServer changes.
ORIGINAL_FRAME_ARTIFACT_TEMPLATE = (
    "{capture_id}.node.{safe_node_id}.original.jpg"
)

#: ADDITIVE (imts-triple-inspection-hmi Requirements 4.4, 4.12):
#: run-artifact filename of an Inspection's Annotated_Image — the same
#: crop bytes with the Bedrock answer's Defect_Object boxes drawn on
#: them, in the same port-generic node-frame naming so the new
#: ``annotated`` port is listed and served with zero LocalServer
#: changes.
ANNOTATED_FRAME_ARTIFACT_TEMPLATE = (
    "{capture_id}.node.{safe_node_id}.annotated.jpg"
)

#: ADDITIVE (hmi-payload-reference-visibility): run-artifact filename of
#: an Inspection's Reference_Image — the image the Bedrock node compared
#: the crop against, decoded from the trigger payload
#: (``reference_payload_path``). Same port-generic node-frame naming, so
#: the new ``reference`` port is listed by ``GET .../results`` and served
#: by ``GET .../node-image`` with zero LocalServer changes.
#:
#: Only the PAYLOAD-sourced reference is written here. When the node's
#: ``reference`` port is fed by a video source instead, the executor's
#: ``_persist_node_frames`` already writes this very filename, so the two
#: producers can never collide.
REFERENCE_FRAME_ARTIFACT_TEMPLATE = (
    "{capture_id}.node.{safe_node_id}.reference.jpg"
)

#: Filename-unsafe characters in a node id — the very same discipline
#: ``PipelineExecutor._UNSAFE_NODE_ID_CHARS`` applies when it persists
#: node frames, so the filenames written here always parse back to the
#: same (``nodeId``, ``port``) pair ``list_node_images`` reports.
_UNSAFE_NODE_ID_CHARS = re.compile(r"[^A-Za-z0-9_.-]")


def sanitize_node_id_for_artifact(node_id: Optional[str]) -> str:
    """The filename-safe form of ``node_id`` used in node-frame artifact
    names, mirroring ``PipelineExecutor._UNSAFE_NODE_ID_CHARS`` exactly
    (unsafe characters replaced by ``_``, empty ids becoming ``node``)."""
    return _UNSAFE_NODE_ID_CHARS.sub("_", str(node_id or "")) or "node"


#: Box outline/label colors of an Annotated_Image, in OpenCV BGR order:
#: red for a NOK Defect_Object, green for an OK one (design Decision 2 —
#: visually distinct per ``qc``).
_DEFECT_NOK_COLOR = (0, 0, 255)
_DEFECT_OK_COLOR = (0, 200, 0)


def extract_defect_objects(text: str) -> Optional[List[Any]]:
    """ADDITIVE (imts-triple-inspection-hmi Requirement 4.12): the
    Bedrock answer's ``objects`` list, or ``None`` when the answer
    yields no parseable one.

    Tolerant in the :func:`parse_bedrock_answer` style — fenced code
    blocks (``` / ```json) and surrounding prose are accepted and the
    first JSON object carrying an ``objects`` list wins. Entries are
    returned verbatim (including malformed ones); the annotated-frame
    draw skips the entries it cannot use. A parseable but empty
    ``objects: []`` list returns ``[]`` (a clean part), which is
    deliberately distinct from ``None`` (no Annotated_Image at all).

    Purely additive: never raises, and never touches the existing
    ``is_anomalous``/``confidence`` parse or its failure behavior.
    """
    try:
        candidates = [
            match.group(1) for match in _FENCED_BLOCK.finditer(text or "")
        ]
        candidates.append(text or "")
        for candidate in candidates:
            start = candidate.find("{")
            end = candidate.rfind("}")
            if start < 0 or end <= start:
                continue
            try:
                parsed = json.loads(candidate[start:end + 1])
            except ValueError:
                continue
            if not isinstance(parsed, dict):
                continue
            objects = parsed.get("objects")
            if isinstance(objects, list):
                return list(objects)
    except Exception:  # noqa: BLE001 - extraction is best-effort
        logger.debug(
            "Could not extract the answer's Defect_Objects", exc_info=True)
    return None


def clamp_defect_box(
    bounding_box: Any,
    width: int,
    height: int,
) -> Optional[Tuple[int, int, int, int]]:
    """The integer pixel rectangle ``(x0, y0, x1, y1)`` of a
    Defect_Object's ``bounding_box`` clamped to a ``width`` x ``height``
    image, or ``None`` when the box is missing, malformed, or empty after
    clamping (imts-triple-inspection-hmi Requirement 4.12).

    Coordinates are read in the pixel space of the image sent to Bedrock
    — i.e. the detection crop itself — so no coordinate-space
    translation is involved. Mins floor and maxes ceil, so a box with a
    non-empty intersection never collapses to an empty rectangle through
    rounding alone.
    """
    if not isinstance(bounding_box, dict):
        return None
    try:
        width = int(width)
        height = int(height)
    except (TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    values = []
    for key in ("x_min", "y_min", "x_max", "y_max"):
        value = bounding_box.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        value = float(value)
        if math.isnan(value) or math.isinf(value):
            return None
        values.append(value)
    x_min, y_min, x_max, y_max = values
    x0 = int(math.floor(max(0.0, min(float(width), x_min))))
    y0 = int(math.floor(max(0.0, min(float(height), y_min))))
    x1 = int(math.ceil(max(0.0, min(float(width), x_max))))
    y1 = int(math.ceil(max(0.0, min(float(height), y_max))))
    if x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1, y1


def draw_defect_objects(
    frame: Any,
    objects: List[Any],
) -> List[Tuple[int, int, int, int]]:
    """Draw every valid Defect_Object of ``objects`` onto ``frame`` in
    place and return the drawn rectangles in draw order
    (imts-triple-inspection-hmi Requirement 4.12).

    Each box is the clamped intersection of the entry's ``bounding_box``
    with the frame bounds (:func:`clamp_defect_box`), rendered as a
    rectangle outline plus the entry's ``name``/``qc`` label — red for
    NOK, green for OK. Entries whose box is missing, malformed, or empty
    after clamping are skipped without affecting the valid entries.
    """
    import cv2

    drawn: List[Tuple[int, int, int, int]] = []
    if not isinstance(objects, list) or frame is None:
        return drawn
    height, width = frame.shape[:2]
    thickness = max(2, int(round(min(height, width) / 240.0)))
    for entry in objects:
        if not isinstance(entry, dict):
            continue
        box = clamp_defect_box(entry.get("bounding_box"), width, height)
        if box is None:
            continue
        x0, y0, x1, y1 = box
        qc = entry.get("qc")
        qc_text = str(qc).strip() if qc is not None else ""
        color = (
            _DEFECT_OK_COLOR if qc_text.upper() == "OK"
            else _DEFECT_NOK_COLOR
        )
        cv2.rectangle(frame, (x0, y0), (x1 - 1, y1 - 1), color, thickness)
        name = entry.get("name")
        name_text = str(name).strip() if name is not None else ""
        label = " ".join(part for part in (name_text, qc_text) if part)
        if label:
            scale = max(0.4, min(height, width) / 600.0)
            baseline = y0 - max(4, thickness * 2)
            if baseline < int(20 * scale):
                baseline = min(height - 2, y1 + int(20 * scale))
            cv2.putText(
                frame, label, (x0, int(baseline)),
                cv2.FONT_HERSHEY_SIMPLEX, scale, color,
                max(1, thickness - 1), cv2.LINE_AA,
            )
        drawn.append(box)
    return drawn


#: Verdict banner geometry of an ``answer_format: inspection`` overlay
#: (bedrock-inspection-chain): ``OK``/``NOK`` at the top-left corner,
#: FONT_HERSHEY_SIMPLEX scale 1.5, thickness 3.
VERDICT_BANNER_ORIGIN = (20, 50)
VERDICT_BANNER_SCALE = 1.5
VERDICT_BANNER_THICKNESS = 3
VERDICT_BANNER_PASS_TEXT = "OK"
VERDICT_BANNER_FAIL_TEXT = "NOK"


def draw_verdict_banner(frame: Any, verdict: Any) -> None:
    """Write the inspection verdict onto ``frame`` in place: ``OK`` in
    green (:data:`_DEFECT_OK_COLOR`) for ``pass``, ``NOK`` in red
    (:data:`_DEFECT_NOK_COLOR`) for anything else, at
    :data:`VERDICT_BANNER_ORIGIN` (bedrock-inspection-chain). Drawn
    after :func:`draw_defect_objects`, also when the answer carries no
    drawable box — the verdict is never lost over a picture."""
    import cv2

    if frame is None:
        return
    passed = str(verdict).strip().lower() == "pass"
    cv2.putText(
        frame,
        VERDICT_BANNER_PASS_TEXT if passed else VERDICT_BANNER_FAIL_TEXT,
        VERDICT_BANNER_ORIGIN,
        cv2.FONT_HERSHEY_SIMPLEX,
        VERDICT_BANNER_SCALE,
        _DEFECT_OK_COLOR if passed else _DEFECT_NOK_COLOR,
        VERDICT_BANNER_THICKNESS,
    )


def compute_crop_box(
    box: Tuple[float, float, float, float],
    frame_width: int,
    frame_height: int,
    margin_percent: float,
    source_dimensions: Optional[Tuple[float, float]] = None,
) -> Optional[Tuple[int, int, int, int]]:
    """The integer pixel crop rectangle ``(x0, y0, x1, y1)`` of a
    detection ``box`` within the captured frame, or ``None`` when the
    crop would be degenerate/empty (design Property 3: never a zero-size
    crop — the caller records an error instead).

    ``box`` is the detection's ``(x_min, y_min, x_max, y_max)`` in
    source-frame pixels. ``source_dimensions`` (``(width, height)`` of
    the source frame, from the capture record's input image) enables the
    defensive mapping: when the captured frame's dimensions differ from
    the source's, the box is scaled by ``frame / source`` per axis
    (Requirement 2.6 — the capture sink chain performs no scaling, so
    this normally degenerates to a clamp). ``margin_percent`` expands the
    box on every side by that percentage of the box's own width/height
    (Requirement 2.3); the result is clamped to the frame bounds.
    """
    try:
        x_min, y_min, x_max, y_max = (float(value) for value in box)
        frame_width = int(frame_width)
        frame_height = int(frame_height)
        margin = float(margin_percent or 0.0)
    except (TypeError, ValueError):
        return None
    if frame_width <= 0 or frame_height <= 0:
        return None
    if margin < 0:
        margin = 0.0
    if source_dimensions is not None:
        try:
            source_width, source_height = (
                float(value) for value in source_dimensions
            )
        except (TypeError, ValueError):
            source_width = source_height = 0.0
        if (
            source_width > 0
            and source_height > 0
            and (source_width != frame_width or source_height != frame_height)
        ):
            scale_x = frame_width / source_width
            scale_y = frame_height / source_height
            x_min, x_max = x_min * scale_x, x_max * scale_x
            y_min, y_max = y_min * scale_y, y_max * scale_y
    if x_max <= x_min or y_max <= y_min:
        # A degenerate or inverted box never yields a crop: the margin
        # is a percentage of the box's own dimensions, so a non-positive
        # dimension would SHRINK the margined rectangle (and floor/ceil
        # rounding could still leave a spurious 1-pixel band on the
        # margin-free path). Design Property 3: a degenerate box is a
        # recorded error, never a zero-size or rounding-artifact crop.
        return None
    margin_x = (x_max - x_min) * margin / 100.0
    margin_y = (y_max - y_min) * margin / 100.0
    x0 = max(0, int(math.floor(x_min - margin_x)))
    y0 = max(0, int(math.floor(y_min - margin_y)))
    x1 = min(frame_width, int(math.ceil(x_max + margin_x)))
    y1 = min(frame_height, int(math.ceil(y_max + margin_y)))
    if x1 - x0 < 1 or y1 - y0 < 1:
        return None
    return x0, y0, x1, y1


def _capture_record_source_dimensions(
    output_dir: Optional[str], capture_id: Optional[str]
) -> Optional[Tuple[int, int]]:
    """The ``(width, height)`` of the capture record's input image, or
    ``None`` (best-effort, never raises).

    The Marshal_Model's capture record (``{output_dir}/{capture_id}.jsonl``)
    references the frame ``emltriton`` actually processed under
    ``deviceFleetAuxiliaryInputs`` (``data-ref: file://...``); its
    dimensions are the source-pixel space the detection boxes live in.
    ``None`` (no record, no input reference, unreadable image) means the
    caller treats captured and source dimensions as identical — the normal
    case, since the capture sink chain performs no scaling."""
    if not output_dir or not capture_id:
        return None
    path = os.path.join(output_dir, "{0}.jsonl".format(capture_id))
    try:
        with open(path, "r") as jsonl_file:
            lines = [
                line for line in jsonl_file.read().splitlines()
                if line.strip()
            ]
        if not lines:
            return None
        record = json.loads(lines[-1])
        inputs = record.get("deviceFleetAuxiliaryInputs") or []
    except Exception:  # noqa: BLE001 - best-effort, never fail the crop
        logger.debug(
            "Could not read the capture record at %s for source "
            "dimensions", path, exc_info=True,
        )
        return None
    if not isinstance(inputs, list):
        return None
    for entry in inputs:
        if not isinstance(entry, dict):
            continue
        ref = entry.get("data-ref")
        if not isinstance(ref, str) or not ref.startswith("file://"):
            continue
        image_path = ref[len("file://"):]
        try:
            import cv2  # lazy: keeps this module importable everywhere

            frame = cv2.imread(image_path)
        except Exception:  # noqa: BLE001 - best-effort
            logger.debug(
                "Could not load the capture record's input image at %s",
                image_path, exc_info=True,
            )
            return None
        if frame is None:
            return None
        height, width = frame.shape[:2]
        return width, height
    return None


@dataclass(frozen=True)
class RunContext:
    """Per-run context the executor threads into the Bedrock processor
    (detection-guided-bedrock-inspection Requirement 7.1).

    Carries what the crop / payload-reference / nested-verdict paths
    need beyond the compiled binding itself:

    - ``tag_values``: the run's metadata dict (Run_Metadata) — the
      merged Detection_List (``detections``) and the Trigger_Context
      (``trigger.payload_json``) are resolved from it;
    - ``output_dir`` / ``capture_id``: where run artifacts (capture
      record, Detection_Crops) live and how they are keyed;
    - ``graph_document``: the registration's ``workflow.json`` graph
      (Detection_Sort_Order resolution);
    - ``node_status``: the run's NodeStatusCollector, for recorded
      per-node error outcomes;
    - ``artifact_path``: the registration's workflow version directory,
      whose ``references/`` holds the reference files uploaded in the
      workflow editor (``upload://{sha256}.{ext}`` lines), verified
      against its ``manifest.json``.

    Every field defaults to ``None`` so partially-populated contexts
    (and the absent-context legacy path) degrade to today's behavior.
    """

    tag_values: Optional[Dict[str, Any]] = None
    output_dir: Optional[str] = None
    capture_id: Optional[str] = None
    graph_document: Optional[dict] = None
    node_status: Optional[Any] = None
    artifact_path: Optional[str] = None


@dataclass(frozen=True)
class PreparedReference:
    """One reference file of an ``answer_format: inspection`` node, loaded
    and prepared for sending (the single-image form, or one entry of a
    list)."""

    index: int                      # 1-based position in the list
    label: str                      # "Reference image" or "Reference {n}"
    kind: str                       # KIND_IMAGE or KIND_DOCUMENT
    format: str                     # "jpeg", or the document format
    data: bytes                     # the bytes sent
    source: str                     # redacted URI, upload line or "base64 payload data"
    source_sha256: str              # sha256 of the bytes as loaded
    transform: Tuple[str, ...] = ()  # prepare_reference_image steps; () for documents
    width: Optional[int] = None     # of the bytes sent; None for documents
    height: Optional[int] = None

    def as_file(self) -> ReferenceFile:
        """The shared builder's input for this reference."""
        return ReferenceFile(kind=self.kind, format=self.format, data=self.data)

    def summary(self) -> Dict[str, Any]:
        """The run-metadata record of this reference, without content."""
        return {
            "label": self.label, "kind": self.kind, "format": self.format,
            "source": self.source,
            "sha256": hashlib.sha256(self.data).hexdigest(),
            "bytes": len(self.data),
        }


def prepare_reference_image(
    data: bytes, max_dim: Optional[int]
) -> Tuple[bytes, Tuple[str, ...], Tuple[int, int]]:
    """``(bytes to send, transforms applied, (width, height) sent)`` of a
    reference image.

    Every image block is declared ``jpeg``, so a reference that is not a
    plain upright JPEG within ``max_dim`` is re-encoded once as JPEG at
    :data:`CROP_JPEG_QUALITY`, applying the needed steps in this order
    and recording each: ``exif_transposed`` (EXIF orientation other than
    1), ``flattened_alpha`` (transparency composited onto white, so a
    transparent legend does not arrive black), ``reencoded_jpeg`` (the
    source is not a JPEG in RGB or L mode) and ``downscaled`` (longer
    edge above ``max_dim``; LANCZOS, the :func:`downscale_image_bytes`
    rule; never upscaled). Otherwise the bytes are returned unchanged
    with no transform. ``max_dim`` None or 0 caps nothing. Raises on a
    decode or encode failure (the caller records it). Pillow is imported
    lazily so this module stays importable everywhere."""
    import io

    from PIL import Image, ImageOps

    cap = int(max_dim) if max_dim else 0
    with Image.open(io.BytesIO(data)) as source:
        width, height = source.size
        orientation = source.getexif().get(0x0112)
        plain_jpeg = source.format == "JPEG" and source.mode in ("RGB", "L")
        upright = orientation in (None, 1)
        if plain_jpeg and upright and (cap <= 0 or max(width, height) <= cap):
            return data, (), (int(width), int(height))
        transparent = (source.mode in ("RGBA", "LA", "PA")
                       or "transparency" in source.info)
        transforms: List[str] = []
        image = source
        if not upright:
            image = ImageOps.exif_transpose(image)
            transforms.append("exif_transposed")
        if transparent:
            rgba = image.convert("RGBA")
            flattened = Image.new("RGB", rgba.size, (255, 255, 255))
            flattened.paste(rgba, mask=rgba.split()[3])
            image = flattened
            transforms.append("flattened_alpha")
        if not plain_jpeg:
            if image.mode not in ("RGB", "L"):
                image = image.convert("RGB")
            transforms.append("reencoded_jpeg")
        width, height = image.size
        if cap > 0 and max(width, height) > cap:
            if width >= height:
                new_size = (cap, max(1, round(height * cap / float(width))))
            else:
                new_size = (max(1, round(width * cap / float(height))), cap)
            resampling = getattr(Image, "Resampling", Image)
            image = image.resize(new_size, resampling.LANCZOS)
            transforms.append("downscaled")
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=CROP_JPEG_QUALITY)
        width, height = image.size
    return buffer.getvalue(), tuple(transforms), (int(width), int(height))


def _allowed_uri_prefixes(parameters: Dict[str, Any]) -> Tuple[str, ...]:
    """The node's newline-separated ``allowed_uri_prefixes``, trimmed."""
    raw_prefixes = parameters.get("allowed_uri_prefixes")
    if not isinstance(raw_prefixes, str):
        return ()
    return tuple(
        line.strip() for line in raw_prefixes.splitlines() if line.strip())


def _reference_display(spec: Any) -> str:
    """How a reference line is named in the run log and in its error: the
    upload line itself, the redacted URI, or ``payload path '<path>'``."""
    if spec.uploaded:
        return spec.text
    if spec.static:
        return describe_reference_source(spec.text)
    return "payload path '{0}'".format(spec.text)


def _sent_image_problem(reference: PreparedReference,
                        single: bool) -> Optional[str]:
    """The Converse per-image limits, checked on the bytes as sent
    (3.75 MB, 8000 px per side): the error text, or ``None``."""
    if reference.kind != KIND_IMAGE:
        return None
    size = len(reference.data)
    width, height = reference.width or 0, reference.height or 0
    if (size <= MAX_SENT_IMAGE_BYTES and width <= MAX_IMAGE_SIDE_PX
            and height <= MAX_IMAGE_SIDE_PX):
        return None
    subject = ("its reference image" if single
               else "reference {0}".format(reference.index))
    return (
        "{0} is {1} bytes and {2}\u00d7{3} px as sent; Bedrock Converse "
        "accepts at most 3.75 MB and 8000 px per side".format(
            subject, size, width, height))


#: The workflow version directory's manifest, which lists the uploaded
#: reference files' checksums (``referenceFiles``).
PACKAGE_MANIFEST_FILE = "manifest.json"


#: Upper bound on the Bedrock branch thread pool
#: (detection-guided-bedrock-inspection Requirement 5.2): binding work
#: is network-I/O-bound (Bedrock Converse, S3 fetch, MQTT publish) with
#: 30 s read timeouts; a small pool bounds memory. The effective pool
#: size is ``min(len(bindings), BEDROCK_MAX_POOL_WORKERS)``.
BEDROCK_MAX_POOL_WORKERS = 4


# ---------------------------------------------------------------------------
# answer_format: inspection (bedrock-inspection-chain)
#
# Helpers of the structured inspection path of BedrockInferenceProcessor:
# per-run prompt rendering, the expected-count rule, the box_scale
# convention, the attempt/budget policy and the error classification. A
# binding with answer_format absent/legacy never reaches any of them.
# ---------------------------------------------------------------------------

#: A ``{json:<dotted.path>}`` token of a rendered prompt — the compact
#: JSON of the run-metadata value replaces it (:func:`render_prompt_text`).
#: The shared ``JSON_TOKEN_RE``, under this module's historical name.
_JSON_TOKEN_RE = JSON_TOKEN_RE

#: ``on_error`` values of a bedrock_inference node.
BEDROCK_ON_ERROR_FAIL_RUN = "fail_run"
BEDROCK_ON_ERROR_RECORD = "record"

#: ``error_verdict`` value that exposes a failure as a ``fail`` verdict.
BEDROCK_ERROR_VERDICT_FAIL = "fail"

# ``BEDROCK_DEFAULT_ATTEMPTS``, ``BEDROCK_DEFAULT_ATTEMPT_TIMEOUT_SEC``,
# ``BEDROCK_DEFAULT_BUDGET_SEC`` and ``BEDROCK_TERMINAL_ERROR_CODES`` are the
# shared workflow_core constants of the attempt/budget policy, imported above.

#: Recorded error text of a node with ``enabled: false``.
BEDROCK_DISABLED_MESSAGE = "bedrock check disabled by configuration"

#: Run-artifact filename of the bytes actually sent to Bedrock when
#: ``max_image_dimension`` downscaled the captured frame.
INPUT_FRAME_ARTIFACT_TEMPLATE = "{capture_id}.node.{safe_node_id}.input.jpg"

#: Run-artifact filename of a reference image the inspection path sent,
#: written verbatim: port ``reference`` for the single-image form (the
#: legacy Reference_Image name, so the run view and the HMI show it
#: unchanged) and ``reference_{n}`` for each image of a list.
SENT_REFERENCE_ARTIFACT_TEMPLATE = (
    "{capture_id}.node.{safe_node_id}.{port}.jpg"
)

# ``render_prompt_text``, ``resolve_box_scale`` and ``resolve_expected_count``
# are the shared workflow_core functions, imported above under their
# historical names.


def _truthy(value: Any) -> bool:
    """A boolean node parameter as the compiled document or a
    configuration override spells it (``True``/``"false"``/``0``...)."""
    return bool(_coerce(value))


def _bool_parameter(raw: Any, default: bool) -> bool:
    """A boolean node parameter: absent/blank → ``default``."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    return _truthy(raw)


def _records_errors(binding: dict) -> bool:
    """True when the bedrock_inference ``binding`` has ``on_error:
    record`` (its branch outputs run on a recorded error)."""
    parameters = binding.get("parameters") or {}
    return (str(parameters.get("on_error") or BEDROCK_ON_ERROR_FAIL_RUN)
            == BEDROCK_ON_ERROR_RECORD)


#: The shared ``policy_int`` (absent/blank/invalid → default, never below
#: the minimum), under this module's historical name.
_policy_int = policy_int


def image_dimensions(data: bytes) -> Optional[Tuple[int, int]]:
    """``(width, height)`` of an encoded image, or ``None`` when the
    bytes do not decode (Pillow header read, imported lazily)."""
    import io

    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
    except Exception:  # noqa: BLE001 - "undecodable" is the answer
        return None
    return int(width), int(height)


# ``bedrock_error_code`` and ``is_terminal_bedrock_error`` (the terminal
# ClientError classification, by shape) are the shared workflow_core
# functions, imported above.


def scale_box_to_pixels(
    box: Dict[str, Any], box_scale: str, width: int, height: int,
) -> Dict[str, Any]:
    """A ``bounding_box`` in the pixel space of the ``width`` x ``height``
    image sent: ``normalized_1000`` coordinates are rescaled with
    ``round(x * width / 1000)`` / ``round(y * height / 1000)``; ``pixels``
    boxes are copied unchanged."""
    if box_scale != BOX_SCALE_NORMALIZED_1000:
        return dict(box)
    return {
        "x_min": int(round(box["x_min"] * width / float(NORMALIZED_BOX_MAX))),
        "y_min": int(round(box["y_min"] * height / float(NORMALIZED_BOX_MAX))),
        "x_max": int(round(box["x_max"] * width / float(NORMALIZED_BOX_MAX))),
        "y_max": int(round(box["y_max"] * height / float(NORMALIZED_BOX_MAX))),
    }


class BedrockInferenceProcessor:
    """Runs a compiled document's ``bedrock_inference`` bindings.

    Called by the WorkflowExecutor after a successful pipeline run and
    before the run is finalized (so the merged metadata reaches the
    post-run output bindings). The invoker is injectable so tests run
    without boto3 or network access.

    ``output_processor`` (optional; default None → the sequential
    legacy path, byte-identical to today for every existing
    caller/test) is the run's :class:`OutputBindingProcessor`. When the
    executor injects it, ``process`` fans the bindings out to a thread
    pool and, as each outcome lands, merges it under a shared lock and
    runs that branch's output bindings through
    :meth:`OutputBindingProcessor.process_subset` — publish-on-completion
    (detection-guided-bedrock-inspection Requirements 5.2, 5.3).
    """

    def __init__(
        self,
        invoker: Optional[Callable] = None,
        output_processor: Optional["OutputBindingProcessor"] = None,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self._invoker = invoker or _default_bedrock_invoker
        self._output_processor = output_processor
        #: Monotonic clock of the attempt/budget policy (bedrock-
        #: inspection-chain); injectable so tests drive the budget.
        self._clock = clock or time.monotonic

    def bindings(self, document: dict) -> List[dict]:
        return [
            binding for binding in (document.get("executorBindings") or [])
            if binding.get("binding") == BINDING_BEDROCK_INFERENCE
        ]

    def process(
        self,
        document: dict,
        tag_values: dict,
        work_dir: Optional[str],
        duration_sink: Optional[Callable[[Optional[str], float], None]] = None,
        run_context: Optional[RunContext] = None,
        detail_sink: Optional[Callable[[Optional[str], str], None]] = None,
        export_context: Optional[ExportContext] = None,
    ) -> Dict[str, Any]:
        """Run every bedrock_inference binding and return the run's
        inference metadata with the parsed fields merged in. Raises
        :class:`BedrockInferenceError` naming the failing node.

        ``duration_sink`` (optional; default None → behavior byte-identical
        to today) receives ``(node_id, elapsed_ms)`` for every invocation,
        measured with the monotonic clock and reported in a ``try/finally``
        so error-terminated invocations are timed too, with raises
        propagating exactly as today (node-execution-timing Requirements
        1.3, 1.7).

        ``run_context`` (optional; default None → behavior byte-identical
        to today) is the executor-supplied :class:`RunContext`; it is
        forwarded to each ``_run_one`` for the detection-crop /
        payload-reference / nested-verdict paths
        (detection-guided-bedrock-inspection Requirement 7.1).

        ``detail_sink`` (optional; default None) receives ``(node_id,
        detail)`` sent-message summaries from the per-branch output
        bindings on the concurrent path; it is forwarded to
        :meth:`OutputBindingProcessor.process_subset` and never consulted
        on the sequential legacy path.

        ``export_context`` (optional; default None → no Sample_Export,
        byte-identical to today) is the run identity every exported
        tuning sample is attributed to (quality-prompt-tuning
        Requirement 2.2).

        With no ``output_processor`` configured (every pre-feature
        caller), the bindings run sequentially in ``executorBindings``
        order — the legacy path, byte-identical to today. With one, the
        bindings fan out to a
        ``ThreadPoolExecutor(max_workers=min(len(bindings), 4))`` and
        each completion merges under a shared lock, then runs its
        branch's output bindings on the spot — publish-on-completion
        (detection-guided-bedrock-inspection Requirements 5.2-5.6)."""
        bindings = self.bindings(document)
        if self._output_processor is None:
            return self._process_sequential(
                bindings, tag_values, work_dir, duration_sink, run_context,
                export_context)
        return self._process_concurrent(
            document, bindings, tag_values, work_dir, duration_sink,
            detail_sink, run_context, export_context)

    def _process_sequential(
        self,
        bindings: List[dict],
        tag_values: dict,
        work_dir: Optional[str],
        duration_sink: Optional[Callable[[Optional[str], float], None]],
        run_context: Optional[RunContext],
        export_context: Optional[ExportContext] = None,
    ) -> Dict[str, Any]:
        """The pre-feature sequential path, verbatim: bindings run one
        after another in ``executorBindings`` order and the first raise
        aborts the loop (later bindings never run) — byte-identical to
        today for every caller without an ``output_processor``
        (Requirement 7.1, Property 7)."""
        metadata = dict(tag_values or {})
        for binding in bindings:
            node_id = binding.get("nodeId")
            try:
                started = time.monotonic()
                try:
                    result = self._run_one(
                        binding, work_dir, run_context=run_context,
                        export_context=export_context)
                finally:
                    _emit_duration(
                        duration_sink, node_id,
                        (time.monotonic() - started) * 1000.0,
                    )
                # Freeform-mode results carry a nested 'bedrock' sub-dict
                # ({node_id: {"text": ...}}): merge it into any existing
                # 'bedrock' entry so multiple freeform nodes in one
                # document keep their per-node entries (the flat
                # 'bedrock_text' key, like flat is_anomalous/confidence,
                # is overwritten by later nodes — the nested keys
                # disambiguate).
                nested = result.pop("bedrock", None)
                metadata.update(result)
                if nested:
                    merged = dict(metadata.get("bedrock") or {})
                    merged.update(nested)
                    metadata["bedrock"] = merged
                logger.info(
                    "Bedrock inference binding (node %s) processed", node_id
                )
            except BedrockInferenceError:
                raise
            except Exception as e:  # noqa: BLE001 - re-raised with the node
                raise BedrockInferenceError(
                    node_id,
                    "Bedrock inference node '{0}' failed: {1}".format(
                        node_id, e),
                ) from e
        return metadata

    def _process_concurrent(
        self,
        document: dict,
        bindings: List[dict],
        tag_values: dict,
        work_dir: Optional[str],
        duration_sink: Optional[Callable[[Optional[str], float], None]],
        detail_sink: Optional[Callable[[Optional[str], str], None]],
        run_context: Optional[RunContext],
        export_context: Optional[ExportContext] = None,
    ) -> Dict[str, Any]:
        """Fan the bindings out to a thread pool with per-completion
        merge + branch publishing (detection-guided-bedrock-inspection
        Requirements 5.2-5.6).

        Each worker runs ``_run_one``; on completion, under the shared
        merge lock, its outcome merges into the metadata (nested + flat
        keys; flat writes keep dict-update semantics — last COMPLETION
        wins, the concurrent analogue of today's last-binding-wins,
        design Risk 4) and, when the document's branch plan
        (``branching.bedrock_branches``) names output bindings for that
        node, a metadata snapshot runs through
        ``OutputBindingProcessor.process_subset`` on the spot — each
        inspection's outputs publish as its result lands (Requirement
        5.3), serialized by the lock so branch publishes never interleave
        their metadata views.

        - An errored branch (recorded error outcome at
          ``bedrock.{nodeId}.error``) skips its output bindings — the
          node status was already set by ``_recorded_error`` — and the
          sibling branches proceed (Requirements 5.4, 5.5).
        - ``process`` returns only after ALL futures complete (join),
          with every outcome merged (Requirement 5.6).
        - A legacy-path raise (``BedrockInferenceError``) is re-raised
          AFTER the join — the first in ``executorBindings`` order when
          several — preserving today's run-failure semantics
          (Requirement 7.1). Unlike the sequential path, sibling
          bindings have already run by then (they were in flight
          concurrently); their branch publishes stand (Requirement 5.4).
        - Branch output-binding failures are collected per branch and
          surfaced through the existing :class:`OutputBindingError`
          aggregation after the join; other branches are unaffected
          (design Error Handling table). A ``BedrockInferenceError``
          takes precedence when both occurred.
        """
        metadata = dict(tag_values or {})
        if not bindings:
            return metadata
        branch_plans = bedrock_branches(document)
        merge_lock = threading.Lock()
        #: index-in-bindings-order -> BedrockInferenceError (legacy raises).
        raised: Dict[int, BedrockInferenceError] = {}
        #: One entry per failed branch-subset invocation:
        #: (failing node ids, aggregated message).
        output_failures: List[Tuple[List[Any], str]] = []

        def run_branch(index: int, binding: dict) -> None:
            node_id = binding.get("nodeId")
            try:
                started = time.monotonic()
                try:
                    result = self._run_one(
                        binding, work_dir, run_context=run_context,
                        export_context=export_context)
                finally:
                    # Elapsed time is measured here (error-terminated
                    # invocations are timed too, exactly as the
                    # sequential path), but the sink INVOCATION is
                    # routed through the shared merge lock so concurrent
                    # workers never interleave duration_sink calls with
                    # each other or with the detail/duration sinks the
                    # branch publishes fire inside ``process_subset``
                    # (which already runs under this lock) —
                    # detection-guided-bedrock-inspection Requirement
                    # 5.6, design "Thread safety inventory".
                    elapsed_ms = (time.monotonic() - started) * 1000.0
                    with merge_lock:
                        _emit_duration(duration_sink, node_id, elapsed_ms)
            except BedrockInferenceError as error:
                with merge_lock:
                    raised[index] = error
                return
            except Exception as error:  # noqa: BLE001 - wrapped as today
                wrapped = BedrockInferenceError(
                    node_id,
                    "Bedrock inference node '{0}' failed: {1}".format(
                        node_id, error),
                )
                wrapped.__cause__ = error
                with merge_lock:
                    raised[index] = wrapped
                return
            # Completion path: merge + branch publish under the shared
            # lock. The nested-``bedrock`` merge REPLACES
            # metadata["bedrock"] with a fresh dict (never mutates the
            # previous one), so a shallow ``dict(metadata)`` snapshot
            # taken here stays stable while sibling completions keep
            # merging.
            with merge_lock:
                nested = result.pop("bedrock", None)
                metadata.update(result)
                if nested:
                    merged = dict(metadata.get("bedrock") or {})
                    merged.update(nested)
                    metadata["bedrock"] = merged
                logger.info(
                    "Bedrock inference binding (node %s) processed", node_id
                )
                plan = branch_plans.get(node_id)
                if plan is None or not plan.binding_ids:
                    return
                errored = (
                    isinstance(nested, dict)
                    and isinstance(nested.get(node_id), dict)
                    and "error" in nested[node_id]
                )
                if errored and not _records_errors(binding):
                    # Recorded error outcome: the branch's output
                    # bindings are skipped entirely (the node status was
                    # set by _recorded_error); siblings proceed
                    # (Requirements 5.4, 5.5). With ``on_error: record``
                    # (bedrock-inspection-chain) the branch runs its
                    # outputs instead, the error visible to them.
                    logger.info(
                        "Bedrock branch %s recorded an error; skipping "
                        "its %d branch output binding(s)",
                        node_id, len(plan.binding_ids),
                    )
                    return
                if errored:
                    logger.info(
                        "Bedrock branch %s recorded an error; running its "
                        "%d branch output binding(s) with the error visible "
                        "(on_error: record)", node_id, len(plan.binding_ids),
                    )
                snapshot = dict(metadata)
                subset_kwargs: Dict[str, Any] = {}
                if detail_sink is not None:
                    subset_kwargs["detail_sink"] = detail_sink
                if duration_sink is not None:
                    subset_kwargs["duration_sink"] = duration_sink
                if work_dir is not None:
                    # The run's work directory, so a branch-member
                    # s3_upload can resolve ``{work_dir}`` in its capture
                    # path exactly as the post-run path does
                    # (bedrock-inspection-chain; design review finding 1).
                    subset_kwargs["work_dir"] = work_dir
                try:
                    produced = self._output_processor.process_subset(
                        document, snapshot, list(plan.binding_ids),
                        **subset_kwargs)
                    # The branch's output-binding results (e.g.
                    # ``s3_upload.<id>.*``, bedrock-inspection-chain) join
                    # the run metadata, still under the merge lock, so the
                    # run's metadata file and /metadata carry them.
                    if isinstance(produced, dict) and produced:
                        merge_binding_outputs(metadata, produced)
                except OutputBindingError as error:
                    # process_subset already aggregated this branch's
                    # binding failures (every branch binding was still
                    # attempted); collect for the post-join surfacing.
                    # What the branch's other bindings produced stays
                    # visible in the run metadata.
                    if getattr(error, "outputs", None):
                        merge_binding_outputs(metadata, error.outputs)
                    output_failures.append(
                        (list(error.node_ids), str(error)))
                except Exception as error:  # noqa: BLE001 - contained
                    logger.exception(
                        "Bedrock branch %s output bindings failed; other "
                        "branches are unaffected", node_id,
                    )
                    output_failures.append(
                        ([node_id],
                         "branch {0} output bindings failed: {1}".format(
                             node_id, error)))

        pool_size = min(len(bindings), BEDROCK_MAX_POOL_WORKERS)
        with ThreadPoolExecutor(
            max_workers=pool_size,
            thread_name_prefix="bedrock-branch",
        ) as pool:
            futures = [
                pool.submit(run_branch, index, binding)
                for index, binding in enumerate(bindings)
            ]
            # Join: process returns (or raises) only after every future
            # has completed and merged (Requirement 5.6). run_branch
            # contains its own failures, so result() re-raises nothing
            # in practice — the loop still surfaces a defect loudly
            # rather than swallowing it.
            for future in futures:
                future.result()

        if raised:
            # Today's run-failure semantics, deterministically: the
            # failure of the earliest binding in executorBindings order
            # (the one the sequential path would have raised).
            raise raised[min(raised)]
        if output_failures:
            failing_ids = [
                failing_id
                for ids, _ in output_failures
                for failing_id in ids
                if failing_id is not None
            ]
            summary = "; ".join(message for _, message in output_failures)
            raise OutputBindingError(failing_ids, summary)
        return metadata

    def _run_one(
        self,
        binding: dict,
        work_dir: Optional[str],
        run_context: Optional[RunContext] = None,
        export_context: Optional[ExportContext] = None,
    ) -> Dict[str, Any]:
        # ``run_context`` (default None → byte-identical legacy path)
        # carries the run state the detection-crop path resolves against
        # (detection-guided-bedrock-inspection Requirement 7.1); the
        # payload-reference path lands separately.
        #
        # ``export_context`` (default None → no export at all) is the
        # run identity Sample_Export attributes an exported sample to
        # (quality-prompt-tuning Requirement 2.2).
        node_id = binding.get("nodeId")
        parameters = dict(binding.get("parameters") or {})
        capture_paths = binding.get("capturePaths") or {}

        # bedrock-inspection-chain: ``enabled: false`` (the booth's off
        # switch) makes no Bedrock call and ALWAYS records the
        # unconditional error, whatever ``on_error``/``error_verdict``
        # say; ``answer_format: inspection`` takes the structured path.
        # Both parameters default to today's behaviour.
        inspection = (
            str(parameters.get("answer_format") or "")
            == ANSWER_FORMAT_INSPECTION)
        if not _bool_parameter(parameters.get("enabled"), True):
            logger.info(
                "Bedrock inference node '%s' is disabled by configuration; "
                "recording the error outcome without a Bedrock call", node_id)
            if inspection:
                model = str(parameters.get("model") or BEDROCK_DEFAULT_MODEL)
                return self._inspection_failure(
                    node_id, BEDROCK_DISABLED_MESSAGE, run_context,
                    entry={
                        "attempts": 0, "latency_ms": 0, "model": model,
                        "box_scale": resolve_box_scale(
                            parameters.get("box_scale"), model),
                    },
                    record=True, fail_verdict=False)
            return self._recorded_error(
                node_id, BEDROCK_DISABLED_MESSAGE, run_context)
        # bedrock-text-only-requests: ``send_images`` unchecked sends the
        # prompt alone, for a model that accepts no image (Amazon
        # Ergo-1.0), and reads no frame. An option that needs an image
        # (rejected at save time by BEDROCK_TEXT_ONLY_INPUTS) fails the
        # node here before any Bedrock call, so a request is never sent
        # with an option silently dropped.
        text_only = not sends_images(parameters)
        if text_only:
            conflicts = text_only_conflicts(
                parameters,
                reference_connected=bool(capture_paths.get("reference")))
            if conflicts:
                raise BedrockInferenceError(
                    node_id,
                    "Bedrock inference node '{0}': 'send_images' is "
                    "unchecked, so the request carries no image, but "
                    "{1}".format(node_id, " and ".join(conflicts)))
        if inspection:
            return self._run_inspection(
                binding, work_dir, run_context, export_context)

        # Detection crop (Requirement 2): a binding carrying
        # ``crop_detection_index`` sends the Detection_Crop as its
        # "Input image" instead of the whole captured frame. Every
        # crop-path failure (missing/out-of-range Detection_List entry,
        # missing/unreadable captured frame, degenerate crop) is a
        # RECORDED error outcome — the run and sibling bindings proceed
        # (Requirement 2.4) — unlike the legacy whole-frame path below,
        # whose failures keep raising ``BedrockInferenceError``
        # byte-identically (Requirements 2.1, 7.1).
        detection_id: Optional[str] = None
        # ADDITIVE (imts-triple-inspection-hmi Requirements 4.4, 4.12):
        # the crop bytes are retained past the invocation so the
        # Annotated_Image can be drawn onto a copy of them once the
        # answer arrives. None on the legacy whole-frame path — no
        # per-inspection artifacts are produced there.
        crop_bytes: Optional[bytes] = None
        # The resolved "Input image" bytes (the Detection_Crop on the
        # crop path, the captured 'in' frame otherwise) and the optional
        # "Reference image" bytes — the two inputs the shared
        # Invocation_Builder attaches, in that order.
        input_image: Optional[bytes] = None
        reference_image: Optional[bytes] = None
        crop_raw = parameters.get("crop_detection_index")
        if text_only:
            # Nothing to read: the request carries the prompt alone.
            pass
        elif crop_raw is not None and str(crop_raw).strip() != "":
            crop_error, detection_id, crop_bytes = self._detection_crop(
                node_id, parameters, capture_paths, work_dir, run_context)
            if crop_error is not None:
                return self._recorded_error(node_id, crop_error, run_context)
            input_image = crop_bytes
        else:
            # The 'in' (primary) frame is required: a missing path or an
            # unreadable file fails the node with the existing surfacing.
            port = "in"
            path = capture_paths.get(port)
            if not path:
                raise BedrockInferenceError(
                    node_id,
                    "Bedrock inference node '{0}' has no captured frame for "
                    "its '{1}' input (the port is not fed by any video "
                    "source)".format(node_id, port))
            if work_dir:
                path = path.replace("{work_dir}", work_dir)
            try:
                with open(path, "rb") as f:
                    input_image = f.read()
            except OSError as e:
                raise BedrockInferenceError(
                    node_id,
                    "Bedrock inference node '{0}' could not read the "
                    "captured '{1}' frame from {2}: {3}".format(
                        node_id, port, path, e)) from e

        # Payload_Reference (Requirement 3): a binding carrying
        # ``reference_payload_path`` resolves its reference image from
        # the run's Trigger_Context ``payload_json`` instead of a
        # captured reference frame. ANY failure (missing trigger
        # payload, unresolvable path, prefix denial, fetch failure,
        # size cap, timeout, non-image bytes) is a RECORDED error
        # outcome — NEVER the single-image fallback the frame-port path
        # below uses (Requirement 3.5, design Property 4). An absent
        # parameter keeps today's reference-port behavior
        # byte-identical (Requirement 3.1).
        reference_raw = parameters.get("reference_payload_path")
        if text_only:
            # No reference either (text_only_conflicts guarantees neither
            # reference_payload_path nor the reference port is set).
            pass
        elif reference_raw is not None and str(reference_raw).strip() != "":
            reference_error, reference_bytes = self._payload_reference(
                node_id, parameters, run_context)
            if reference_error is not None:
                return self._recorded_error(
                    node_id, reference_error, run_context)
            reference_image = reference_bytes
            # ADDITIVE (hmi-payload-reference-visibility): persist what
            # this Inspection compared against, so the HMI can show it
            # even when the answer yields no Annotated_Image. Entirely
            # best-effort; never affects the inference or the metadata.
            self._persist_reference_frame(
                run_context, node_id, reference_bytes)
        else:
            # The 'reference' frame is optional: the portal compiler
            # emits capturePaths.reference = None when the port is not
            # fed by any video source. When the reference frame is
            # unavailable for any reason, log the omission and proceed
            # with single-image inference on the primary frame alone.
            reference_path = capture_paths.get("reference")
            if not reference_path:
                logger.warning(
                    "Bedrock inference node '%s': reference port not fed "
                    "by any video source; performing single-image "
                    "inference", node_id)
            else:
                if work_dir:
                    reference_path = reference_path.replace(
                        "{work_dir}", work_dir)
                try:
                    with open(reference_path, "rb") as f:
                        reference_image = f.read()
                except OSError as e:
                    logger.warning(
                        "Bedrock inference node '%s': could not read the "
                        "captured 'reference' frame from %s (%s); "
                        "performing single-image inference",
                        node_id, reference_path, e)

        # Request construction, delegated to the shared
        # Invocation_Builder (quality-prompt-tuning Requirements 6.2,
        # 11.1). It applies the rules that used to be inline here,
        # unchanged: the response mode — anomaly (default: absent/None)
        # demands the JSON verdict and gets the Verdict_Instruction
        # appended to the USER prompt only, freeform (anomaly_mode:
        # false) sends the prompt as-is and records the raw answer text
        # (no parsing, answer format never fails); the optional system
        # prompt normalized to None when absent/empty/whitespace-only and
        # otherwise passed VERBATIM; the model/region/max_tokens
        # fallbacks; and the two images in the "Input image", "Reference
        # image" order. Anomaly mode ALSO records the raw answer text
        # under the same keys freeform uses (bedrock-response-mode
        # Requirement 5), so prompts asking for notes alongside the
        # verdict don't silently lose that text from the run metadata.
        invocation = build_bedrock_invocation(
            parameters, input_image, reference_image)
        anomaly_mode = invocation.anomaly_mode

        invoker_args = (
            invocation.model,
            invocation.prompt,
            [(label, data) for label, data in invocation.images],
            invocation.region,
            invocation.max_tokens,
        )
        # bedrock-additional-model-request-fields: the keyword travels
        # only when the node sets the fields, so the call (and every
        # injected fake that predates the keyword) is unchanged otherwise.
        invoker_kwargs = _request_fields_kwargs(invocation)
        if invocation.system_prompt is not None:
            answer = self._invoker(*invoker_args, invocation.system_prompt,
                                   **invoker_kwargs)
        else:
            # Pre-feature arity: injected fakes that predate the
            # system_prompt parameter keep working (Requirement 7.3).
            answer = self._invoker(*invoker_args, **invoker_kwargs)
        # The nested per-node entry ``bedrock.{nodeId}.*`` (merged by
        # ``process``): the answer ``text`` (freeform's existing key,
        # recorded in both modes) plus, when a Detection_Crop was
        # inspected, the selected entry's Detection_ID so each verdict
        # is attributable to the exact detection it judged (Requirement
        # 2.7); anomaly mode adds ``is_anomalous``/``confidence`` below
        # (Requirement 4.1). ``detection_id`` is None on the legacy
        # whole-frame path — freeform entries stay byte-identical to
        # today's, and every nested key is additive (Requirement 7.1).
        nested_entry: Dict[str, Any] = {"text": answer}
        if detection_id is not None:
            nested_entry["detection_id"] = detection_id
        if anomaly_mode:
            # An unparseable answer raises here — the existing
            # BedrockInferenceError path — before any text is recorded
            # (Requirement 5.3: the error message carries the excerpt).
            #
            # Sample_Export (quality-prompt-tuning Requirements 2.2,
            # 11.1, 11.2): the invocation returned an answer, so the
            # pair it judged is exported — with the parsed verdict, or
            # with the parse failure when the answer is unparseable
            # (the raise below is re-raised unchanged, so the run and
            # the recorded error stay byte-identical). Entirely
            # contained and inert unless a device has export
            # configured; freeform invocations export nothing.
            try:
                verdict = parse_bedrock_answer(answer)
            except Exception as parse_error:
                export_bedrock_sample(
                    export_context, node_id, invocation,
                    binding.get("parameters") or {}, answer,
                    parse_error=str(parse_error),
                    detection_id=detection_id,
                )
                raise
            export_bedrock_sample(
                export_context, node_id, invocation,
                binding.get("parameters") or {}, answer, verdict=verdict,
                detection_id=detection_id,
            )
            verdict["bedrock_text"] = answer
            # Nested per-node verdict keys (Requirement 4.1): the
            # anomaly verdict ALSO lands under
            # ``bedrock.{nodeId}.is_anomalous`` /
            # ``bedrock.{nodeId}.confidence`` beside the nested ``text``
            # (and ``detection_id`` when a Detection_Crop was
            # inspected), merged through the same nested-``bedrock``
            # mechanism freeform mode uses, so parallel inspections in
            # one run never overwrite each other. The FLAT
            # ``is_anomalous``/``confidence`` keys in ``verdict`` keep
            # today's last-writer-wins behavior byte-identical
            # (Requirements 4.1, 4.5, 7.1).
            nested_entry["is_anomalous"] = verdict["is_anomalous"]
            nested_entry["confidence"] = verdict["confidence"]
            verdict["bedrock"] = {node_id: nested_entry}
            result: Dict[str, Any] = verdict
        else:
            result = {
                "bedrock_text": answer,
                "bedrock": {node_id: nested_entry},
            }
        # bedrock-inspection-chain ``annotate: true`` on a legacy-format
        # node (design §3.6; default false → the crop-only behaviour
        # below, byte-identical): the overlay is drawn on the whole image
        # sent — the answer's ``objects`` boxes (none when the answer
        # carries no list) and, in anomaly mode, the OK/NOK verdict
        # banner — and its path is exposed as
        # ``bedrock.<nodeId>.annotated_image_path`` (what an ``s3_upload``
        # with ``source: annotated_image`` takes). Freeform mode has no
        # verdict: boxes only, no banner.
        if _bool_parameter(parameters.get("annotate"), False):
            objects = extract_defect_objects(answer or "")
            annotated_path = self._persist_annotated_frame(
                run_context, node_id, input_image, answer,
                objects=objects if objects is not None else [],
                verdict=(("fail" if result["is_anomalous"] else "pass")
                         if anomaly_mode else None))
            if annotated_path is not None:
                nested_entry["annotated_image_path"] = annotated_path
            return result
        # ADDITIVE (imts-triple-inspection-hmi Requirements 4.4, 4.12):
        # the Inspection's Annotated_Image, drawn from the answer's
        # Defect_Objects onto a copy of the crop. Runs AFTER the existing
        # parse and the result assembly, is entirely contained, and never
        # merges anything into the returned metadata — the metadata shape
        # stays byte-identical to today.
        self._persist_annotated_frame(
            run_context, node_id, crop_bytes, answer)
        return result

    def _run_inspection(
        self,
        binding: dict,
        work_dir: Optional[str],
        run_context: Optional[RunContext],
        export_context: Optional[ExportContext] = None,
    ) -> Dict[str, Any]:
        """The ``answer_format: inspection`` path (bedrock-inspection-
        chain): whole-frame; the frame read, the optional downscale, the
        configured reference files (``reference_payload_path``: one
        image, or a list of images and documents), the expected-count
        rule and the per-run prompt rendering happen BEFORE the Converse
        call (each a terminal pre-call failure); the call runs under the
        attempt/budget policy (:meth:`_invoke_with_policy`); the accepted
        answer is the structured verdict of ``parse_inspection_answer``;
        the OK/NOK overlay is drawn on the whole frame. Every failure
        goes through :meth:`_inspection_failure` (recorded, or raised,
        per ``on_error``). An invocation where an attempt returned text
        is exported as a tuning sample when export is configured
        (``export_context``)."""
        node_id = binding.get("nodeId")
        parameters = dict(binding.get("parameters") or {})
        capture_paths = binding.get("capturePaths") or {}
        record = (str(parameters.get("on_error") or BEDROCK_ON_ERROR_FAIL_RUN)
                  == BEDROCK_ON_ERROR_RECORD)
        fail_verdict = (str(parameters.get("error_verdict") or "")
                        == BEDROCK_ERROR_VERDICT_FAIL)
        model = str(parameters.get("model") or BEDROCK_DEFAULT_MODEL)
        box_scale = resolve_box_scale(parameters.get("box_scale"), model)
        # The error-path key set accumulates here: attempts/latency_ms
        # are overwritten once the loop ran; expected_count/input_* land
        # as soon as they are known (design §3.3 error body).
        entry: Dict[str, Any] = {
            "attempts": 0, "latency_ms": 0, "model": model,
            "box_scale": box_scale,
        }
        run_metadata: Dict[str, Any] = dict(
            (run_context.tag_values if run_context is not None else None)
            or {})

        def failure(message: str, answer_text: Optional[str] = None):
            return self._inspection_failure(
                node_id, message, run_context, entry=entry, record=record,
                fail_verdict=fail_verdict, answer_text=answer_text)

        # 1. The captured 'in' frame (whole-frame path only: the validator
        #    rejects crop_detection_index / a connected reference port).
        path = capture_paths.get("in")
        if not path:
            return failure(
                "no captured frame for the 'in' input (the port is not fed "
                "by any video source)")
        if work_dir:
            path = str(path).replace("{work_dir}", work_dir)
        try:
            with open(path, "rb") as frame_file:
                input_image = frame_file.read()
        except OSError as error:
            return failure(
                "could not read the captured 'in' frame from {0}: {1}".format(
                    path, error))
        input_path = path

        # 2. max_image_dimension > 0: downscale the bytes actually sent
        #    and keep them as a sibling artifact the s3_upload
        #    ``source: input_image`` can take.
        raw_max_dim = parameters.get("max_image_dimension")
        max_dim = None
        if raw_max_dim not in (None, 0, False, ""):
            max_dim, notice = resolve_max_image_dimension(raw_max_dim)
            if notice:
                logger.warning(
                    "Bedrock inference node '%s': %s", node_id, notice)
        if max_dim:
            try:
                sent_image = downscale_image_bytes(input_image, max_dim)
            except Exception as error:  # noqa: BLE001 - undecodable frame
                return failure(
                    "could not decode the captured 'in' frame from {0} for "
                    "downscaling: {1}".format(path, error))
            if sent_image is not input_image:
                # The sibling artifact is the only file holding the bytes
                # actually sent: when it could not be written (logged by
                # _persist_input_frame) ``input_image_path`` stays unset —
                # an ``s3_upload`` with ``source: input_image`` then skips
                # — instead of naming the full-resolution capture beside
                # the downscaled ``input_width``/``input_height``.
                input_path = self._persist_input_frame(
                    run_context, node_id, sent_image)
        else:
            sent_image = input_image
        dimensions = image_dimensions(sent_image)
        if dimensions is None:
            return failure(
                "could not decode the captured 'in' frame from {0}".format(
                    path))
        width, height = dimensions
        if input_path is not None:
            entry["input_image_path"] = input_path
        entry["input_width"] = width
        entry["input_height"] = height

        # 3. The configured reference files, every one loaded and
        #    prepared before the call, or none sent: a reference that
        #    cannot be loaded fails the node (never a single-image
        #    fallback). No reference configured: () and today's request.
        reference_error, references = self._inspection_references(
            node_id, parameters, run_context, max_dim)
        if reference_error is not None:
            return failure(reference_error)
        return self._run_inspection_call(
            node_id, parameters, run_metadata, sent_image, width, height,
            box_scale, entry, failure, run_context, references=references,
            export_context=export_context)

    def _run_inspection_call(
        self,
        node_id: Optional[str],
        parameters: Dict[str, Any],
        run_metadata: Dict[str, Any],
        sent_image: bytes,
        width: int,
        height: int,
        box_scale: str,
        entry: Dict[str, Any],
        failure: Callable[..., Dict[str, Any]],
        run_context: Optional[RunContext],
        references: Tuple[PreparedReference, ...] = (),
        export_context: Optional[ExportContext] = None,
    ) -> Dict[str, Any]:
        """Second half of :meth:`_run_inspection`: the expected-count rule,
        the per-run prompt rendering, the Converse call under the attempt
        policy, the tuning-sample export, the pixel-space boxes, the
        overlay and the metadata. The expected count and the rendering
        are the shared workflow_core steps the Portal's replay runs."""
        # 4. expected_count_path, resolved BEFORE the call by the one rule
        #    (list → len, non-bool int → itself, >= 1).
        try:
            expected_count = inspection_expected_count(
                parameters, run_metadata)
        except InspectionRequestError as error:
            return failure(str(error))
        if expected_count is not None:
            entry["expected_count"] = expected_count

        # 5. render_prompt: prompt and system_prompt rendered per run
        #    against the run metadata + the size of the image sent.
        try:
            invocation_parameters = render_inspection_parameters(
                parameters, run_metadata, (width, height))
        except InspectionRequestError as error:
            return failure(str(error))
        # An additional_model_request_fields value that is not a JSON
        # object (bedrock-additional-model-request-fields) is a terminal
        # pre-call failure like the rules above: recorded or raised per
        # on_error, with no Bedrock call. Checked on its own so every other
        # request-construction behaviour stays as it was.
        try:
            resolve_additional_model_request_fields(
                parameters.get(ADDITIONAL_MODEL_REQUEST_FIELDS_PARAMETER))
        except ValueError as error:
            return failure(str(error))
        invocation = build_bedrock_invocation(
            invocation_parameters, sent_image,
            references=[reference.as_file() for reference in references]
            or None)
        if references:
            # Recorded before the call, so a failed call records it too.
            entry["references"] = [
                reference.summary() for reference in references]
        if invocation.attachments and not _accepts_keyword(
                self._invoker, "attachments"):
            return failure(
                "the configured Bedrock invoker cannot send a list of "
                "reference files")

        # 6. The Converse call under the attempt/budget policy.
        outcome = self._invoke_with_policy(
            node_id, invocation, parameters,
            lambda text: parse_inspection_answer(
                text, expected_count, box_scale))
        entry["attempts"] = outcome["attempts"]
        entry["latency_ms"] = outcome["latency_ms"]
        # Sample_Export: one tuning sample when any attempt returned text,
        # accepted or malformed, BEFORE a failure is recorded or raised
        # (``on_error: fail_run`` raises after the export). Contained and
        # inert unless export is configured.
        self._export_inspection(
            export_context, node_id, invocation, parameters, outcome,
            (width, height), references, run_metadata)
        if outcome.get("parsed") is None:
            return failure(outcome["failure"], outcome.get("malformed_text"))
        parsed = outcome["parsed"]
        answer = outcome["answer"]

        # 7. Pixel-space boxes (box_scale) — clamping stays in the drawer.
        objects_px = [
            {
                "name": obj.get("name"), "qc": obj.get("qc"),
                "reason": obj.get("reason"),
                "bounding_box": scale_box_to_pixels(
                    obj["bounding_box"], box_scale, width, height),
            }
            for obj in parsed["objects"]
        ]
        # 8. The OK/NOK overlay on the whole frame sent.
        annotated_path = self._persist_annotated_frame(
            run_context, node_id, sent_image, answer,
            objects=objects_px, verdict=parsed["verdict"])
        # 9. Metadata: nested bedrock.<nodeId>.* plus the flat
        #    compatibility keys (is_anomalous = verdict is fail).
        verdict = parsed["verdict"]
        entry.update({
            "outcome": verdict, "verdict": verdict,
            "confidence": parsed["confidence"], "reason": parsed["reason"],
            "objects": parsed["objects"], "objects_px": objects_px,
            "text": answer,
        })
        if annotated_path is not None:
            entry["annotated_image_path"] = annotated_path
        return {
            "is_anomalous": verdict == "fail",
            "confidence": parsed["confidence"],
            "bedrock_text": answer,
            "bedrock": {node_id: entry},
        }

    def _invoke_with_policy(
        self,
        node_id: Optional[str],
        invocation: BedrockInvocation,
        parameters: Dict[str, Any],
        parse: Callable[[str], Dict[str, Any]],
    ) -> Dict[str, Any]:
        """The attempt/budget policy around ``self._invoker`` (design
        §3.5). ``attempts``/``attempt_timeout_s``/``budget_s`` all at
        their defaults → one call through the unchanged client (today's
        invoker arities); otherwise the invoker gets
        ``timeouts=(BEDROCK_CONNECT_TIMEOUT_SEC, attempt_timeout_s)`` and
        ``retries={"total_max_attempts": 1, "mode": "standard"}``. Attempt
        k >= 2 starts only while ``attempts`` allows and, with a budget,
        only if ``deadline - now >= attempt_timeout_s``. Terminal
        ``ClientError`` codes end the loop at once; everything else,
        including a malformed answer (``ValueError`` from ``parse``), is
        one failed attempt. Returns ``{"attempts", "latency_ms"}`` plus
        either ``"answer"``/``"parsed"`` (accepted) or ``"failure"`` (the
        text) and, when the last failure was a malformed answer, its
        ``"malformed_text"``.

        A list-form invocation (``invocation.attachments``) also passes
        ``attachments=`` to the invoker, which sends exactly those
        content blocks, and an invocation carrying model request fields
        passes ``additional_model_request_fields=``; every other
        invocation keeps today's call. Every attempt whose invoker
        returned a ``str`` (including ``""``) sets
        ``"last_text"`` to it and ``"last_parse_error"`` to the parser's
        message for it (without the ``malformed Bedrock answer: ``
        prefix), or ``None`` when it was accepted; a later attempt that
        raises leaves both as they are (the tuning sample export reads
        them)."""
        policy = resolve_attempt_policy(parameters)
        attempts, attempt_timeout_s, budget_s = policy
        default_policy = policy.is_default
        client_options: Dict[str, Any] = {} if default_policy else {
            "timeouts": (BEDROCK_CONNECT_TIMEOUT_SEC, attempt_timeout_s),
            "retries": {"total_max_attempts": 1, "mode": "standard"},
        }
        if invocation.attachments:
            # The list form only: the invoker sends the request built.
            client_options["attachments"] = invocation.attachments
        client_options.update(_request_fields_kwargs(invocation))
        invoker_args = (
            invocation.model, invocation.prompt,
            [(label, data) for label, data in invocation.images],
            invocation.region, invocation.max_tokens,
        )
        if invocation.system_prompt is not None:
            invoker_args = invoker_args + (invocation.system_prompt,)
        started = self._clock()
        deadline = started + budget_s if budget_s > 0 else None
        outcome: Dict[str, Any] = {"attempts": 0, "latency_ms": 0}
        attempt = 0
        while True:
            attempt += 1
            outcome["attempts"] = attempt
            outcome.pop("malformed_text", None)
            terminal = False
            try:
                answer = self._invoker(*invoker_args, **client_options)
            except Exception as error:  # noqa: BLE001 - classified below
                outcome["failure"] = "{0}: {1}".format(
                    type(error).__name__, error)[:300]
                terminal = is_terminal_bedrock_error(error)
            else:
                returned_text = isinstance(answer, str)
                if returned_text:
                    outcome["last_text"] = answer
                    outcome["last_parse_error"] = None
                try:
                    parsed = parse(answer)
                except ValueError as error:
                    outcome["failure"] = "malformed Bedrock answer: {0}".format(
                        error)
                    outcome["malformed_text"] = answer
                    if returned_text:
                        outcome["last_parse_error"] = str(error)
                else:
                    outcome["answer"] = answer
                    outcome["parsed"] = parsed
                    outcome.pop("failure", None)
                    break
            logger.warning(
                "Bedrock inference node '%s': attempt %d of %d failed: %s",
                node_id, attempt, attempts, outcome["failure"])
            if terminal or attempt >= attempts:
                break
            if deadline is not None and (
                    deadline - self._clock() < attempt_timeout_s):
                logger.warning(
                    "Bedrock inference node '%s': budget of %d s leaves no "
                    "room for attempt %d (attempt timeout %d s)",
                    node_id, budget_s, attempt + 1, attempt_timeout_s)
                break
        outcome["latency_ms"] = int(round((self._clock() - started) * 1000.0))
        return outcome

    def _inspection_failure(
        self,
        node_id: Optional[str],
        message: str,
        run_context: Optional[RunContext],
        entry: Dict[str, Any],
        record: bool,
        fail_verdict: bool,
        answer_text: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Every failure of the inspection path. ``on_error: fail_run``
        (``record`` False) raises :class:`BedrockInferenceError` as the
        legacy path does; ``record`` returns the recorded outcome through
        :meth:`_recorded_error`: ``outcome: "error"`` plus the accumulated
        ``entry`` keys and either the ``error`` text (``error_verdict:
        error``) or ``verdict: "fail"``, ``confidence: 0.0``, ``reason``
        with the flat ``is_anomalous: True`` / ``confidence: 0.0``
        (``error_verdict: fail`` — the only path that writes the flat
        keys). ``text`` / flat ``bedrock_text`` are written only when a
        malformed answer text was received. Never ``verdict``/``objects``/
        ``annotated_image_path`` on the ``error`` body."""
        if not record:
            raise BedrockInferenceError(
                node_id,
                "Bedrock inference node '{0}' failed: {1}".format(
                    node_id, message))
        nested = dict(entry)
        nested["outcome"] = "error"
        flat: Dict[str, Any] = {}
        if fail_verdict:
            nested["verdict"] = "fail"
            nested["confidence"] = 0.0
            nested["reason"] = message
            flat["is_anomalous"] = True
            flat["confidence"] = 0.0
        else:
            nested["error"] = message
        if answer_text is not None:
            nested["text"] = answer_text
            flat["bedrock_text"] = answer_text
        return self._recorded_error(
            node_id, message, run_context, entry=nested, flat=flat)

    def _recorded_error(
        self,
        node_id: Optional[str],
        message: str,
        run_context: Optional[RunContext],
        entry: Optional[Dict[str, Any]] = None,
        flat: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Record a per-node error outcome and return the result dict
        (Requirements 2.4, 4.2).

        The error lands at ``bedrock.{nodeId}.error`` through the
        existing nested-``bedrock`` merge in :meth:`process` and on the
        run's node status (gating semantics identical to a failed
        condition: the node is marked failed, its downstream outputs are
        gated, and the run and the sibling bindings proceed — this path
        NEVER raises ``BedrockInferenceError``).

        ``entry`` / ``flat`` (bedrock-inspection-chain; default None →
        today's ``{"error": message}`` entry, byte-identical) replace the
        nested entry and add flat result keys for the inspection path's
        error bodies (:meth:`_inspection_failure`)."""
        logger.error("Bedrock inference recorded error: %s", message)
        if run_context is not None and run_context.node_status is not None:
            try:
                run_context.node_status.mark_failure(node_id, message)
            except Exception:  # noqa: BLE001 - recording is best-effort
                logger.debug(
                    "Could not record the node status failure for node %s",
                    node_id, exc_info=True,
                )
        result: Dict[str, Any] = dict(flat or {})
        result["bedrock"] = {
            node_id: {"error": message} if entry is None else entry}
        return result

    def _payload_reference(
        self,
        node_id: Optional[str],
        parameters: Dict[str, Any],
        run_context: Optional[RunContext],
    ) -> Tuple[Optional[str], Optional[bytes]]:
        """Resolve the binding's ``reference_payload_path`` to
        reference-image bytes on the legacy path: ``(error_message,
        reference_bytes)`` (Requirements 3.2, 3.3, 3.4, 3.7).

        The value is read as a reference list first: several lines, a
        document or a malformed ``upload://`` line are refused before any
        fetch (a list form is inspection-only). The one line is then:

        - a dotted path (payload reference): it resolves against the
          run's Trigger_Context ``payload_json``
          (``tag_values["trigger"]["payload_json"]``) and the resolved
          value fetches/decodes through :mod:`workflow_engine.payload_fetch`;
          the bytes are returned unchanged, exactly as before;
        - a typed URI (``file://``, ``s3://``, ``http(s)://``) or an
          uploaded file (``upload://``): it is fetched or read directly,
          and prepared by :func:`prepare_reference_image` without a size
          cap, so the image block's ``jpeg`` declaration holds.

        URI fetches are gated by the binding's newline-separated
        ``allowed_uri_prefixes``. On success the error message is
        ``None``. On ANY failure the error message is set naming the
        node and the reason and the caller records it — never raises,
        never falls back to single-image inference (Requirement 3.5,
        design Property 4). Only the source string (the redacted URI,
        the upload line or ``"base64 payload data"``) is ever logged —
        never the decoded bytes (Requirement 3.8)."""
        specs = parse_reference_list(parameters.get("reference_payload_path"))
        if not specs:
            # A non-string value: read as a dotted path, as before.
            message, _, data, _ = self._payload_line_reference(
                node_id,
                str(parameters.get("reference_payload_path") or "").strip(),
                parameters, run_context)
            return message, data
        problems = reference_list_problems(
            specs, parameters.get("answer_format"))
        if problems:
            return problems[0], None
        spec = specs[0]
        if not spec.static:
            message, _, data, _ = self._payload_line_reference(
                node_id, spec.text, parameters, run_context)
            return message, data
        reason, data, source = self._resolve_reference(
            node_id, spec, parameters, run_context, {})
        if reason is not None:
            return (
                "Bedrock inference node '{0}' could not load its reference "
                "image: {1}".format(node_id, reason),
                None)
        try:
            prepared, _, _ = prepare_reference_image(data, None)
        except Exception as error:  # noqa: BLE001 - recorded by the caller
            return (
                "Bedrock inference node '{0}' could not prepare its "
                "reference image from {1}: {2}: {3}".format(
                    node_id, source, type(error).__name__, error),
                None)
        return None, prepared

    def _payload_line_reference(
        self,
        node_id: Optional[str],
        dotted_path: str,
        parameters: Dict[str, Any],
        run_context: Optional[RunContext],
    ) -> Tuple[Optional[str], Optional[str], Optional[bytes], Optional[str]]:
        """One payload reference line (a dotted path into the trigger
        payload): the Payload_Reference flow, byte for byte. Returns
        ``(message, reason, data, source)``: on failure ``message`` is the
        legacy path's recorded text and ``reason`` the same failure
        without the node prefix; on success both are ``None``, ``data``
        holds the fetched bytes, unchanged, and ``source`` describes the
        resolved value."""
        trigger = None
        if run_context is not None and isinstance(
            run_context.tag_values, dict
        ):
            trigger = run_context.tag_values.get("trigger")
        payload_json = (
            trigger.get("payload_json") if isinstance(trigger, dict)
            else None
        )
        if payload_json is None:
            # Distinguish "no trigger payload at all" from "the payload
            # arrived but is not parseable JSON" — the latter is what a
            # publisher emitting Unicode whitespace (e.g. non-breaking
            # spaces from a console paste) produces, and the generic
            # message sent a debugging session down the wrong path.
            raw_payload = (
                trigger.get("payload") if isinstance(trigger, dict) else None
            )
            if isinstance(raw_payload, str) and raw_payload.strip():
                reason = (
                    "requested reference_payload_path '{0}' but the trigger "
                    "payload is not parseable JSON (payload_json is None); "
                    "check the publisher's JSON — JSON allows only space, "
                    "tab, CR and LF as whitespace, so indentation made of "
                    "non-breaking spaces is rejected".format(dotted_path))
            else:
                reason = (
                    "requested reference_payload_path '{0}' but the run has "
                    "no trigger payload_json to resolve it against".format(
                        dotted_path))
            return (
                "Bedrock inference node '{0}' {1}".format(node_id, reason),
                reason, None, None)
        allowed_prefixes = _allowed_uri_prefixes(parameters)
        try:
            value = resolve_payload_path(payload_json, dotted_path)
            source = describe_reference_source(value)
            # The run log records the resolved source string — the URI
            # or "base64 payload data" — never the decoded bytes
            # (Requirement 3.8).
            logger.info(
                "Bedrock inference node '%s': resolving Payload_Reference "
                "'%s' from %s", node_id, dotted_path, source)
            data = fetch_reference_bytes(value, allowed_prefixes)
        except Exception as e:  # noqa: BLE001 - contained per Req. 3.5
            return (
                "Bedrock inference node '{0}' could not load its "
                "Payload_Reference: {1}".format(node_id, e),
                str(e), None, None)
        return None, None, data, source

    @staticmethod
    def _log_reference_load(
        node_id: Optional[str],
        display: str,
        position: Optional[Tuple[int, int]],
    ) -> None:
        """The INFO line before a reference is fetched or read: "loading
        its reference image" in the single-image form, "loading reference
        n of N" in a list. ``display`` is redacted (never bytes)."""
        if position is None:
            logger.info(
                "Bedrock inference node '%s': loading its reference image "
                "from %s", node_id, display)
        else:
            logger.info(
                "Bedrock inference node '%s': loading reference %d of %d "
                "from %s", node_id, position[0], position[1], display)

    def _resolve_reference(
        self,
        node_id: Optional[str],
        spec: Any,
        parameters: Dict[str, Any],
        run_context: Optional[RunContext],
        manifest_cache: Dict[str, Any],
        position: Optional[Tuple[int, int]] = None,
    ) -> Tuple[Optional[str], Optional[bytes], Optional[str]]:
        """``(reason, bytes, source)`` of one image reference line
        ``spec``; ``reason`` is the bare failure text, without any node
        prefix, or ``None``. Shared by the legacy and inspection paths.

        - uploaded line: :func:`read_packaged_reference` against the
          run's workflow package, then the image check; ``source`` is the
          line itself;
        - typed URI: :func:`fetch_reference_bytes` with the node's
          ``allowed_uri_prefixes``; ``source`` is the redacted URI;
        - payload path: the Payload_Reference flow, byte-identical;
          ``source`` describes the resolved value.

        ``position`` ``(n, N)`` names a list entry in the INFO line."""
        display = _reference_display(spec)
        if spec.static or position is not None:
            self._log_reference_load(node_id, display, position)
        if spec.uploaded:
            try:
                data = self._read_uploaded_reference(
                    spec, run_context, manifest_cache, MAX_REFERENCE_BYTES)
                _validate_image(spec.text, data)
            except Exception as error:  # noqa: BLE001 - recorded by the caller
                return str(error), None, spec.text
            return None, data, spec.text
        if spec.static:
            try:
                data = fetch_reference_bytes(
                    spec.text, _allowed_uri_prefixes(parameters))
            except Exception as error:  # noqa: BLE001 - recorded by the caller
                return str(error), None, display
            return None, data, display
        _, reason, data, source = self._payload_line_reference(
            node_id, spec.text, parameters, run_context)
        return reason, data, source

    def _read_uploaded_reference(
        self,
        spec: Any,
        run_context: Optional[RunContext],
        manifest_cache: Dict[str, Any],
        max_bytes: int,
    ) -> bytes:
        """The verified bytes of an ``upload://`` line from the run's
        workflow version directory. ``manifest.json`` is read once per
        call (``manifest_cache``) and only for an upload line; nothing is
        cached across runs. Raises :class:`PayloadReferenceError`."""
        artifact_path = (
            run_context.artifact_path if run_context is not None else None)
        manifest = None
        if artifact_path:
            if "manifest" not in manifest_cache:
                manifest_cache["manifest"] = self._read_package_manifest(
                    artifact_path)
            manifest = manifest_cache["manifest"]
        return read_packaged_reference(
            artifact_path, spec.upload_name, manifest, max_bytes)

    @staticmethod
    def _read_package_manifest(artifact_path: str) -> Optional[Dict[str, Any]]:
        """The version directory's ``manifest.json`` object, or ``None``
        when it cannot be read or is not an object."""
        try:
            with open(os.path.join(artifact_path, PACKAGE_MANIFEST_FILE),
                      "r", encoding="utf-8") as handle:
                document = json.load(handle)
        except Exception:  # noqa: BLE001 - "unreadable" is the answer
            logger.debug(
                "Could not read the workflow package manifest in %s",
                artifact_path, exc_info=True)
            return None
        return document if isinstance(document, dict) else None

    def _inspection_references(
        self,
        node_id: Optional[str],
        parameters: Dict[str, Any],
        run_context: Optional[RunContext],
        max_dim: Optional[int],
    ) -> Tuple[Optional[str], Tuple[PreparedReference, ...]]:
        """``(error, prepared)``: the inspection path's configured
        reference files (``reference_payload_path``, one per line).

        No reference configured: ``(None, ())`` and today's request. The
        statically known problems (a count over a Converse limit, a
        malformed upload line) fail before any file is read. Then every
        reference is loaded in list order, on every run: an image is
        resolved, prepared (:func:`prepare_reference_image`, capped at
        ``max_dim``) and checked as sent; a document is fetched or read
        and checked. The first failure ends the loading (later files are
        never opened) and is the node's error, without a node prefix.
        Every image sent is persisted verbatim (port ``reference``, or
        ``reference_{n}`` in a list); documents are not persisted."""
        specs = parse_reference_list(parameters.get("reference_payload_path"))
        if not specs:
            return None, ()
        problems = reference_list_problems(specs, ANSWER_FORMAT_INSPECTION)
        if problems:
            return problems[0], ()
        single = len(specs) == 1 and specs[0].kind == KIND_IMAGE
        total = len(specs)
        manifest_cache: Dict[str, Any] = {}
        prepared: List[PreparedReference] = []
        for spec in specs:
            position = None if single else (spec.index, total)
            if spec.kind == KIND_DOCUMENT:
                reason, reference = self._load_reference_document(
                    node_id, spec, parameters, run_context, manifest_cache,
                    position)
            else:
                reason, reference = self._load_reference_image(
                    node_id, spec, parameters, run_context, manifest_cache,
                    max_dim, position)
            if reason is not None:
                if single:
                    return (
                        "could not load its reference image: {0}".format(
                            reason), ())
                return (
                    "could not load reference {0} of {1} ({2}): {3}".format(
                        spec.index, total, _reference_display(spec), reason),
                    ())
            limit_error = _sent_image_problem(reference, single)
            if limit_error is not None:
                return limit_error, ()
            prepared.append(reference)
        for reference in prepared:
            if reference.kind == KIND_IMAGE:
                self._persist_sent_reference_frame(
                    run_context, node_id,
                    "reference" if single
                    else "reference_{0}".format(reference.index),
                    reference.data)
        return None, tuple(prepared)

    def _load_reference_image(
        self,
        node_id: Optional[str],
        spec: Any,
        parameters: Dict[str, Any],
        run_context: Optional[RunContext],
        manifest_cache: Dict[str, Any],
        max_dim: Optional[int],
        position: Optional[Tuple[int, int]],
    ) -> Tuple[Optional[str], Optional[PreparedReference]]:
        """``(reason, prepared)`` of one image reference of the
        inspection path: resolved, then prepared for sending."""
        reason, data, source = self._resolve_reference(
            node_id, spec, parameters, run_context, manifest_cache, position)
        if reason is not None:
            return reason, None
        try:
            sent, transform, (width, height) = prepare_reference_image(
                data, max_dim)
        except Exception as error:  # noqa: BLE001 - a pre-call failure
            return (
                "could not prepare the image: {0}: {1}".format(
                    type(error).__name__, error), None)
        return None, PreparedReference(
            index=spec.index, label=spec.label, kind=KIND_IMAGE,
            format=BEDROCK_IMAGE_FORMAT, data=sent, source=source,
            source_sha256=hashlib.sha256(data).hexdigest(),
            transform=transform, width=width, height=height)

    def _load_reference_document(
        self,
        node_id: Optional[str],
        spec: Any,
        parameters: Dict[str, Any],
        run_context: Optional[RunContext],
        manifest_cache: Dict[str, Any],
        position: Optional[Tuple[int, int]],
    ) -> Tuple[Optional[str], Optional[PreparedReference]]:
        """``(reason, prepared)`` of one document reference: a typed URI
        through :func:`fetch_reference_document`, an uploaded file from
        the workflow package, each checked for its format and sent
        unchanged."""
        display = _reference_display(spec)
        self._log_reference_load(node_id, display, position)
        try:
            if spec.uploaded:
                data = self._read_uploaded_reference(
                    spec, run_context, manifest_cache, MAX_DOCUMENT_BYTES)
                _validate_document(spec.text, spec.format, data)
            else:
                data = fetch_reference_document(
                    spec.text, spec.format, _allowed_uri_prefixes(parameters))
        except Exception as error:  # noqa: BLE001 - recorded by the caller
            return str(error), None
        return None, PreparedReference(
            index=spec.index, label=spec.label, kind=KIND_DOCUMENT,
            format=spec.format, data=data, source=display,
            source_sha256=hashlib.sha256(data).hexdigest())

    @staticmethod
    def _persist_sent_reference_frame(
        run_context: Optional[RunContext],
        node_id: Optional[str],
        port: str,
        data: bytes,
    ) -> None:
        """Persist a reference image the inspection path sends, verbatim,
        as ``{capture_id}.node.{safeNodeId}.{port}.jpg`` beside the run's
        other node artifacts. Contained: a missing output_dir/capture_id
        writes nothing, and a write failure is logged and never affects
        the inspection."""
        try:
            output_dir = run_context.output_dir if run_context else None
            capture_id = run_context.capture_id if run_context else None
            if not output_dir or not capture_id:
                return
            path = os.path.join(
                output_dir,
                SENT_REFERENCE_ARTIFACT_TEMPLATE.format(
                    capture_id=capture_id,
                    safe_node_id=sanitize_node_id_for_artifact(node_id),
                    port=port,
                ),
            )
            with open(path, "wb") as frame_file:
                frame_file.write(data)
        except Exception:  # noqa: BLE001 - contained; never affects the run
            logger.warning(
                "Bedrock inference node '%s': could not persist the "
                "reference image it sends (%s); the inspection proceeds on "
                "the bytes in memory", node_id, port, exc_info=True)

    @staticmethod
    def _export_inspection(
        export_context: Optional[ExportContext],
        node_id: Optional[str],
        invocation: BedrockInvocation,
        parameters: Dict[str, Any],
        outcome: Dict[str, Any],
        input_size: Tuple[int, int],
        references: Tuple[PreparedReference, ...],
        run_metadata: Dict[str, Any],
    ) -> None:
        """Hand the invocation to Sample_Export when an attempt returned
        text: the accepted answer and its verdict, else the last text
        with its parse error. No text, no sample. Contained."""
        try:
            if outcome.get("parsed") is not None:
                export_inspection_sample(
                    export_context, node_id, invocation, parameters,
                    outcome.get("answer"), parsed=outcome["parsed"],
                    input_size=input_size, references=references,
                    metadata=run_metadata)
            elif outcome.get("last_text") is not None:
                export_inspection_sample(
                    export_context, node_id, invocation, parameters,
                    outcome["last_text"],
                    parse_error=outcome.get("last_parse_error"),
                    input_size=input_size, references=references,
                    metadata=run_metadata)
        except Exception:  # noqa: BLE001 - export never touches the run
            logger.debug(
                "Tuning sample export skipped for bedrock node %s; the run "
                "is unaffected", node_id, exc_info=True)

    def _detection_crop(
        self,
        node_id: Optional[str],
        parameters: Dict[str, Any],
        capture_paths: Dict[str, Any],
        work_dir: Optional[str],
        run_context: Optional[RunContext],
    ) -> Tuple[Optional[str], Optional[str], Optional[bytes]]:
        """Resolve the binding's ``crop_detection_index`` to a
        Detection_Crop: ``(error_message, detection_id, crop_bytes)``
        (Requirements 2.2-2.6).

        On success the error message is ``None`` and the crop bytes are
        the re-encoded JPEG slice of the captured 'in' frame, already
        persisted as a run artifact. On ANY failure the error message is
        set (naming the node and, where applicable, the requested index
        and the available detection count) and the caller records it —
        never raises, never falls back to the whole frame."""
        detections = None
        if run_context is not None and isinstance(
            run_context.tag_values, dict
        ):
            detections = run_context.tag_values.get(METADATA_KEY_DETECTIONS)
        available = len(detections) if isinstance(detections, list) else 0
        raw_index = parameters.get("crop_detection_index")
        try:
            index = int(str(raw_index).strip())
        except (TypeError, ValueError):
            return (
                "Bedrock inference node '{0}' has an invalid "
                "crop_detection_index {1!r} (expected an integer >= 0); "
                "{2} detection(s) available".format(
                    node_id, raw_index, available),
                None, None)
        if not isinstance(detections, list):
            return (
                "Bedrock inference node '{0}' requested "
                "crop_detection_index {1} but the run has no "
                "Detection_List (0 detections available)".format(
                    node_id, index),
                None, None)
        if index < 0 or index >= available:
            return (
                "Bedrock inference node '{0}' requested "
                "crop_detection_index {1} but only {2} detection(s) are "
                "available".format(node_id, index, available),
                None, None)
        entry = detections[index]
        try:
            detection_id = str(entry["id"])
            box = (
                float(entry["x_min"]), float(entry["y_min"]),
                float(entry["x_max"]), float(entry["y_max"]),
            )
        except (TypeError, KeyError, ValueError):
            return (
                "Bedrock inference node '{0}': Detection_List entry {1} "
                "of {2} is malformed (missing id or bounding box): "
                "{3!r}".format(node_id, index, available, entry),
                None, None)

        # The captured 'in' frame: on the crop path its absence is a
        # recorded error, not a raise (a graph without a capture node
        # lands no captured .jpg on disk — the run must proceed).
        path = capture_paths.get("in")
        if not path:
            return (
                "Bedrock inference node '{0}' requested "
                "crop_detection_index {1} but has no captured frame for "
                "its 'in' input (the port is not fed by any video "
                "source)".format(node_id, index),
                None, None)
        if work_dir:
            path = path.replace("{work_dir}", work_dir)
        try:
            import cv2  # lazy: keeps this module importable everywhere
        except Exception:  # noqa: BLE001 - contained per Requirement 2.4
            return (
                "Bedrock inference node '{0}' could not produce the "
                "Detection_Crop: cv2 is unavailable".format(node_id),
                None, None)
        frame = cv2.imread(path)
        if frame is None:
            return (
                "Bedrock inference node '{0}' could not read or decode "
                "the captured 'in' frame from {1} for the "
                "Detection_Crop".format(node_id, path),
                None, None)
        frame_height, frame_width = frame.shape[:2]

        source_dimensions = None
        if run_context is not None:
            source_dimensions = _capture_record_source_dimensions(
                run_context.output_dir, run_context.capture_id)
        margin_raw = parameters.get("crop_margin_percent")
        try:
            margin = float(margin_raw) if margin_raw is not None else 0.0
        except (TypeError, ValueError):
            logger.warning(
                "Bedrock inference node '%s': invalid crop_margin_percent "
                "%r; using 0", node_id, margin_raw)
            margin = 0.0
        crop_box = compute_crop_box(
            box, frame_width, frame_height, margin, source_dimensions)
        if crop_box is None:
            return (
                "Bedrock inference node '{0}': detection {1} (index {2}, "
                "box [{3}, {4}, {5}, {6}]) yields an empty crop within "
                "the {7}x{8} captured frame".format(
                    node_id, detection_id, index,
                    box[0], box[1], box[2], box[3],
                    frame_width, frame_height),
                None, None)
        x0, y0, x1, y1 = crop_box
        ok, encoded = cv2.imencode(
            ".jpg", frame[y0:y1, x0:x1],
            [int(cv2.IMWRITE_JPEG_QUALITY), CROP_JPEG_QUALITY])
        if not ok:
            return (
                "Bedrock inference node '{0}' could not re-encode the "
                "Detection_Crop for detection {1}".format(
                    node_id, detection_id),
                None, None)
        crop_bytes = bytes(encoded.tobytes())
        self._persist_crop(node_id, detection_id, crop_bytes, run_context)
        self._persist_original_frame(run_context, node_id, crop_bytes)
        return None, detection_id, crop_bytes

    @staticmethod
    def _persist_crop(
        node_id: Optional[str],
        detection_id: str,
        crop_bytes: bytes,
        run_context: Optional[RunContext],
    ) -> None:
        """Persist the Detection_Crop as
        ``{output_dir}/{capture_id}.crop.{detection_id}.jpg`` alongside
        the existing captured frames (Requirement 2.5).

        Best-effort: a missing output_dir/capture_id or a write failure
        is logged and never affects the inspection outcome."""
        output_dir = run_context.output_dir if run_context else None
        capture_id = run_context.capture_id if run_context else None
        if not output_dir or not capture_id:
            logger.warning(
                "Bedrock inference node '%s': no output_dir/capture_id in "
                "the run context; the Detection_Crop for detection %s was "
                "not persisted", node_id, detection_id)
            return
        path = os.path.join(
            output_dir,
            CROP_ARTIFACT_TEMPLATE.format(
                capture_id=capture_id, detection_id=detection_id),
        )
        try:
            with open(path, "wb") as crop_file:
                crop_file.write(crop_bytes)
        except OSError:
            logger.warning(
                "Bedrock inference node '%s': could not persist the "
                "Detection_Crop at %s", node_id, path, exc_info=True)

    @staticmethod
    def _persist_original_frame(
        run_context: Optional[RunContext],
        node_id: Optional[str],
        crop_bytes: Optional[bytes],
    ) -> None:
        """ADDITIVE (imts-triple-inspection-hmi Requirement 4.4): beside
        the existing ``{capture_id}.crop.{detection_id}.jpg`` artifact,
        persist the exact crop bytes sent to Bedrock as
        ``{capture_id}.node.{sanitizedNodeId}.original.jpg`` — the
        Inspection's Original_Image.

        Called at crop time (beside :meth:`_persist_crop`). The node id
        is sanitized with the executor's ``_UNSAFE_NODE_ID_CHARS``
        discipline, so the filename parses back to the same
        (``nodeId``, ``port``) pair ``run_artifacts.list_node_images``
        reports: filename-pattern compatibility alone makes the new
        ``original`` port listable in ``GET .../results`` and servable by
        ``GET .../node-image`` with zero LocalServer changes.

        Entirely best-effort in the
        ``pipeline_executor._persist_node_frames`` containment style: a
        missing output_dir/capture_id, empty bytes, or any write failure
        is logged and swallowed — the run status, the node outcome, and
        the ``is_anomalous``/``confidence`` metadata merge are
        untouched."""
        try:
            output_dir = run_context.output_dir if run_context else None
            capture_id = run_context.capture_id if run_context else None
            if not output_dir or not capture_id or not crop_bytes:
                logger.debug(
                    "Bedrock inference node '%s': no output_dir/capture_id "
                    "or no crop bytes; the Inspection's Original_Image was "
                    "not persisted", node_id)
                return
            path = os.path.join(
                output_dir,
                ORIGINAL_FRAME_ARTIFACT_TEMPLATE.format(
                    capture_id=capture_id,
                    safe_node_id=sanitize_node_id_for_artifact(node_id),
                ),
            )
            with open(path, "wb") as frame_file:
                frame_file.write(crop_bytes)
        except Exception:  # noqa: BLE001 - contained; never affects the run
            logger.warning(
                "Bedrock inference node '%s': could not persist the "
                "Inspection's Original_Image; the inspection outcome and "
                "the run status are unaffected", node_id, exc_info=True)

    @staticmethod
    def _persist_reference_frame(
        run_context: Optional[RunContext],
        node_id: Optional[str],
        reference_bytes: Optional[bytes],
    ) -> None:
        """ADDITIVE (hmi-payload-reference-visibility): persist the
        payload-sourced Reference_Image as
        ``{capture_id}.node.{sanitizedNodeId}.reference.jpg`` — the image
        the Bedrock node compared the Detection_Crop against.

        Called immediately after the reference bytes are resolved from
        the trigger payload, so the artifact exists no matter what the
        model answers: the HMI can then show the operator what was being
        compared even when the answer carries no Defect_Objects and no
        Annotated_Image is produced.

        The bytes are re-encoded to JPEG so the artifact's content
        matches the ``.jpg`` name the node-image route serves it under
        (payload references are frequently PNG). A payload image that
        cannot be decoded is skipped rather than written under a
        misleading name.

        Entirely best-effort in the ``_persist_annotated_frame``
        containment style: a missing output_dir/capture_id, empty bytes,
        an undecodable image, or any write failure is logged and
        swallowed — the run status, the node outcome, and the recorded
        metadata are untouched."""
        try:
            output_dir = run_context.output_dir if run_context else None
            capture_id = run_context.capture_id if run_context else None
            if not output_dir or not capture_id or not reference_bytes:
                logger.debug(
                    "Bedrock inference node '%s': no output_dir/capture_id "
                    "or no reference bytes; the Inspection's "
                    "Reference_Image was not persisted", node_id)
                return

            import cv2
            import numpy as np

            frame = cv2.imdecode(
                np.frombuffer(reference_bytes, dtype=np.uint8),
                cv2.IMREAD_COLOR)
            if frame is None:
                logger.warning(
                    "Bedrock inference node '%s': could not decode the "
                    "payload reference image; the Inspection's "
                    "Reference_Image was not persisted", node_id)
                return
            ok, encoded = cv2.imencode(
                ".jpg", frame,
                [int(cv2.IMWRITE_JPEG_QUALITY), CROP_JPEG_QUALITY])
            if not ok:
                logger.warning(
                    "Bedrock inference node '%s': could not encode the "
                    "Inspection's Reference_Image", node_id)
                return
            path = os.path.join(
                output_dir,
                REFERENCE_FRAME_ARTIFACT_TEMPLATE.format(
                    capture_id=capture_id,
                    safe_node_id=sanitize_node_id_for_artifact(node_id),
                ),
            )
            with open(path, "wb") as frame_file:
                frame_file.write(bytes(encoded.tobytes()))
            logger.debug(
                "Bedrock inference node '%s': persisted the Inspection's "
                "Reference_Image from the trigger payload", node_id)
        except Exception:  # noqa: BLE001 - contained; never affects the run
            logger.warning(
                "Bedrock inference node '%s': could not persist the "
                "Inspection's Reference_Image; the inspection outcome and "
                "the run status are unaffected", node_id, exc_info=True)

    @staticmethod
    def _persist_input_frame(
        run_context: Optional[RunContext],
        node_id: Optional[str],
        sent_bytes: bytes,
    ) -> Optional[str]:
        """bedrock-inspection-chain: persist the downscaled bytes actually
        sent to Bedrock as ``{capture_id}.node.{safeNodeId}.input.jpg``
        beside the run's other node artifacts and return the path, or
        ``None`` (no output_dir/capture_id, or a write failure — logged,
        never affecting the inspection)."""
        try:
            output_dir = run_context.output_dir if run_context else None
            capture_id = run_context.capture_id if run_context else None
            if not output_dir or not capture_id:
                return None
            path = os.path.join(
                output_dir,
                INPUT_FRAME_ARTIFACT_TEMPLATE.format(
                    capture_id=capture_id,
                    safe_node_id=sanitize_node_id_for_artifact(node_id),
                ),
            )
            with open(path, "wb") as frame_file:
                frame_file.write(sent_bytes)
            return path
        except Exception:  # noqa: BLE001 - contained; never affects the run
            logger.warning(
                "Bedrock inference node '%s': could not persist the "
                "downscaled input image; the inspection proceeds on the "
                "bytes in memory", node_id, exc_info=True)
            return None

    @staticmethod
    def _persist_annotated_frame(
        run_context: Optional[RunContext],
        node_id: Optional[str],
        crop_bytes: Optional[bytes],
        answer_text: Optional[str],
        objects: Optional[List[Any]] = None,
        verdict: Optional[str] = None,
    ) -> Optional[str]:
        """ADDITIVE (imts-triple-inspection-hmi Requirements 4.4, 4.12):
        persist the Inspection's Annotated_Image as
        ``{capture_id}.node.{sanitizedNodeId}.annotated.jpg`` — the crop
        sent to Bedrock with the answer's Defect_Object boxes drawn on
        it. Returns the written path (bedrock-inspection-chain; ``None``
        whenever nothing was written — legacy callers ignore it).

        ``objects`` / ``verdict`` (bedrock-inspection-chain; default None
        → the legacy crop-only behaviour below, byte-identical): the
        inspection path passes the whole frame it sent, its pixel-space
        ``objects_px`` list (so no extraction from the answer text) and
        the verdict, which :func:`draw_verdict_banner` writes after the
        boxes — also for ``objects: []`` and after a box-drawing failure.

        Called after the Bedrock invocation returns and after the
        existing ``is_anomalous``/``confidence`` parse, once the answer
        text is available. The answer's ``objects`` list is extracted
        tolerantly (:func:`extract_defect_objects`); the extraction is
        purely additive and never affects the existing parse or its
        failure behavior, and the parsed list is deliberately NOT merged
        into run metadata (the raw answer is already recorded at
        ``bedrock.{nodeId}.text``, so the metadata shape stays
        byte-identical to today).

        IF the answer yields no parseable ``objects`` list, nothing is
        persisted — the HMI then shows its no-annotated-image
        placeholder (Requirement 4.10). A parseable but empty
        ``objects: []`` list persists the crop unchanged with zero boxes
        (a clean part).

        Entirely best-effort in the
        ``pipeline_executor._persist_node_frames`` containment style: a
        missing output_dir/capture_id, an undecodable crop, a cv2 or
        write failure — anything at all — is logged and swallowed, never
        affecting the run status, the node outcome, or the
        ``is_anomalous``/``confidence`` metadata merge."""
        try:
            output_dir = run_context.output_dir if run_context else None
            capture_id = run_context.capture_id if run_context else None
            if not output_dir or not capture_id or not crop_bytes:
                logger.debug(
                    "Bedrock inference node '%s': no output_dir/capture_id "
                    "or no crop bytes; the Inspection's Annotated_Image "
                    "was not persisted", node_id)
                return None
            if objects is None:
                objects = extract_defect_objects(answer_text or "")
            if objects is None:
                # No parseable ``objects`` list: no Annotated_Image is
                # produced for this Inspection (Requirements 4.10, 4.12).
                logger.debug(
                    "Bedrock inference node '%s': the answer carries no "
                    "parseable objects list; no Annotated_Image was "
                    "persisted", node_id)
                return None

            import cv2
            import numpy as np

            frame = cv2.imdecode(
                np.frombuffer(crop_bytes, dtype=np.uint8),
                cv2.IMREAD_COLOR)
            if frame is None:
                logger.warning(
                    "Bedrock inference node '%s': could not decode the crop "
                    "bytes for the Inspection's Annotated_Image", node_id)
                return None
            try:
                drawn = draw_defect_objects(frame, objects)
            except Exception:  # noqa: BLE001 - the banner still carries the verdict
                if verdict is None:
                    raise
                logger.warning(
                    "Bedrock inference node '%s': could not draw the answer's "
                    "boxes; the verdict banner is still written", node_id,
                    exc_info=True)
                drawn = []
            if verdict is not None:
                draw_verdict_banner(frame, verdict)
            ok, encoded = cv2.imencode(
                ".jpg", frame,
                [int(cv2.IMWRITE_JPEG_QUALITY), CROP_JPEG_QUALITY])
            if not ok:
                logger.warning(
                    "Bedrock inference node '%s': could not encode the "
                    "Inspection's Annotated_Image", node_id)
                return None
            path = os.path.join(
                output_dir,
                ANNOTATED_FRAME_ARTIFACT_TEMPLATE.format(
                    capture_id=capture_id,
                    safe_node_id=sanitize_node_id_for_artifact(node_id),
                ),
            )
            with open(path, "wb") as frame_file:
                frame_file.write(bytes(encoded.tobytes()))
            logger.debug(
                "Bedrock inference node '%s': persisted the Inspection's "
                "Annotated_Image with %d defect box(es) of %d answer "
                "object(s)", node_id, len(drawn), len(objects))
            return path
        except Exception:  # noqa: BLE001 - contained; never affects the run
            logger.warning(
                "Bedrock inference node '%s': could not persist the "
                "Inspection's Annotated_Image; the inspection outcome and "
                "the run status are unaffected", node_id, exc_info=True)
            return None


# ---------------------------------------------------------------------------
# LLM text-generation inference (llm_inference bindings)
#
# vllm-triton-inference Requirements 7.3–7.7. Runs BEFORE the
# gating/output bindings evaluate (and after the Bedrock processor, so
# prompts can reference Bedrock-produced fields): per binding the
# processor renders the Prompt_Template from the run's inference
# metadata (strict {placeholder} substitution — llm_inference.render_prompt)
# and calls the device Text_Generation_API with the bound model name and
# generation parameters, merging the outcome under
# metadata['llm'][nodeId]. Unlike Bedrock, a binding failure is recorded
# ({'error': reason}), never raised: remaining bindings and the run's
# independent nodes continue, and the merged metadata (text or error)
# reaches downstream filters, conditionals, outputs, and custom Python
# through the existing metadata flow.
# ---------------------------------------------------------------------------

#: The device-local Text_Generation_API generate route (LocalServer's
#: own plaintext listener). Like every other device router, the route
#: carries no ``/api`` prefix — that form exists only behind the
#: frontend proxy (see ``endpoints/text_generation.py`` and the router
#: registration in ``app.py``).
TEXT_GENERATION_URL = (
    "http://localhost:5000/text-generation/{model_name}/generate"
)

#: Client-side wall-clock timeout for one generate call. The API's own
#: request timeout defaults to 120 s (TEXT_GEN_TIMEOUT_SECONDS), so the
#: margin lets its 504 (model name + timeout indication) arrive as the
#: recorded failure reason instead of a bare client timeout.
LLM_GENERATION_TIMEOUT_SEC = 130

#: Poll interval between generate re-POSTs while the model reports 409
#: state='loading' (transient warm-up — the API answers 409 with a
#: ``state`` field precisely so callers can distinguish a warming model
#: from a failed one; see ``vllm_runtime/server.py``).
LLM_LOADING_POLL_INTERVAL_SEC = 5

#: Wall-clock budget for the 409-loading retry window: comfortably above
#: small-model warm-up, bounded well below the executor thread's
#: tolerance. Once exhausted, the last 409-loading response is raised as
#: the node's terminal error.
LLM_LOADING_BUDGET_SEC = 240

#: Generation parameters forwarded from the compiled binding to the API.
#: The shared Invocation_Builder owns the order the request body carries
#: them in (``LLM_GENERATION_PARAMETERS``); this alias keeps the module's
#: historical name resolving for existing importers.
_LLM_GENERATION_PARAMETERS = LLM_GENERATION_PARAMETERS

#: Documented default Output_Token_Budget applied by the LLM_Binding when
#: the node's ``max_tokens`` parameter is absent or invalid
#: (vllm-workflow-latency-optimization Requirements 3.3, 3.4). The shared
#: Invocation_Builder's :data:`DEFAULT_MAX_TOKENS`, under this module's
#: historical name.
DEFAULT_OUTPUT_TOKEN_BUDGET = DEFAULT_MAX_TOKENS

# The Output_Token_Budget and image-downscaling-bound resolution rules
# moved verbatim to the shared Invocation_Builder (quality-prompt-tuning
# Requirement 6.2) — which :func:`build_llm_invocation` applies — and are
# imported above under their historical names
# (``resolve_output_token_budget``, ``resolve_max_image_dimension``), so
# this module's callers and every existing importer keep working
# unchanged.


def downscale_image_bytes(data: bytes, max_dim: int) -> bytes:
    """Downscale a captured frame so its longer edge equals ``max_dim``
    (vllm-workflow-latency-optimization Requirements 5.3, 5.7).

    When the decoded image's longer edge exceeds ``max_dim``, the image
    is resized so the longer edge equals ``max_dim`` with the aspect
    ratio preserved (LANCZOS resampling) and re-encoded as JPEG. When
    the longer edge is already <= ``max_dim`` the ORIGINAL bytes are
    returned unchanged — never upscaled, byte-identical (R5.7).

    Raises on decode/encode failure — the caller contains the failure
    per R5.4 (:func:`_downscale_frame_or_original`). Pillow is imported
    lazily so this module stays importable everywhere."""
    import io

    from PIL import Image

    with Image.open(io.BytesIO(data)) as image:
        width, height = image.size
        longer = max(width, height)
        if longer <= max_dim:
            return data
        if width >= height:
            new_size = (
                max_dim, max(1, round(height * max_dim / float(width))))
        else:
            new_size = (
                max(1, round(width * max_dim / float(height))), max_dim)
        # Pillow >= 9.1 moved the resampling constants to
        # ``Image.Resampling``; the fallback keeps older Pillow working.
        resampling = getattr(Image, "Resampling", Image)
        resized = image.resize(new_size, resampling.LANCZOS)
    if resized.mode not in ("RGB", "L"):
        # JPEG cannot encode e.g. RGBA/P frames; normalize to RGB.
        resized = resized.convert("RGB")
    buffer = io.BytesIO()
    resized.save(buffer, format="JPEG")
    return buffer.getvalue()


def _downscale_frame_or_original(
    data: bytes, max_dim: int, node_id: Any, port: str
) -> bytes:
    """Apply :func:`downscale_image_bytes` under the R5.4 containment
    contract: a raised decode/encode failure logs one run-log WARNING
    naming the node and the failure, and the ORIGINAL captured bytes are
    returned so the request proceeds and the run reaches the same
    terminal state it would reach without the downscaling failure."""
    try:
        return downscale_image_bytes(data, max_dim)
    except Exception as e:  # noqa: BLE001 - downscaling is best-effort (R5.4)
        logger.warning(
            "LLM inference node '%s': downscaling the captured '%s' "
            "frame to max_image_dimension %s failed (%s); sending the "
            "original image", node_id, port, max_dim, e,
        )
        return data


def _format_generation_metrics_line(
    node_id: Any, model_name: Any, metrics: Dict[str, Any]
) -> str:
    """Format the run-log Generation_Phase_Breakdown line from the API's
    ``generation_metrics`` payload dict (vllm-workflow-latency-optimization
    Requirements 1.2, 3.5, 3.6).

    The payload arrives already rendered by the manager side
    (``GenerationPhaseBreakdown.to_payload()``): each value is an ``int``,
    the string ``"unavailable"``, or — for the image token count of an
    image-less request — the string ``"n/a"``. Every field is always
    present in the line, never dropped; a missing key degrades to
    ``"unavailable"``. The prefill label honors
    ``prefill_includes_queueing`` (the manager-clock fallback path). The
    truncation statement names the Output_Token_Budget exactly when the
    payload reports ``truncated: true`` (R3.5); ``false`` renders as
    "output not truncated" and anything else as "truncation unavailable"
    (R3.6 — no truncation is reported)."""
    def _ms(key: str) -> str:
        value = metrics.get(key, "unavailable")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return "{0} ms".format(value)
        return str(value)

    def _count(key: str) -> str:
        return str(metrics.get(key, "unavailable"))

    prefill_label = (
        "prefill (includes queueing)"
        if metrics.get("prefill_includes_queueing") else "prefill"
    )
    truncated = metrics.get("truncated")
    if truncated is True:
        output_tokens = metrics.get("output_tokens")
        if (isinstance(output_tokens, int)
                and not isinstance(output_tokens, bool)):
            truncation = ("output truncated at the output token budget "
                          "({0})".format(output_tokens))
        else:
            truncation = "output truncated at the output token budget"
    elif truncated is False:
        truncation = "output not truncated"
    else:
        truncation = "truncation unavailable"
    return (
        "LLM generation breakdown (node {node}, model {model}): "
        "queueing {queueing}, {prefill_label} {prefill}, "
        "decode {decode}, prompt tokens {prompt}, image tokens {image}, "
        "output tokens {output}; {truncation}".format(
            node=node_id,
            model=model_name,
            queueing=_ms("queueing_ms"),
            prefill_label=prefill_label,
            prefill=_ms("prefill_ms"),
            decode=_ms("decode_ms"),
            prompt=_count("prompt_tokens"),
            image=_count("image_tokens"),
            output=_count("output_tokens"),
            truncation=truncation,
        )
    )


def _merge_generation_metrics(
    outcome: Dict[str, Any],
    metrics: Optional[Dict[str, Any]],
    node_id: Any,
) -> Dict[str, Any]:
    """Merge a captured ``generation_metrics`` dict additively into a
    node outcome as ``outcome["generation_metrics"]``
    (vllm-workflow-latency-optimization Requirements 1.2, 1.5).

    ``None`` (no metrics captured) is a no-op — the outcome stays
    byte-identical to a metrics-less run. Contained: a merge failure is
    logged at debug and the outcome is returned unchanged, never
    affecting the node outcome shape or the run state."""
    if metrics is None:
        return outcome
    try:
        outcome["generation_metrics"] = metrics
    except Exception:  # noqa: BLE001 - metrics are best-effort
        logger.debug(
            "LLM inference node %s: generation-metrics outcome merge "
            "failed; ignored", node_id, exc_info=True,
        )
    return outcome


def post_to_text_generation_api(url, json, timeout):
    """POST ``json`` to the device's own Text_Generation_API and return
    the answer.

    The request goes to the backend's own listener on this device, so it
    is sent without the proxy settings of the environment: a session with
    ``trust_env`` off reads none of them. ``requests`` is imported lazily
    so this module stays importable everywhere.
    """
    import requests

    with requests.Session() as session:
        session.trust_env = False
        return session.post(url, json=json, timeout=timeout)


def _text_generation_bridge():
    """The backend's text-generation bridge when the next request is to
    be handed to it, else ``None``.

    A request is handed over only in a backend that has given the bridge
    the device API's event loop, and only while the device API would
    refuse a request without a credential, which is the station's local
    login or token authentication on. In every other case the request is
    POSTed to the device API: with neither sign-in on, in a process
    without a registered loop, and where the bridge cannot be imported
    or asked. The loop is asked for first, so a process without one
    imports the bridge's module and nothing more.
    """
    try:
        from endpoints import text_generation_bridge

        if text_generation_bridge.api_loop() is None:
            return None
        if text_generation_bridge.device_api_asks_for_credential() is not True:
            return None
        return text_generation_bridge
    except Exception:  # noqa: BLE001 - the request is POSTed instead
        logger.debug(
            "the text-generation bridge could not be asked; the request "
            "is POSTed to the device API", exc_info=True,
        )
        return None


def _default_llm_invoker(
    model_name: str,
    prompt: str,
    parameters: Dict[str, Any],
    image_b64: Optional[str] = None,
    reference_b64: Optional[str] = None,
    system_prompt: Optional[str] = None,
    *,
    metrics_sink: Optional[Callable[[dict], None]] = None,
) -> str:
    """POST the rendered prompt to the local Text_Generation_API and
    return the generated text. The request is sent by
    :func:`post_to_text_generation_api`; any HTTP/validation failure is
    raised for the processor to record as the node's error.

    ``image_b64`` (edge-vlm-image-inference Requirement 2.1) carries the
    captured frame as a base64-encoded JPEG; when set it rides the POST
    body as the API's optional ``image`` field. When ``None`` the body
    is byte-identical to the pre-feature request (Requirement 2.2).

    ``reference_b64`` (vlm-anomaly-reference-parity Requirement 4.3)
    carries the captured reference frame the same way; when set it rides
    the POST body as the API's optional ``reference_image`` field beside
    ``image``. When ``None`` the body is byte-identical to the
    reference-less request.

    ``system_prompt`` (json-trigger-metadata-pipeline Requirements 8.2,
    8.5), when non-empty, rides the POST body verbatim as the API's
    optional ``system_prompt`` field; when ``None``/empty the body is
    byte-identical to the pre-feature request.

    ``metrics_sink`` (vllm-workflow-latency-optimization Requirements
    1.2, 1.5), when provided, receives the 200 response's additive
    ``generation_metrics`` payload (``payload.get("generation_metrics")``,
    which is ``None`` for a metrics-less response) before the generated
    text is returned. The call is contained: a raising sink is logged at
    debug and never disturbs the generated-text return or the request
    semantics.

    A ``409 {'state': 'loading'}`` response (transient model warm-up) is
    re-POSTed every :data:`LLM_LOADING_POLL_INTERVAL_SEC` seconds until
    :data:`LLM_LOADING_BUDGET_SEC` of wall clock elapses; the first 200
    wins. A 409 with any other state, any other non-200, or budget
    exhaustion raises the existing RuntimeError shape (the last state
    payload included). The 200-first-attempt path stays a single POST
    with the original URL, body, and timeout.

    The body itself comes from :meth:`LlmInvocation.request_body` — the
    shared Invocation_Builder (quality-prompt-tuning Requirement 6.2) —
    so this transport and the device's Device_Score_Job runner send the
    identical body for the identical invocation. The transport keeps
    owning the URL, the timeout, the loading-wait policy and the
    generated-text/metrics extraction.

    While the device API would refuse a request without a credential,
    which is the station's local login or token authentication on, a
    backend that has given its text-generation bridge the device API's
    event loop does not POST: each request is handed to the generate
    route's function inside the backend
    (``endpoints.text_generation_bridge.generate``), with the same body
    and the same time limit, and its status and payload are read as
    those of the POST are. The choice is made for each request
    (:func:`_text_generation_bridge`). With neither sign-in on, and in
    a process without that loop, every request is POSTed as described
    above."""
    body = LlmInvocation(
        model_name=model_name,
        prompt=prompt,
        generation={
            key: parameters.get(key) for key in LLM_GENERATION_PARAMETERS
        },
        image_b64=image_b64,
        reference_b64=reference_b64,
        system_prompt=system_prompt,
    ).request_body()
    url = TEXT_GENERATION_URL.format(model_name=model_name)
    deadline = time.monotonic() + LLM_LOADING_BUDGET_SEC
    while True:
        bridge = _text_generation_bridge()
        if bridge is not None:
            # Inside the backend: the generate route's function answers.
            response = None
            status_code, payload = bridge.generate(
                model_name, body, LLM_GENERATION_TIMEOUT_SEC)
        else:
            response = post_to_text_generation_api(
                url,
                json=body,
                timeout=LLM_GENERATION_TIMEOUT_SEC,
            )
            status_code = response.status_code
            if status_code == 200:
                payload = response.json()
            else:
                try:
                    payload = response.json()
                except ValueError:
                    payload = None
        if status_code == 200:
            if metrics_sink is not None:
                # Generation-metrics return path (R1.2), contained
                # (R1.5): a sink failure never disturbs the generated
                # text or the request semantics.
                try:
                    metrics_sink(payload.get("generation_metrics"))
                except Exception:  # noqa: BLE001 - metrics are best-effort
                    logger.debug(
                        "generation_metrics sink raised for model %s; "
                        "ignored", model_name, exc_info=True,
                    )
            return str(payload.get("generated_text", ""))
        if (
            status_code == 409
            and isinstance(payload, dict)
            and payload.get("state") == "loading"
            and time.monotonic() < deadline
        ):
            # Transient warm-up: wait for READY within the bounded budget.
            logger.info(
                "Text_Generation_API model '%s' is loading; retrying in "
                "%ds", model_name, LLM_LOADING_POLL_INTERVAL_SEC,
            )
            time.sleep(LLM_LOADING_POLL_INTERVAL_SEC)
            continue
        # An answer of the POST can have a body that is not JSON; its
        # first characters are named then.
        raise RuntimeError(
            "Text_Generation_API returned {0} for model '{1}': {2}".format(
                status_code, model_name,
                payload if payload is not None or response is None
                else (response.text or "")[:200],
            ))


class LlmInferenceProcessor:
    """Runs a compiled document's ``llm_inference`` bindings.

    Called by the WorkflowExecutor after a successful pipeline run —
    after the Bedrock processor and before the output bindings evaluate.
    The invoker is injectable so tests run without HTTP.
    """

    def __init__(self, invoker: Optional[Callable] = None) -> None:
        self._invoker = invoker or _default_llm_invoker

    def bindings(self, document: dict) -> List[dict]:
        return [
            binding for binding in (document.get("executorBindings") or [])
            if binding.get("binding") == BINDING_LLM_INFERENCE
        ]

    def process(
        self,
        document: dict,
        tag_values: dict,
        work_dir: Optional[str] = None,
        duration_sink: Optional[Callable[[Optional[str], float], None]] = None,
        export_context: Optional[ExportContext] = None,
    ) -> Dict[str, Any]:
        """Run every llm_inference binding and return the run's inference
        metadata with each node's outcome merged under
        ``metadata['llm'][nodeId]`` (Requirements 7.4, 7.7).

        ``work_dir`` (edge-vlm-image-inference Requirement 2.4) is the
        per-run work directory substituted for the ``{work_dir}``
        placeholder in a binding's ``capturePaths``; it stays optional so
        pre-feature call sites (and compiled documents without
        ``capturePaths``) keep byte-identical behavior (Requirement 6.1).

        Never raises: a binding failure — unresolved placeholder (7.5)
        or API error/timeout (7.6) — is recorded as that node's
        ``{'error': reason}`` and processing continues with the
        remaining bindings. Results merge progressively, so a later
        binding's prompt may reference an earlier node's output (for
        example ``{llm.node1.generated_text}``).

        Anomaly-mode parity (vlm-parity-run-results Requirement 1.2):
        when a node's outcome carries a parsed verdict, its
        ``is_anomalous``/``confidence`` are ALSO merged FLAT into the
        metadata — exactly like Bedrock's — so downstream filters,
        conditionals, and outputs gate on them. The nested
        ``llm[nodeId]`` record stays complete (verdict keys included).
        Flat keys follow the documented last-writer-wins convention.

        ``duration_sink`` (optional; default None → behavior byte-identical
        to today) receives ``(node_id, elapsed_ms)`` for every invocation,
        measured with the monotonic clock and reported in a ``try/finally``
        (node-execution-timing Requirements 1.3, 1.7).

        ``export_context`` (optional; default None → no Sample_Export,
        byte-identical to today) is the run identity every exported
        tuning sample is attributed to (quality-prompt-tuning
        Requirement 2.2)."""
        metadata = dict(tag_values or {})
        bindings = self.bindings(document)
        if not bindings:
            return metadata
        metadata["llm"] = dict(metadata.get("llm") or {})
        for binding in bindings:
            node_id = binding.get("nodeId")
            started = time.monotonic()
            try:
                outcome = self._run_one(
                    binding, metadata, work_dir,
                    export_context=export_context)
            finally:
                _emit_duration(
                    duration_sink, node_id,
                    (time.monotonic() - started) * 1000.0,
                )
            metadata["llm"][node_id] = outcome
            for key in ("is_anomalous", "confidence"):
                if key in outcome:
                    metadata[key] = outcome[key]
        return metadata

    def _run_one(
        self,
        binding: dict,
        metadata: Dict[str, Any],
        work_dir: Optional[str] = None,
        export_context: Optional[ExportContext] = None,
    ) -> Dict[str, Any]:
        node_id = binding.get("nodeId")
        parameters = dict(binding.get("parameters") or {})
        try:
            rendered_prompt = render_prompt(
                str(parameters.get("prompt_template") or ""), metadata
            )
        except UnresolvedPlaceholderError as e:
            # No API call for an unrenderable prompt (Requirement 7.5).
            logger.error(
                "LLM inference node %s failed: unresolved placeholder %s",
                node_id, e.name,
            )
            return {"error": "unresolved placeholder {0}".format(e.name)}
        # Anomaly-mode parity with Bedrock (vlm-parity-run-results
        # Requirement 1), the optional system prompt, the image
        # downscaling and the Output_Token_Budget are all applied by the
        # shared Invocation_Builder below (quality-prompt-tuning
        # Requirements 6.2, 11.1); what stays here is the prompt
        # rendering above, the capturePaths reads with their fail-closed
        # rules, the invoker arities and the metrics handling.
        #
        # Image downscaling option (vllm-workflow-latency-optimization
        # Requirements 5.3-5.8) is resolved once per binding HERE too,
        # only to emit the invalid-value WARNING at exactly the point in
        # the run log it has always appeared (before the frame reads);
        # the builder re-applies the same pure rule when it encodes.
        # Unconfigured (absent/None) ⇒ no downscaling is attempted, so
        # the encoded bytes and request body stay byte-identical to
        # pre-feature behavior (R5.6, R5.5). An invalid configured value
        # (non-positive, non-numeric, bool, non-integral) is treated as
        # unconfigured with one run-log WARNING naming the rejected
        # value (R5.8).
        max_image_dimension, dimension_notice = resolve_max_image_dimension(
            parameters.get("max_image_dimension"))
        if dimension_notice is not None:
            logger.warning(
                "LLM inference node %s: %s", node_id, dimension_notice)
        # Captured-frame attachment (edge-vlm-image-inference
        # Requirements 2.1, 2.2, 2.3). Three capturePaths shapes:
        # - 'in' maps to a path and the resolved file is readable →
        #   the frame rides the invocation base64-encoded;
        # - capturePaths absent or 'in' is None (pre-feature package /
        #   unfed port) → no image, request byte-identical to today;
        # - 'in' maps to a path but the file cannot be read → contained
        #   node error naming node/port/path, invoker never called —
        #   silently answering without the image is the bug being fixed.
        input_frame: Optional[bytes] = None
        capture_paths = binding.get("capturePaths") or {}
        port = "in"
        path = capture_paths.get(port)
        if path:
            if work_dir:
                path = path.replace("{work_dir}", work_dir)
            try:
                with open(path, "rb") as f:
                    input_frame = f.read()
            except OSError as e:
                logger.error(
                    "LLM inference node %s failed: could not read the "
                    "captured '%s' frame from %s (%s); other bindings "
                    "are unaffected", node_id, port, path, e,
                )
                return {
                    "error": (
                        "LLM inference node '{0}' could not read the "
                        "captured '{1}' frame from {2}: {3}".format(
                            node_id, port, path, e)
                    )
                }
        # Reference-frame attachment (vlm-bedrock-parity Requirements
        # 3.1, 3.2, 3.3). Three shapes, and the FED-but-unreadable case
        # FAILS CLOSED — this supersedes vlm-anomaly-reference-parity
        # Requirement 4.2's degrade-to-single-image rule:
        # - reference unfed (None) or key absent (pre-feature package) →
        #   single-image inference on the input frame alone (3.3);
        # - fed and readable → the frame rides the invocation
        #   base64-encoded beside the input frame (3.1);
        # - fed but unreadable → contained node error naming node,
        #   port and resolved path, invoker never called (3.2). The
        #   author asked for a comparison the device could not deliver;
        #   answering anyway yields a confident verdict about an image
        #   the model never saw.
        # Bedrock keeps degrading (Requirement 6.4) — only this node
        # type moves.
        reference_frame: Optional[bytes] = None
        reference_path = capture_paths.get("reference")
        if not reference_path:
            logger.warning(
                "LLM inference node '%s': no captured reference frame "
                "(reference port unfed or pre-feature package); "
                "performing single-image inference", node_id)
        else:
            if work_dir:
                reference_path = reference_path.replace(
                    "{work_dir}", work_dir)
            try:
                with open(reference_path, "rb") as f:
                    reference_bytes = f.read()
            except OSError as e:
                # FAIL CLOSED (vlm-bedrock-parity Requirement 3.2): a
                # fed-but-unreadable reference is a contained node
                # error — the invoker is never called.
                logger.error(
                    "LLM inference node %s failed: could not read the "
                    "captured '%s' frame from %s (%s); other bindings "
                    "are unaffected", node_id, "reference",
                    reference_path, e,
                )
                return {
                    "error": (
                        "LLM inference node '{0}' could not read the "
                        "captured '{1}' frame from {2}: {3}".format(
                            node_id, "reference", reference_path, e)
                    )
                }
            else:
                reference_frame = reference_bytes
        # Request construction, delegated to the shared
        # Invocation_Builder (quality-prompt-tuning Requirements 6.2,
        # 11.1). It applies the rules that used to be inline here,
        # unchanged: a truthy ``anomaly_mode`` appends the
        # Verdict_Instruction to the RENDERED prompt (unlike Bedrock's
        # default-True, absent/None/false stays today's freeform path
        # byte-identical — vlm-parity-run-results Requirement 1.4); the
        # optional system prompt is normalized like Bedrock's
        # (absent/empty/whitespace-only ⇒ None, otherwise the configured
        # text verbatim, never rendered, never stripped — json-trigger-
        # metadata-pipeline Requirements 8.2, 8.5, 8.9) and never touched
        # by the anomaly append; both captured frames are downscaled
        # (R5.3, R5.4 containment through the executor's own helper, both
        # frames the request sends contributing image tokens to prefill)
        # BEFORE base64 encoding; and a reference only ever rides beside
        # an input image, the API's reference-requires-image rule the
        # 3-argument invocation below expresses.
        invocation = build_llm_invocation(
            parameters,
            rendered_prompt,
            input_frame,
            reference_frame,
            downscaler=(
                lambda data, max_dim, frame_port: (
                    _downscale_frame_or_original(
                        data, max_dim, node_id, frame_port))
            ),
        )
        prompt = invocation.prompt
        system_prompt = invocation.system_prompt
        image_b64 = invocation.image_b64
        reference_b64 = invocation.reference_b64
        anomaly_mode = invocation.anomaly_mode
        # Output_Token_Budget resolution (vllm-workflow-latency-
        # optimization Requirements 3.1, 3.3, 3.4): every LLM_Binding
        # invocation carries an explicit ``max_tokens`` — the configured
        # value when valid, the documented 256-token default otherwise.
        # The builder above resolved the same budget for its own
        # ``generation``; it is resolved here as well so the WARNING
        # keeps its run-log position and so ``parameters`` — the invoker's
        # third positional argument, from which the transport reads the
        # generation parameters — carries the effective value. A
        # substitution is logged at WARNING (run-log capture is active
        # during binding processing) naming the rejected value, so a
        # previously-invalid configured value no longer fails the node —
        # it generates with the documented default.
        budget, budget_notice = resolve_output_token_budget(
            parameters.get("max_tokens"))
        if budget_notice is not None:
            logger.warning(
                "LLM inference node %s: %s", node_id, budget_notice)
        parameters["max_tokens"] = budget
        # Generation-metrics capture (vllm-workflow-latency-optimization
        # Requirements 1.2, 1.5): the sink collects the invoker's 200
        # ``generation_metrics`` payload. Only dict payloads are kept —
        # a metrics-less response delivers None and stays a no-op.
        captured_metrics: List[Dict[str, Any]] = []

        def _capture_metrics(metrics: Any) -> None:
            if isinstance(metrics, dict):
                captured_metrics.append(metrics)

        try:
            model_name = str(parameters.get("modelName") or "")
            if image_b64 is not None and reference_b64 is not None:
                # Both frames: the extended 5-argument invocation
                # (Requirement 4.1). A reference can only ride beside
                # the input image — the 'in' error path above returns
                # before the reference is read, matching the API's
                # reference-requires-image rule.
                invoker_args = (
                    model_name, prompt, parameters, image_b64,
                    reference_b64,
                )
            elif image_b64 is not None:
                # Input frame only: the shipped 4-argument form stays
                # byte-identical so pre-feature injected invokers keep
                # working unchanged (Requirements 4.2, 7.1).
                invoker_args = (model_name, prompt, parameters, image_b64)
            else:
                # No frame: the invocation (arity included) stays
                # byte-identical to pre-feature behavior (Requirements
                # 2.2, 6.1) so pre-feature injected invokers keep
                # working unchanged.
                invoker_args = (model_name, prompt, parameters)
            # Pre-feature arity: keywords are only supplied when needed
            # (system_prompt when configured — json-trigger-metadata-
            # pipeline Requirement 8.5) or accepted (metrics_sink only
            # when the possibly-injected invoker declares it — the
            # _accepts_keyword pattern), so injected fakes that predate
            # either parameter keep working unchanged.
            invoker_kwargs: Dict[str, Any] = {}
            if system_prompt is not None:
                invoker_kwargs["system_prompt"] = system_prompt
            if _accepts_keyword(self._invoker, "metrics_sink"):
                invoker_kwargs["metrics_sink"] = _capture_metrics
            text = self._invoker(*invoker_args, **invoker_kwargs)
        except Exception as e:  # noqa: BLE001 - recorded per 7.6, not raised
            logger.error(
                "LLM inference node %s failed: %s; other bindings are "
                "unaffected", node_id, e,
            )
            return {"error": str(e)}
        # Generation-metrics emission and merge (vllm-workflow-latency-
        # optimization Requirements 1.2, 1.5, 3.5, 3.6): with a captured
        # metrics dict, emit one INFO run-log line (run-log capture is
        # active during binding processing) and merge the dict additively
        # into the node outcome below. Both steps are contained — a
        # failure logs at debug and leaves the node outcome and run
        # state exactly as a metrics-less run.
        generation_metrics: Optional[Dict[str, Any]] = (
            captured_metrics[-1] if captured_metrics else None
        )
        if generation_metrics is not None:
            try:
                logger.info(_format_generation_metrics_line(
                    node_id, model_name, generation_metrics))
            except Exception:  # noqa: BLE001 - metrics are best-effort
                logger.debug(
                    "LLM inference node %s: generation-metrics run-log "
                    "emission failed; ignored", node_id, exc_info=True,
                )
        if anomaly_mode:
            # Sample_Export (quality-prompt-tuning Requirements 2.2,
            # 11.1, 11.2): the invocation returned an answer, so the
            # pair it judged is exported — with the parsed verdict, or
            # with the parse failure when the answer is unparseable.
            # Entirely contained and inert unless a device has export
            # configured; freeform invocations export nothing.
            try:
                verdict = parse_bedrock_answer(text)
            except ValueError as e:
                # Recorded, never raised — the llm containment contract
                # (Requirement 1.3). The parser's message carries the
                # answer excerpt; the raw text is still recorded so the
                # run metadata keeps what the model said.
                logger.error(
                    "LLM inference node %s failed: %s; other bindings "
                    "are unaffected", node_id, e,
                )
                export_llm_sample(
                    export_context, node_id, invocation,
                    binding.get("parameters") or {}, text, metadata,
                    parse_error=str(e),
                )
                return _merge_generation_metrics(
                    {"error": str(e), "generated_text": text},
                    generation_metrics, node_id)
            export_llm_sample(
                export_context, node_id, invocation,
                binding.get("parameters") or {}, text, metadata,
                verdict=verdict,
            )
            logger.info("LLM inference binding (node %s) processed", node_id)
            outcome = {"generated_text": text}
            outcome.update(verdict)
            return _merge_generation_metrics(
                outcome, generation_metrics, node_id)
        logger.info("LLM inference binding (node %s) processed", node_id)
        return _merge_generation_metrics(
            {"generated_text": text}, generation_metrics, node_id)


# ---------------------------------------------------------------------------
# Processor
# ---------------------------------------------------------------------------

class OutputBindingError(Exception):
    """One or more output bindings failed during
    :meth:`OutputBindingProcessor.process`.

    Every binding is still attempted (Requirement 13.7): failures are
    collected inside the per-binding ``try/except`` and this error is
    raised only after the loop so the executor can mark the run failed
    with the failing node id(s) identified — mirroring
    :class:`BedrockInferenceError`.

    ``node_ids`` carries every failing node id; ``node_id`` is the first
    of them so the executor's existing ``getattr(e, "node_id", None)``
    pattern surfaces a node id (Requirements 2.3, 2.4). ``outputs`` is
    what the bindings that DID succeed in the same call produced
    (``{"<binding kind>": {"<nodeId>": {...}}}``, bedrock-inspection-chain)
    so the callers can still fold it into the run metadata; empty when
    none did."""

    def __init__(self, node_ids: List[str], message: str,
                 outputs: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.node_ids: List[str] = list(node_ids)
        self.node_id: Optional[str] = self.node_ids[0] if self.node_ids else None
        self.outputs: Dict[str, Any] = dict(outputs or {})


class OutputBindingProcessor:
    """Post-run handler processing a compiled document's executorBindings.

    Matches the ``PostRunHandler`` signature from ``pipeline_executor``:
    ``(registration, compiled_document, tag_values) -> None``. Clients
    are injectable so tests run without GPIO, a broker, or an OPC UA
    server.
    """

    def __init__(
        self,
        dio_actuator: Optional[Callable] = None,
        mqtt_publisher: Optional[Callable] = None,
        opcua_writer: Optional[Callable] = None,
        greengrass_publisher: Optional[Callable] = None,
        modbus_writer: Optional[Callable] = None,
        event_gate_store=None,
        clock_ms: Optional[Callable[[], int]] = None,
        s3_uploader: Optional[Callable] = None,
    ) -> None:
        self._dio_actuator = dio_actuator or _default_dio_actuator
        self._mqtt_publisher = mqtt_publisher or _default_mqtt_publisher
        self._opcua_writer = opcua_writer or _default_opcua_writer
        self._greengrass_publisher = (
            greengrass_publisher or _default_greengrass_publisher
        )
        self._modbus_writer = modbus_writer or _default_modbus_writer
        # s3_upload bindings: ``(destination, body, content_type,
        # timeout_s, retries, region)``; injectable so tests run without
        # S3 or a presigned endpoint.
        self._s3_uploader = s3_uploader or _default_s3_uploader
        # Event gates (rtsp-rtmp-stream-cameras Requirement 15): their
        # per-registration state, in memory, and the clock their
        # repeat interval reads. Injectable for tests.
        self._event_gate_store = (
            event_gate_store if event_gate_store is not None
            else scene_analytics.EVENT_GATE_STATES
        )
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))

    def __call__(
        self,
        registration,
        document: dict,
        tag_values: dict,
        detail_sink: Optional[Callable[[Optional[str], str], None]] = None,
        duration_sink: Optional[Callable[[Optional[str], float], None]] = None,
        work_dir: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        # Forward duration_sink only when one was provided AND the (possibly
        # overridden) process() signature accepts it, so subclasses that
        # override process() without the new keyword keep working unchanged
        # (default None -> behavior byte-identical to today;
        # node-execution-timing R5.2 backward compatibility). ``work_dir``
        # (the run's capture directory, needed by s3_upload) is forwarded
        # under the same rule. The return value is what ``process`` returns
        # (the bindings' outputs, bedrock-inspection-chain; None from a
        # subclass that returns nothing).
        kwargs: Dict[str, Any] = {"detail_sink": detail_sink}
        if duration_sink is not None and _accepts_keyword(
            self.process, "duration_sink"
        ):
            kwargs["duration_sink"] = duration_sink
        if work_dir is not None and _accepts_keyword(self.process, "work_dir"):
            kwargs["work_dir"] = work_dir
        return self.process(registration, document, tag_values, **kwargs)

    def _gate_store(self):
        # getattr: subclasses predating event gates may skip __init__.
        store = getattr(self, "_event_gate_store", None)
        return store if store is not None else scene_analytics.EVENT_GATE_STATES

    def _gate_clock_ms(self) -> int:
        clock = getattr(self, "_clock_ms", None)
        return clock() if clock is not None else int(time.time() * 1000)

    @staticmethod
    def _emit_detail(
        detail_sink: Optional[Callable[[Optional[str], str], None]],
        node_id: Optional[str],
        detail: str,
    ) -> None:
        """Send ``detail`` to ``detail_sink`` (node_id, detail), contained.

        A None sink is a no-op (default behavior byte-identical to today); a
        raising sink is swallowed so detail recording never affects binding
        execution or the OutputBindingError aggregation (Requirements 3.1,
        3.2)."""
        if detail_sink is None:
            return
        try:
            detail_sink(node_id, detail)
        except Exception:  # noqa: BLE001 - recording is best-effort
            logger.debug(
                "Output binding detail_sink raised for node %s; ignored",
                node_id, exc_info=True,
            )

    def process(
        self,
        registration,
        document: dict,
        tag_values: dict,
        detail_sink: Optional[Callable[[Optional[str], str], None]] = None,
        duration_sink: Optional[Callable[[Optional[str], float], None]] = None,
        work_dir: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Process every output binding independently (Requirement 13.7).

        ``detail_sink`` (optional; default None → behavior byte-identical to
        today) receives ``(node_id, detail)`` sent-message / skipped-outcome
        summaries for the output-node-sent-message feature. It is invoked only
        AROUND successful runners and on the gated/condition-skip paths, never
        alters control flow, and a raising sink is contained (Requirement
        3.1).

        ``duration_sink`` (optional; default None → behavior byte-identical
        to today) receives ``(node_id, elapsed_ms)`` for every binding whose
        runner is actually invoked (after the gating checks), measured with
        the monotonic clock and reported in a ``try/finally`` so
        error-terminated invocations are timed too. Gated-out /
        condition-skipped bindings and filter/conditional evaluations report
        nothing (node-execution-timing Requirements 1.3, 1.7).

        ``work_dir`` (optional; default None) is the run's per-run capture
        directory: ``s3_upload`` bindings resolve their ``{work_dir}``-rooted
        capture path against it. Without it an s3_upload binding fails
        (contained); every other binding ignores it.

        Delegates to :meth:`process_subset` with the full binding list
        (detection-guided-bedrock-inspection Requirement 5.7): the
        pre-refactor body lives there unchanged, so behavior is
        byte-identical to the pre-refactor ``process``. Returns what
        ``process_subset`` returns (the bindings' outputs)."""
        bindings = document.get("executorBindings") or []
        return self.process_subset(
            document,
            tag_values,
            [binding.get("nodeId") for binding in bindings],
            detail_sink=detail_sink,
            duration_sink=duration_sink,
            work_dir=work_dir,
        )

    def process_subset(
        self,
        document: dict,
        tag_values: dict,
        binding_ids: List[Any],
        detail_sink: Optional[Callable[[Optional[str], str], None]] = None,
        duration_sink: Optional[Callable[[Optional[str], float], None]] = None,
        work_dir: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Process only the executor bindings named by ``binding_ids``
        (detection-guided-bedrock-inspection, Requirement 5.7).

        The pre-refactor ``process`` body, verbatim, over a filtered
        binding list: the named bindings run through the exact same
        gating (inference filters, conditionals), metadata attachment,
        condition evaluation, template rendering, and runner dispatch
        code paths, in ``executorBindings`` emission order -- except that
        output bindings fed by other output bindings of the subset run
        after them (:func:`order_output_bindings`; no legacy document has
        such an edge, bedrock-inspection-chain).

        A runner may return ``(detail, outputs)``: ``outputs`` is merged
        into this call's metadata under ``<binding kind>.<nodeId>`` at once
        (later bindings render against it) and into the returned dict
        ``{"<binding kind>": {"<nodeId>": outputs}}`` -- empty when no
        binding produced outputs; callers ignoring the value are
        unaffected (``merge_binding_outputs`` folds it into a run's
        metadata).

        ``binding_ids`` are ``nodeId`` values; a binding whose node id is
        not named is not evaluated at all — a branch's filter/conditional
        gates and metadata bindings travel with the branch (see
        ``branching.bedrock_branches``). ``process`` delegates here with
        the full binding list; the Bedrock processor's per-branch
        completion path calls it with one branch's binding ids so each
        inspection's outputs publish as its result lands.

        ``detail_sink`` / ``duration_sink`` / ``work_dir`` are documented on
        :meth:`process` and behave identically here."""
        wanted = set(binding_ids or [])
        bindings = [
            binding
            for binding in (document.get("executorBindings") or [])
            if binding.get("nodeId") in wanted
        ]
        produced: Dict[str, Any] = {}
        if not bindings:
            return produced
        metadata = {
            key: _coerce(value) for key, value in dict(tag_values or {}).items()
        }
        # Metadata_Node passthrough (workflow-manager-gaps Requirements
        # 7.1, 7.7, 7.8): resolve every ``metadata`` binding once against
        # the run's Trigger_Context and fan the attached maps out to
        # their ``attachTo`` output nodes. Outputs absent from this map
        # take the exact pre-feature code path (byte-identical payloads).
        attached_by_output = attached_metadata_by_output(
            bindings, metadata.get("trigger") or {}
        )
        # Scene analytics gating (rtsp-rtmp-stream-cameras Requirements
        # 13.6, 14.6, 15.2-15.4): event gates step first, in topological
        # order over the full run metadata, and merge ``event.<nodeId>``
        # before the filters and conditionals evaluate (they may reference
        # it). A counter or association with an error outcome, and a gate
        # that did not pass, gate their direct downstream nodes exactly
        # like a failed inference filter. Documents without analytics
        # bindings add nothing here.
        gate_passed = scene_analytics.evaluate_event_gates(
            document, bindings, metadata, tag_values,
            evaluate=evaluate_condition, store=self._gate_store(),
            now_ms=self._gate_clock_ms(), detail_sink=detail_sink,
        )
        filter_outcomes = self._evaluate_filters(bindings, metadata)
        filter_outcomes.update(scene_analytics.analytics_gating(document))
        filter_outcomes.update(gate_passed)
        conditional_allowed = self._evaluate_conditionals(bindings, metadata)

        # Collected (node_id, error) for every binding that raised. A
        # gated-out or condition-skipped binding is NOT a failure (it
        # ``continue``s before the runner and never reaches the except).
        failed: List[tuple] = []
        for binding in order_output_bindings(bindings):
            kind = binding.get("binding")
            node_id = binding.get("nodeId")
            try:
                if kind == BINDING_INFERENCE_FILTER:
                    continue  # evaluated above; gates outputs, no action
                if kind == BINDING_CONDITIONAL:
                    continue  # evaluated above; routes/gates, no action
                if kind == BINDING_DIGITAL_INPUT:
                    continue  # input side; not an output binding
                if kind == BINDING_BEDROCK_INFERENCE:
                    continue  # ran before this processor; fields merged
                if kind == BINDING_LLM_INFERENCE:
                    continue  # ran before this processor; fields merged
                if kind == BINDING_NIBBLER_INFERENCE:
                    continue  # ran before this processor; fields merged
                if kind == BINDING_METADATA:
                    continue  # resolved before the loop; attaches, no action
                if kind in scene_analytics.SCENE_ANALYTICS_BINDINGS:
                    continue  # evaluated above (or by the executor); gates
                if kind == BINDING_DIGITAL_OUTPUT:
                    runner = self._run_digital_output
                elif kind == BINDING_MQTT_PUBLISH:
                    runner = self._run_mqtt_publish
                elif kind == BINDING_OPCUA_WRITE:
                    runner = self._run_opcua_write
                elif kind == BINDING_MODBUS_WRITE:
                    runner = self._run_modbus_write
                elif kind == BINDING_S3_UPLOAD:
                    runner = self._run_s3_upload
                else:
                    logger.debug(
                        "Skipping unknown executor binding %r (node %s)",
                        kind, node_id,
                    )
                    continue

                if self._gated_out(binding, filter_outcomes, conditional_allowed):
                    logger.info(
                        "Output binding %s (node %s) gated out by an "
                        "upstream inference filter or conditional", kind, node_id,
                    )
                    self._emit_detail(
                        detail_sink, node_id,
                        "not sent: gated out by an upstream inference "
                        "filter or conditional",
                    )
                    continue
                # workflow-manager-gaps Requirements 7.7, 7.8: an output
                # node listed in a metadata binding's ``attachTo`` gets an
                # effective metadata dict (attached entries visible to
                # ``payload_template`` placeholders and ``condition``
                # expressions, plus a ``metadata_json`` placeholder); every
                # other output sees the unmodified metadata — the exact
                # pre-feature code path.
                attached = attached_by_output.get(node_id)
                effective = (
                    metadata if attached is None
                    else self._effective_metadata(node_id, metadata, attached)
                )
                allowed, skip_detail = self._condition_result(binding, effective)
                if not allowed:
                    if skip_detail is not None:
                        self._emit_detail(detail_sink, node_id, skip_detail)
                    continue
                parameters = dict(binding.get("parameters") or {})
                if kind == BINDING_S3_UPLOAD:
                    # bedrock-inspection-chain: a ``source`` image the
                    # upstream Bedrock node did not write this run skips
                    # the upload exactly like a false condition (detail,
                    # no runner, outputs unset); not a failure.
                    source, source_path = s3_upload_source_path(
                        parameters, binding, effective)
                    if source != S3_UPLOAD_SOURCE_FRAME and source_path is None:
                        logger.info(
                            "Output binding %s (node %s) has no %s image "
                            "this run; not uploading", kind, node_id, source,
                        )
                        self._emit_detail(
                            detail_sink, node_id, s3_upload_skip_detail(source))
                        continue

                # Record the SUCCESS detail ONLY after the runner returns
                # successfully; on a runner exception nothing new is recorded
                # (mark_failure already captured the error and set_detail
                # refuses to overwrite failure details, Requirement 3.3).
                started = time.monotonic()
                try:
                    if kind == BINDING_MQTT_PUBLISH:
                        # Only mqtt_publish embeds the attached map into its
                        # emitted payload (Requirement 7.7); opcua_write /
                        # modbus_write / digital_output write scalars and gain
                        # no automatic embedding.
                        detail = runner(parameters, effective, attached)
                    elif kind == BINDING_S3_UPLOAD:
                        # The upload reads the frame named by the binding's
                        # capturePaths, resolved against the run's work_dir.
                        detail = runner(parameters, effective, binding, work_dir)
                    else:
                        detail = runner(parameters, effective)
                finally:
                    _emit_duration(
                        duration_sink, node_id,
                        (time.monotonic() - started) * 1000.0,
                    )
                # A runner returning ``(detail, outputs)`` exposes its
                # results (bedrock-inspection-chain): merged at once under
                # ``<kind>.<nodeId>`` so the bindings ordered after it
                # render against them, and into the returned dict.
                outputs = None
                if isinstance(detail, tuple):
                    detail, outputs = detail
                logger.info(
                    "Output binding %s (node %s) processed", kind, node_id
                )
                if detail:
                    self._emit_detail(detail_sink, node_id, detail)
                if isinstance(outputs, dict) and outputs:
                    merge_binding_outputs(
                        metadata, {kind: {node_id: dict(outputs)}})
                    produced.setdefault(kind, {})[node_id] = dict(outputs)
            except Exception as e:  # noqa: BLE001 - contained per 13.7
                logger.exception(
                    "Output binding %s (node %s) failed; other bindings "
                    "are unaffected", kind, node_id,
                )
                # Collect, do not short-circuit: the remaining bindings
                # are still attempted (Requirement 13.7).
                failed.append((node_id, str(e)))

        if failed:
            node_ids = [nid for nid, _ in failed]
            summary = "Output binding(s) failed: " + "; ".join(
                "node {0}: {1}".format(nid, err) for nid, err in failed
            )
            raise OutputBindingError(node_ids, summary, produced)
        return produced

    # ------------------------------------------------------------------
    # Gating
    # ------------------------------------------------------------------

    @staticmethod
    def _evaluate_filters(
        bindings: List[dict], metadata: Dict[str, Any]
    ) -> Dict[Any, Optional[bool]]:
        """Outcome per inference_filter node: True/False, or None when
        the condition could not be evaluated (which gates like False —
        never actuate on an unevaluable rule)."""
        outcomes: Dict[Any, Optional[bool]] = {}
        for binding in bindings:
            if binding.get("binding") != BINDING_INFERENCE_FILTER:
                continue
            node_id = binding.get("nodeId")
            condition = str(
                (binding.get("parameters") or {}).get("condition", "") or "")
            try:
                outcomes[node_id] = evaluate_condition(condition, metadata)
            except ValueError as e:
                outcomes[node_id] = None
                logger.error(
                    "Inference filter condition on node %s could not be "
                    "evaluated: %s", node_id, e,
                )
        return outcomes


    @staticmethod
    def _evaluate_conditionals(
        bindings: List[dict], metadata: Dict[str, Any]
    ) -> Dict[Any, set]:
        """Allowed downstream node ids per conditional node: the union of the
        downstream node ids of every output port whose gate condition
        (compiler ``portConditions``: "true" = the condition, "false" =
        its negation) evaluated True. A port whose condition cannot be
        evaluated allows nothing — with both ports negations of the same
        expression, an unevaluable condition gates both sides (never
        actuate on an unevaluable rule)."""
        allowed: Dict[Any, set] = {}
        for binding in bindings:
            if binding.get("binding") != BINDING_CONDITIONAL:
                continue
            node_id = binding.get("nodeId")
            port_conditions = binding.get("portConditions") or {}
            by_port = binding.get("downstreamNodeIdsByPort") or {}
            passing: set = set()
            for port, condition in port_conditions.items():
                try:
                    outcome = evaluate_condition(str(condition), metadata)
                except ValueError as e:
                    logger.error(
                        "Conditional condition for port %r on node %s "
                        "could not be evaluated: %s", port, node_id, e,
                    )
                    continue
                if outcome:
                    passing.update(by_port.get(port) or [])
            allowed[node_id] = passing
        return allowed

    @staticmethod
    def _gated_out(
        binding: dict,
        filter_outcomes: Dict[Any, Optional[bool]],
        conditional_allowed: Dict[Any, set],
    ) -> bool:
        """True when any directly-upstream inference filter did not pass,
        or a directly-upstream conditional did not route to this node."""
        node_id = binding.get("nodeId")
        for upstream in binding.get("upstreamNodeIds") or []:
            if upstream in filter_outcomes and filter_outcomes[upstream] is not True:
                return True
            if upstream in conditional_allowed and node_id not in conditional_allowed[upstream]:
                return True
        return False

    @staticmethod
    def _effective_metadata(
        node_id: Any, metadata: Dict[str, Any], attached: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Build the effective metadata dict for an output binding with
        an attached metadata map (workflow-manager-gaps Requirement 7.7).

        The attached entries extend the run's tag values so
        ``payload_template`` placeholders and ``condition`` expressions
        can reference them; an attached key colliding with an existing
        tag key keeps the tag value (logged). ``metadata_json`` — the
        attached map serialized as JSON — is added as a placeholder for
        templates and conditions."""
        effective = dict(metadata)
        for key, value in attached.items():
            if key in effective:
                logger.info(
                    "Output node %s: attached metadata key %r collides "
                    "with an existing tag value; the existing tag value "
                    "wins", node_id, key,
                )
                continue
            effective[key] = value
        effective["metadata_json"] = json.dumps(
            attached, sort_keys=True, default=str
        )
        return effective

    @staticmethod
    def _condition_result(
        binding: dict, metadata: Dict[str, Any]
    ) -> tuple:
        """Evaluate the binding's own condition parameter, when present
        (digital_output's actuation rule, Requirement 9.4).

        Returns ``(allowed, skip_detail)``: an absent condition allows
        (``(True, None)``); a condition that evaluates false blocks with a
        ``not sent: condition ... evaluated false`` skip detail; an
        unevaluable one blocks with a ``... could not be evaluated`` skip
        detail (never actuate on an unevaluable rule)."""
        condition = (binding.get("parameters") or {}).get("condition")
        if not condition:
            return True, None
        node_id = binding.get("nodeId")
        try:
            result = evaluate_condition(str(condition), metadata)
        except ValueError as e:
            logger.error(
                "Output condition on node %s could not be evaluated: %s; "
                "not actuating", node_id, e,
            )
            return False, (
                "not sent: condition {0!r} could not be evaluated".format(
                    condition)
            )
        if not result:
            logger.info(
                "Output condition on node %s evaluated false; not actuating",
                node_id,
            )
            return False, (
                "not sent: condition {0!r} evaluated false".format(condition)
            )
        return True, None

    # ------------------------------------------------------------------
    # Binding runners
    # ------------------------------------------------------------------

    def _run_digital_output(
        self, parameters: Dict[str, Any], metadata: Dict[str, Any]
    ) -> Optional[str]:
        """Actuate the configured pin/signal type/pulse width (9.4).

        Returns the sent-message detail describing the actuation
        (Requirement 1.3)."""
        pin = parameters["pin"]
        signal_type = str(parameters.get("signal_type", SIGNAL_TYPE_PULSE))
        pulse_width_ms = parameters.get("pulse_width_ms", 100)
        self._dio_actuator(pin, signal_type, pulse_width_ms)
        if signal_type == SIGNAL_TYPE_PULSE:
            return "pulsed pin {0} ({1}ms)".format(pin, pulse_width_ms)
        return "set pin {0} {1}".format(pin, signal_type)

    def _run_mqtt_publish(
        self,
        parameters: Dict[str, Any],
        metadata: Dict[str, Any],
        attached: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        """Publish the rendered payload to the configured broker (9.5).

        ``attached`` (workflow-manager-gaps Requirement 7.7) is the
        metadata map attached to this output node by upstream
        Metadata_Node bindings; when present the rendered payload embeds
        it — a JSON-object payload merges the entries top-level
        (workflow-result keys win, logged), any other payload is wrapped
        as ``{"payload": <rendered>, "metadata": {...}}``. ``None``
        (no Metadata_Node attaches here) keeps the pre-feature payload
        byte-identical (Requirement 7.8).

        With ``greengrass`` enabled the publish is zero-config: it goes
        through the device's Greengrass-managed MQTT (the on-device
        nucleus owns the AWS IoT Core connection), so only the
        topic/payload/qos are used — no broker host/port and no
        certificate paths.

        With ``aws_iot`` enabled the publish targets AWS IoT Core over
        mutual TLS: the thing name becomes the MQTT client id, the
        device-local certificate paths are passed as ``tls_set``
        arguments, a ``broker_port`` left at the plain-MQTT default
        (1883) switches to the standard mutual-TLS port (8883), and the
        qos is clamped to 1 (AWS IoT Core does not support QoS 2). The
        host is ``iot_endpoint`` when set (an IoT Core data endpoint in
        any account/region — mqtt-iot-endpoint), else ``broker_host``.

        ``retain`` (mqtt-retained-publish) sets the MQTT retain bit on
        whichever path is selected. It reaches the publisher as the
        keyword ``retain=True`` only when enabled, so a workflow without
        it (every pre-feature workflow) makes the exact pre-feature
        publisher call; the sent-message detail then carries
        ``, retained`` after the path name.

        ``payload_format`` (bedrock-inspection-chain) ``json`` parses
        ``payload_template`` as JSON once and renders it structurally
        (:func:`render_json_template`: native types, the ``{ulid}`` /
        ``{now_iso}`` / ``{latency_ms}`` functions, unresolved keys
        omitted), serialized with ``ensure_ascii=False``; ``text`` (the
        default) is the pre-feature rendering, byte-identical.
        """
        if str(parameters.get("payload_format") or MQTT_PAYLOAD_FORMAT_TEXT) \
                == MQTT_PAYLOAD_FORMAT_JSON:
            payload_text = self._render_json_payload(
                str(parameters.get("payload_template") or "{inference_json}"),
                metadata,
            )
        else:
            payload = render_template(
                str(parameters.get("payload_template") or "{inference_json}"),
                metadata,
            )
            payload_text = (
                payload if isinstance(payload, str)
                else json.dumps(payload, default=str)
            )
        if attached is not None:
            payload_text = self._embed_attached_metadata(
                payload_text, attached)
        topic = str(parameters["topic"])
        qos = int(parameters.get("qos", 0))
        retain = bool(parameters.get("retain", False))
        # Passed as a keyword only when set: the pinned Publisher_Call
        # shapes for every pre-feature workflow stay `(args, {})`, and a
        # publisher that does not understand the flag fails loudly
        # (TypeError) instead of silently publishing non-retained.
        retain_kwargs = {"retain": True} if retain else {}

        if parameters.get("greengrass"):
            # Zero-config Greengrass-managed publishing: the on-device
            # nucleus owns the AWS IoT Core connection, so only the
            # topic/payload/qos are supplied (no broker host/port, no
            # certificate paths).
            self._greengrass_publisher(
                topic, payload_text, qos, **retain_kwargs)
            return self._mqtt_detail(
                topic, qos, "greengrass", payload_text, retain)

        port = int(parameters.get("broker_port", DEFAULT_MQTT_PORT))

        if not parameters.get("aws_iot"):
            host = str(parameters["broker_host"])
            self._mqtt_publisher(
                host, port, topic, payload_text, qos, **retain_kwargs)
            return self._mqtt_detail(topic, qos, "plain", payload_text, retain)

        missing = [
            name for name in AWS_IOT_REQUIRED_PARAMETERS
            if not parameters.get(name)
        ]
        if missing:
            raise ValueError(
                "AWS IoT publishing requires {0}".format(", ".join(missing)))
        # mqtt-iot-endpoint: an explicit AWS IoT Core data endpoint (any
        # account/region) takes precedence over broker_host on this path;
        # an empty/absent iot_endpoint keeps the pre-feature broker_host
        # behaviour byte-for-byte. A node with neither (only reachable
        # around the validator) fails with a named gap instead of trying
        # to connect to an empty host.
        broker_host = parameters.get("broker_host")
        host = aws_iot_endpoint(
            parameters, str(broker_host) if broker_host is not None else "")
        if not host.strip():
            raise ValueError(
                "AWS IoT publishing requires iot_endpoint or broker_host "
                "(the AWS IoT Core endpoint, e.g. xxxxxxxx-ats.iot.<region>."
                "amazonaws.com)")
        if port == DEFAULT_MQTT_PORT:
            port = AWS_IOT_TLS_PORT
        qos = min(qos, AWS_IOT_MAX_QOS)
        tls = {
            "ca_certs": str(parameters["iot_ca_cert_path"]),
            "certfile": str(parameters["iot_client_cert_path"]),
            "keyfile": str(parameters["iot_private_key_path"]),
        }
        self._mqtt_publisher(
            host, port, topic, payload_text, qos,
            str(parameters["iot_thing_name"]), tls, **retain_kwargs
        )
        return self._mqtt_detail(topic, qos, "aws_iot", payload_text, retain)

    @staticmethod
    def _embed_attached_metadata(
        payload_text: str, attached: Dict[str, Any]
    ) -> str:
        """Embed an attached metadata map into a rendered MQTT payload
        (workflow-manager-gaps Requirement 7.7).

        A payload that parses as a JSON object gets the attached entries
        merged top-level — a workflow-result key wins a collision
        (logged) so result values are never altered or replaced — and is
        re-serialized. Any other payload (non-JSON text, or JSON that is
        not an object) is wrapped as
        ``{"payload": <rendered text>, "metadata": {...attached}}``. A
        merge re-serialization failure falls back to the wrapped form."""
        try:
            parsed = json.loads(payload_text)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            for key in attached:
                if key in parsed:
                    logger.info(
                        "MQTT payload key %r present in both the workflow "
                        "result and the attached metadata; the workflow "
                        "result value wins", key,
                    )
            merged = dict(attached)
            merged.update(parsed)
            try:
                return json.dumps(merged, default=str)
            except (TypeError, ValueError):
                logger.exception(
                    "Re-serializing the metadata-merged MQTT payload "
                    "failed; falling back to the wrapped payload form")
        return json.dumps(
            {"payload": payload_text, "metadata": attached}, default=str)

    @staticmethod
    def _render_json_payload(template: str, metadata: Dict[str, Any]) -> str:
        """The ``payload_format: json`` payload text: ``template`` parsed as
        JSON (a non-JSON template fails the binding loudly; the validator
        rejects it upstream), rendered by :func:`render_json_template` over
        the metadata (plus ``inference_json`` as in text mode) and
        serialized with ``ensure_ascii=False``."""
        try:
            parsed = json.loads(template)
        except ValueError as exc:
            raise ValueError(
                "mqtt_publish payload_template is not valid JSON "
                "(payload_format json): {0}".format(exc)) from exc
        values = dict(metadata)
        values.setdefault(
            "inference_json", json.dumps(metadata, sort_keys=True, default=str)
        )
        return json.dumps(
            render_json_template(parsed, values), ensure_ascii=False,
            default=str)

    @staticmethod
    def _mqtt_detail(
        topic: str, qos: int, path: str, payload_text: str,
        retain: bool = False,
    ) -> str:
        """Compose an mqtt_publish sent-message detail (Requirement 1.1):
        topic, qos, publish path (plain/aws_iot/greengrass), and the rendered
        payload truncated to the preview bound (Requirement 2.3). A retained
        publish (mqtt-retained-publish) appends ``, retained`` to the path
        segment; a non-retained one is the pre-feature string. Signed query
        values (``X-Amz-*``) in the payload are masked in the preview
        (bedrock-inspection-chain; unchanged bytes for any other payload)."""
        from workflow_engine.trigger_runtime import redact_signed_query
        flags = "{0}, retained".format(path) if retain else path
        return "sent to topic '{0}' (qos {1}, {2}): {3}".format(
            topic, qos, flags, _preview(redact_signed_query(payload_text)))

    def _run_s3_upload(
        self,
        parameters: Dict[str, Any],
        metadata: Dict[str, Any],
        binding: dict,
        work_dir: Optional[str],
    ) -> Tuple[Optional[str], Dict[str, Any]]:
        """Upload the frame captured on the node's input branch.

        The ``destination`` template renders over the run metadata (flat
        and dotted placeholders, e.g. ``{trigger.payload_json.body.key}``);
        a placeholder left unresolved, an empty result, or a scheme other
        than ``s3://`` / ``https://`` fails the binding loudly rather than
        uploading to a mistyped target. ``strip_suffix`` / ``append_suffix``
        rewrite the rendered ``s3://`` key only (an https:// presigned URL is
        signed for one exact key). The frame is the binding's
        ``capturePaths["in"]`` file with ``{work_dir}`` resolved against the
        run's work directory -- or, with ``source`` ``input_image`` /
        ``annotated_image`` (bedrock-inspection-chain), the image the
        upstream Bedrock node wrote (``s3_upload_source_path``; the caller
        skips the binding when there is none). Returns ``(detail,
        outputs)``: the sent-message detail ``uploaded <masked destination>
        (<n> bytes)`` and the outputs of :func:`_s3_upload_outputs`
        (``bucket``, ``key``, ``uri``, ``https_url``, ``presigned_url``,
        ...), which ``process_subset`` exposes as ``s3_upload.<nodeId>``."""
        rendered = render_template(
            str(parameters.get("destination") or ""), metadata)
        destination = str(rendered).strip()
        if not destination:
            raise ValueError("s3_upload destination rendered empty")
        if "{" in destination or "}" in destination:
            raise ValueError(
                "s3_upload destination has unresolved placeholder(s): "
                "{0}".format(_mask_destination(destination)))
        if destination.startswith(S3_UPLOAD_SCHEME_S3):
            bucket, key = _split_s3_destination(destination)
            strip_suffix = parameters.get("strip_suffix")
            if strip_suffix and key.endswith(str(strip_suffix)):
                key = key[:-len(str(strip_suffix))]
            append_suffix = parameters.get("append_suffix")
            if append_suffix:
                key += str(append_suffix)
            if not key:
                raise ValueError(
                    "s3_upload key is empty after the suffix rewrite")
            destination = S3_UPLOAD_SCHEME_S3 + bucket + "/" + key
        elif not destination.startswith(S3_UPLOAD_SCHEME_HTTPS):
            raise ValueError(
                "s3_upload destination must start with s3:// or https://, "
                "got {0!r}".format(_mask_destination(destination)[:40]))

        source, source_path = s3_upload_source_path(parameters, binding, metadata)
        if source != S3_UPLOAD_SOURCE_FRAME:
            if source_path is None:
                raise ValueError(
                    "s3_upload has no {0} image for this run".format(source))
            capture_path = source_path
        else:
            capture_path = (binding.get("capturePaths") or {}).get("in")
            if not isinstance(capture_path, str) or not capture_path:
                raise ValueError(
                    "s3_upload node has no captured input frame (the compiled "
                    "binding carries no capturePaths['in'])")
            if S3_UPLOAD_WORK_DIR_TOKEN in capture_path:
                if not work_dir:
                    raise ValueError(
                        "s3_upload needs the run's work directory to resolve "
                        "{work_dir} in its capture path, but none was supplied")
                capture_path = capture_path.replace(S3_UPLOAD_WORK_DIR_TOKEN, work_dir)
        if not os.path.isfile(capture_path):
            raise FileNotFoundError(
                "s3_upload input frame was not captured: {0}".format(capture_path))
        with open(capture_path, "rb") as handle:
            body = handle.read()

        content_type = str(
            parameters.get("content_type") or S3_UPLOAD_DEFAULT_CONTENT_TYPE)
        timeout_s = int(parameters.get("timeout_s") or 10)
        retries = int(parameters.get("retries") if parameters.get("retries") is not None else 1)
        region = parameters.get("region") or None
        # ``expected_bucket_owner`` reaches the uploader as a keyword only
        # when set (and only for an s3:// PutObject), so every other node
        # makes today's exact uploader call.
        owner = parameters.get("expected_bucket_owner")
        owner_kwargs = (
            {"expected_bucket_owner": str(owner)}
            if owner and destination.startswith(S3_UPLOAD_SCHEME_S3) else {}
        )
        self._s3_uploader(
            destination, body, content_type, timeout_s, retries, region,
            **owner_kwargs)
        presign_expiry_s = int(parameters.get("presign_get_expiry_s") or 0)
        outputs = _s3_upload_outputs(
            destination, body, content_type, timeout_s, region,
            presign_expiry_s)
        return "uploaded {0} ({1} bytes)".format(
            _mask_destination(destination), len(body)), outputs

    def _run_opcua_write(
        self, parameters: Dict[str, Any], metadata: Dict[str, Any]
    ) -> Optional[str]:
        """Write the rendered value to the configured server node (9.6).

        When authentication parameters are configured (username/password
        and/or a security policy + client certificate), a security config is
        passed to the writer so it can authenticate; otherwise the writer is
        called with the original three-argument (anonymous) signature.

        Returns the sent-message detail carrying the endpoint, node id, and
        the rendered value (Requirement 1.2).
        """
        value = render_template(
            parameters.get("value_template") or "{is_anomalous}", metadata
        )
        endpoint = str(parameters["endpoint"])
        node_id = str(parameters["node_id"])
        security = _opcua_security_from_params(parameters)
        if security:
            self._opcua_writer(endpoint, node_id, value, security)
        else:
            self._opcua_writer(endpoint, node_id, value)
        return "wrote {0} to {1} at {2}".format(
            _preview(repr(value)), node_id, endpoint)

    def _run_modbus_write(
        self, parameters: Dict[str, Any], metadata: Dict[str, Any]
    ) -> Optional[str]:
        """Write the rendered value to the configured coil or holding
        register on a Modbus TCP server (modbus-tcp-output feature,
        Requirements 4.1-4.4, 4.9).

        The ``value_template`` (default ``{is_anomalous}``) is rendered
        over the run's inference metadata; a coil write coerces the
        rendered value to a boolean via the shared ``_coerce``
        normalization (Requirement 4.2), a holding-register write to an
        integer in 0-65535, raising ``ValueError`` — before any write —
        when the value cannot be coerced or is out of range (Requirements
        4.3, 4.4). The injected ``modbus_writer`` performs the exchange
        (Requirement 4.6; pulse semantics live in the writer).

        Returns the sent-message detail naming the written value, the
        register type and address, the host:port, the unit id, and the
        pulse duration when pulsed (Requirement 4.9).
        """
        rendered = render_template(
            parameters.get("value_template") or "{is_anomalous}", metadata
        )
        host = str(parameters["host"])
        port = int(parameters.get("port", DEFAULT_MODBUS_PORT))
        unit_id = int(parameters.get("unit_id", 1))
        register_type = str(
            parameters.get("register_type") or REGISTER_TYPE_COIL)
        address = int(parameters["address"])
        pulse_ms = int(parameters.get("pulse_ms") or 0)

        if register_type == REGISTER_TYPE_COIL:
            value: Any = bool(_coerce(rendered))
        elif register_type == REGISTER_TYPE_HOLDING_REGISTER:
            coerced = _coerce(rendered)
            try:
                value = int(coerced)
            except (TypeError, ValueError):
                raise ValueError(
                    "Modbus holding-register value {0!r} cannot be coerced "
                    "to an integer in {1}-{2}".format(
                        rendered, MODBUS_REGISTER_MIN, MODBUS_REGISTER_MAX)
                ) from None
            if not MODBUS_REGISTER_MIN <= value <= MODBUS_REGISTER_MAX:
                raise ValueError(
                    "Modbus holding-register value {0!r} is outside the "
                    "permitted range {1}-{2}".format(
                        rendered, MODBUS_REGISTER_MIN, MODBUS_REGISTER_MAX))
        else:
            raise ValueError(
                "Unknown Modbus register type {0!r}".format(register_type))

        self._modbus_writer(
            host, port, unit_id, register_type, address, value, pulse_ms
        )
        pulsed = (
            ", pulse {0}ms".format(pulse_ms)
            if register_type == REGISTER_TYPE_COIL and pulse_ms > 0
            else ""
        )
        return "wrote {0} to {1} {2} at {3}:{4} (unit {5}{6})".format(
            _preview(repr(value)), register_type, address, host, port,
            unit_id, pulsed)
