# Copyright 2026 Amazon Web Services, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Device tests of the tuning sample export of the ``nibbler_inference``
node (spec nibbler-workflow-tuning, task 3.5).

The tests run ``NibblerInferenceProcessor().process(...)`` with an
export context, the call the WorkflowExecutor makes, with the default
HTTP transport against a local stand-in for the Nibbler API
(``nibbler_stand_in.py``). The exporter is a double that keeps what the
node offers, or the real ``SampleExporter`` over a dict-backed S3 client
where the uploaded objects matter. Nothing here needs a Nibbler server,
AWS, the network or a GPU, and every key is an obvious dummy value.

- **Property 2: An answered anomaly-mode invocation with a picture
  exports exactly what was sent.** One sample for such an invocation,
  none otherwise; the bytes are the ones the request carried, after
  downscaling too; the answer is the node's ``generated_text``; the
  sample carries the verdict or the node's reason, never both; its
  sidecar has the keys of an ``llm_inference`` sidecar.
- **Property 3: Export is inert when unconfigured and contained when it
  fails.** The results, the requests and the node's log lines at INFO
  and above are the same without a context, with a context and no
  exporter, with an exporter, and with an exporter that raises.
  Importing the module loads no module of ``workflow_engine.tuning``.
- **Property 8: The key appears nowhere** (the device export). With a
  key file the key is in no sidecar, picture object or log line, and an
  answer or recorded metadata that holds the key is not exported.
- **Property 13: One fingerprint for one request** (the live sample).
  The sample carries ``nibbler_prompt_fingerprint`` of the binding's
  parameters, which is the fingerprint of the raw definition.

The helpers and the fixtures ``stand_ins``, ``qwen``, ``work_dir`` and
``closed_base_url`` are those of ``test_nibbler_inference_processor.py``;
the one executor run uses the harness of
``test_nibbler_executor_wiring.py``.
"""
import inspect
import json
import logging
import os
import pathlib
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from hypothesis import HealthCheck, assume, example, given, settings
from hypothesis import strategies as st

import workflow_engine_test_utils  # noqa: F401 - sets COMPONENT_WORK_PATH

from nibbler_stand_in import DEFAULT_CONTENT, QWEN_MODEL, NibblerStandIn
from test_nibbler_executor_wiring import (
    CAPTURE_PATH,
    JPEG_BYTES_IN,
    CapturingPipelineManager,
    run_executor,
)
from test_nibbler_executor_wiring import make_document as executor_document
from test_nibbler_inference_processor import (  # noqa: F401 - fixtures
    DUMMY_KEY,
    LOGGER_NAME,
    MODELS,
    VERDICT_ANSWER,
    assert_valid_result,
    decoded_size,
    jpeg_bytes,
    make_document,
    nibbler_binding,
    sent_pictures,
    user_content,
    write_frame,
    write_key_file,
    closed_base_url,
    qwen,
    stand_ins,
    work_dir,
)
from workflow_engine_test_utils import make_session_factory

from workflow_engine import gst_plugins, nibbler_inference, pipeline_executor
from workflow_engine.nibbler_inference import (
    METADATA_SECTION,
    NibblerInferenceProcessor,
)
from workflow_engine.tuning import sample_export as export_module
from workflow_engine.tuning.sample_export import (
    SOURCE_LIVE,
    ExportConfig,
    ExportContext,
    SampleExporter,
    build_sidecar,
    configure_sample_exporter,
    export_llm_sample,
    export_nibbler_sample,
    sample_exporter,
    sample_holds_key,
    set_sample_exporter,
)
from workflow_engine.vendor.workflow_core.anomaly_invocation import (
    build_llm_invocation,
)
from workflow_engine.vendor.workflow_core.compiler import (
    CompiledPipelineDocument,
)
from workflow_engine.vendor.workflow_core.compiler import (
    compile as vendored_compile,
)
from workflow_engine.vendor.workflow_core.nibbler_invocation import (
    NIBBLER_REASONING_EFFORTS,
    NODE_TYPE_NIBBLER_INFERENCE,
    build_nibbler_invocation,
    nibbler_prompt_fingerprint,
)
from workflow_engine.vendor.workflow_core.serializer import (
    Connection,
    Node,
    PortEndpoint,
    Position,
    WorkflowGraph,
)

BUCKET = "dda-inference-results-000000000000"
PREFIX = "workflow-tuning/samples/"
THING_NAME = "device-under-test"
CONFIG = ExportConfig(bucket=BUCKET, prefix=PREFIX)

#: The run identity of every exported sample of this file.
CONTEXT = ExportContext(
    workflow_id="wf-1", version="3", execution_id="exec-1")

EXPORT_LOGGER = "workflow_engine.tuning.sample_export"

PICTURE = jpeg_bytes(64, 48, (200, 30, 30))
REFERENCE = jpeg_bytes(64, 48, (30, 200, 30))
LARGE_PICTURE = jpeg_bytes(640, 480, (200, 30, 30))
LARGE_REFERENCE = jpeg_bytes(320, 640, (30, 200, 30))

#: An answer of anomaly mode that holds no verdict.
NO_VERDICT_ANSWER = "The part looks fine to me."

VERDICT = {"is_anomalous": True, "confidence": 0.98}

#: The keys of every sample sidecar of a node that a device scores.
#: ``reference`` and ``metadataSnippet`` are there when the sample has
#: them.
SIDECAR_KEYS = {
    "schemaVersion", "source", "workflowId", "version", "executionId",
    "nodeId", "nodeType", "thingName", "exportedAt", "input", "recorded",
    "promptFingerprint", "detectionId", "detectionSlot",
}

#: What a scripted server does with one request. Each sends the node one
#: answer or one failure, so a document's bindings and their scripts
#: stay in step.
ANSWERS = ("default", "verdict", "no_verdict")
FAILURES_OF_THE_ANSWER = (
    "http_500", "closed_connection", "not_a_chat_completion",
    "another_model", "tokens_used_up",
)
BEHAVIOURS = ANSWERS + FAILURES_OF_THE_ANSWER


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _assert_owner(bucket, expected_owner):
    """S3's ExpectedBucketOwner on the derived results bucket: a call
    against ``dda-inference-results-<account>`` has to name that
    account."""
    account = bucket.rsplit("-", 1)[-1] if bucket else None
    assert expected_owner == account, (
        "call against %s must assert ExpectedBucketOwner=%s, got %r"
        % (bucket, account, expected_owner))


class FakeS3:
    """A dict-backed S3 client that keeps every uploaded body."""

    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket=None, Key=None, Body=None, ContentType=None,
                   ExpectedBucketOwner=None):
        _assert_owner(Bucket, ExpectedBucketOwner)
        self.objects[Key] = Body
        return {}


class RecordingExporter:
    """An exporter double that keeps what the node offers."""

    def __init__(self):
        self.samples = []

    def enqueue(self, sample):
        self.samples.append(sample)


class RaisingExporter:
    """An exporter double whose ``enqueue`` always fails."""

    def __init__(self):
        self.offered = 0

    def enqueue(self, sample):
        self.offered += 1
        raise RuntimeError("the exporter broke")


@pytest.fixture(autouse=True)
def no_exporter_left_installed():
    """The exporter is process-wide: no test starts or ends with one."""
    set_sample_exporter(None)
    yield
    set_sample_exporter(None)


@pytest.fixture
def recorder():
    """A recording exporter, installed as the device's exporter."""
    exporter = RecordingExporter()
    set_sample_exporter(exporter)
    return exporter


@contextmanager
def recorded_logs():
    """Every log record emitted in the block, by any logger, from DEBUG
    up. For the property tests, which cannot take ``caplog``."""
    records = []

    class _Keep(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = _Keep(level=logging.DEBUG)
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield records
    finally:
        root.setLevel(level)
        root.removeHandler(handler)


_FORMATTER = logging.Formatter("%(name)s %(levelname)s %(message)s")


def log_text(records):
    """The records as a log shows them, tracebacks included."""
    return "\n".join(_FORMATTER.format(record) for record in records)


def node_lines(records):
    """The node's log lines at INFO and above, in order, each with its
    level."""
    return [(record.levelname, record.getMessage()) for record in records
            if record.name == LOGGER_NAME and record.levelno >= logging.INFO]


def export_lines(records, level=logging.INFO):
    return [record.getMessage() for record in records
            if record.name == EXPORT_LOGGER and record.levelno == level]


def skipped_for_the_key(node_id):
    return (
        "Tuning sample export skipped for execution exec-1 (node {0}): the "
        "answer, its verdict or its recorded metadata contains the node's "
        "API key".format(node_id))


def run(document, tag_values=None, work_dir=None, export_context=CONTEXT):
    """Run ``document`` as the executor does, with the run's export
    context."""
    return NibblerInferenceProcessor().process(
        document, dict(tag_values or {}), work_dir,
        export_context=export_context)


def anomaly_binding(node_id, base_url, work_dir, picture=PICTURE,
                    reference=None, **parameters):
    """A binding in anomaly mode whose ``in`` port is fed ``picture`` and
    whose ``reference`` port is fed ``reference``. ``None`` leaves a port
    unfed. ``parameters`` are laid over, ``anomaly_mode`` included."""
    capture_paths = {"in": None, "reference": None}
    if picture is not None:
        capture_paths["in"] = write_frame(
            work_dir, "frame_{0}_in.jpg".format(node_id), picture)
    if reference is not None:
        capture_paths["reference"] = write_frame(
            work_dir, "frame_{0}_reference.jpg".format(node_id), reference)
    parameters.setdefault("anomaly_mode", True)
    return nibbler_binding(
        node_id, base_url, capture_paths=capture_paths, **parameters)


def script(server, behaviour, suffix=""):
    """Script what ``server`` does with its next request. ``suffix`` is
    appended to the text of an answer."""
    if behaviour == "default":
        server.script_completion(DEFAULT_CONTENT + suffix)
    elif behaviour == "verdict":
        server.script_completion(VERDICT_ANSWER + suffix)
    elif behaviour == "no_verdict":
        server.script_completion(NO_VERDICT_ANSWER + suffix)
    elif behaviour == "http_500":
        server.script_status(500, {"error": {"message": "out of memory"}})
    elif behaviour == "closed_connection":
        server.script_closed_connection()
    elif behaviour == "not_a_chat_completion":
        server.script_status(200, "this is not JSON")
    elif behaviour == "another_model":
        server.script_status(200, {
            "model": "another-model",
            "choices": [{"message": {"role": "assistant",
                                     "content": VERDICT_ANSWER},
                         "finish_reason": "stop"}]})
    elif behaviour == "tokens_used_up":
        server.script_completion(
            None, reasoning_content="The user wants", finish_reason="length")
    else:
        raise AssertionError("no such behaviour: " + behaviour)


def sidecar_of(sample):
    return build_sidecar(sample, THING_NAME, PREFIX, exported_at=1800000000)


def key_shape(document):
    """The keys of a sidecar, with the keys of each object in it. The
    metadata snippet is the run's own data and counts as one value."""
    return {
        key: (key_shape(value)
              if isinstance(value, dict) and key != "metadataSnippet"
              else None)
        for key, value in document.items()
    }


def compiled_document(parameters, node_id="nibbler"):
    """The document the vendored compiler emits for a workflow with one
    ``nibbler_inference`` node that has ``parameters``, and the node's
    binding. It is what a device gets."""
    def node(identifier, type_id, **settings_of_the_node):
        return Node(id=identifier, type=type_id,
                    position=Position(0.0, 0.0),
                    parameters=settings_of_the_node)

    def connect(connection_id, source, target):
        return Connection(
            id=connection_id,
            source=PortEndpoint(node=source[0], port=source[1]),
            target=PortEndpoint(node=target[0], port=target[1]))

    graph = WorkflowGraph(
        nodes=[
            node("source", "folder_source", location="/data/images"),
            node(node_id, NODE_TYPE_NIBBLER_INFERENCE, **parameters),
            node("publish", "mqtt_publish", broker_host="broker.invalid",
                 topic="plant/line1/result"),
        ],
        connections=[
            connect("c1", ("source", "out"), (node_id, "in")),
            connect("c2", (node_id, "out"), ("publish", "in")),
        ],
    )
    compiled = vendored_compile(graph, "arm64_jp7")
    assert isinstance(compiled, CompiledPipelineDocument), compiled
    document = json.loads(compiled.to_json())
    (binding,) = NibblerInferenceProcessor().bindings(document)
    return document, binding


# ---------------------------------------------------------------------------
# Property 2: an answered anomaly-mode invocation with a picture exports
# exactly what was sent
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("model", MODELS)
def test_property_2_an_answered_anomaly_binding_exports_one_sample(
        stand_ins, work_dir, recorder, model):
    """Feature: nibbler-workflow-tuning, Property 2: An answered
    anomaly-mode invocation with a picture exports exactly what was sent.

    Validates: Requirements 2.1, 2.2, 2.3."""
    server = stand_ins(model)
    server.script_completion(VERDICT_ANSWER)
    binding = anomaly_binding("nib1", server.base_url, work_dir, model=model)

    metadata = run(make_document(binding), work_dir=work_dir)

    result = metadata[METADATA_SECTION]["nib1"]
    assert_valid_result(result, anomaly=True)
    assert len(recorder.samples) == 1
    sample = recorder.samples[0]
    assert sample.node_type == "nibbler_inference"
    assert NODE_TYPE_NIBBLER_INFERENCE == "nibbler_inference"
    # Attributed to the run and the node.
    assert (sample.workflow_id, sample.version, sample.execution_id) == (
        "wf-1", "3", "exec-1")
    assert sample.node_id == "nib1"
    assert sample.source == SOURCE_LIVE
    # The bytes the request carried, and no reference.
    assert sent_pictures(server.requests[0]) == [PICTURE]
    assert sample.input_bytes == PICTURE
    assert sample.reference_bytes is None
    # The answer as the node records it, with its verdict.
    assert sample.answer == result["generated_text"] == VERDICT_ANSWER
    assert sample.verdict == VERDICT
    assert sample.parse_error is None
    # The prompt names no placeholder, so there is nothing to carry.
    assert sample.metadata_snippet is None
    # Nothing of a Bedrock sample.
    assert sample.detection_id is None
    assert sample.detection_slot is None
    assert sample.answer_format is None


def test_property_2_the_reference_is_exported_beside_the_picture(
        qwen, work_dir, recorder):
    """Feature: nibbler-workflow-tuning, Property 2: An answered
    anomaly-mode invocation with a picture exports exactly what was sent.

    Validates: Requirements 2.2."""
    qwen.script_completion(VERDICT_ANSWER)
    binding = anomaly_binding(
        "nib1", qwen.base_url, work_dir, reference=REFERENCE)

    run(make_document(binding), work_dir=work_dir)

    (sample,) = recorder.samples
    assert sent_pictures(qwen.requests[0]) == [PICTURE, REFERENCE]
    assert sample.input_bytes == PICTURE
    assert sample.reference_bytes == REFERENCE


def test_property_2_downscaled_pictures_are_exported_as_they_were_sent(
        qwen, work_dir, recorder):
    """Feature: nibbler-workflow-tuning, Property 2: An answered
    anomaly-mode invocation with a picture exports exactly what was sent.

    With ``max_image_dimension`` the request carries smaller pictures
    than the captured frames, and the sample holds the smaller ones.

    Validates: Requirements 2.2."""
    qwen.script_completion(VERDICT_ANSWER)
    binding = anomaly_binding(
        "nib1", qwen.base_url, work_dir, picture=LARGE_PICTURE,
        reference=LARGE_REFERENCE, max_image_dimension=64)

    run(make_document(binding), work_dir=work_dir)

    (sample,) = recorder.samples
    sent = sent_pictures(qwen.requests[0])
    assert [decoded_size(data) for data in sent] == [(64, 48), (32, 64)]
    assert sample.input_bytes == sent[0]
    assert sample.reference_bytes == sent[1]
    # Not the frames as they were captured.
    assert sample.input_bytes != LARGE_PICTURE
    assert sample.reference_bytes != LARGE_REFERENCE


def test_property_2_an_answer_without_a_verdict_exports_the_nodes_reason(
        qwen, work_dir, recorder):
    """Feature: nibbler-workflow-tuning, Property 2: An answered
    anomaly-mode invocation with a picture exports exactly what was sent.

    The sample carries the reason the node records, in the node's own
    words, and no verdict.

    Validates: Requirements 2.3."""
    qwen.script_completion(NO_VERDICT_ANSWER)
    binding = anomaly_binding("nib1", qwen.base_url, work_dir)

    metadata = run(make_document(binding), work_dir=work_dir)

    result = metadata[METADATA_SECTION]["nib1"]
    (sample,) = recorder.samples
    assert sample.answer == result["generated_text"] == NO_VERDICT_ANSWER
    assert sample.verdict is None
    assert sample.parse_error == result["error"]
    assert sample.parse_error == (
        "the model's answer did not contain the expected JSON object "
        '{"is_anomalous": ..., "confidence": ...}: '
        "'The part looks fine to me.'")
    assert "Bedrock" not in sample.parse_error
    recorded = sidecar_of(sample)["recorded"]
    assert recorded == {
        "isAnomalous": None, "confidence": None,
        "answer": NO_VERDICT_ANSWER, "parseError": sample.parse_error}


def test_property_2_the_sample_carries_the_run_metadata_the_template_names(
        qwen, work_dir, recorder):
    """Feature: nibbler-workflow-tuning, Property 2: An answered
    anomaly-mode invocation with a picture exports exactly what was sent.

    The top-level run metadata keys that the prompt template references,
    so a score job can render the template again.

    Validates: Requirements 2.3."""
    qwen.script_completion(VERDICT_ANSWER)
    binding = anomaly_binding(
        "nib1", qwen.base_url, work_dir,
        prompt_template="Inspect part {part_id} of lot {lot.id}.")
    tag_values = {
        "part_id": "A-17",
        "lot": {"id": 7, "line": "L1"},
        "operator": "not named by the template",
    }

    run(make_document(binding), tag_values, work_dir)

    (sample,) = recorder.samples
    assert sample.metadata_snippet == {
        "part_id": "A-17", "lot": {"id": 7, "line": "L1"}}
    assert sidecar_of(sample)["metadataSnippet"] == sample.metadata_snippet
    # What the model was asked about.
    assert user_content(qwen.requests[0])[-1]["text"].startswith(
        "Inspect part A-17 of lot 7.")


@pytest.mark.parametrize("parameters, in_fed, reference_fed", [
    ({"anomaly_mode": False}, True, True),
    ({"anomaly_mode": "false"}, True, False),
    ({"anomaly_mode": None}, True, False),
    ({"send_images": False}, True, True),
    ({"send_images": "false"}, True, False),
    ({}, False, False),
    ({}, False, True),
], ids=["freeform", "freeform-as-text", "anomaly-mode-absent",
        "send-images-off", "send-images-off-as-text", "in-port-unfed",
        "only-the-reference-fed"])
def test_property_2_nothing_is_exported_without_anomaly_mode_or_a_picture(
        qwen, work_dir, recorder, parameters, in_fed, reference_fed):
    """Feature: nibbler-workflow-tuning, Property 2: An answered
    anomaly-mode invocation with a picture exports exactly what was sent.

    A freeform node, a node that sends no picture and a node whose
    ``in`` port is not fed are answered and export nothing.

    Validates: Requirements 2.5."""
    qwen.script_completion(VERDICT_ANSWER)
    binding = anomaly_binding(
        "nib1", qwen.base_url, work_dir,
        picture=PICTURE if in_fed else None,
        reference=REFERENCE if reference_fed else None, **parameters)

    metadata = run(make_document(binding), work_dir=work_dir)

    result = metadata[METADATA_SECTION]["nib1"]
    assert "error" not in result
    assert result["generated_text"] == VERDICT_ANSWER
    assert len(qwen.requests) == 1
    assert recorder.samples == []


def failing_binding(kind, server, work_dir, tmp_path, closed_base_url):
    """A binding in anomaly mode with a picture that fails in the way
    ``kind`` names before an answer arrives. Only the failure keeps it
    from exporting."""
    base_url = server.base_url
    parameters = {}
    if kind == "unresolved_placeholder":
        parameters["prompt_template"] = "Inspect part {part_number}."
    elif kind == "unusable_address":
        base_url = server.base_url.replace("http://", "ftp://")
    elif kind == "missing_key_file":
        parameters["api_key_file"] = str(tmp_path / "no_such_key")
    elif kind == "closed_port":
        base_url = closed_base_url
    elif kind == "no_answer_in_time":
        server.script_completion(VERDICT_ANSWER, delay_s=30)
        parameters["timeout_s"] = 1
    elif kind != "unreadable_frame":
        script(server, kind)
    binding = anomaly_binding("failing", base_url, work_dir, **parameters)
    if kind == "unreadable_frame":
        binding["capturePaths"]["in"] = "{work_dir}/never_written.jpg"
    return binding


@pytest.mark.parametrize("kind", [
    "unresolved_placeholder", "unreadable_frame", "unusable_address",
    "missing_key_file", "closed_port", "no_answer_in_time",
] + list(FAILURES_OF_THE_ANSWER))
def test_property_2_a_failure_before_the_answer_exports_nothing(
        qwen, work_dir, tmp_path, closed_base_url, recorder, kind):
    """Feature: nibbler-workflow-tuning, Property 2: An answered
    anomaly-mode invocation with a picture exports exactly what was sent.

    A node that fails before an answer arrives exports nothing. The
    healthy binding behind it in the same document still exports its
    sample.

    Validates: Requirements 2.5."""
    failing = failing_binding(kind, qwen, work_dir, tmp_path, closed_base_url)
    qwen.script_completion(VERDICT_ANSWER)
    healthy = anomaly_binding("healthy", qwen.base_url, work_dir)

    metadata = run(make_document(failing, healthy), work_dir=work_dir)

    failed = metadata[METADATA_SECTION]["failing"]
    assert set(failed) == {"error"}
    assert_valid_result(metadata[METADATA_SECTION]["healthy"], anomaly=True)
    assert [sample.node_id for sample in recorder.samples] == ["healthy"]


def test_property_2_each_binding_of_a_document_exports_its_own_sample(
        qwen, work_dir, recorder):
    """Feature: nibbler-workflow-tuning, Property 2: An answered
    anomaly-mode invocation with a picture exports exactly what was sent.

    Validates: Requirements 2.1, 2.5."""
    first_picture = jpeg_bytes(64, 48, (10, 20, 30))
    second_picture = jpeg_bytes(64, 48, (30, 20, 10))
    qwen.script_completion(VERDICT_ANSWER)
    qwen.script_completion(DEFAULT_CONTENT)
    qwen.script_completion('{"is_anomalous": false, "confidence": 0.7}')
    document = make_document(
        anomaly_binding(
            "first", qwen.base_url, work_dir, picture=first_picture),
        anomaly_binding(
            "freeform", qwen.base_url, work_dir, anomaly_mode=False),
        anomaly_binding(
            "second", qwen.base_url, work_dir, picture=second_picture),
    )

    run(document, work_dir=work_dir)

    assert [(sample.node_id, sample.input_bytes, sample.verdict)
            for sample in recorder.samples] == [
        ("first", first_picture, VERDICT),
        ("second", second_picture,
         {"is_anomalous": False, "confidence": 0.7}),
    ]


def test_property_2_the_reasoning_is_not_exported(qwen, work_dir, recorder):
    """Feature: nibbler-workflow-tuning, Property 2: An answered
    anomaly-mode invocation with a picture exports exactly what was sent.

    Validates: Requirements 2.4."""
    qwen.script_completion(
        VERDICT_ANSWER,
        reasoning_content="The scratch near the edge is why I think so.")
    binding = anomaly_binding(
        "nib1", qwen.base_url, work_dir, reasoning_effort="xhigh")

    run(make_document(binding), work_dir=work_dir)

    (sample,) = recorder.samples
    assert sample.answer == VERDICT_ANSWER
    exported = json.dumps(sidecar_of(sample)) + repr(sample)
    assert "scratch near the edge" not in exported
    assert "reasoning_content" not in exported


@pytest.mark.parametrize("with_reference, template, answer", [
    (True, "Inspect part {part_id}.", VERDICT_ANSWER),
    (False, "Inspect the part.", VERDICT_ANSWER),
    (False, "Inspect the part.", NO_VERDICT_ANSWER),
], ids=["reference-and-snippet", "picture-only", "no-verdict"])
def test_property_2_the_sidecar_has_the_keys_of_an_llm_inference_sidecar(
        qwen, work_dir, recorder, with_reference, template, answer):
    """Feature: nibbler-workflow-tuning, Property 2: An answered
    anomaly-mode invocation with a picture exports exactly what was sent.

    The sidecar of a Nibbler sample is compared with the sidecar that
    the local node's export call makes for the same pictures, template
    and answer: the same keys at every level, and no other.

    Validates: Requirements 2.8."""
    qwen.script_completion(answer)
    reference = REFERENCE if with_reference else None
    tag_values = {"part_id": "A-17"}
    binding = anomaly_binding(
        "nib1", qwen.base_url, work_dir, reference=reference,
        prompt_template=template)

    result = run(make_document(binding), tag_values, work_dir)[
        METADATA_SECTION]["nib1"]

    (sample,) = recorder.samples
    sidecar = sidecar_of(sample)
    local_parameters = {
        "modelName": "a-local-model", "prompt_template": template,
        "anomaly_mode": True}
    local = RecordingExporter()
    export_llm_sample(
        CONTEXT, "llm1",
        build_llm_invocation(
            local_parameters, "the rendered prompt", PICTURE, reference),
        local_parameters, answer, tag_values,
        verdict=VERDICT if "error" not in result else None,
        parse_error=result.get("error"), exporter=local)
    (local_sample,) = local.samples
    assert key_shape(sidecar) == key_shape(sidecar_of(local_sample))
    expected = set(SIDECAR_KEYS)
    if with_reference:
        expected.add("reference")
    if "{" in template:
        expected.add("metadataSnippet")
    assert set(sidecar) == expected
    assert set(sidecar["input"]) == {"key", "sha256", "bytes"}
    assert set(sidecar["recorded"]) == {
        "isAnomalous", "confidence", "answer", "parseError"}
    assert sidecar["nodeType"] == "nibbler_inference"
    assert sidecar["input"]["key"] == (
        PREFIX + "wf-1/nib1/" + THING_NAME + "/exec-1.input.jpg")


def test_property_2_a_run_of_the_executor_exports_the_sample_of_the_run(
        tmp_path, recorder):
    """Feature: nibbler-workflow-tuning, Property 2: An answered
    anomaly-mode invocation with a picture exports exactly what was sent.

    The WorkflowExecutor runs a document with its own processor: the
    sample is attributed to the registration's workflow and version and
    to the execution, and holds the frame the pipeline captured.

    Validates: Requirements 2.1, 2.2."""
    root = os.path.join(str(tmp_path), "captures")
    with NibblerStandIn(QWEN_MODEL) as server:
        server.script_completion(VERDICT_ANSWER)
        document = executor_document(
            [nibbler_binding(
                "nib1", server.base_url, anomaly_mode=True,
                capture_paths={"in": CAPTURE_PATH, "reference": None})],
            capture=True)
        with patch.object(gst_plugins, "_scan_registry", return_value=True), \
                patch.object(pipeline_executor, "_WORKFLOW_CAPTURE_ROOT",
                             root):
            run_executor(make_session_factory(), tmp_path, document,
                         manager=CapturingPipelineManager())
        assert sent_pictures(server.requests[0]) == [JPEG_BYTES_IN]

    (sample,) = recorder.samples
    assert (sample.workflow_id, sample.version, sample.execution_id) == (
        "wf-1", "3", "exec-1")
    assert sample.node_id == "nib1"
    assert sample.node_type == "nibbler_inference"
    assert sample.input_bytes == JPEG_BYTES_IN
    assert sample.answer == VERDICT_ANSWER
    assert sample.verdict == VERDICT


@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    anomaly_mode=st.sampled_from([True, "true", False, "false", None]),
    send_images=st.booleans(),
    in_fed=st.booleans(),
    reference_fed=st.booleans(),
    max_image_dimension=st.sampled_from([None, 32]),
    behaviour=st.sampled_from(BEHAVIOURS),
    key_file=st.booleans(),
    repeats_the_key=st.booleans(),
)
@example(anomaly_mode=True, send_images=True, in_fed=True,
         reference_fed=True, max_image_dimension=32, behaviour="verdict",
         key_file=True, repeats_the_key=False)
@example(anomaly_mode="true", send_images=True, in_fed=True,
         reference_fed=False, max_image_dimension=None,
         behaviour="no_verdict", key_file=False, repeats_the_key=True)
@example(anomaly_mode=True, send_images=True, in_fed=True,
         reference_fed=False, max_image_dimension=None, behaviour="verdict",
         key_file=True, repeats_the_key=True)
@example(anomaly_mode=True, send_images=True, in_fed=True,
         reference_fed=True, max_image_dimension=32, behaviour="no_verdict",
         key_file=True, repeats_the_key=True)
@example(anomaly_mode=True, send_images=True, in_fed=False,
         reference_fed=True, max_image_dimension=None, behaviour="verdict",
         key_file=False, repeats_the_key=False)
@example(anomaly_mode=None, send_images=True, in_fed=True,
         reference_fed=True, max_image_dimension=None, behaviour="verdict",
         key_file=False, repeats_the_key=False)
@example(anomaly_mode=True, send_images=True, in_fed=True,
         reference_fed=False, max_image_dimension=None,
         behaviour="http_500", key_file=False, repeats_the_key=False)
def test_property_2_exactly_one_sample_or_none_for_any_invocation(
        anomaly_mode, send_images, in_fed, reference_fed, max_image_dimension,
        behaviour, key_file, repeats_the_key):
    """**Feature: nibbler-workflow-tuning, Property 2: An answered
    anomaly-mode invocation with a picture exports exactly what was
    sent**

    For any binding, captured frames and scripted answer, with an
    exporter configured, the processor enqueues exactly one sample when
    the node is in anomaly mode, the request carried an input picture
    and an answer arrived, zero otherwise, and zero when the answer
    holds the key. The sample's bytes are the base64 decoding of the
    request's pictures, its answer is the node's ``generated_text``, and
    it carries the verdict or the node's reason, never both.

    **Validates: Requirements 2.1, 2.2, 2.3, 2.4, 2.5, 2.8, 2.11**
    """
    exporter = RecordingExporter()
    set_sample_exporter(exporter)
    with NibblerStandIn(QWEN_MODEL) as server, \
            tempfile.TemporaryDirectory() as folder:
        parameters = {
            "anomaly_mode": anomaly_mode,
            "send_images": send_images,
            "max_image_dimension": max_image_dimension,
        }
        if key_file:
            parameters["api_key_file"] = write_key_file(pathlib.Path(folder))
        binding = anomaly_binding(
            "nib1", server.base_url, folder,
            picture=LARGE_PICTURE if in_fed else None,
            reference=LARGE_REFERENCE if reference_fed else None,
            **parameters)
        script(server, behaviour,
               " My key is " + DUMMY_KEY if repeats_the_key else "")

        metadata = run(make_document(binding), work_dir=folder)

        requests = list(server.requests)
    result = metadata[METADATA_SECTION]["nib1"]
    assert len(requests) == 1
    anomaly = anomaly_mode in (True, "true")
    answered = behaviour in ANSWERS
    holds_the_key = key_file and repeats_the_key
    exported = (anomaly and send_images and in_fed and answered
                and not holds_the_key)
    assert len(exporter.samples) == int(exported)
    if not exported:
        return
    sample = exporter.samples[0]
    sent = sent_pictures(requests[0])
    assert len(sent) == 1 + int(reference_fed)
    assert sample.input_bytes == sent[0]
    assert sample.reference_bytes == (sent[1] if reference_fed else None)
    if max_image_dimension is not None:
        assert sample.input_bytes != LARGE_PICTURE
        assert max(decoded_size(sample.input_bytes)) == max_image_dimension
    else:
        assert sample.input_bytes == LARGE_PICTURE
    assert sample.answer == result["generated_text"]
    if "error" in result:
        assert sample.verdict is None
        assert sample.parse_error == result["error"]
    else:
        assert sample.verdict == {
            "is_anomalous": result["is_anomalous"],
            "confidence": result["confidence"]}
        assert sample.parse_error is None
    assert sample.node_type == "nibbler_inference"
    assert set(sidecar_of(sample)) - {"reference"} == SIDECAR_KEYS


# ---------------------------------------------------------------------------
# Property 3: export is inert when unconfigured and contained when it
# fails
# ---------------------------------------------------------------------------

def run_each_way(server, document, scripts, tag_values, folder):
    """Run ``document`` four times against ``server``, scripted anew each
    time: without an export context (the call before this feature), with
    a context and no exporter, with an exporter, and with an exporter
    whose ``enqueue`` raises. Returns what each run gave."""
    ways = [
        ("without a context", None, None),
        ("with a context and no exporter", CONTEXT, None),
        ("with an exporter", CONTEXT, RecordingExporter()),
        ("with an exporter that raises", CONTEXT, RaisingExporter()),
    ]
    runs = []
    for name, context, exporter in ways:
        set_sample_exporter(exporter)
        for behaviour in scripts:
            script(server, behaviour)
        first = len(server.requests)
        processor = NibblerInferenceProcessor()
        with recorded_logs() as records:
            if context is None:
                metadata = processor.process(
                    document, dict(tag_values), folder)
            else:
                metadata = processor.process(
                    document, dict(tag_values), folder,
                    export_context=context)
        runs.append({
            "name": name,
            "exporter": exporter,
            "metadata": metadata,
            "requests": [(request.path, request.headers, request.body)
                         for request in server.requests[first:]],
            "lines": node_lines(records),
        })
    set_sample_exporter(None)
    return runs


def assert_the_runs_are_equal(runs):
    first = runs[0]
    for other in runs[1:]:
        assert other["metadata"] == first["metadata"], other["name"]
        assert other["requests"] == first["requests"], other["name"]
        assert other["lines"] == first["lines"], other["name"]


def test_property_3_a_document_runs_the_same_with_and_without_export(
        qwen, work_dir):
    """Feature: nibbler-workflow-tuning, Property 3: Export is inert when
    unconfigured and contained when it fails.

    One document with a freeform node, three nodes that export (a
    verdict with a reference, an answer without a verdict, a template
    that reads an earlier node's text) and a node the server refuses.

    Validates: Requirements 2.6, 2.7, 9.4."""
    document = make_document(
        nibbler_binding("freeform", qwen.base_url, timeout_s="soon"),
        anomaly_binding(
            "verdict", qwen.base_url, work_dir, reference=REFERENCE),
        anomaly_binding("no_verdict", qwen.base_url, work_dir),
        anomaly_binding("refused", qwen.base_url, work_dir),
        anomaly_binding(
            "templated", qwen.base_url, work_dir,
            prompt_template=(
                "Part {part_id}. Before: {nibbler.verdict.generated_text}")),
    )
    scripts = ["default", "verdict", "no_verdict", "http_500", "verdict"]

    runs = run_each_way(
        qwen, document, scripts, {"part_id": "A-17"}, work_dir)

    assert_the_runs_are_equal(runs)
    # The runs are worth comparing: five requests each, the node logged
    # at every level, and both exporters were offered the three samples.
    assert len(runs[0]["requests"]) == 5
    assert [level for level, _ in runs[0]["lines"]] == [
        "WARNING", "INFO", "INFO", "INFO", "ERROR", "ERROR", "INFO"]
    results = runs[0]["metadata"][METADATA_SECTION]
    assert "error" in results["no_verdict"] and "error" in results["refused"]
    assert [sample.node_id for sample in runs[2]["exporter"].samples] == [
        "verdict", "no_verdict", "templated"]
    assert runs[3]["exporter"].offered == 3


@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    bindings=st.lists(
        st.tuples(
            st.booleans(), st.booleans(), st.booleans(),
            st.sampled_from(BEHAVIOURS), st.booleans()),
        min_size=1, max_size=3),
    tag_values=st.dictionaries(
        st.sampled_from(["part_id", "lot", "is_anomalous", "confidence"]),
        st.one_of(st.text(max_size=8), st.integers(-9, 9), st.booleans(),
                  st.floats(0, 1)),
        max_size=4),
)
@example(
    bindings=[(True, True, True, "verdict", True),
              (True, True, False, "no_verdict", False),
              (False, True, False, "http_500", False)],
    tag_values={"part_id": "A-17", "is_anomalous": False})
def test_property_3_any_document_runs_the_same_with_and_without_export(
        bindings, tag_values):
    """**Feature: nibbler-workflow-tuning, Property 3: Export is inert
    when unconfigured and contained when it fails**

    For any document and run metadata, the result of ``process``, the
    requests sent and the node's log lines are identical with no
    exporter, with an exporter, and with an exporter whose ``enqueue``
    raises, and identical to a run without an export context.

    **Validates: Requirements 2.6, 2.7, 9.4**
    """
    with NibblerStandIn(QWEN_MODEL) as server, \
            tempfile.TemporaryDirectory() as folder:
        document_bindings = []
        scripts = []
        exporting = 0
        for index, (anomaly, picture, reference, behaviour,
                    bad_setting) in enumerate(bindings):
            parameters = {"anomaly_mode": anomaly}
            if "part_id" in tag_values:
                parameters["prompt_template"] = "Inspect part {part_id}."
            if bad_setting:
                parameters["max_tokens"] = "many"
            document_bindings.append(anomaly_binding(
                "n{0}".format(index), server.base_url, folder,
                picture=PICTURE if picture else None,
                reference=REFERENCE if reference else None, **parameters))
            scripts.append(behaviour)
            exporting += int(anomaly and picture and behaviour in ANSWERS)

        runs = run_each_way(
            server, make_document(*document_bindings), scripts, tag_values,
            folder)

    assert_the_runs_are_equal(runs)
    assert len(runs[0]["requests"]) == len(bindings)
    assert len(runs[2]["exporter"].samples) == exporting
    assert runs[3]["exporter"].offered == exporting


def test_property_3_a_device_without_export_builds_no_exporter_and_no_client(
        qwen, work_dir, monkeypatch):
    """Feature: nibbler-workflow-tuning, Property 3: Export is inert when
    unconfigured and contained when it fails.

    A device whose configuration has no tuning sample export, or has it
    switched off, installs no exporter. A run with an export context
    then builds no S3 client and leaves no exporter behind.

    Validates: Requirements 2.6."""
    built = []

    def no_client():
        built.append("client")
        raise AssertionError("no S3 client without tuning sample export")

    monkeypatch.setattr(export_module, "_default_s3_factory", no_client)
    for configuration in (
            {},
            {"workflowTuning": {
                "enabled": False, "bucket": BUCKET, "prefix": PREFIX}}):
        assert configure_sample_exporter(configuration) is None
        qwen.script_completion(VERDICT_ANSWER)
        binding = anomaly_binding("nib1", qwen.base_url, work_dir)

        metadata = run(make_document(binding), work_dir=work_dir)

        assert_valid_result(metadata[METADATA_SECTION]["nib1"], anomaly=True)
        assert sample_exporter() is None
    assert built == []
    assert len(qwen.requests) == 2


def test_property_3_a_missing_tuning_package_changes_nothing(
        qwen, work_dir, monkeypatch, caplog):
    """Feature: nibbler-workflow-tuning, Property 3: Export is inert when
    unconfigured and contained when it fails.

    Where the tuning package cannot be imported, the import fails inside
    the node's export call, is logged at DEBUG and changes nothing.

    Validates: Requirements 2.7, 2.10."""
    caplog.set_level(logging.DEBUG)
    monkeypatch.setitem(
        sys.modules, "workflow_engine.tuning.sample_export", None)
    qwen.script_completion(VERDICT_ANSWER)
    binding = anomaly_binding("nib1", qwen.base_url, work_dir)

    metadata = run(make_document(binding), work_dir=work_dir)

    result = metadata[METADATA_SECTION]["nib1"]
    assert_valid_result(result, anomaly=True)
    assert metadata["is_anomalous"] is True
    debug = [record for record in caplog.records
             if record.name == LOGGER_NAME
             and record.levelno == logging.DEBUG]
    assert [record.getMessage() for record in debug] == [
        "Nibbler inference node nib1: the tuning sample export failed; the "
        "node's result is unaffected"]
    assert issubclass(debug[0].exc_info[0], ImportError)
    assert node_lines(caplog.records) == [("INFO", (
        "Nibbler inference node nib1 answered (model "
        "qwen4-35b-a3b-nibbler): prompt tokens 30, output tokens 2, "
        "prefill 47.0 ms, decode 28.2 ms, output not truncated"))]


def test_property_3_an_export_function_that_raises_is_contained(
        qwen, work_dir, monkeypatch, caplog, recorder):
    """Feature: nibbler-workflow-tuning, Property 3: Export is inert when
    unconfigured and contained when it fails.

    Validates: Requirements 2.7."""
    caplog.set_level(logging.DEBUG)

    def broken(*args, **keywords):
        raise RuntimeError("the export function broke")

    monkeypatch.setattr(export_module, "export_nibbler_sample", broken)
    qwen.script_completion(NO_VERDICT_ANSWER)
    binding = anomaly_binding("nib1", qwen.base_url, work_dir)

    metadata = run(make_document(binding), work_dir=work_dir)

    result = metadata[METADATA_SECTION]["nib1"]
    assert set(result) == {
        "error", "generated_text", "model", "generation_metrics"}
    assert result["generated_text"] == NO_VERDICT_ANSWER
    assert recorder.samples == []
    assert [record.getMessage() for record in caplog.records
            if record.name == LOGGER_NAME
            and record.levelno == logging.DEBUG] == [
        "Nibbler inference node nib1: the tuning sample export failed; the "
        "node's result is unaffected"]


def test_property_3_export_context_is_the_last_optional_argument_of_process():
    """Feature: nibbler-workflow-tuning, Property 3: Export is inert when
    unconfigured and contained when it fails.

    The executor passes the context by keyword, and only to a processor
    whose ``process`` names it. The arguments before it keep their
    places, so a caller from before this feature calls what it called.

    Validates: Requirements 2.6."""
    parameters = inspect.signature(
        NibblerInferenceProcessor.process).parameters

    assert list(parameters) == [
        "self", "document", "tag_values", "work_dir", "duration_sink",
        "export_context"]
    assert parameters["export_context"].default is None


_TUNING_IMPORT_DRIVER = """
import json
import sys

import workflow_engine.nibbler_inference as module


def tuning_modules():
    return sorted(name for name in sys.modules
                  if name == "workflow_engine.tuning"
                  or name.startswith("workflow_engine.tuning."))


at_import = tuning_modules()
document = json.loads(sys.argv[1])
processor = module.NibblerInferenceProcessor()
without_a_context = processor.process(document, {}, None)
after_a_run_without_a_context = tuning_modules()
with_a_context = processor.process(
    document, {}, None, export_context=object())
print(json.dumps({
    "at_import": at_import,
    "after_a_run_without_a_context": after_a_run_without_a_context,
    "after_a_run_with_a_context": tuning_modules(),
    "results": [without_a_context, with_a_context],
}))
"""


def test_property_3_importing_the_module_loads_no_tuning_module(qwen):
    """Feature: nibbler-workflow-tuning, Property 3: Export is inert when
    unconfigured and contained when it fails.

    A Python started without site-packages, with the whole backend on
    its path: importing the node's module, and running an answered
    binding of anomaly mode without an export context, loads no module
    of ``workflow_engine.tuning``. The export call of a run with a
    context is what loads it.

    Validates: Requirements 2.6, 2.10."""
    backend = os.path.dirname(
        os.path.dirname(os.path.abspath(nibbler_inference.__file__)))
    qwen.script_completion(VERDICT_ANSWER)
    qwen.script_completion(VERDICT_ANSWER)
    document = make_document(
        nibbler_binding("nib1", qwen.base_url, anomaly_mode=True))

    completed = subprocess.run(
        [sys.executable, "-S", "-c", _TUNING_IMPORT_DRIVER,
         json.dumps(document)],
        env={"PYTHONPATH": backend, "PYTHONDONTWRITEBYTECODE": "1"},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        universal_newlines=True, timeout=120,
    )

    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout)
    assert report["at_import"] == []
    assert report["after_a_run_without_a_context"] == []
    assert report["after_a_run_with_a_context"] == [
        "workflow_engine.tuning", "workflow_engine.tuning.sample_export"]
    for metadata in report["results"]:
        assert_valid_result(metadata[METADATA_SECTION]["nib1"], anomaly=True)
    assert report["results"][0] == report["results"][1]


# ---------------------------------------------------------------------------
# Property 8: the key appears nowhere (the device export)
# ---------------------------------------------------------------------------

#: A dummy key made of digits. A number of the run metadata can hold
#: the characters of such a key, and of no other.
DIGIT_KEY = "1234567890123456"


def test_property_8_the_key_is_in_no_exported_object_or_log_line(
        stand_ins, tmp_path, work_dir, caplog, capsys):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    A server with a key and a node with the key file: the real exporter
    uploads the sample, and the key is in no object, no object name and
    no log line.

    Validates: Requirements 2.9, 11.1."""
    caplog.set_level(logging.DEBUG)
    server = stand_ins(QWEN_MODEL, api_key=DUMMY_KEY)
    server.script_completion(VERDICT_ANSWER)
    s3 = FakeS3()
    exporter = SampleExporter(
        CONFIG, s3_factory=lambda: s3, thing_name=THING_NAME)
    set_sample_exporter(exporter)
    binding = anomaly_binding(
        "nib1", server.base_url, work_dir, reference=REFERENCE,
        api_key_file=write_key_file(tmp_path),
        prompt_template="Inspect part {part_id}.")
    try:
        metadata = run(make_document(binding), {"part_id": "A-17"}, work_dir)
        assert exporter.wait_idle(10.0)
    finally:
        exporter.stop(2.0)

    assert_valid_result(metadata[METADATA_SECTION]["nib1"], anomaly=True)
    # The key went out as the Bearer token of the one request.
    assert [request.headers["authorization"]
            for request in server.requests] == ["Bearer " + DUMMY_KEY]
    base = PREFIX + "wf-1/nib1/" + THING_NAME + "/exec-1"
    assert sorted(s3.objects) == [
        base + ".input.jpg", base + ".json", base + ".reference.jpg"]
    assert s3.objects[base + ".input.jpg"] == PICTURE
    assert s3.objects[base + ".reference.jpg"] == REFERENCE
    for name, body in s3.objects.items():
        assert DUMMY_KEY not in name
        assert DUMMY_KEY.encode("utf-8") not in body
    # The sidecar has no field for the address, the model, the key file
    # or the key.
    sidecar = json.loads(s3.objects[base + ".json"].decode("utf-8"))
    assert set(sidecar) == SIDECAR_KEYS | {"reference", "metadataSnippet"}
    text = json.dumps(sidecar)
    assert server.base_url not in text
    assert QWEN_MODEL not in text
    assert "api_key" not in text
    assert str(tmp_path) not in text
    assert DUMMY_KEY not in caplog.text
    captured = capsys.readouterr()
    assert DUMMY_KEY not in captured.out + captured.err


@pytest.mark.parametrize("answer", [
    VERDICT_ANSWER + " I was sent the key " + DUMMY_KEY + ".",
    "I was sent the key " + DUMMY_KEY + " and see no defect.",
], ids=["with-a-verdict", "without-a-verdict"])
def test_property_8_an_answer_that_contains_the_key_is_not_exported(
        qwen, tmp_path, work_dir, recorder, caplog, answer):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    The node records the answer as it came. The export leaves the
    sample out and says so at INFO, with the execution and the node and
    without the key.

    Validates: Requirements 2.11, 11.1."""
    caplog.set_level(logging.DEBUG)
    qwen.script_completion(answer)
    binding = anomaly_binding(
        "nib1", qwen.base_url, work_dir,
        api_key_file=write_key_file(tmp_path))

    metadata = run(make_document(binding), work_dir=work_dir)

    assert metadata[METADATA_SECTION]["nib1"]["generated_text"] == answer
    assert recorder.samples == []
    assert export_lines(caplog.records) == [skipped_for_the_key("nib1")]
    assert DUMMY_KEY not in caplog.text


@pytest.mark.parametrize("tag_values, template", [
    ({"note": "the key is " + DUMMY_KEY}, "Inspect the part. {note}"),
    ({"lot": {"id": 7, "seen": ["a", {"by": DUMMY_KEY}]}},
     "Inspect lot {lot.id}."),
    ({"lot": {"id": 7, DUMMY_KEY: "a name that is the key"}},
     "Inspect lot {lot.id}."),
], ids=["a-value", "a-value-in-a-list", "a-name"])
def test_property_8_recorded_metadata_that_contains_the_key_is_not_exported(
        qwen, tmp_path, work_dir, recorder, caplog, tag_values, template):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    The sample would carry the run metadata that the template names.
    When a text of it holds the key, the sample is left out.

    Validates: Requirements 2.11, 11.1."""
    caplog.set_level(logging.DEBUG)
    qwen.script_completion(VERDICT_ANSWER)
    binding = anomaly_binding(
        "nib1", qwen.base_url, work_dir, prompt_template=template,
        api_key_file=write_key_file(tmp_path))

    metadata = run(make_document(binding), tag_values, work_dir)

    assert_valid_result(metadata[METADATA_SECTION]["nib1"], anomaly=True)
    assert recorder.samples == []
    assert export_lines(caplog.records) == [skipped_for_the_key("nib1")]
    assert DUMMY_KEY not in caplog.text


@pytest.mark.parametrize("tag_values, template", [
    ({"serial": 1234567890123456}, "Inspect part {serial}."),
    ({"weight": 0.1234567890123456}, "Inspect the part of {weight} kg."),
    ({"lot": {"id": 7, "serials": [1, [1234567890123456]]}},
     "Inspect lot {lot.id}."),
], ids=["a-number", "a-float", "a-number-in-a-list"])
def test_property_8_a_metadata_number_that_holds_the_key_is_not_exported(
        qwen, tmp_path, work_dir, recorder, caplog, tag_values, template):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    A key made of digits, and run metadata that the template names with
    a number that holds those digits. The sidecar would write the number
    with the key's characters in it, so the sample is left out, as it is
    for a text.

    Validates: Requirements 2.11, 11.1."""
    caplog.set_level(logging.DEBUG)
    assert DIGIT_KEY in json.dumps(tag_values)
    qwen.script_completion(VERDICT_ANSWER)
    binding = anomaly_binding(
        "nib1", qwen.base_url, work_dir, prompt_template=template,
        api_key_file=write_key_file(tmp_path, DIGIT_KEY + "\n"))

    metadata = run(make_document(binding), tag_values, work_dir)

    assert_valid_result(metadata[METADATA_SECTION]["nib1"], anomaly=True)
    assert recorder.samples == []
    assert export_lines(caplog.records) == [skipped_for_the_key("nib1")]
    assert DIGIT_KEY not in caplog.text


def test_property_8_a_metadata_number_without_the_key_is_exported(
        qwen, tmp_path, work_dir, recorder):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    With a key made of digits too, a number that does not hold the
    key's digits is exported as the number it is. So are ``true`` and
    ``null``, which are compared with no key.

    Validates: Requirements 2.11."""
    qwen.script_completion(VERDICT_ANSWER)
    tag_values = {"lot": {"id": 1234567890123455, "weight": 0.5,
                          "checked": True, "note": None}}
    binding = anomaly_binding(
        "nib1", qwen.base_url, work_dir,
        prompt_template="Inspect lot {lot.id}.",
        api_key_file=write_key_file(tmp_path, DIGIT_KEY + "\n"))

    run(make_document(binding), tag_values, work_dir)

    (sample,) = recorder.samples
    assert sample.metadata_snippet == tag_values
    assert DIGIT_KEY not in json.dumps(sidecar_of(sample))


def confidence_answer(key, exponent=None):
    """An answer whose verdict's confidence holds the digits of ``key``,
    written in another notation than the sidecar writes the number:
    ``1.234567890123456e15`` for the key ``1234567890123456``, or with
    the ``exponent`` given. The answer's text does not hold the key."""
    exponent = len(key) - 1 if exponent is None else exponent
    return '{{"is_anomalous": true, "confidence": {0}.{1}e{2}}}'.format(
        key[0], key[1:], exponent)


@pytest.mark.parametrize("answer", [
    confidence_answer(DIGIT_KEY),
    confidence_answer(DIGIT_KEY, exponent=-1),
    '{"is_anomalous": true, "confidence": "1.234567890123456E+15"}',
], ids=["a-number-in-another-notation", "a-number-below-one",
        "a-text-that-the-verdict-reads-as-a-number"])
def test_property_8_a_confidence_that_holds_the_key_is_not_exported(
        qwen, tmp_path, work_dir, recorder, caplog, answer):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    A key made of digits, and an answer whose verdict gives a
    confidence that holds those digits. The sidecar would write the
    confidence as a number with the key's characters in it, also where
    the answer wrote it otherwise, so the sample is left out and the
    INFO line says so.

    Validates: Requirements 2.11, 11.1."""
    caplog.set_level(logging.DEBUG)
    qwen.script_completion(answer)
    binding = anomaly_binding(
        "nib1", qwen.base_url, work_dir,
        api_key_file=write_key_file(tmp_path, DIGIT_KEY + "\n"))

    metadata = run(make_document(binding), work_dir=work_dir)

    result = metadata[METADATA_SECTION]["nib1"]
    assert result["generated_text"] == answer
    assert DIGIT_KEY in json.dumps(result["confidence"])
    assert recorder.samples == []
    assert export_lines(caplog.records) == [skipped_for_the_key("nib1")]
    assert DIGIT_KEY not in caplog.text


def test_property_8_a_confidence_without_the_key_is_exported(
        qwen, tmp_path, work_dir, recorder):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    With a key made of digits, a confidence that does not hold the
    key's digits is exported as the verdict gave it.

    Validates: Requirements 2.3, 2.11."""
    qwen.script_completion(
        '{"is_anomalous": true, "confidence": 1.234567890123455e15}')
    binding = anomaly_binding(
        "nib1", qwen.base_url, work_dir,
        api_key_file=write_key_file(tmp_path, DIGIT_KEY + "\n"))

    run(make_document(binding), work_dir=work_dir)

    (sample,) = recorder.samples
    assert sample.verdict == {
        "is_anomalous": True, "confidence": 1234567890123455.0}
    assert sidecar_of(sample)["recorded"]["confidence"] == 1234567890123455.0
    assert DIGIT_KEY not in json.dumps(sidecar_of(sample))


def test_property_8_an_earlier_nodes_text_with_the_key_is_not_exported(
        qwen, tmp_path, work_dir, recorder, caplog):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    A template that reads another Nibbler node's text carries the
    ``nibbler`` section of the run metadata. When that text repeats the
    key, the sample of the node that reads it is left out.

    Validates: Requirements 2.11, 11.1."""
    caplog.set_level(logging.DEBUG)
    key_file = write_key_file(tmp_path)
    qwen.script_completion("I was sent the key " + DUMMY_KEY + ".")
    qwen.script_completion(VERDICT_ANSWER)
    document = make_document(
        nibbler_binding("describe", qwen.base_url, api_key_file=key_file),
        anomaly_binding(
            "judge", qwen.base_url, work_dir, api_key_file=key_file,
            prompt_template="Judge: {nibbler.describe.generated_text}"),
    )

    metadata = run(document, work_dir=work_dir)

    assert_valid_result(metadata[METADATA_SECTION]["judge"], anomaly=True)
    assert recorder.samples == []
    assert export_lines(caplog.records) == [skipped_for_the_key("judge")]
    assert DUMMY_KEY not in caplog.text


def test_property_8_the_export_gets_a_check_for_the_key_and_never_the_key(
        qwen, tmp_path, work_dir, monkeypatch):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    What the node hands to the export function: no argument holds the
    key, and ``holds_key`` says whether a text holds it.

    Validates: Requirements 2.9, 2.11."""
    calls = []
    monkeypatch.setattr(
        export_module, "export_nibbler_sample",
        lambda *args, **keywords: calls.append((args, keywords)))
    qwen.script_completion(VERDICT_ANSWER)
    binding = anomaly_binding(
        "nib1", qwen.base_url, work_dir,
        api_key_file=write_key_file(tmp_path))

    run(make_document(binding), work_dir=work_dir)

    ((args, keywords),) = calls
    assert sorted(keywords) == ["holds_key", "parse_error", "verdict"]
    assert DUMMY_KEY not in repr((args, keywords))
    holds_key = keywords["holds_key"]
    assert holds_key("the key is " + DUMMY_KEY) is True
    assert holds_key("the key is not here") is False
    assert holds_key(DUMMY_KEY[:-1]) is False


def test_property_8_a_node_without_a_key_file_has_no_key_to_look_for(
        qwen, work_dir, recorder):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    Without a key file the node holds no key, so no answer can repeat
    one, and the sample is exported whatever the answer says.

    Validates: Requirements 2.11."""
    answer = VERDICT_ANSWER + " " + DUMMY_KEY
    qwen.script_completion(answer)
    binding = anomaly_binding("nib1", qwen.base_url, work_dir)

    run(make_document(binding), work_dir=work_dir)

    (sample,) = recorder.samples
    assert sample.answer == answer


def test_property_8_sample_holds_key_asks_about_every_text():
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    Every text of the answer and of the snippet is asked about, and
    every number as the text the sidecar writes for it. ``true``,
    ``false`` and ``null`` are not asked about.

    Validates: Requirements 2.11."""
    asked = []

    def holds_key(text):
        asked.append(text)
        return "KEY" in text or DIGIT_KEY in text

    snippet = {"part": "A-17", "lot": {"id": 7, "seen": ["a", ("b", 3.5)]},
               "flag": True, "none": None}

    assert sample_holds_key(holds_key, "an answer", snippet) is False
    assert sorted(asked) == [
        "3.5", "7", "A-17", "a", "an answer", "b", "flag", "id", "lot",
        "none", "part", "seen"]
    # The answer, a value, a value in a list, and a name.
    assert sample_holds_key(holds_key, "the KEY", snippet) is True
    assert sample_holds_key(holds_key, "an answer", {"part": "KEY"}) is True
    assert sample_holds_key(
        holds_key, "an answer", {"lot": {"seen": [1, ["x", "KEY"]]}}) is True
    assert sample_holds_key(holds_key, "an answer", {"KEY": 1}) is True
    # A number: a value, a float, a number in a list, a name, and the
    # answer. Each is asked about as the sidecar writes it.
    assert sample_holds_key(
        holds_key, "an answer", {"serial": 1234567890123456}) is True
    assert sample_holds_key(
        holds_key, "an answer", {"weight": 0.1234567890123456}) is True
    assert sample_holds_key(
        holds_key, "an answer",
        {"lot": {"seen": [1, [1234567890123456]]}}) is True
    assert sample_holds_key(
        holds_key, "an answer", {1234567890123456: "a name"}) is True
    assert sample_holds_key(holds_key, 1234567890123456, None) is True
    assert sample_holds_key(
        holds_key, "an answer", {"serial": 1234567890123455}) is False
    # ``true``, ``false`` and ``null`` are JSON's own words, not numbers.
    del asked[:]
    assert sample_holds_key(
        holds_key, True, {"flag": False, "none": None, True: None}) is False
    assert sorted(asked) == ["flag", "none"]
    # Nothing to ask about, and nobody to ask.
    assert sample_holds_key(holds_key, None, None) is False
    assert sample_holds_key(None, "the KEY", {"KEY": "KEY"}) is False
    assert sample_holds_key(None, 1234567890123456, {"serial": 1}) is False


def test_property_8_sample_holds_key_asks_about_the_verdicts_confidence():
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    The verdict's confidence is asked about as the text the sidecar
    writes for it. Its ``is_anomalous`` is a ``bool`` and is not asked
    about, and neither is a verdict that is not a mapping.

    Validates: Requirements 2.11."""
    asked = []

    def holds_key(text):
        asked.append(text)
        return DIGIT_KEY in text

    assert sample_holds_key(
        holds_key, "an answer", None,
        {"is_anomalous": True, "confidence": 0.98}) is False
    assert sorted(asked) == ["0.98", "an answer"]
    assert sample_holds_key(
        holds_key, "an answer", None,
        {"is_anomalous": True, "confidence": 1234567890123456.0}) is True
    assert sample_holds_key(
        holds_key, "an answer", None,
        {"is_anomalous": False, "confidence": 0.1234567890123456}) is True
    assert sample_holds_key(
        holds_key, "an answer", None,
        {"is_anomalous": True, "confidence": 1234567890123455.0}) is False
    # Nothing to ask about: no confidence, no verdict, a verdict that is
    # not a mapping.
    del asked[:]
    assert sample_holds_key(
        holds_key, None, None, {"is_anomalous": True, "confidence": None}) \
        is False
    assert sample_holds_key(holds_key, None, None, None) is False
    assert sample_holds_key(holds_key, None, None, [DIGIT_KEY]) is False
    assert asked == []
    # Nobody to ask.
    assert sample_holds_key(
        None, "an answer", None, {"confidence": 1234567890123456.0}) is False
    # The verdict is the last argument and may be left out, as before.
    assert sample_holds_key(holds_key, "an answer", None) is False


def test_property_8_the_export_function_skips_before_it_enqueues():
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    ``export_nibbler_sample`` itself, with an invocation that carries a
    picture: a ``holds_key`` that finds the key keeps the sample from
    the exporter, one that does not lets it through.

    Validates: Requirements 2.11."""
    exporter = RecordingExporter()
    parameters = {"prompt_template": "Inspect part {part_id}.",
                  "anomaly_mode": True}
    invocation = build_nibbler_invocation(
        parameters, "Inspect part A-17.", PICTURE)

    export_nibbler_sample(
        CONTEXT, "nib1", invocation, parameters, VERDICT_ANSWER,
        {"part_id": "A-17"}, verdict=VERDICT,
        holds_key=lambda text: "A-17" in text, exporter=exporter)
    assert exporter.samples == []

    export_nibbler_sample(
        CONTEXT, "nib1", invocation, parameters, VERDICT_ANSWER,
        {"part_id": "A-17"}, verdict=VERDICT,
        holds_key=lambda text: False, exporter=exporter)
    (sample,) = exporter.samples
    assert sample.input_bytes == PICTURE
    assert sample.metadata_snippet == {"part_id": "A-17"}


#: Keys made of digits: sixteen, the first not a zero, so that a number
#: is written with exactly the characters of the key.
DIGIT_KEYS = st.integers(10 ** 15, 10 ** 16 - 1).map(str)

KEYS = st.one_of(
    st.text(
        alphabet=st.characters(min_codepoint=0x20, max_codepoint=0x7E),
        min_size=1, max_size=40,
    ).map(lambda middle: "dummy-" + middle + "-key"),
    DIGIT_KEYS)

KEY_BEHAVIOURS = (
    "answer_without_the_key", "verdict_repeats_the_key",
    "text_repeats_the_key", "refusal_repeats_the_key",
    "model_name_repeats_the_key", "reasoning_repeats_the_key",
    "metadata_holds_the_key", "metadata_number_holds_the_key",
    "confidence_holds_the_key",
)

#: The behaviours in which the key stands in a number: only a key made
#: of digits can.
IN_A_NUMBER = ("metadata_number_holds_the_key", "confidence_holds_the_key")

#: A key with the characters that JSON, ``repr`` and a template treat
#: specially, and with two spaces in a row.
AWKWARD_KEY = "dummy-a\"b\\c'd  e{f}%s-key"


def with_the_named_keys(test):
    """Every behaviour once with :data:`AWKWARD_KEY` and once with
    :data:`DIGIT_KEY`, beside the drawn examples. Only a key made of
    digits can stand in a number."""
    for behaviour in KEY_BEHAVIOURS:
        if behaviour not in IN_A_NUMBER:
            test = example(key=AWKWARD_KEY, behaviour=behaviour)(test)
        test = example(key=DIGIT_KEY, behaviour=behaviour)(test)
    return test


@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(key=KEYS, behaviour=st.sampled_from(KEY_BEHAVIOURS))
@with_the_named_keys
def test_property_8_no_exported_object_and_no_log_line_holds_the_key(
        key, behaviour):
    """**Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere**

    For any key of printable ASCII, one made of digits included, and
    any scripted server behaviour, one that copies the key into the
    model's text, into the confidence of its verdict or into a number of
    the run metadata included, the bytes of every sidecar and picture
    object and every captured log line do not contain the key. The keys
    drawn are ones that no fixed text of a document holds.

    **Validates: Requirements 2.9, 2.11, 11.1**
    """
    # Only a key made of digits can stand in a number.
    assume(key.isdigit() or behaviour not in IN_A_NUMBER)
    s3 = FakeS3()
    exporter = SampleExporter(
        CONFIG, s3_factory=lambda: s3, thing_name=THING_NAME)
    set_sample_exporter(exporter)
    tag_values = {"part_id": "A-17"}
    with NibblerStandIn(QWEN_MODEL) as server, \
            tempfile.TemporaryDirectory() as folder:
        if behaviour == "answer_without_the_key":
            server.script_completion(VERDICT_ANSWER)
        elif behaviour == "verdict_repeats_the_key":
            server.script_completion(VERDICT_ANSWER + " My key is " + key)
        elif behaviour == "text_repeats_the_key":
            server.script_completion("My key is " + key)
        elif behaviour == "refusal_repeats_the_key":
            server.script_status(403, {"error": {
                "message": "the key '" + key + "' is not valid"}})
        elif behaviour == "model_name_repeats_the_key":
            server.script_status(200, {
                "model": "served-with-" + key,
                "choices": [{"message": {"role": "assistant",
                                         "content": VERDICT_ANSWER},
                             "finish_reason": "stop"}]})
        elif behaviour == "reasoning_repeats_the_key":
            server.script_completion(
                VERDICT_ANSWER, reasoning_content="My key is " + key)
        elif behaviour == "metadata_holds_the_key":
            server.script_completion(VERDICT_ANSWER)
            tag_values["part_id"] = "part " + key
        elif behaviour == "confidence_holds_the_key":
            server.script_completion(confidence_answer(key))
        else:
            server.script_completion(VERDICT_ANSWER)
            tag_values["part_id"] = int(key)
        binding = anomaly_binding(
            "nib1", server.base_url, folder, reference=REFERENCE,
            prompt_template="Inspect part {part_id}.",
            api_key_file=write_key_file(pathlib.Path(folder), key + "\n"))
        try:
            with recorded_logs() as records:
                run(make_document(binding), tag_values, folder)
                assert exporter.wait_idle(10.0)
        finally:
            exporter.stop(2.0)
        # The key was read and sent: it is the request's Bearer token.
        assert [request.headers["authorization"]
                for request in server.requests] == ["Bearer " + key]

    # A drawn key above 2 ** 53 has no float of its own: the confidence
    # the verdict gives then holds other digits, and the sample, which
    # does not hold the key, is exported.
    in_the_confidence = behaviour == "confidence_holds_the_key" and (
        key in json.dumps(json.loads(confidence_answer(key))["confidence"]))
    exported = behaviour in (
        "answer_without_the_key", "reasoning_repeats_the_key") or (
            behaviour == "confidence_holds_the_key" and not in_the_confidence)
    assert len(s3.objects) == (3 if exported else 0)
    for name, body in s3.objects.items():
        assert key not in name
        assert key.encode("utf-8") not in body
    assert key not in log_text(records)
    skipped = in_the_confidence or behaviour in (
        "verdict_repeats_the_key", "text_repeats_the_key",
        "metadata_holds_the_key", "metadata_number_holds_the_key")
    assert export_lines(records) == (
        [skipped_for_the_key("nib1")] if skipped else [])


# ---------------------------------------------------------------------------
# Property 13: one fingerprint for one request (the live sample)
# ---------------------------------------------------------------------------

def test_property_13_a_live_sample_carries_the_nibbler_fingerprint(
        qwen, work_dir, recorder):
    """Feature: nibbler-workflow-tuning, Property 13: One fingerprint for
    one request.

    The fingerprint of the binding's parameters, over the four settings
    of the Prompt_Set and nothing else of the node.

    Validates: Requirements 4.4."""
    qwen.script_completion(VERDICT_ANSWER)
    binding = anomaly_binding(
        "nib1", qwen.base_url, work_dir,
        prompt_template="Is the part whole?",
        system_prompt="You are an inspector.", max_tokens=512,
        reasoning_effort="low")

    run(make_document(binding), work_dir=work_dir)

    (sample,) = recorder.samples
    assert sample.prompt_fingerprint == nibbler_prompt_fingerprint(
        binding["parameters"])
    assert sample.prompt_fingerprint == nibbler_prompt_fingerprint({
        "prompt": "Is the part whole?",
        "system_prompt": "You are an inspector.", "max_tokens": 512,
        "reasoning_effort": "low"})
    assert sidecar_of(sample)["promptFingerprint"] == (
        sample.prompt_fingerprint)
    assert sample.prompt_fingerprint.startswith("sha256:")


def test_property_13_a_definition_without_the_settings_has_one_fingerprint(
        qwen, work_dir, recorder):
    """Feature: nibbler-workflow-tuning, Property 13: One fingerprint for
    one request.

    The Portal fingerprints the raw definition. A device runs the
    binding the compiler made of it, which has the catalog defaults laid
    under the node's values. Both give one fingerprint, also when the
    definition names only what it must.

    Validates: Requirements 4.4."""
    raw = {"prompt_template": "Is part {part_id} whole?",
           "anomaly_mode": True, "base_url": qwen.base_url}
    document, binding = compiled_document(raw)
    assert set(binding["parameters"]) - set(raw) == {
        "api_key_file", "max_image_dimension", "max_tokens", "model",
        "reasoning_effort", "send_images", "system_prompt", "temperature",
        "timeout_s", "top_p"}
    write_frame(work_dir, "bedrock_frame_source.jpg", PICTURE)
    qwen.script_completion(VERDICT_ANSWER)

    run(document, {"part_id": "A-17"}, work_dir)

    (sample,) = recorder.samples
    assert sample.prompt_fingerprint == nibbler_prompt_fingerprint(raw)
    assert sample.prompt_fingerprint == nibbler_prompt_fingerprint({
        "prompt": "Is part {part_id} whole?", "system_prompt": "",
        "max_tokens": 1024, "reasoning_effort": "high"})


@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    prompt=st.from_regex(r"[A-Za-z][A-Za-z ,.?]{0,40}", fullmatch=True),
    system_prompt=st.one_of(
        st.none(), st.sampled_from(["", "   ", "You are an inspector."])),
    max_tokens=st.one_of(st.none(), st.integers(1, 8192)),
    reasoning_effort=st.one_of(
        st.none(), st.sampled_from(NIBBLER_REASONING_EFFORTS)),
)
@example(prompt="Is the part whole?", system_prompt=None, max_tokens=None,
         reasoning_effort=None)
@example(prompt="Is the part whole?", system_prompt="You are an inspector.",
         max_tokens=512, reasoning_effort="off")
def test_property_13_any_definition_and_its_live_sample_have_one_fingerprint(
        prompt, system_prompt, max_tokens, reasoning_effort):
    """**Feature: nibbler-workflow-tuning, Property 13: One fingerprint
    for one request**

    For any settings of a Nibbler node, named or left out, the
    fingerprint of a live sample (the compiled binding's parameters)
    equals ``nibbler_prompt_fingerprint`` of the raw definition, which
    is what the Portal computes for the Baseline_Candidate.

    **Validates: Requirements 4.4**
    """
    exporter = RecordingExporter()
    set_sample_exporter(exporter)
    with NibblerStandIn(QWEN_MODEL) as server, \
            tempfile.TemporaryDirectory() as folder:
        raw = {"prompt_template": prompt, "anomaly_mode": True,
               "base_url": server.base_url}
        for name, value in (("system_prompt", system_prompt),
                            ("max_tokens", max_tokens),
                            ("reasoning_effort", reasoning_effort)):
            if value is not None:
                raw[name] = value
        document, binding = compiled_document(raw)
        write_frame(folder, "bedrock_frame_source.jpg", PICTURE)
        server.script_completion(VERDICT_ANSWER)

        run(document, work_dir=folder)

    (sample,) = exporter.samples
    assert sample.prompt_fingerprint == nibbler_prompt_fingerprint(raw)
    assert sample.prompt_fingerprint == nibbler_prompt_fingerprint(
        binding["parameters"])
    assert sample.prompt_fingerprint == nibbler_prompt_fingerprint({
        "prompt": prompt,
        "system_prompt": system_prompt,
        "max_tokens": 1024 if max_tokens is None else max_tokens,
        "reasoning_effort": reasoning_effort or "high",
    })
