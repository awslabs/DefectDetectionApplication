"""Workflow_Validator checks V1-V5 and W1 (Requirements 4.1-4.6).

``validate(graph, catalog)`` is a pure function: it always runs every
check (no short-circuiting) and returns the complete list of
:class:`ValidationFinding` records, each carrying severity, a stable
code, a human-readable message, and the associated node or connection
identifier (Requirement 4.6).

| Check | Rule                                                        | Requirement |
|-------|-------------------------------------------------------------|-------------|
| V1    | >=1 input node and >=1 output node                          | 4.1         |
| V2    | every connection joins an output port to an input port with | 4.2         |
|       | compatible types                                            |             |
| V3    | no cycles; report the nodes in each cycle (Tarjan SCC)      | 4.3         |
| V4    | required parameters have values satisfying constraints      | 4.4         |
| V5    | every node reachable from some input node (forward BFS)     | 4.5         |
| W1    | warnings: output node with no incoming connection, unused   | 4.6         |
|       | output ports                                                |             |

Model-reference resolution (vllm-triton-inference Requirements 6.5,
6.12; llamacpp-engine-support Requirement 10.14): when the caller
supplies a ``model_registry`` snapshot (a mapping of model name to
registry record), every ``model_ref`` parameter value is resolved against
it. The record's ``model_type`` must match the node family:
``llm_inference`` nodes require a ``vllm``-typed record, every other node
family (``model_inference``) requires a record that is not of an LLM
type, so neither a ``vllm`` nor a ``llamacpp`` record.
An unresolvable reference (missing record or model-type mismatch)
produces an error finding identifying the node and the model reference.
Callers without a registry snapshot (the vendored device copy, existing
callers) omit the argument and the resolution check is skipped.
"""

from __future__ import annotations

import json
import math
import posixpath
import re
from dataclasses import dataclass
from typing import (
    AbstractSet, Any, Dict, List, Mapping, Optional, Sequence, Tuple,
)

from ..analytics.layout import MAX_MIN_OUTLINE_OVERLAP, parse_expected_regions
from ..analytics.scene import (
    MAX_CLASS_LIST_ITEMS,
    MAX_REQUIRED_CLASSES,
    parse_label_list,
    parse_zone,
)
from ..anomaly_invocation import (
    ADDITIONAL_MODEL_REQUEST_FIELDS_PARAMETER,
    BEDROCK_DEFAULT_MODEL,
    KIND_DOCUMENT,
    UPLOAD_REFERENCE_SCHEME,
    parse_reference_list,
    reference_list_problems,
    resolve_additional_model_request_fields,
    text_only_conflicts,
)
from ..catalog import NODE_CATALOG
from ..catalog import metadata_config
from ..catalog.compatibility import incompatibility_reason
from ..catalog.models import (
    CATEGORY_INPUT,
    CATEGORY_OUTPUT,
    CATEGORY_TRIGGER,
    NodeTypeDescriptor,
    PARAM_TYPE_MODEL_REF,
    PORT_TYPES,
)
from ..catalog.nodes import SOURCE_KIND_TO_SOURCE_TYPE
from ..serializer.models import Node, WorkflowGraph
from ..stream_url import SCHEMES_BY_NODE_TYPE, check_stream_url
from ..text_template import (
    KIND_JSON_OBJECT_IN_SINGLE_BRACES,
    text_template_problem,
)
from .parameters import VIOLATION_REQUIRED, check_parameter_value

# --------------------------------------------------------------------------
# Severities
# --------------------------------------------------------------------------

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"

# --------------------------------------------------------------------------
# Finding codes (stable identifiers shared with the frontend mirror)
# --------------------------------------------------------------------------

# Structural precondition: a node whose type is not in the catalog cannot
# be checked for ports or parameters, so it gets its own error finding.
CODE_UNKNOWN_NODE_TYPE = "UNKNOWN_NODE_TYPE"

# V1 (Requirement 4.1)
CODE_V1_NO_INPUT_NODE = "V1_NO_INPUT_NODE"
CODE_V1_NO_OUTPUT_NODE = "V1_NO_OUTPUT_NODE"

# V2 (Requirement 4.2)
CODE_V2_UNKNOWN_NODE = "V2_UNKNOWN_NODE"
CODE_V2_UNKNOWN_PORT = "V2_UNKNOWN_PORT"
CODE_V2_SOURCE_NOT_OUTPUT = "V2_SOURCE_NOT_OUTPUT"
CODE_V2_TARGET_NOT_INPUT = "V2_TARGET_NOT_INPUT"
CODE_V2_INCOMPATIBLE_TYPES = "V2_INCOMPATIBLE_TYPES"

# V3 (Requirement 4.3)
CODE_V3_CYCLE = "V3_CYCLE"

# V4 (Requirement 4.4)
CODE_V4_MISSING_REQUIRED_PARAMETER = "V4_MISSING_REQUIRED_PARAMETER"
CODE_V4_INVALID_PARAMETER_VALUE = "V4_INVALID_PARAMETER_VALUE"

# V5 (Requirement 4.5)
CODE_V5_UNREACHABLE_NODE = "V5_UNREACHABLE_NODE"

# V6 (workflow-manager-integration-bugfixes Bug 2, Requirements 2.2, 3.2):
# an ``mqtt_publish`` node must declare a publish target. ``broker_host``
# is no longer statically required (so the topic-only Greengrass path is
# not force-failed by V4), so this check keeps a target-less config
# rejected — an error when the node enables neither ``greengrass`` nor
# ``aws_iot`` and supplies no non-empty ``broker_host``.
CODE_V6_MQTT_NO_TARGET = "V6_MQTT_NO_TARGET"

# V7 (triggers-stage-and-unified-input Requirements 4.2, 4.3): a
# CATEGORY_TRIGGER node has no input ports and may only feed an Input's
# activation port, so any connection whose target is a trigger node is an
# illegal stage ordering (a trigger placed downstream of another node).
CODE_V7_STAGE_ORDER = "V7_STAGE_ORDER"

# V8 (trigger-activation-runtime Requirement 1.6): an ``mqtt_subscribe``
# trigger node must declare a connection target, mirroring V6's
# ``mqtt_publish`` rule — an error when the node enables neither
# ``greengrass`` nor ``aws_iot`` and supplies no non-empty
# ``broker_host``. Kept as a code separate from V6 so V6's
# publish-specific message and existing finding sets are untouched.
CODE_V8_MQTT_SUB_NO_TARGET = "V8_MQTT_SUB_NO_TARGET"

# V9 (trigger-activation-runtime Requirements 4.1, 4.2): a workflow has
# exactly one activation model — when the graph contains at least one
# subscription trigger (``mqtt_subscribe`` / ``opcua_subscribe``), every
# CATEGORY_INPUT node must have its ``activation`` input port connected.
# Graphs without the new trigger types produce zero V9 findings
# (``digital_input`` alone does not engage V9).
CODE_V9_MIXED_ACTIVATION_MODEL = "V9_MIXED_ACTIVATION_MODEL"

# V7-coexistence (portal-build-fleet-and-workflow-gates Requirement 8.2):
# note the "V7" prefix was independently assigned by two features; the
# finding-code strings remain distinct (V7_STAGE_ORDER vs
# V7_COEXISTENCE_CONFLICT) so no consumer is ambiguous. Node types
# that cannot coexist in one workflow. The rule table below is grounded
# in real runtime contracts of the workflow engine: the entries are the
# frame-feed source types (``aravis_camera_source``,
# ``custom_python_source``, ``rtsp_camera_source`` and
# ``rtmp_stream_source``), whose single-frame appsrc Frame_Feed
# supports exactly one frame-feed source per workflow (a document
# with more than one frame-feed binding point fails feed planning on the
# device — see workflow_engine.aravis_feed.plan_aravis_feeds). V7
# surfaces that conflict at validation time, one error finding per
# offending node, each naming the full conflicting membership.
CODE_V7_COEXISTENCE_CONFLICT = "V7_COEXISTENCE_CONFLICT"

#: Node types allowed at most once per workflow: two or more instances
#: cannot coexist. Maps type id -> the plain-language reason.
COEXISTENCE_SINGLETON_TYPES: Dict[str, str] = {
    "aravis_camera_source": (
        "the single-frame appsrc feed supports exactly one Aravis "
        "camera source per workflow"
    ),
    # custom-python-source Requirement 8.1: the source node rides the same
    # single-frame appsrc Frame_Feed machinery as the Aravis source.
    "custom_python_source": (
        "the single-frame appsrc feed serves exactly one frame-feed "
        "source per workflow"
    ),
    # rtsp-rtmp-stream-cameras Requirement 2.4: both Stream_Camera_Source
    # types feed the runtime through the same single-frame appsrc
    # Frame_Feed as the Aravis and custom-python sources.
    "rtsp_camera_source": (
        "the single-frame appsrc feed serves exactly one frame-feed "
        "source per workflow"
    ),
    "rtmp_stream_source": (
        "the single-frame appsrc feed serves exactly one frame-feed "
        "source per workflow"
    ),
}

#: Node types that all bind the runtime's single frame feed; at most one
#: node across the whole group may exist per workflow (custom-python-source
#: Requirements 8.1, 8.2; rtsp-rtmp-stream-cameras Requirement 2.4). When
#: TWO OR MORE of these types appear in one workflow, the mixed frame-feed
#: group rule below reports every member of the union; same-type-only
#: multiples stay covered by the singleton rule, so no graph is
#: double-reported.
FRAME_FEED_SOURCE_TYPES = frozenset({
    "aravis_camera_source",
    "custom_python_source",
    # rtsp-rtmp-stream-cameras Requirement 2.4: the Stream_Camera_Source
    # nodes are Frame_Feed_Source_Nodes too.
    "rtsp_camera_source",
    "rtmp_stream_source",
})

# V10 (workflow-manager-gaps Requirement 6.4): Metadata_Node
# configuration validity. One SEVERITY_ERROR finding per violation
# reported by the shared ``catalog.metadata_config`` parsers, so the
# validator, the compiler, and the designer's TypeScript mirror agree
# on what a valid ``metadata`` node configuration is. These codes are
# deliberately NOT in ``generation_gate.STRUCTURAL_ERROR_CODES`` —
# like parameter violations they flow to the client inside the
# findings list without changing gate decisions.
CODE_V10_METADATA_MAPPINGS_INVALID = "V10_METADATA_MAPPINGS_INVALID"
CODE_V10_METADATA_EMPTY_FIELD_PATH = "V10_METADATA_EMPTY_FIELD_PATH"
CODE_V10_METADATA_EMPTY_KEY = "V10_METADATA_EMPTY_KEY"
CODE_V10_METADATA_DUPLICATE_KEY = "V10_METADATA_DUPLICATE_KEY"
CODE_V10_METADATA_TOO_MANY_MAPPINGS = "V10_METADATA_TOO_MANY_MAPPINGS"
CODE_V10_METADATA_STATIC_JSON_INVALID = "V10_METADATA_STATIC_JSON_INVALID"

#: Shared metadata_config error class -> V10 finding code.
_METADATA_ERROR_CODES: Dict[str, str] = {
    metadata_config.ERROR_MAPPINGS_INVALID: CODE_V10_METADATA_MAPPINGS_INVALID,
    metadata_config.ERROR_EMPTY_FIELD_PATH: CODE_V10_METADATA_EMPTY_FIELD_PATH,
    metadata_config.ERROR_EMPTY_KEY: CODE_V10_METADATA_EMPTY_KEY,
    metadata_config.ERROR_DUPLICATE_KEY: CODE_V10_METADATA_DUPLICATE_KEY,
    metadata_config.ERROR_TOO_MANY_MAPPINGS: CODE_V10_METADATA_TOO_MANY_MAPPINGS,
    metadata_config.ERROR_STATIC_JSON_INVALID: CODE_V10_METADATA_STATIC_JSON_INVALID,
}

# V11 (rtsp-rtmp-stream-cameras Requirements 2.1, 2.2): a
# Stream_Camera_Source_Node's ``url`` must be a Stream_URL for its node
# type — the scheme must belong to the type (``rtsp``/``rtsps`` for
# ``rtsp_camera_source``, ``rtmp``/``rtmps`` for ``rtmp_stream_source``),
# there must be a host, and the URL must carry neither embedded user
# information nor a Secret_Query_Parameter, because credentials belong in
# the camera's configuration. The verdict and the message both come from
# the shared ``stream_url.check_stream_url``, so the validator, the
# catalog constraint, the Portal registry and the frontend mirror cannot
# disagree. Like V10 these codes are deliberately NOT in
# ``generation_gate.STRUCTURAL_ERROR_CODES``: they flow to the client
# inside the findings list without changing gate decisions.
CODE_V11_STREAM_URL = "V11_STREAM_URL"

# V12 (rtsp-rtmp-stream-cameras Requirement 2.3): continuous processing is
# its own activation model, so a Stream_Camera_Source_Node in
# ``continuous`` mode may neither have a connection into its
# ``activation`` port nor share the workflow with a Subscription_Trigger.
CODE_V12_CONTINUOUS_ACTIVATION = "V12_CONTINUOUS_ACTIVATION"

# V13 (rtsp-rtmp-stream-cameras Requirements 13.7, 14.6): a
# Scene_Analytics_Node's ``zone``, ``classes``, ``subject_class`` or
# ``required_classes`` value fails to parse through the shared
# ``analytics.scene`` parsers (invalid JSON, a point count outside 3-32, a
# coordinate outside 0-1, an empty or unaddressable label, too many
# labels).
CODE_V13_ANALYTICS_CONFIG_INVALID = "V13_ANALYTICS_CONFIG_INVALID"

# V14 (car-assembly-check Requirement 5.6): a ``layout_check`` node's
# ``expected_regions`` value fails the shared ``analytics.layout`` parser
# (invalid JSON, 0 or more than 10 classes, a bad label, a point count
# outside 3-64, a coordinate outside 0-1, a region under 0.5 % of the
# frame, a self-intersecting ring), or its ``min_iou``,
# ``min_confidence`` or ``min_outline_overlap`` lies outside its range.
CODE_V14_LAYOUT_CONFIG_INVALID = "V14_LAYOUT_CONFIG_INVALID"

# W3 (rtsp-rtmp-stream-cameras Requirement 13.8): a ``detection_counter``
# or ``object_association`` node with no ``model_inference`` node upstream
# has no Detection_List to analyze at runtime — a warning, mirroring
# BEDROCK_CROP_NO_MODEL's shape.
CODE_W3_ANALYTICS_NO_DETECTOR = "W3_ANALYTICS_NO_DETECTOR"

# W4 (car-assembly-check Requirement 5.6): a ``layout_check`` node with no
# ``model_inference`` node upstream has no instance masks to check at
# runtime — a warning, W3's walk with its own consumer type and message.
CODE_W4_LAYOUT_NO_DETECTOR = "W4_LAYOUT_NO_DETECTOR"

# W1 warnings (Requirement 4.6)
CODE_W1_OUTPUT_NODE_NO_INPUT = "W1_OUTPUT_NODE_NO_INPUT"
CODE_W1_UNUSED_OUTPUT_PORT = "W1_UNUSED_OUTPUT_PORT"

# W2 (workflow-manager-gaps Requirement 6.5): in a graph with no
# CATEGORY_TRIGGER node, a Metadata_Node with at least one
# Metadata_Mapping has no trigger payload to resolve its field paths
# against at runtime — exactly one warning per such node; a node
# configured with only static JSON gets none.
CODE_W2_METADATA_NO_TRIGGER = "W2_METADATA_NO_TRIGGER"

# Detection-guided Bedrock inspection checks
# (detection-guided-bedrock-inspection Requirements 3.6, 6.2, 6.3): a
# ``bedrock_inference`` node's ``reference_payload_path`` and a fed
# ``reference`` frame port are mutually exclusive reference sources
# (error); ``crop_detection_index`` without any ``model_inference`` node
# in the graph can never resolve a detection (warning); and
# ``reference_payload_path`` without any CATEGORY_TRIGGER node has no
# trigger payload to resolve against at runtime (warning). Range
# violations (a negative ``crop_detection_index``, a
# ``crop_margin_percent`` outside 0-100) are deliberately NOT
# re-implemented here: the catalog descriptors carry ``min``/``max``
# constraints, so V4 reports them through the existing
# descriptor-constraint mechanism (Requirement 6.4).
CODE_BEDROCK_REFERENCE_CONFLICT = "BEDROCK_REFERENCE_CONFLICT"
CODE_BEDROCK_CROP_NO_MODEL = "BEDROCK_CROP_NO_MODEL"
CODE_BEDROCK_PAYLOAD_NO_TRIGGER = "BEDROCK_PAYLOAD_NO_TRIGGER"
# Reference lists (inspection-format tuning fix): ``reference_payload_path``
# holds one reference per line — an uploaded file (``upload://``), a fixed
# URI or a payload path.
# - BEDROCK_REFERENCE_URI_NOT_ALLOWED (error): a fixed URI line that the
#   device's allow-list would refuse (the lexical ``file://`` rule, or no
#   ``s3://``/``http(s)://`` prefix entry when the list is non-empty).
# - BEDROCK_REFERENCE_LIST_INVALID (error): a statically known list
#   problem (``anomaly_invocation.reference_list_problems``).
# - BEDROCK_REFERENCE_UPLOAD_MISSING (error): an upload line naming a file
#   the workflow does not store; checked only when the caller supplies
#   the stored names (``reference_uploads``).
# - BEDROCK_REFERENCE_MODEL_UNVERIFIED (warning): a list with a document
#   and a model this Portal does not know to accept documents.
CODE_BEDROCK_REFERENCE_URI_NOT_ALLOWED = "BEDROCK_REFERENCE_URI_NOT_ALLOWED"
CODE_BEDROCK_REFERENCE_LIST_INVALID = "BEDROCK_REFERENCE_LIST_INVALID"
CODE_BEDROCK_REFERENCE_UPLOAD_MISSING = "BEDROCK_REFERENCE_UPLOAD_MISSING"
CODE_BEDROCK_REFERENCE_MODEL_UNVERIFIED = "BEDROCK_REFERENCE_MODEL_UNVERIFIED"

#: Lowercased model-id substrings of the models known to accept document
#: blocks in Bedrock Converse (``us.`` profiles and ARNs match too).
DOCUMENT_CAPABLE_MODEL_MARKERS = (
    "amazon.nova-lite", "amazon.nova-pro", "amazon.nova-premier",
    "amazon.nova-2-lite", "anthropic.claude")

# Built-in inspection chain checks (bedrock-inspection-chain): every rule fires
# only on a node that sets one of the NEW parameters off its default, so
# every pre-existing graph produces identical findings.
# - MQTT_PAYLOAD_TEMPLATE_JSON (error): ``mqtt_publish`` with
#   ``payload_format: json`` whose ``payload_template`` is not a JSON
#   object or array — the executor renders that template structurally.
# - S3_UPLOAD_SOURCE_NO_BEDROCK (error): ``s3_upload`` with ``source``
#   other than ``frame`` whose ``in`` port is not fed by exactly one
#   ``bedrock_inference`` node — the image comes from that node's run
#   metadata, so there is nothing to upload otherwise.
# - BEDROCK_EXPECTED_COUNT_PATH (warning): ``expected_count_path`` set in
#   a graph with no CATEGORY_TRIGGER node (mirrors
#   BEDROCK_PAYLOAD_NO_TRIGGER: no trigger payload to resolve against).
# - BEDROCK_INSPECTION_INPUTS (error): ``answer_format: inspection`` with
#   ``crop_detection_index`` set or a connected ``reference`` port — the
#   inspection path judges the whole frame, and its references come only
#   from ``reference_payload_path``.
# - BEDROCK_BUDGET_TOO_SMALL (warning): ``0 < budget_s <
#   attempt_timeout_s`` — the first attempt would always overrun the
#   budget. Range violations stay with V4 (descriptor min/max).
CODE_MQTT_PAYLOAD_TEMPLATE_JSON = "MQTT_PAYLOAD_TEMPLATE_JSON"
CODE_S3_UPLOAD_SOURCE_NO_BEDROCK = "S3_UPLOAD_SOURCE_NO_BEDROCK"
CODE_BEDROCK_EXPECTED_COUNT_PATH = "BEDROCK_EXPECTED_COUNT_PATH"
CODE_BEDROCK_INSPECTION_INPUTS = "BEDROCK_INSPECTION_INPUTS"
CODE_BEDROCK_BUDGET_TOO_SMALL = "BEDROCK_BUDGET_TOO_SMALL"

# Model request fields check (bedrock-additional-model-request-fields):
# - BEDROCK_REQUEST_FIELDS_JSON (error): ``additional_model_request_fields``
#   set to anything other than a JSON object. Fires only when the
#   parameter is non-empty, so every pre-existing graph produces identical
#   findings. Whether the selected model ACCEPTS the fields cannot be
#   known here; Bedrock answers that with a ValidationException at run
#   time, recorded against the node.
CODE_BEDROCK_REQUEST_FIELDS_JSON = "BEDROCK_REQUEST_FIELDS_JSON"

# Text-only request check (bedrock-text-only-requests):
# - BEDROCK_TEXT_ONLY_INPUTS (error): ``send_images`` unchecked together
#   with an option that needs an image: ``answer_format: inspection``,
#   ``crop_detection_index``, a connected ``reference`` port,
#   ``reference_payload_path`` or ``annotate``. Fires only when
#   ``send_images`` is unchecked (it defaults to checked), so every
#   pre-existing graph produces identical findings. The device applies
#   the same rule (``text_only_conflicts``) and fails such a node before
#   any Bedrock call.
CODE_BEDROCK_TEXT_ONLY_INPUTS = "BEDROCK_TEXT_ONLY_INPUTS"

# Text template check:
# - TEXT_TEMPLATE_UNRENDERABLE (error): a text template of an output node
#   that the device can render for no run values, so that the node could
#   never send: a dotted placeholder between doubled braces, a
#   placeholder inside another one, a JSON object written with single
#   braces, a template that ``str.format`` cannot read, or a placeholder
#   that no value fills. Judged by ``text_template.text_template_problem``,
#   which follows the device's ``render_template``. A template that some
#   run values render produces no finding, so a graph that packaged and
#   ran before produces the findings it produced before. A graph that
#   packaged and whose node failed at every run now has an error.
CODE_TEXT_TEMPLATE_UNRENDERABLE = "TEXT_TEMPLATE_UNRENDERABLE"

# Model-reference resolution against a registry snapshot
# (vllm-triton-inference Requirements 6.5, 6.12; llamacpp-engine-support
# Requirement 10.14): the reference names no record in the snapshot, or
# the record's model type does not match the node family (llm_inference
# requires ``vllm``; model_inference and every other family requires a
# type that is not an LLM type, so neither ``vllm`` nor ``llamacpp``).
CODE_MODEL_REF_UNRESOLVED = "MODEL_REF_UNRESOLVED"

#: Model_Registry record ``model_type`` value of vLLM_Model_Records.
MODEL_TYPE_VLLM = "vllm"

#: Model_Registry record ``model_type`` value of LlamaCpp_Model_Records.
MODEL_TYPE_LLAMACPP = "llamacpp"

#: The ``model_type`` values of LLM records. A node type other than
#: ``llm_inference`` accepts a record of none of them.
LLM_MODEL_TYPES = (MODEL_TYPE_VLLM, MODEL_TYPE_LLAMACPP)

#: Node type whose ``model_ref`` parameters must resolve to a
#: ``vllm``-typed record; every other node family requires a record
#: whose type is not in ``LLM_MODEL_TYPES``.
TYPE_LLM_INFERENCE = "llm_inference"

#: Output node type that publishes over MQTT; V6 requires it to declare a
#: publish target (Greengrass, AWS IoT Core, or a plain broker host).
TYPE_MQTT_PUBLISH = "mqtt_publish"

#: Trigger node type that subscribes over MQTT; V8 requires it to declare
#: a connection target (Greengrass, AWS IoT Core, or a plain broker host).
TYPE_MQTT_SUBSCRIBE = "mqtt_subscribe"

#: Trigger node type that subscribes to an OPC UA monitored node.
TYPE_OPCUA_SUBSCRIBE = "opcua_subscribe"

#: Post-processing node type that attaches trigger-payload mappings and
#: static JSON to downstream output results (workflow-manager-gaps
#: Requirement 6). V10 and W2 fire only on nodes of this type, so
#: metadata-free graphs produce identical findings (Requirement 8.1).
TYPE_METADATA = "metadata"

#: Inference node type calling the Bedrock Converse API; the
#: detection-guided inspection checks fire only on nodes of this type,
#: so Bedrock-free graphs produce identical findings.
TYPE_BEDROCK_INFERENCE = "bedrock_inference"

#: Inference node type running the deployed vision model; its presence
#: is what populates the run's detection list, so ``crop_detection_index``
#: is meaningless without it (Requirement 6.2).
TYPE_MODEL_INFERENCE = "model_inference"

#: The reference-image input port on ``bedrock_inference`` nodes; a fed
#: reference port and ``reference_payload_path`` are mutually exclusive
#: reference sources (Requirement 3.6).
BEDROCK_REFERENCE_PORT = "reference"

#: Output node type uploading an image to S3 (bedrock-inspection-chain): the
#: ``source`` check fires only on nodes of this type, and its frame input
#: port is ``in``.
TYPE_S3_UPLOAD = "s3_upload"
S3_UPLOAD_IN_PORT = "in"

#: Output node types that write a rendered value to a PLC.
TYPE_OPCUA_WRITE = "opcua_write"
TYPE_MODBUS_WRITE = "modbus_write"

#: Output node type -> the parameter that the device renders as a text
#: template with ``render_template``. ``mqtt_publish`` renders it as
#: text unless ``payload_format`` is json.
TEXT_TEMPLATE_PARAMETERS: Dict[str, str] = {
    TYPE_MQTT_PUBLISH: "payload_template",
    TYPE_S3_UPLOAD: "destination",
    TYPE_OPCUA_WRITE: "value_template",
    TYPE_MODBUS_WRITE: "value_template",
}

#: The ``s3_upload.source`` value that uploads the captured frame (the
#: default; needs no Bedrock feeder).
S3_UPLOAD_SOURCE_FRAME = "frame"

#: The ``bedrock_inference.answer_format`` value engaging the inspection
#: path, and the ``mqtt_publish.payload_format`` value engaging the JSON
#: payload mode.
BEDROCK_ANSWER_FORMAT_INSPECTION = "inspection"
MQTT_PAYLOAD_FORMAT_JSON = "json"

#: The subscription trigger node types whose presence engages the V9
#: mixed-activation-model rule (``digital_input`` is deliberately absent:
#: its activation behavior is unchanged by trigger-activation-runtime).
SUBSCRIPTION_TRIGGER_TYPES = frozenset({TYPE_MQTT_SUBSCRIBE, TYPE_OPCUA_SUBSCRIBE})

#: The unified input node type: one palette entry whose ``source_kind``
#: selects the underlying frame source. V11 and V12 evaluate a unified
#: node through that effective source type, so save-time validation of an
#: unexpanded graph agrees with compile-time validation of the graph the
#: compiler's ``expand_unified_inputs`` produces.
TYPE_UNIFIED_INPUT = "unified_input"

#: The ``source_kind`` parameter carrying a unified node's effective type.
SOURCE_KIND_PARAMETER = "source_kind"

#: The Stream_Camera_Source_Node types (rtsp-rtmp-stream-cameras
#: Requirements 2.1-2.3). Derived from the shared scheme map, which is the
#: single source of truth for which schemes each type accepts, so a type
#: can never be checked by V11 without an accepted-scheme list.
STREAM_SOURCE_TYPES = frozenset(SCHEMES_BY_NODE_TYPE)

#: The Stream_Camera_Source_Node parameter selecting the activation model,
#: and the value that makes continuous processing its own activation model
#: (Requirement 2.3). The value used is the node's effective one, so the
#: descriptor default (``continuous``) counts.
PROCESSING_MODE_PARAMETER = "processing_mode"
PROCESSING_MODE_CONTINUOUS = "continuous"

#: The ``url`` parameter V11 checks on a Stream_Camera_Source_Node.
STREAM_URL_PARAMETER = "url"

#: The Scene_Analytics_Node types (rtsp-rtmp-stream-cameras Requirements
#: 13.1, 14.1, 15.1). ``event_gate`` carries none of the parsed
#: parameters, so V13 never reports it; it is listed for consumers that
#: need the family.
TYPE_DETECTION_COUNTER = "detection_counter"
TYPE_OBJECT_ASSOCIATION = "object_association"
TYPE_EVENT_GATE = "event_gate"
SCENE_ANALYTICS_TYPES = frozenset({
    TYPE_DETECTION_COUNTER, TYPE_OBJECT_ASSOCIATION, TYPE_EVENT_GATE,
})

#: The Scene_Analytics_Node types that consume a Detection_List and so
#: need a detector upstream (W3, Requirement 13.8). ``event_gate`` gates on
#: a condition over whatever metadata exists, so it is not included.
DETECTION_CONSUMER_TYPES = frozenset({
    TYPE_DETECTION_COUNTER, TYPE_OBJECT_ASSOCIATION,
})

#: The Layout Check node type (car-assembly-check Requirement 5.1). It is
#: deliberately not a Scene_Analytics_Node type: SCENE_ANALYTICS_TYPES
#: feeds the packager's stream feature floor and the V13/W3 scope, which
#: stay as they were; V14 and W4 cover this type.
TYPE_LAYOUT_CHECK = "layout_check"

#: The ``layout_check`` parameter V14 parses with the shared
#: ``analytics.layout`` parser.
LAYOUT_REGIONS_PARAMETER = "expected_regions"

#: The ``layout_check`` thresholds V14 range-checks when their value is a
#: number or a numeric string: name, inclusive bounds, and the problem
#: sentence (the Workflow_Builder's inline mirror reports the same text).
_LAYOUT_RANGE_PARAMETERS: Tuple[Tuple[str, float, float, str], ...] = (
    ("min_iou", 0.01, 1.0, "The value must be between 0.01 and 1."),
    ("min_confidence", 0.0, 1.0, "The value must be between 0 and 1."),
    ("min_outline_overlap", 0.0, MAX_MIN_OUTLINE_OVERLAP,
     "The value must be between 0 and 0.5."),
)

#: A decimal number as text (ASCII digits, optional sign and exponent):
#: the numeric strings V14 range-checks. The inline mirror uses the same
#: pattern, and both languages read such a text to the same double.
_LAYOUT_NUMBER_TEXT = re.compile(
    r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
)

#: Scene_Analytics_Node type -> the parameters V13 parses on it, each with
#: the shared ``analytics.scene`` parser that defines "well formed" and the
#: item cap that parser takes. ``subject_class`` is a single label, hence a
#: cap of 1: a comma-separated value there would be read as one label key
#: (``person_dog``) that matches no detection, so it is reported instead.
_ANALYTICS_LABEL_PARAMETERS: Dict[str, Dict[str, int]] = {
    TYPE_DETECTION_COUNTER: {"classes": MAX_CLASS_LIST_ITEMS},
    TYPE_OBJECT_ASSOCIATION: {
        "subject_class": 1,
        "required_classes": MAX_REQUIRED_CLASSES,
    },
}

#: Scene_Analytics_Node type -> its Zone parameters (Requirement 13.7).
_ANALYTICS_ZONE_PARAMETERS: Dict[str, Tuple[str, ...]] = {
    TYPE_DETECTION_COUNTER: ("zone",),
    TYPE_OBJECT_ASSOCIATION: ("zone",),
}

#: The activation input port name on CATEGORY_INPUT nodes (the unified
#: input node and the four legacy sources all declare it).
ACTIVATION_PORT = "activation"


@dataclass(frozen=True)
class ValidationFinding:
    """One validation error or warning (Requirement 4.6).

    ``node_id`` / ``connection_id`` identify the associated graph element
    (at most one is set; both are None only for graph-level findings such
    as V1). ``to_dict`` emits the wire form with camelCase keys.
    """

    severity: str  # SEVERITY_ERROR | SEVERITY_WARNING
    code: str
    message: str
    node_id: Optional[str] = None
    connection_id: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "nodeId": self.node_id,
            "connectionId": self.connection_id,
        }


def validate(
    graph: WorkflowGraph,
    catalog: Sequence[NodeTypeDescriptor] = NODE_CATALOG,
    model_registry: Optional[Mapping[str, Any]] = None,
    reference_uploads: Optional[AbstractSet[str]] = None,
) -> List[ValidationFinding]:
    """Run all validator checks on ``graph`` and return every finding.

    All checks always run; nothing short-circuits. The result is the
    complete list of errors and warnings, each with the associated node
    or connection identifier (Requirement 4.6).

    ``model_registry`` is an optional Model_Registry snapshot — a mapping
    of model name to registry record (each record a mapping whose
    ``model_type`` key discriminates LLM records, ``vllm`` and
    ``llamacpp``, from vision records). When supplied, every
    ``model_ref`` parameter value is resolved against it with the
    model-type/node-family rule (vllm-triton-inference Requirements 6.5,
    6.12; llamacpp-engine-support Requirement 10.14); when omitted (the
    default) the resolution check is skipped and behavior is unchanged.

    ``reference_uploads`` is the set of uploaded reference file names
    (``"{sha256}.{ext}"``) the workflow stores. When supplied, every
    well-formed ``upload://`` line of a ``bedrock_inference`` node's
    ``reference_payload_path`` must name one of them
    (``BEDROCK_REFERENCE_UPLOAD_MISSING``); when omitted the existence
    check is skipped.
    """
    descriptors: Dict[str, NodeTypeDescriptor] = {d.type_id: d for d in catalog}

    findings: List[ValidationFinding] = []

    # Node id -> descriptor for nodes whose type is known; unknown types
    # get an error finding and are excluded from port/parameter checks.
    typed_nodes: Dict[str, NodeTypeDescriptor] = {}
    for node in graph.nodes:
        descriptor = descriptors.get(node.type)
        if descriptor is None:
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                CODE_UNKNOWN_NODE_TYPE,
                "Node '{0}' has unknown type '{1}'".format(node.id, node.type),
                node_id=node.id,
            ))
        else:
            typed_nodes[node.id] = descriptor

    findings.extend(_check_v1(graph, typed_nodes))
    findings.extend(_check_v2(graph, typed_nodes))
    findings.extend(_check_v3(graph))
    findings.extend(_check_v4(graph, typed_nodes))
    findings.extend(_check_v5(graph, typed_nodes))
    findings.extend(_check_v6(graph, typed_nodes))
    findings.extend(_check_v7_coexistence(graph))
    findings.extend(_check_w1(graph, typed_nodes))
    findings.extend(_check_v7(graph, typed_nodes))
    findings.extend(_check_v8(graph, typed_nodes))
    findings.extend(_check_v9(graph, typed_nodes))
    findings.extend(_check_v10_metadata(graph, typed_nodes))
    findings.extend(_check_w2_metadata_no_trigger(graph, typed_nodes))
    findings.extend(_check_bedrock_inspection(
        graph, typed_nodes, reference_uploads=reference_uploads))
    findings.extend(_check_v11_stream_url(graph, typed_nodes))
    findings.extend(_check_v12_continuous_activation(graph, typed_nodes))
    findings.extend(_check_v13_analytics_config(graph, typed_nodes))
    findings.extend(_check_w3_analytics_no_detector(graph))
    findings.extend(_check_v14_layout_config(graph, typed_nodes))
    findings.extend(_check_w4_layout_no_detector(graph))
    findings.extend(_check_inspection_chain(graph, typed_nodes))
    findings.extend(_check_bedrock_request_fields(graph, typed_nodes))
    findings.extend(_check_bedrock_text_only(graph, typed_nodes))
    findings.extend(_check_text_templates(graph, typed_nodes))
    if model_registry is not None:
        findings.extend(_check_model_references(graph, typed_nodes, model_registry))

    return findings


# --------------------------------------------------------------------------
# Port resolution
# --------------------------------------------------------------------------

def _resolved_ports(node: Node, descriptor: NodeTypeDescriptor) -> tuple:
    """Return ``(inputs, outputs)`` as ``{port_name: port_type}`` maps.

    Custom Python nodes declare their input and output port types per
    node instance (Requirement 2.7): when the descriptor exposes
    ``input_port_type`` / ``output_port_type`` parameters and the node
    carries a known port type value, that value overrides the declared
    default type of the node's ports.
    """
    inputs = {port.name: port.port_type for port in descriptor.inputs}
    outputs = {port.name: port.port_type for port in descriptor.outputs}

    parameter_names = {parameter.name for parameter in descriptor.parameters}

    if "input_port_type" in parameter_names:
        override = node.parameters.get("input_port_type")
        if override in PORT_TYPES:
            inputs = {name: override for name in inputs}
    if "output_port_type" in parameter_names:
        override = node.parameters.get("output_port_type")
        if override in PORT_TYPES:
            outputs = {name: override for name in outputs}

    return inputs, outputs


# --------------------------------------------------------------------------
# V1: at least one input node and one output node (Requirement 4.1)
# --------------------------------------------------------------------------

def _check_v1(graph: WorkflowGraph, typed_nodes: Dict[str, NodeTypeDescriptor]) -> List[ValidationFinding]:
    findings = []
    categories = {descriptor.category for descriptor in typed_nodes.values()}
    if not (categories & {CATEGORY_INPUT, CATEGORY_TRIGGER}):
        findings.append(ValidationFinding(
            SEVERITY_ERROR,
            CODE_V1_NO_INPUT_NODE,
            "Workflow must contain at least one input node",
        ))
    if CATEGORY_OUTPUT not in categories:
        findings.append(ValidationFinding(
            SEVERITY_ERROR,
            CODE_V1_NO_OUTPUT_NODE,
            "Workflow must contain at least one output node",
        ))
    return findings


# --------------------------------------------------------------------------
# V2: connection port direction and type compatibility (Requirement 4.2)
# --------------------------------------------------------------------------

def _check_v2(graph: WorkflowGraph, typed_nodes: Dict[str, NodeTypeDescriptor]) -> List[ValidationFinding]:
    findings = []
    for connection in graph.connections:
        source_type = _endpoint_port_type(
            graph, typed_nodes, connection, connection.source.node,
            connection.source.port, is_source=True, findings=findings,
        )
        target_type = _endpoint_port_type(
            graph, typed_nodes, connection, connection.target.node,
            connection.target.port, is_source=False, findings=findings,
        )
        if source_type is None or target_type is None:
            continue

        reason = incompatibility_reason(source_type, target_type)
        if reason is not None:
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                CODE_V2_INCOMPATIBLE_TYPES,
                "Connection '{0}': {1}".format(connection.id, reason),
                connection_id=connection.id,
            ))
    return findings


def _endpoint_port_type(
    graph: WorkflowGraph,
    typed_nodes: Dict[str, NodeTypeDescriptor],
    connection,
    node_id: str,
    port_name: str,
    is_source: bool,
    findings: List[ValidationFinding],
) -> Optional[str]:
    """Resolve the port type of one connection endpoint, appending V2
    findings for unknown nodes/ports and wrong port direction."""
    role = "source" if is_source else "target"

    node = graph.node_by_id(node_id)
    if node is None or node_id not in typed_nodes:
        # Missing node, or a node whose type is unknown (already reported
        # by UNKNOWN_NODE_TYPE) — the endpoint cannot be resolved.
        if node is None:
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                CODE_V2_UNKNOWN_NODE,
                "Connection '{0}' {1} references unknown node '{2}'".format(
                    connection.id, role, node_id
                ),
                connection_id=connection.id,
            ))
        return None

    inputs, outputs = _resolved_ports(node, typed_nodes[node_id])
    expected = outputs if is_source else inputs
    opposite = inputs if is_source else outputs

    if port_name in expected:
        return expected[port_name]

    if port_name in opposite:
        # The port exists but has the wrong direction: a connection must
        # start at an output port and end at an input port.
        code = CODE_V2_SOURCE_NOT_OUTPUT if is_source else CODE_V2_TARGET_NOT_INPUT
        direction = "an output" if is_source else "an input"
        findings.append(ValidationFinding(
            SEVERITY_ERROR,
            code,
            "Connection '{0}' {1} port '{2}' on node '{3}' is not {4} port".format(
                connection.id, role, port_name, node_id, direction
            ),
            connection_id=connection.id,
        ))
        return None

    findings.append(ValidationFinding(
        SEVERITY_ERROR,
        CODE_V2_UNKNOWN_PORT,
        "Connection '{0}' {1} references unknown port '{2}' on node '{3}'".format(
            connection.id, role, port_name, node_id
        ),
        connection_id=connection.id,
    ))
    return None


# --------------------------------------------------------------------------
# V3: cycle detection via Tarjan SCC (Requirement 4.3)
# --------------------------------------------------------------------------

def _check_v3(graph: WorkflowGraph) -> List[ValidationFinding]:
    node_ids = [node.id for node in graph.nodes]
    known = set(node_ids)

    successors: Dict[str, List[str]] = {node_id: [] for node_id in node_ids}
    self_loops = set()
    for connection in graph.connections:
        source = connection.source.node
        target = connection.target.node
        if source in known and target in known:
            if target not in successors[source]:
                successors[source].append(target)
            if source == target:
                self_loops.add(source)

    findings = []
    for scc in _tarjan_sccs(node_ids, successors):
        is_cycle = len(scc) > 1 or (len(scc) == 1 and scc[0] in self_loops)
        if not is_cycle:
            continue
        # Report every node participating in the cycle, each finding
        # naming the full cycle membership (Requirement 4.3).
        members = ", ".join(sorted(scc))
        for node_id in sorted(scc):
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                CODE_V3_CYCLE,
                "Node '{0}' participates in a cycle with nodes: {1}".format(
                    node_id, members
                ),
                node_id=node_id,
            ))
    return findings


def _tarjan_sccs(node_ids: List[str], successors: Dict[str, List[str]]) -> List[List[str]]:
    """Iterative Tarjan strongly-connected-components."""
    index_counter = 0
    index: Dict[str, int] = {}
    lowlink: Dict[str, int] = {}
    stack: List[str] = []
    on_stack = set()
    sccs: List[List[str]] = []

    for root in node_ids:
        if root in index:
            continue
        work = [(root, 0)]
        while work:
            node, next_child = work[-1]
            if node not in index:
                index[node] = lowlink[node] = index_counter
                index_counter += 1
                stack.append(node)
                on_stack.add(node)

            descended = False
            children = successors.get(node, [])
            for position in range(next_child, len(children)):
                child = children[position]
                if child not in index:
                    work[-1] = (node, position + 1)
                    work.append((child, 0))
                    descended = True
                    break
                if child in on_stack:
                    lowlink[node] = min(lowlink[node], index[child])
            if descended:
                continue

            if lowlink[node] == index[node]:
                scc = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    scc.append(member)
                    if member == node:
                        break
                sccs.append(scc)

            work.pop()
            if work:
                parent = work[-1][0]
                lowlink[parent] = min(lowlink[parent], lowlink[node])

    return sccs


# --------------------------------------------------------------------------
# V4: required parameters satisfy constraints (Requirement 4.4)
# --------------------------------------------------------------------------

def _check_v4(graph: WorkflowGraph, typed_nodes: Dict[str, NodeTypeDescriptor]) -> List[ValidationFinding]:
    findings = []
    for node in graph.nodes:
        descriptor = typed_nodes.get(node.id)
        if descriptor is None:
            continue
        for parameter in descriptor.parameters:
            value = _effective_value(node, parameter)
            violation = check_parameter_value(parameter, value)
            if violation is None:
                continue
            code = (
                CODE_V4_MISSING_REQUIRED_PARAMETER
                if violation.code == VIOLATION_REQUIRED
                else CODE_V4_INVALID_PARAMETER_VALUE
            )
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                code,
                "Node '{0}': {1}".format(node.id, violation.message),
                node_id=node.id,
            ))
    return findings


def _effective_value(node: Node, parameter) -> Any:
    """The value V4 validates: the explicitly set value when the key is
    present (an explicit null counts as cleared), else the declared
    default (a default is a value, so required parameters with defaults
    are satisfied when omitted)."""
    if parameter.name in node.parameters:
        return node.parameters[parameter.name]
    return parameter.default


# --------------------------------------------------------------------------
# Model-reference resolution against a Model_Registry snapshot
# (vllm-triton-inference Requirements 6.5, 6.12)
# --------------------------------------------------------------------------

def _record_model_type(record: Any) -> Optional[str]:
    """The ``model_type`` of one registry record. Records are mappings
    (the stored Model_Registry item shape); a bare string is accepted as
    the model type itself for snapshot convenience."""
    if isinstance(record, str):
        return record
    if isinstance(record, Mapping):
        model_type = record.get("model_type")
        return model_type if isinstance(model_type, str) else None
    return None


def _check_model_references(
    graph: WorkflowGraph,
    typed_nodes: Dict[str, NodeTypeDescriptor],
    model_registry: Mapping[str, Any],
) -> List[ValidationFinding]:
    """Resolve every ``model_ref`` parameter value against the registry
    snapshot with the model-type/node-family rule: ``llm_inference``
    requires a ``vllm``-typed record (Requirement 6.12), so it refuses a
    ``llamacpp`` record as it refuses a vision record; every other node
    family (``model_inference``) refuses a record whose type is in
    ``LLM_MODEL_TYPES`` (llamacpp-engine-support Requirement 10.14), and
    the finding names the record's own type. Missing or blank values are
    V4's concern and are skipped here."""
    findings = []
    for node in graph.nodes:
        descriptor = typed_nodes.get(node.id)
        if descriptor is None:
            continue
        requires_vllm = node.type == TYPE_LLM_INFERENCE
        for parameter in descriptor.parameters:
            if parameter.param_type != PARAM_TYPE_MODEL_REF:
                continue
            reference = _effective_value(node, parameter)
            if not isinstance(reference, str) or not reference:
                # Missing/blank/mistyped values are reported by V4
                # (required, min_length, type) — nothing to resolve.
                continue

            if reference not in model_registry:
                family = "vLLM model" if requires_vllm else "model"
                findings.append(ValidationFinding(
                    SEVERITY_ERROR,
                    CODE_MODEL_REF_UNRESOLVED,
                    "Node '{0}': model reference '{1}' (parameter '{2}') "
                    "does not resolve to a registered {3} in the use "
                    "case's model registry".format(
                        node.id, reference, parameter.name, family
                    ),
                    node_id=node.id,
                ))
                continue

            model_type = _record_model_type(model_registry[reference])
            is_vllm = model_type == MODEL_TYPE_VLLM
            is_llm = model_type in LLM_MODEL_TYPES
            if requires_vllm and not is_vllm:
                findings.append(ValidationFinding(
                    SEVERITY_ERROR,
                    CODE_MODEL_REF_UNRESOLVED,
                    "Node '{0}': model reference '{1}' (parameter '{2}') "
                    "resolves to a record of model type '{3}', but node "
                    "type '{4}' requires a '{5}'-typed model".format(
                        node.id, reference, parameter.name,
                        model_type, node.type, MODEL_TYPE_VLLM
                    ),
                    node_id=node.id,
                ))
            elif not requires_vllm and is_llm:
                findings.append(ValidationFinding(
                    SEVERITY_ERROR,
                    CODE_MODEL_REF_UNRESOLVED,
                    "Node '{0}': model reference '{1}' (parameter '{2}') "
                    "resolves to a '{3}'-typed record, but node type "
                    "'{4}' requires a non-'{3}' model".format(
                        node.id, reference, parameter.name,
                        model_type, node.type
                    ),
                    node_id=node.id,
                ))
    return findings


# --------------------------------------------------------------------------
# V5: reachability from input nodes via forward BFS (Requirement 4.5)
# --------------------------------------------------------------------------

def _check_v5(graph: WorkflowGraph, typed_nodes: Dict[str, NodeTypeDescriptor]) -> List[ValidationFinding]:
    known = {node.id for node in graph.nodes}
    successors: Dict[str, List[str]] = {node_id: [] for node_id in known}
    for connection in graph.connections:
        source = connection.source.node
        target = connection.target.node
        if source in known and target in known:
            successors[source].append(target)

    roots = [
        node.id for node in graph.nodes
        if typed_nodes.get(node.id) is not None
        and typed_nodes[node.id].category in (CATEGORY_INPUT, CATEGORY_TRIGGER)
    ]

    visited = set(roots)
    frontier = list(roots)
    while frontier:
        current = frontier.pop()
        for child in successors.get(current, []):
            if child not in visited:
                visited.add(child)
                frontier.append(child)

    findings = []
    for node in graph.nodes:
        if node.id not in visited:
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                CODE_V5_UNREACHABLE_NODE,
                "Node '{0}' is not reachable from any input node".format(node.id),
                node_id=node.id,
            ))
    return findings


# --------------------------------------------------------------------------
# V6: mqtt_publish must declare a publish target
# (workflow-manager-integration-bugfixes Bug 2, Requirements 2.2, 3.2)
# --------------------------------------------------------------------------

def _check_v6(graph: WorkflowGraph, typed_nodes: Dict[str, NodeTypeDescriptor]) -> List[ValidationFinding]:
    """Every ``mqtt_publish`` node must name a publish target.

    Since Bug 2 relaxed ``broker_host`` from statically-required to
    optional (so a topic-only Greengrass config is not force-failed by
    V4), this check keeps a target-less config rejected under a dedicated
    code: an error when the node enables neither the Greengrass path
    (``greengrass``) nor the AWS IoT Core path (``aws_iot``) and supplies
    no non-empty ``broker_host``. This preserves the pre-Bug-2
    accept/reject outcome for the plain-broker path while allowing the new
    topic-only Greengrass config to validate. It does not double-report
    with V4 (``broker_host`` is no longer statically required, so V4 never
    fires for it)."""
    findings = []
    for node in graph.nodes:
        if node.type != TYPE_MQTT_PUBLISH:
            continue
        descriptor = typed_nodes.get(node.id)
        if descriptor is None:
            continue
        values = {
            parameter.name: _effective_value(node, parameter)
            for parameter in descriptor.parameters
        }
        greengrass = bool(values.get("greengrass"))
        aws_iot = bool(values.get("aws_iot"))
        broker_host = values.get("broker_host")
        has_broker_host = isinstance(broker_host, str) and broker_host.strip() != ""
        if not (greengrass or aws_iot or has_broker_host):
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                CODE_V6_MQTT_NO_TARGET,
                "Node '{0}': mqtt_publish requires a publish target — enable "
                "'greengrass', enable 'aws_iot', or set 'broker_host'".format(node.id),
                node_id=node.id,
            ))
    return findings


# --------------------------------------------------------------------------
# V7: trigger stage ordering
# (triggers-stage-and-unified-input Requirements 4.2, 4.3)
# --------------------------------------------------------------------------

def _check_v7(graph: WorkflowGraph, typed_nodes: Dict[str, NodeTypeDescriptor]) -> List[ValidationFinding]:
    """A ``CATEGORY_TRIGGER`` node has no input ports and may only feed an
    Input's activation port, so any connection whose target resolves to a
    trigger node is an illegal ordering — the only way to place a trigger
    downstream of another node. The check is target-category based, which
    also makes the legal ``Trigger -> Unified activation-port`` case pass
    automatically (its target is the ``CATEGORY_INPUT`` unified node)."""
    findings = []
    for connection in graph.connections:
        target = typed_nodes.get(connection.target.node)
        if target is not None and target.category == CATEGORY_TRIGGER:
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                CODE_V7_STAGE_ORDER,
                "Connection '{0}' targets trigger node '{1}': a trigger may not be "
                "downstream of any node (Trigger -> Input ordering)".format(
                    connection.id, connection.target.node
                ),
                connection_id=connection.id,
            ))
    return findings


# --------------------------------------------------------------------------
# V8: mqtt_subscribe must declare a connection target
# (trigger-activation-runtime Requirement 1.6)
# --------------------------------------------------------------------------

def _check_v8(graph: WorkflowGraph, typed_nodes: Dict[str, NodeTypeDescriptor]) -> List[ValidationFinding]:
    """Every ``mqtt_subscribe`` node must name a connection target.

    V6's target logic applied to the subscribe trigger: ``broker_host``
    is not statically required (so a topic-only Greengrass config is not
    force-failed by V4), so this check rejects a target-less config under
    a dedicated code — an error when the node enables neither the
    Greengrass path (``greengrass``) nor the AWS IoT Core path
    (``aws_iot``) and supplies no non-empty ``broker_host``. Kept
    separate from V6 so V6's publish-specific behavior is untouched."""
    findings = []
    for node in graph.nodes:
        if node.type != TYPE_MQTT_SUBSCRIBE:
            continue
        descriptor = typed_nodes.get(node.id)
        if descriptor is None:
            continue
        values = {
            parameter.name: _effective_value(node, parameter)
            for parameter in descriptor.parameters
        }
        greengrass = bool(values.get("greengrass"))
        aws_iot = bool(values.get("aws_iot"))
        broker_host = values.get("broker_host")
        has_broker_host = isinstance(broker_host, str) and broker_host.strip() != ""
        if not (greengrass or aws_iot or has_broker_host):
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                CODE_V8_MQTT_SUB_NO_TARGET,
                "Node '{0}': mqtt_subscribe requires a connection target — enable "
                "'greengrass', enable 'aws_iot', or set 'broker_host'".format(node.id),
                node_id=node.id,
            ))
    return findings


# --------------------------------------------------------------------------
# V9: one activation model per workflow
# (trigger-activation-runtime Requirements 4.1, 4.2)
# --------------------------------------------------------------------------

def _check_v9(graph: WorkflowGraph, typed_nodes: Dict[str, NodeTypeDescriptor]) -> List[ValidationFinding]:
    """A workflow has exactly one activation model: when the graph
    contains at least one subscription trigger node (``mqtt_subscribe``
    or ``opcua_subscribe``), every ``CATEGORY_INPUT`` node must have at
    least one connection targeting its ``activation`` input port — one
    error finding per unconnected input node. Graphs with zero
    subscription trigger nodes produce zero V9 findings, preserving the
    pre-feature finding set (``digital_input`` presence alone does not
    engage V9: its activation behavior is unchanged).

    Continuous Stream_Camera_Source_Nodes are skipped
    (rtsp-rtmp-stream-cameras Requirement 2.3): such a node cannot be
    driven from a trigger at all, and V12 reports exactly that conflict,
    so a graph mixing a subscription trigger with a continuous stream
    node gets one finding per node, not two. An ``on_trigger`` stream
    node takes the rule unchanged, like any other input node
    (Requirement 2.5), and graphs without continuous stream nodes are
    untouched.
    """
    has_subscription_trigger = any(
        node.type in SUBSCRIPTION_TRIGGER_TYPES for node in graph.nodes
    )
    if not has_subscription_trigger:
        return []

    activation_connected = {
        connection.target.node
        for connection in graph.connections
        if connection.target.port == ACTIVATION_PORT
    }

    findings = []
    for node in graph.nodes:
        descriptor = typed_nodes.get(node.id)
        if descriptor is None or descriptor.category != CATEGORY_INPUT:
            continue
        if _is_continuous_stream_node(node, descriptor):
            # Reported by V12 instead (Requirement 2.3).
            continue
        if node.id not in activation_connected:
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                CODE_V9_MIXED_ACTIVATION_MODEL,
                "Input node '{0}' has no trigger connected to its 'activation' "
                "port: a workflow with subscription triggers must drive every "
                "input from a trigger".format(node.id),
                node_id=node.id,
            ))
    return findings


# --------------------------------------------------------------------------
# V7-coexistence: node-type coexistence conflicts
# (portal-build-fleet-and-workflow-gates Requirement 8.2)
# --------------------------------------------------------------------------

def _check_v7_coexistence(graph: WorkflowGraph) -> List[ValidationFinding]:
    """Report node types that cannot coexist in one workflow.

    Driven by :data:`COEXISTENCE_SINGLETON_TYPES` — node types whose
    runtime contract allows at most one instance per workflow. When two
    or more nodes of such a type are present, every one of them gets an
    error finding naming the full conflicting membership (mirroring the
    V3 cycle-reporting shape), so each offending node is individually
    addressable by the caller.

    The check keys on ``node.type`` directly (not the catalog) so a
    conflict is reported even when the type is also unknown to the
    catalog in use.

    Mixed frame-feed group rule (custom-python-source Requirement 8.2;
    rtsp-rtmp-stream-cameras Requirement 2.4): the
    :data:`FRAME_FEED_SOURCE_TYPES` all bind the runtime's single
    frame feed, so when the workflow contains TWO OR MORE of those
    types, every frame-feed node gets one error finding (same finding
    code) naming the full conflicting membership across those types and
    stating that the runtime serves one frame-feed source per workflow.
    The mixed rule is restricted to "two or more of the types present",
    and the singleton loop skips the frame-feed types in that case, so
    each offending node is reported exactly once; graphs with only one of
    the types present (including Aravis-only graphs, Requirement 8.3)
    take the singleton path unchanged. With the two pre-feature members
    "two or more distinct types present" is the same test as "both types
    present", so every pre-feature graph keeps its findings
    (rtsp-rtmp-stream-cameras Requirement 2.7).
    """
    findings = []
    by_type: Dict[str, List[str]] = {}
    for node in graph.nodes:
        if node.type in COEXISTENCE_SINGLETON_TYPES:
            by_type.setdefault(node.type, []).append(node.id)

    frame_feed_types_present = FRAME_FEED_SOURCE_TYPES & set(by_type)
    mixed_frame_feed = len(frame_feed_types_present) >= 2
    if mixed_frame_feed:
        member_ids = sorted(
            node_id
            for node_type in frame_feed_types_present
            for node_id in by_type[node_type]
        )
        members = ", ".join("'{0}'".format(i) for i in member_ids)
        for node_id in member_ids:
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                CODE_V7_COEXISTENCE_CONFLICT,
                "Node '{0}': frame-feed source nodes ({1}) cannot coexist "
                "in one workflow: the runtime serves one frame-feed source "
                "per workflow".format(node_id, members),
                node_id=node_id,
            ))

    for node_type, node_ids in sorted(by_type.items()):
        if mixed_frame_feed and node_type in FRAME_FEED_SOURCE_TYPES:
            # Already reported by the mixed frame-feed rule above; a
            # singleton finding here would double-report these nodes.
            continue
        if len(node_ids) < 2:
            continue
        reason = COEXISTENCE_SINGLETON_TYPES[node_type]
        members = ", ".join("'{0}'".format(i) for i in sorted(node_ids))
        for node_id in sorted(node_ids):
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                CODE_V7_COEXISTENCE_CONFLICT,
                "Node '{0}': {1} nodes of type '{2}' cannot coexist in "
                "one workflow ({3}): {4}".format(
                    node_id, len(node_ids), node_type, members, reason
                ),
                node_id=node_id,
            ))
    return findings


# --------------------------------------------------------------------------
# W1: warnings (Requirement 4.6)
# --------------------------------------------------------------------------

def _check_w1(graph: WorkflowGraph, typed_nodes: Dict[str, NodeTypeDescriptor]) -> List[ValidationFinding]:
    incoming = set()  # node ids with at least one incoming connection
    used_output_ports = set()  # (node id, port name) pairs feeding a connection
    for connection in graph.connections:
        incoming.add(connection.target.node)
        used_output_ports.add((connection.source.node, connection.source.port))

    findings = []
    for node in graph.nodes:
        descriptor = typed_nodes.get(node.id)
        if descriptor is None:
            continue

        if descriptor.category == CATEGORY_OUTPUT and node.id not in incoming:
            findings.append(ValidationFinding(
                SEVERITY_WARNING,
                CODE_W1_OUTPUT_NODE_NO_INPUT,
                "Output node '{0}' has no incoming connection".format(node.id),
                node_id=node.id,
            ))

        # An output node's result port (s3_upload.out, bedrock-inspection-chain)
        # is optional by nature: leaving it unconnected is the normal
        # shape, so no unused-port warning is raised for CATEGORY_OUTPUT
        # descriptors. No output-category descriptor had an output port
        # before, so no pre-existing finding changes.
        if descriptor.category == CATEGORY_OUTPUT:
            continue

        _, outputs = _resolved_ports(node, descriptor)
        for port_name in outputs:
            if (node.id, port_name) not in used_output_ports:
                findings.append(ValidationFinding(
                    SEVERITY_WARNING,
                    CODE_W1_UNUSED_OUTPUT_PORT,
                    "Output port '{0}' of node '{1}' is not connected".format(
                        port_name, node.id
                    ),
                    node_id=node.id,
                ))
    return findings


# --------------------------------------------------------------------------
# V10: Metadata_Node configuration validity
# (workflow-manager-gaps Requirements 6.4, 8.1)
# --------------------------------------------------------------------------

def _check_v10_metadata(graph: WorkflowGraph, typed_nodes: Dict[str, NodeTypeDescriptor]) -> List[ValidationFinding]:
    """Validate every ``metadata`` node's configuration parameters.

    The node's ``mappings`` and ``static_json`` string parameters are
    parsed through the shared ``catalog.metadata_config`` helpers — the
    single source of truth for Metadata_Node validity, also consumed by
    the compiler and mirrored in the designer's TypeScript — and every
    reported error class becomes one SEVERITY_ERROR finding under its
    dedicated V10 code (Requirement 6.4): unparseable mappings, an
    empty field path or output key per offending mapping, a duplicated
    output key, more than 50 mappings, and static JSON that is too
    long, unparseable, or not a JSON object. A valid configuration
    produces zero findings, and the check fires only on
    ``metadata``-typed nodes so graphs without them produce identical
    findings (Requirement 8.1)."""
    findings = []
    for node in graph.nodes:
        if node.type != TYPE_METADATA:
            continue
        descriptor = typed_nodes.get(node.id)
        if descriptor is None:
            continue
        _, mapping_errors = metadata_config.parse_mappings(
            node.parameters.get("mappings"))
        _, static_errors = metadata_config.parse_static_json(
            node.parameters.get("static_json"))
        for error in mapping_errors + static_errors:
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                _METADATA_ERROR_CODES[error["code"]],
                "Node '{0}': {1}".format(node.id, error["message"]),
                node_id=node.id,
            ))
    return findings


# --------------------------------------------------------------------------
# W2: Metadata_Node mappings without a trigger node
# (workflow-manager-gaps Requirements 6.5, 8.1)
# --------------------------------------------------------------------------

def _check_w2_metadata_no_trigger(graph: WorkflowGraph, typed_nodes: Dict[str, NodeTypeDescriptor]) -> List[ValidationFinding]:
    """Warn on trigger-payload mappings that can never resolve.

    When the graph contains no ``CATEGORY_TRIGGER`` node, a
    Metadata_Mapping's field path has no trigger payload to resolve
    against at runtime, so every ``metadata`` node carrying at least
    one mapping gets exactly one SEVERITY_WARNING finding
    (Requirement 6.5). Nodes configured with only static JSON (zero
    mappings) get none — static entries attach regardless of a
    trigger. Graphs with a trigger node produce zero W2 findings, and
    the check fires only on ``metadata``-typed nodes so metadata-free
    graphs produce identical findings (Requirement 8.1). An
    unparseable ``mappings`` value contributes zero mappings here (its
    error is V10's concern)."""
    has_trigger = any(
        descriptor.category == CATEGORY_TRIGGER
        for descriptor in typed_nodes.values()
    )
    if has_trigger:
        return []

    findings = []
    for node in graph.nodes:
        if node.type != TYPE_METADATA:
            continue
        descriptor = typed_nodes.get(node.id)
        if descriptor is None:
            continue
        mappings, _ = metadata_config.parse_mappings(
            node.parameters.get("mappings"))
        if not mappings:
            continue
        findings.append(ValidationFinding(
            SEVERITY_WARNING,
            CODE_W2_METADATA_NO_TRIGGER,
            "Node '{0}': the workflow has no trigger node, so its {1} "
            "trigger-payload metadata mapping(s) will have no source at "
            "runtime".format(node.id, len(mappings)),
            node_id=node.id,
        ))
    return findings


# --------------------------------------------------------------------------
# Detection-guided Bedrock inspection checks
# (detection-guided-bedrock-inspection Requirements 3.6, 6.2, 6.3, 6.4)
# --------------------------------------------------------------------------

def _check_bedrock_inspection(
    graph: WorkflowGraph,
    typed_nodes: Dict[str, NodeTypeDescriptor],
    reference_uploads: Optional[AbstractSet[str]] = None,
) -> List[ValidationFinding]:
    """Validate the detection-guided inspection parameters on every
    ``bedrock_inference`` node — at most one finding per rule per node
    (per line for the per-line reference rules).

    ``reference_payload_path`` is a list of references, one per line
    (``anomaly_invocation.parse_reference_list``): uploaded files, fixed
    URIs and payload paths. The reference rules:

    - ``BEDROCK_REFERENCE_LIST_INVALID`` (error): each text of
      ``reference_list_problems`` — a malformed upload line, a list or a
      document on a node not in inspection format, counts over the
      Converse limits.
    - ``BEDROCK_REFERENCE_URI_NOT_ALLOWED`` (error), at most once per
      fixed-URI line: the device's ``file://`` rule applied lexically
      (empty or ``localhost`` authority, an absolute path, a permitting
      ``file://`` directory entry after ``posixpath.normpath``), and its
      ``s3://``/``http(s)://`` string-prefix rule when
      ``allowed_uri_prefixes`` is non-empty. Upload lines are exempt:
      the device reads them from the workflow version's own directory.
      The device's ``realpath`` check stays authoritative (symlinks are
      invisible here).
    - ``BEDROCK_REFERENCE_MODEL_UNVERIFIED`` (warning): a list with a
      document and a model outside ``DOCUMENT_CAPABLE_MODEL_MARKERS``.
    - ``BEDROCK_REFERENCE_UPLOAD_MISSING`` (error), only when
      ``reference_uploads`` is a set: a well-formed upload line whose
      file the workflow does not store.

    Three earlier rules:

    - ``BEDROCK_REFERENCE_CONFLICT`` (error, Requirement 3.6): the node
      sets ``reference_payload_path`` AND its ``reference`` input port is
      fed by at least one connection. The two reference sources are
      mutually exclusive on one node — the executor cannot honor both.
    - ``BEDROCK_CROP_NO_MODEL`` (warning, Requirement 6.2): the node sets
      ``crop_detection_index`` in a graph with no ``model_inference``
      node, so no detection model can populate the Detection_List the
      index selects from at runtime.
    - ``BEDROCK_PAYLOAD_NO_TRIGGER`` (warning, Requirement 6.3): the
      node's list holds a payload-path line in a graph with no
      ``CATEGORY_TRIGGER`` node, so no trigger payload will exist to
      resolve the dotted path against at runtime (mirroring W2's
      trigger-presence rule for metadata mappings). Fixed URIs and
      upload lines need no trigger.

    Range constraints — a negative ``crop_detection_index`` or a
    ``crop_margin_percent`` outside 0-100 (Requirement 6.4) — are
    deliberately NOT re-implemented here: the catalog descriptors carry
    ``min``/``max`` constraints, so V4 already reports them through the
    existing descriptor-constraint mechanism.

    The check fires only on ``bedrock_inference``-typed nodes with a
    known descriptor, so graphs without the new parameters produce
    identical findings (Requirement 7 posture: purely additive).
    """
    fed_reference_nodes = {
        connection.target.node
        for connection in graph.connections
        if connection.target.port == BEDROCK_REFERENCE_PORT
    }
    has_model_inference = any(
        node.type == TYPE_MODEL_INFERENCE for node in graph.nodes
    )
    has_trigger = any(
        descriptor.category == CATEGORY_TRIGGER
        for descriptor in typed_nodes.values()
    )

    findings = []
    for node in graph.nodes:
        if node.type != TYPE_BEDROCK_INFERENCE:
            continue
        descriptor = typed_nodes.get(node.id)
        if descriptor is None:
            continue
        values = {
            parameter.name: _effective_value(node, parameter)
            for parameter in descriptor.parameters
        }
        payload_path = values.get("reference_payload_path")
        has_payload_path = (
            isinstance(payload_path, str) and payload_path.strip() != ""
        )
        specs = parse_reference_list(payload_path)
        has_payload_line = any(not spec.static for spec in specs)
        has_crop_index = values.get("crop_detection_index") is not None

        if has_payload_path and node.id in fed_reference_nodes:
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                CODE_BEDROCK_REFERENCE_CONFLICT,
                "Node '{0}': 'reference_payload_path' is set and the "
                "'reference' input port is connected — the two reference "
                "sources are mutually exclusive on one node".format(node.id),
                node_id=node.id,
            ))

        if has_crop_index and not has_model_inference:
            findings.append(ValidationFinding(
                SEVERITY_WARNING,
                CODE_BEDROCK_CROP_NO_MODEL,
                "Node '{0}': 'crop_detection_index' is set but the "
                "workflow has no 'model_inference' node, so no detection "
                "model can populate the detection list it selects "
                "from".format(node.id),
                node_id=node.id,
            ))

        if has_payload_line and not has_trigger:
            findings.append(ValidationFinding(
                SEVERITY_WARNING,
                CODE_BEDROCK_PAYLOAD_NO_TRIGGER,
                "Node '{0}': 'reference_payload_path' is set but the "
                "workflow has no trigger node, so no trigger payload will "
                "exist to resolve the path against at "
                "runtime".format(node.id),
                node_id=node.id,
            ))

        if specs:
            findings.extend(_reference_list_findings(
                node.id, values, specs, reference_uploads))
    return findings


def _allowed_prefix_entries(raw: Any) -> Tuple[str, ...]:
    """The non-empty stripped lines of ``allowed_uri_prefixes``, as the
    device splits them."""
    if not isinstance(raw, str):
        return ()
    return tuple(line.strip() for line in raw.splitlines() if line.strip())


def _file_reference_problem(uri: str, entries: Sequence[str]) -> Optional[str]:
    """Why the device's ``file://`` rule refuses ``uri``, applied
    lexically (``payload_fetch._local_path`` / ``_allowed_file_roots``),
    or ``None`` when an entry permits it."""
    remainder = uri[len("file://"):]
    authority, sep, tail = remainder.partition("/")
    if authority not in ("", "localhost"):
        return ("names the host '{0}' (only file:/// or file://localhost/ "
                "name a file on the device)".format(authority))
    path = "/" + tail if sep else ""
    if not path or path == "/":
        return "names no absolute path (expected file:///absolute/path)"
    uri_path = posixpath.normpath(path)
    for entry in entries:
        if not entry.startswith("file://"):
            continue
        raw = entry[len("file://"):]
        if raw.startswith("localhost/"):
            raw = raw[len("localhost"):]
        if not raw.startswith("/"):
            continue
        root = posixpath.normpath(raw)
        if uri_path == root or uri_path.startswith(root.rstrip("/") + "/"):
            return None
    return ("no allowed_uri_prefixes entry permits it (a file:// reference "
            "needs an explicit file:// entry naming its directory)")


def _reference_list_findings(
    node_id: str,
    values: Mapping[str, Any],
    specs: Sequence[Any],
    reference_uploads: Optional[AbstractSet[str]],
) -> List[ValidationFinding]:
    """The reference-list rules of one ``bedrock_inference`` node (see
    :func:`_check_bedrock_inspection`)."""
    findings: List[ValidationFinding] = []
    for problem in reference_list_problems(specs, values.get("answer_format")):
        findings.append(ValidationFinding(
            SEVERITY_ERROR,
            CODE_BEDROCK_REFERENCE_LIST_INVALID,
            "Node '{0}': {1}".format(node_id, problem),
            node_id=node_id,
        ))

    entries = _allowed_prefix_entries(values.get("allowed_uri_prefixes"))
    several = len(specs) > 1
    for spec in specs:
        if not spec.static or spec.uploaded:
            continue
        where = ("line {0} of 'reference_payload_path'".format(spec.index)
                 if several else "'reference_payload_path'")
        if spec.text.startswith("file://"):
            problem = _file_reference_problem(spec.text, entries)
        elif entries and not any(spec.text.startswith(e) for e in entries):
            problem = "no allowed_uri_prefixes entry is a prefix of it"
        else:
            problem = None
        if problem is not None:
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                CODE_BEDROCK_REFERENCE_URI_NOT_ALLOWED,
                "Node '{0}': {1} is the fixed URI {2} but {3}".format(
                    node_id, where, spec.text, problem),
                node_id=node_id,
            ))

    if any(spec.kind == KIND_DOCUMENT for spec in specs):
        model = str(values.get("model") or BEDROCK_DEFAULT_MODEL)
        if not any(marker in model.lower()
                   for marker in DOCUMENT_CAPABLE_MODEL_MARKERS):
            findings.append(ValidationFinding(
                SEVERITY_WARNING,
                CODE_BEDROCK_REFERENCE_MODEL_UNVERIFIED,
                "Node '{0}' sends documents, but this Portal does not know "
                "whether model '{1}' accepts documents in Bedrock Converse; "
                "if it does not, every run records an error.".format(
                    node_id, model),
                node_id=node_id,
            ))

    if isinstance(reference_uploads, (set, frozenset)):
        for spec in specs:
            if spec.upload_name is None or spec.upload_name in reference_uploads:
                continue
            digest, _, extension = spec.upload_name.partition(".")
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                CODE_BEDROCK_REFERENCE_UPLOAD_MISSING,
                "Node '{0}': line {1} of 'reference_payload_path' names an "
                "uploaded file that this workflow does not store "
                "({2}{3}\u2026.{4}); upload the file again in this "
                "workflow".format(node_id, spec.index,
                                  UPLOAD_REFERENCE_SCHEME, digest[:12],
                                  extension),
                node_id=node_id,
            ))
    return findings


# --------------------------------------------------------------------------
# Built-in inspection chain checks (bedrock-inspection-chain)
# --------------------------------------------------------------------------

def _effective_values(node: Node, descriptor: NodeTypeDescriptor) -> Dict[str, Any]:
    """Every declared parameter's V4 effective value (explicit, else the
    descriptor default)."""
    return {
        parameter.name: _effective_value(node, parameter)
        for parameter in descriptor.parameters
    }


def _as_int(value: Any) -> Optional[int]:
    """``value`` as an int when it is one (bools excluded), else None —
    type violations are V4's concern, not this check's."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _check_inspection_chain(graph: WorkflowGraph, typed_nodes: Dict[str, NodeTypeDescriptor]) -> List[ValidationFinding]:
    """The five rules of the built-in inspection chain (see the code
    comments above): MQTT_PAYLOAD_TEMPLATE_JSON, S3_UPLOAD_SOURCE_NO_BEDROCK,
    BEDROCK_EXPECTED_COUNT_PATH, BEDROCK_INSPECTION_INPUTS and
    BEDROCK_BUDGET_TOO_SMALL — at most one finding per rule per node.

    Every rule needs one of the new parameters off its default, so a
    graph that sets none of them produces no finding here (the legacy
    finding set is byte-identical). ``payload_condition`` has no layer-side
    syntax check: its grammar lives in the executor, which fails closed.
    """
    nodes_by_id = {node.id: node for node in graph.nodes}
    fed_reference_nodes = {
        connection.target.node
        for connection in graph.connections
        if connection.target.port == BEDROCK_REFERENCE_PORT
    }
    has_trigger = any(
        descriptor.category == CATEGORY_TRIGGER
        for descriptor in typed_nodes.values()
    )

    findings = []
    for node in graph.nodes:
        descriptor = typed_nodes.get(node.id)
        if descriptor is None:
            continue

        if node.type == TYPE_MQTT_PUBLISH:
            values = _effective_values(node, descriptor)
            if values.get("payload_format") == MQTT_PAYLOAD_FORMAT_JSON:
                template = values.get("payload_template")
                parsed = None
                if isinstance(template, str):
                    try:
                        parsed = json.loads(template)
                    except ValueError:
                        parsed = None
                if not isinstance(parsed, (dict, list)):
                    findings.append(ValidationFinding(
                        SEVERITY_ERROR,
                        CODE_MQTT_PAYLOAD_TEMPLATE_JSON,
                        "Node '{0}': 'payload_format' is json but "
                        "'payload_template' is not a JSON object or array "
                        "(write the template as JSON with placeholders "
                        "inside string values)".format(node.id),
                        node_id=node.id,
                    ))

        elif node.type == TYPE_S3_UPLOAD:
            values = _effective_values(node, descriptor)
            source = values.get("source")
            if source not in (None, "", S3_UPLOAD_SOURCE_FRAME):
                feeders = [
                    connection.source.node for connection in graph.connections
                    if connection.target.node == node.id
                    and connection.target.port == S3_UPLOAD_IN_PORT
                ]
                fed_by_one_bedrock = (
                    len(feeders) == 1
                    and feeders[0] in nodes_by_id
                    and nodes_by_id[feeders[0]].type == TYPE_BEDROCK_INFERENCE
                )
                if not fed_by_one_bedrock:
                    findings.append(ValidationFinding(
                        SEVERITY_ERROR,
                        CODE_S3_UPLOAD_SOURCE_NO_BEDROCK,
                        "Node '{0}': 'source' is {1!r} but the 'in' port is "
                        "not fed by exactly one 'bedrock_inference' node, "
                        "which is where that image comes from".format(
                            node.id, source),
                        node_id=node.id,
                    ))

        elif node.type == TYPE_BEDROCK_INFERENCE:
            values = _effective_values(node, descriptor)
            count_path = values.get("expected_count_path")
            if isinstance(count_path, str) and count_path.strip() != "" \
                    and not has_trigger:
                findings.append(ValidationFinding(
                    SEVERITY_WARNING,
                    CODE_BEDROCK_EXPECTED_COUNT_PATH,
                    "Node '{0}': 'expected_count_path' is set but the "
                    "workflow has no trigger node, so no trigger payload "
                    "will exist to resolve the path against at "
                    "runtime".format(node.id),
                    node_id=node.id,
                ))

            if values.get("answer_format") == BEDROCK_ANSWER_FORMAT_INSPECTION:
                conflicts = []
                if values.get("crop_detection_index") is not None:
                    conflicts.append("'crop_detection_index' is set")
                if node.id in fed_reference_nodes:
                    conflicts.append("the 'reference' input port is connected")
                if conflicts:
                    findings.append(ValidationFinding(
                        SEVERITY_ERROR,
                        CODE_BEDROCK_INSPECTION_INPUTS,
                        "Node '{0}': 'answer_format' is inspection but {1} "
                        "— the inspection answer judges the whole captured "
                        "frame, and its reference image can only come from "
                        "reference_payload_path".format(
                            node.id, " and ".join(conflicts)),
                        node_id=node.id,
                    ))

            budget = _as_int(values.get("budget_s"))
            attempt_timeout = _as_int(values.get("attempt_timeout_s"))
            if budget is not None and attempt_timeout is not None \
                    and 0 < budget < attempt_timeout:
                findings.append(ValidationFinding(
                    SEVERITY_WARNING,
                    CODE_BEDROCK_BUDGET_TOO_SMALL,
                    "Node '{0}': 'budget_s' ({1}) is smaller than "
                    "'attempt_timeout_s' ({2}), so the first attempt would "
                    "always overrun the budget".format(
                        node.id, budget, attempt_timeout),
                    node_id=node.id,
                ))
    return findings


# --------------------------------------------------------------------------
# Model request fields check (bedrock-additional-model-request-fields)
# --------------------------------------------------------------------------

def _check_bedrock_request_fields(graph: WorkflowGraph, typed_nodes: Dict[str, NodeTypeDescriptor]) -> List[ValidationFinding]:
    """BEDROCK_REQUEST_FIELDS_JSON: at most one error per
    ``bedrock_inference`` node whose ``additional_model_request_fields``
    is set but is not a JSON object. Judged by the same rule the
    Invocation_Builder applies before the Converse call
    (:func:`~workflow_core.anomaly_invocation.resolve_additional_model_request_fields`),
    so a graph this check accepts never fails on that parameter at run
    time. An empty value (the default) produces no finding."""
    findings = []
    for node in graph.nodes:
        descriptor = typed_nodes.get(node.id)
        if descriptor is None or node.type != TYPE_BEDROCK_INFERENCE:
            continue
        value = _parameter_value(
            node, descriptor, ADDITIONAL_MODEL_REQUEST_FIELDS_PARAMETER)
        try:
            resolve_additional_model_request_fields(value)
        except ValueError as error:
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                CODE_BEDROCK_REQUEST_FIELDS_JSON,
                "Node '{0}': {1} (write it as a JSON object such as "
                '{{"thinking": {{"type": "disabled"}}}}, or leave it '
                "empty)".format(node.id, error),
                node_id=node.id,
            ))
    return findings


# --------------------------------------------------------------------------
# Text-only request check (bedrock-text-only-requests)
# --------------------------------------------------------------------------

def _check_bedrock_text_only(graph: WorkflowGraph, typed_nodes: Dict[str, NodeTypeDescriptor]) -> List[ValidationFinding]:
    """BEDROCK_TEXT_ONLY_INPUTS: at most one error per ``bedrock_inference``
    node whose ``send_images`` is unchecked while an option that needs an
    image is set, naming every such option. Judged by the rule the device
    applies before the Converse call
    (:func:`~workflow_core.anomaly_invocation.text_only_conflicts`), so a
    graph this check accepts never fails on it at run time. A node with
    ``send_images`` checked (the default) produces no finding."""
    fed_reference_nodes = {
        connection.target.node
        for connection in graph.connections
        if connection.target.port == BEDROCK_REFERENCE_PORT
    }
    findings = []
    for node in graph.nodes:
        descriptor = typed_nodes.get(node.id)
        if descriptor is None or node.type != TYPE_BEDROCK_INFERENCE:
            continue
        conflicts = text_only_conflicts(
            _effective_values(node, descriptor),
            reference_connected=node.id in fed_reference_nodes)
        if conflicts:
            findings.append(ValidationFinding(
                SEVERITY_ERROR,
                CODE_BEDROCK_TEXT_ONLY_INPUTS,
                "Node '{0}': 'send_images' is unchecked, so the request "
                "carries no image, but {1}; check 'send_images' or clear "
                "the image options".format(node.id, " and ".join(conflicts)),
                node_id=node.id,
            ))
    return findings


# --------------------------------------------------------------------------
# Text template check
# --------------------------------------------------------------------------

def _check_text_templates(graph: WorkflowGraph, typed_nodes: Dict[str, NodeTypeDescriptor]) -> List[ValidationFinding]:
    """TEXT_TEMPLATE_UNRENDERABLE: at most one error per output node whose
    text template the device can render for no run values.

    The parameters of ``TEXT_TEMPLATE_PARAMETERS`` are the ones the
    device renders with ``render_template``. ``mqtt_publish`` with
    ``payload_format`` json renders its template another way and is left
    to MQTT_PAYLOAD_TEMPLATE_JSON. The template judged is the one the
    device gets: the node's value, else the catalog default. A value
    that is empty or is not text is V4's concern and gives no finding
    here.

    The verdict and the message come from
    :func:`~workflow_core.text_template.text_template_problem`. The
    message names the node and the parameter and says what to write
    instead.
    """
    findings = []
    for node in graph.nodes:
        name = TEXT_TEMPLATE_PARAMETERS.get(node.type)
        descriptor = typed_nodes.get(node.id)
        if name is None or descriptor is None:
            continue
        values = _effective_values(node, descriptor)
        if node.type == TYPE_MQTT_PUBLISH and \
                values.get("payload_format") == MQTT_PAYLOAD_FORMAT_JSON:
            continue
        problem = text_template_problem(values.get(name))
        if problem is None:
            continue
        message = problem.message
        if node.type == TYPE_MQTT_PUBLISH and \
                problem.kind == KIND_JSON_OBJECT_IN_SINGLE_BRACES:
            message += ", or keep them single and set 'payload_format' to json"
        findings.append(ValidationFinding(
            SEVERITY_ERROR,
            CODE_TEXT_TEMPLATE_UNRENDERABLE,
            "Node '{0}': parameter '{1}': {2}".format(node.id, name, message),
            node_id=node.id,
        ))
    return findings


# --------------------------------------------------------------------------
# Stream camera and scene analytics checks
# (rtsp-rtmp-stream-cameras Requirements 2.1, 2.2, 2.3, 2.5, 13.7, 13.8,
# 14.6)
# --------------------------------------------------------------------------

def _effective_node_type(node: Node) -> str:
    """The node type the stream rules evaluate ``node`` as.

    A ``unified_input`` node is evaluated through its effective
    ``source_kind`` — the source type the compiler's
    ``expand_unified_inputs`` rewrites it into — so save-time validation
    of an unexpanded graph agrees with compile-time validation of the
    expanded graph (design component 3). Every other node, and a unified
    node whose ``source_kind`` is missing or unknown (reported by V4),
    is evaluated as its own type.
    """
    if node.type != TYPE_UNIFIED_INPUT:
        return node.type
    source_kind = node.parameters.get(SOURCE_KIND_PARAMETER)
    if not isinstance(source_kind, str):
        return node.type
    return SOURCE_KIND_TO_SOURCE_TYPE.get(source_kind, node.type)


def _parameter_value(
    node: Node,
    descriptor: Optional[NodeTypeDescriptor],
    name: str,
) -> Any:
    """The effective value of parameter ``name`` on ``node``.

    Goes through :func:`_effective_value` (explicit value, else the
    declared default) when the descriptor declares the parameter, so a
    node relying on a default is judged by that default. Falls back to
    the raw parameter map when there is no descriptor, which keeps the
    checks working against a restricted catalog that does not carry the
    node's descriptor (the type-keyed robustness V7-coexistence also
    has).
    """
    if descriptor is not None:
        for parameter in descriptor.parameters:
            if parameter.name == name:
                return _effective_value(node, parameter)
    return node.parameters.get(name)


def _is_continuous_stream_node(
    node: Node,
    descriptor: Optional[NodeTypeDescriptor],
) -> bool:
    """Whether ``node`` is a Stream_Camera_Source_Node in continuous mode.

    Evaluated through the effective node type, so a ``unified_input`` node
    of a stream kind counts. ``processing_mode`` defaults to
    ``continuous``, so a node that never set it is continuous.
    """
    if _effective_node_type(node) not in STREAM_SOURCE_TYPES:
        return False
    mode = _parameter_value(node, descriptor, PROCESSING_MODE_PARAMETER)
    if mode is None:
        # No descriptor and no explicit value: the descriptor default.
        return True
    return mode == PROCESSING_MODE_CONTINUOUS


def _check_v11_stream_url(
    graph: WorkflowGraph,
    typed_nodes: Dict[str, NodeTypeDescriptor],
) -> List[ValidationFinding]:
    """Every Stream_Camera_Source_Node's ``url`` must be a Stream_URL for
    its node type (Requirements 2.1, 2.2).

    The verdict and the message both come from the shared
    ``stream_url.check_stream_url`` with the node type's accepted schemes,
    so the rule cannot drift from the catalog constraint, the Portal
    registry, the device or the frontend mirror: a scheme outside the
    type's pair names the accepted schemes, and embedded user information
    or a Secret_Query_Parameter states that credentials belong in the
    camera's configuration. At most one finding per node.

    Unified nodes are evaluated through their effective ``source_kind``
    (design component 3), which is also why a blank value is reported
    here: on the expanded node ``url`` is required, so V11 agrees on the
    unexpanded and the expanded graph. V4 may report the same value under
    its own code (the catalog ``regex`` constraint also rejects user
    information); the codes are distinct and V11 carries the reason the
    operator needs, so both are reported.

    The check fires only on stream-typed nodes, so a graph with no
    Stream_Camera_Source_Node produces zero V11 findings
    (Requirement 2.7).
    """
    findings = []
    for node in graph.nodes:
        effective_type = _effective_node_type(node)
        allowed_schemes = SCHEMES_BY_NODE_TYPE.get(effective_type)
        if allowed_schemes is None:
            continue
        descriptor = typed_nodes.get(node.id)
        url = _parameter_value(node, descriptor, STREAM_URL_PARAMETER)
        problem = check_stream_url(url, allowed_schemes)
        if problem is None:
            continue
        findings.append(ValidationFinding(
            SEVERITY_ERROR,
            CODE_V11_STREAM_URL,
            "Node '{0}': parameter '{1}': {2}".format(
                node.id, STREAM_URL_PARAMETER, problem.message
            ),
            node_id=node.id,
        ))
    return findings


def _check_v12_continuous_activation(
    graph: WorkflowGraph,
    typed_nodes: Dict[str, NodeTypeDescriptor],
) -> List[ValidationFinding]:
    """Continuous processing is its own activation model
    (Requirement 2.3).

    Exactly one error finding per Stream_Camera_Source_Node in
    ``continuous`` mode that either has a connection into its
    ``activation`` port or shares the workflow with a
    Subscription_Trigger_Node; the message names every applicable reason.
    A node in ``on_trigger`` mode is left to the existing activation-model
    rule, V9 (Requirement 2.5), and V9 in turn skips the continuous nodes
    reported here, so neither node is reported twice.

    Unified nodes are evaluated through their effective ``source_kind``.
    The check fires only on stream-typed nodes, so a graph with no
    Stream_Camera_Source_Node produces zero V12 findings
    (Requirement 2.7).
    """
    activation_connected = {
        connection.target.node
        for connection in graph.connections
        if connection.target.port == ACTIVATION_PORT
    }
    subscription_trigger_ids = sorted(
        node.id for node in graph.nodes
        if node.type in SUBSCRIPTION_TRIGGER_TYPES
    )

    findings = []
    for node in graph.nodes:
        descriptor = typed_nodes.get(node.id)
        if not _is_continuous_stream_node(node, descriptor):
            continue

        reasons = []
        if node.id in activation_connected:
            reasons.append(
                "a connection into its '{0}' port".format(ACTIVATION_PORT)
            )
        if subscription_trigger_ids:
            reasons.append(
                "the subscription trigger node(s) {0} in the same "
                "workflow".format(
                    ", ".join("'{0}'".format(i) for i in subscription_trigger_ids)
                )
            )
        if not reasons:
            continue

        findings.append(ValidationFinding(
            SEVERITY_ERROR,
            CODE_V12_CONTINUOUS_ACTIVATION,
            "Node '{0}': continuous processing is its own activation model, "
            "but the workflow has {1}. Set '{2}' to 'on_trigger' to drive "
            "this node from a trigger, or remove the trigger".format(
                node.id, " and ".join(reasons), PROCESSING_MODE_PARAMETER
            ),
            node_id=node.id,
        ))
    return findings


def _check_v13_analytics_config(
    graph: WorkflowGraph,
    typed_nodes: Dict[str, NodeTypeDescriptor],
) -> List[ValidationFinding]:
    """Every Scene_Analytics_Node's parsed parameters must be well formed
    (Requirements 13.7, 14.6).

    ``zone``, ``classes``, ``subject_class`` and ``required_classes`` are
    parsed through the shared ``analytics.scene`` parsers — the single
    source of truth for what the device and the sandbox accept — and each
    parameter that reports problems becomes exactly ONE error finding
    naming that parameter and carrying every problem it reported. One
    finding per offending parameter (not per problem) keeps the finding
    count a function of which parameters are malformed, which is what the
    frontend inline-check mirror has to reproduce (Requirement 2.6).

    A blank or missing value is not malformed: emptiness of a required
    parameter is V4's concern, so an unconfigured node produces no V13
    findings. ``event_gate`` carries none of these parameters and is
    therefore never reported. The check fires only on
    Scene_Analytics_Node types, so a graph without them produces zero V13
    findings (Requirement 2.7).
    """
    findings = []
    for node in graph.nodes:
        label_parameters = _ANALYTICS_LABEL_PARAMETERS.get(node.type, {})
        zone_parameters = _ANALYTICS_ZONE_PARAMETERS.get(node.type, ())
        if not label_parameters and not zone_parameters:
            continue
        descriptor = typed_nodes.get(node.id)

        for name, max_items in sorted(label_parameters.items()):
            _keys, problems = parse_label_list(
                _parameter_value(node, descriptor, name), max_items
            )
            if problems:
                findings.append(_analytics_finding(node.id, name, problems))

        for name in zone_parameters:
            _points, problems = parse_zone(
                _parameter_value(node, descriptor, name)
            )
            if problems:
                findings.append(_analytics_finding(node.id, name, problems))
    return findings


def _analytics_finding(
    node_id: str,
    parameter_name: str,
    problems: Sequence[str],
) -> ValidationFinding:
    """One V13 finding naming the offending parameter and its problems."""
    return ValidationFinding(
        SEVERITY_ERROR,
        CODE_V13_ANALYTICS_CONFIG_INVALID,
        "Node '{0}': parameter '{1}': {2}".format(
            node_id, parameter_name, " ".join(problems)
        ),
        node_id=node_id,
    )


def _check_w3_analytics_no_detector(graph: WorkflowGraph) -> List[ValidationFinding]:
    """Warn on a detection-consuming Scene_Analytics_Node with no detector
    upstream (Requirement 13.8).

    ``detection_counter`` and ``object_association`` analyze the run's
    Detection_List, which only a ``model_inference`` node populates. When
    no ``model_inference`` node is transitively upstream of such a node —
    reachable by walking connections backwards — the node can never see a
    detection, so it gets exactly one warning. ``event_gate`` gates on a
    condition over whatever metadata exists and is not reported.

    The check keys on ``node.type`` (not the catalog), like
    V7-coexistence, and fires only on the two consumer types, so a graph
    without Scene_Analytics_Nodes produces zero W3 findings
    (Requirement 2.7).
    """
    known = {node.id for node in graph.nodes}
    predecessors: Dict[str, List[str]] = {node_id: [] for node_id in known}
    for connection in graph.connections:
        source = connection.source.node
        target = connection.target.node
        if source in known and target in known:
            predecessors[target].append(source)

    node_types = {node.id: node.type for node in graph.nodes}

    findings = []
    for node in graph.nodes:
        if node.type not in DETECTION_CONSUMER_TYPES:
            continue
        if _has_upstream_type(node.id, predecessors, node_types,
                              TYPE_MODEL_INFERENCE):
            continue
        findings.append(ValidationFinding(
            SEVERITY_WARNING,
            CODE_W3_ANALYTICS_NO_DETECTOR,
            "Node '{0}': no '{1}' node is upstream of this '{2}' node, so no "
            "detections will exist for it to analyze at runtime".format(
                node.id, TYPE_MODEL_INFERENCE, node.type
            ),
            node_id=node.id,
        ))
    return findings


def _has_upstream_type(
    node_id: str,
    predecessors: Dict[str, List[str]],
    node_types: Dict[str, str],
    wanted_type: str,
) -> bool:
    """Whether a node of ``wanted_type`` is transitively upstream of
    ``node_id`` (the node itself does not count)."""
    visited = {node_id}
    frontier = list(predecessors.get(node_id, ()))
    while frontier:
        current = frontier.pop()
        if current in visited:
            continue
        visited.add(current)
        if node_types.get(current) == wanted_type:
            return True
        frontier.extend(predecessors.get(current, ()))
    return False


# --------------------------------------------------------------------------
# Layout Check rules (car-assembly-check Requirement 5.6): V14, W4
# --------------------------------------------------------------------------

def _check_v14_layout_config(
    graph: WorkflowGraph,
    typed_nodes: Dict[str, NodeTypeDescriptor],
) -> List[ValidationFinding]:
    """Every ``layout_check`` node's configuration must be usable
    (Requirement 5.6).

    ``expected_regions`` is parsed through the shared
    ``analytics.layout.parse_expected_regions`` — what the device and the
    sandbox accept — and a value that reports problems becomes exactly ONE
    error finding carrying every problem, the V13 shape. A blank or missing
    value is V4's concern and yields no V14 finding. ``min_iou`` (0.01 to
    1), ``min_confidence`` (0 to 1) and ``min_outline_overlap`` (0 to 0.5)
    each become one finding when their value is a number or a numeric
    string outside the range; any other value is left to V4's type check.
    The check keys on the node type, so a graph without a ``layout_check``
    node produces zero V14 findings.
    """
    findings = []
    for node in graph.nodes:
        if node.type != TYPE_LAYOUT_CHECK:
            continue
        descriptor = typed_nodes.get(node.id)

        regions = _parameter_value(node, descriptor, LAYOUT_REGIONS_PARAMETER)
        if not (regions is None or (isinstance(regions, str) and regions.strip() == "")):
            _regions, problems = parse_expected_regions(regions)
            if problems:
                findings.append(
                    _layout_finding(node.id, LAYOUT_REGIONS_PARAMETER, problems)
                )

        for name, minimum, maximum, problem in _LAYOUT_RANGE_PARAMETERS:
            number = _layout_number(_parameter_value(node, descriptor, name))
            if number is not None and not (minimum <= number <= maximum):
                findings.append(_layout_finding(node.id, name, [problem]))
    return findings


def _layout_number(value: Any) -> Optional[float]:
    """``value`` as a finite float when it is a number (not a bool) or a
    decimal number text, else ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            number = float(value)
        except OverflowError:
            return None
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        text = value.strip()
        if _LAYOUT_NUMBER_TEXT.fullmatch(text) is None:
            return None
        number = float(text)
        return number if math.isfinite(number) else None
    return None


def _layout_finding(
    node_id: str,
    parameter_name: str,
    problems: Sequence[str],
) -> ValidationFinding:
    """One V14 finding naming the offending parameter and its problems."""
    return ValidationFinding(
        SEVERITY_ERROR,
        CODE_V14_LAYOUT_CONFIG_INVALID,
        "Node '{0}': parameter '{1}': {2}".format(
            node_id, parameter_name, " ".join(problems)
        ),
        node_id=node_id,
    )


def _check_w4_layout_no_detector(graph: WorkflowGraph) -> List[ValidationFinding]:
    """Warn on a ``layout_check`` node with no detector upstream
    (Requirement 5.6).

    The Layout Check compares the instance masks of the run's
    Detection_List, which only a ``model_inference`` node populates. When
    no ``model_inference`` node is transitively upstream — the W3 walk
    over connections backwards — the node gets exactly one warning. The
    check keys on ``node.type``, so a graph without a ``layout_check``
    node produces zero W4 findings.
    """
    known = {node.id for node in graph.nodes}
    predecessors: Dict[str, List[str]] = {node_id: [] for node_id in known}
    for connection in graph.connections:
        source = connection.source.node
        target = connection.target.node
        if source in known and target in known:
            predecessors[target].append(source)

    node_types = {node.id: node.type for node in graph.nodes}

    findings = []
    for node in graph.nodes:
        if node.type != TYPE_LAYOUT_CHECK:
            continue
        if _has_upstream_type(node.id, predecessors, node_types,
                              TYPE_MODEL_INFERENCE):
            continue
        findings.append(ValidationFinding(
            SEVERITY_WARNING,
            CODE_W4_LAYOUT_NO_DETECTOR,
            "Node '{0}': no '{1}' node is upstream of this '{2}' node, so no "
            "instance masks will exist for it to check at runtime".format(
                node.id, TYPE_MODEL_INFERENCE, node.type
            ),
            node_id=node.id,
        ))
    return findings
