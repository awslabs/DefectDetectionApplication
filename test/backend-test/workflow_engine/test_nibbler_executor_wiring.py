# Copyright 2025 Amazon Web Services, Inc.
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
"""Tests for the executor's wiring of the ``nibbler_inference`` node.

- The WorkflowExecutor calls the Nibbler processor after the LLM
  processor and before the output bindings, as
  ``process(document, tag_values, work_dir)``.
- A run with the executor's own processor against a local stand-in for
  the Nibbler API (``nibbler_stand_in.py``) completes: the node is
  ``success``, the run metadata file holds the node's text, and the frame
  the node sent is kept as ``{capture_id}.node.{nodeId}.in.jpg``.
- With the server stopped the run still completes; the node is
  ``failure`` with the reason, and the other binding's node is
  ``success``.
- In anomaly mode the verdict reaches the post-run handler flat, and an
  output binding behind the node can use the node's text, also beside
  other text in a text template. The output loop skips the node's own
  binding.

Uses the executor harness of test_llm_executor_wiring.py and the
capturing pipeline manager of test_node_frame_persistence.py.
"""
import errno
import json
import logging
import os
import socket
import time
from unittest.mock import patch

import pytest

from nibbler_stand_in import DEFAULT_CONTENT, QWEN_MODEL, NibblerStandIn
from workflow_engine_test_utils import (
    DEVICE_ARCH,
    make_session_factory,
    write_artifact_set,
)

from workflow_engine import gst_plugins, pipeline_executor
from workflow_engine.models import WorkflowExecution, WorkflowRegistration
from workflow_engine.nibbler_inference import NibblerInferenceProcessor
from workflow_engine.output_bindings import OutputBindingProcessor
from workflow_engine.pipeline_executor import (
    EXECUTION_STATUS_COMPLETED,
    WorkflowExecutor,
)
from workflow_engine.tuning.sample_export import ExportContext

JPEG_BYTES_IN = b"\xff\xd8fake-input-jpeg\xff\xd9"

CAPTURE_PATH = "{work_dir}/bedrock_frame_cam.jpg"

CAPTURE_ID = "wf-1-exec-1"

VERDICT_ANSWER = '{"is_anomalous": true, "confidence": 0.98}'


# ---------------------------------------------------------------------------
# Fixture helpers (the style of test_llm_executor_wiring.py and
# test_node_frame_persistence.py)
# ---------------------------------------------------------------------------

def nibbler_binding(node_id, base_url, capture_paths=None, **parameters):
    effective = {
        "base_url": base_url,
        "model": QWEN_MODEL,
        "api_key_file": "",
        "prompt_template": "Describe the part.",
        "system_prompt": "",
        "anomaly_mode": False,
        "send_images": True,
        "max_image_dimension": None,
        "reasoning_effort": "high",
        "max_tokens": 1024,
        "temperature": 0.7,
        "top_p": 1.0,
        "timeout_s": 60,
    }
    effective.update(parameters)
    return {
        "nodeId": node_id,
        "binding": "nibbler_inference",
        "parameters": effective,
        "upstreamNodeIds": ["cam"],
        "downstreamNodeIds": [],
        "capturePaths": dict(
            capture_paths or {"in": None, "reference": None}),
    }


def llm_binding(node_id="llm1"):
    return {
        "nodeId": node_id,
        "binding": "llm_inference",
        "parameters": {"modelName": "opt-125m", "prompt_template": "Hello."},
        "upstreamNodeIds": ["cam"],
        "downstreamNodeIds": [],
    }


def mqtt_binding(node_id, upstream, payload_template):
    return {
        "nodeId": node_id,
        "binding": "mqtt_publish",
        "parameters": {
            "broker_host": "broker.example",
            "topic": "plant/line1/result",
            "payload_template": payload_template,
        },
        "upstreamNodeIds": [upstream],
        "downstreamNodeIds": [],
    }


def make_document(bindings, capture=False):
    """A compiled document with one source segment; with ``capture`` the
    segment ends in the frame-capture sink chain the compiler adds on the
    branch that feeds an inference node."""
    elements = [{"nodeId": "cam", "factory": "videotestsrc", "args": {}}]
    if capture:
        elements += [
            {"nodeId": None, "factory": "videoconvert", "args": {}},
            {"nodeId": None, "factory": "jpegenc", "args": {}},
            {"nodeId": None, "factory": "multifilesink",
             "args": {"location": CAPTURE_PATH}},
        ]
    else:
        elements.append({"nodeId": None, "factory": "fakesink", "args": {}})
    return {
        "schemaVersion": 1,
        "workflowId": "wf-1",
        "workflowVersion": "3",
        "targetArch": DEVICE_ARCH,
        "segments": [
            {"name": "s0", "from": None, "linkTo": None,
             "elements": elements},
        ],
        "executorBindings": list(bindings),
        "pluginDependencies": [],
    }


class FakePipelineManager:
    def __init__(self, tag_values=None):
        self.tag_values = tag_values or {}
        self.calls = []

    def run_pipeline(self, pipeline_str, frame_data=None, latency_metrics=None,
                     status_sink=None):
        self.calls.append(pipeline_str)
        return dict(self.tag_values)


class CapturingPipelineManager(FakePipelineManager):
    """Mocked GstPipelineManager that 'captures frames': it writes the
    multifilesink locations found in the launch string, exactly like the
    real capture sink chains would."""

    def run_pipeline(self, pipeline_str, frame_data=None, latency_metrics=None,
                     status_sink=None):
        for token in pipeline_str.split():
            if token.startswith("location=") and token.endswith(".jpg"):
                with open(token[len("location="):], "wb") as f:
                    f.write(JPEG_BYTES_IN)
        return super().run_pipeline(pipeline_str)


class SpyProcessor:
    """A processor double recording process()'s raw positional args.

    ``process`` takes positional arguments only, so the executor passes it
    no keyword. Whether the third argument (work_dir) named an existing
    directory is recorded AT CALL TIME: the executor removes the per-run
    work dir in its finally block."""

    def __init__(self, kind, order, merged=None):
        self.kind = kind
        self.order = order
        self.merged = merged or {}
        self.process_calls = []

    def bindings(self, document):
        return [
            binding for binding in (document.get("executorBindings") or [])
            if binding.get("binding") == self.kind
        ]

    def process(self, *args):
        self.order.append(self.kind)
        work_dir = args[2] if len(args) > 2 else "<missing>"
        self.process_calls.append({
            "args": args,
            "work_dir_isdir": (
                isinstance(work_dir, str) and os.path.isdir(work_dir)
            ),
        })
        return dict(args[1], **self.merged)


class RecordingPublisher:
    def __init__(self):
        self.published = []

    def __call__(self, host, port, topic, payload, qos, *args):
        self.published.append((topic, payload))


@pytest.fixture
def session_factory():
    return make_session_factory()


@pytest.fixture(autouse=True)
def no_registry_scan():
    with patch.object(gst_plugins, "_scan_registry", return_value=True):
        yield


@pytest.fixture(autouse=True)
def capture_root(tmp_path):
    """Per-test artifact root so runs never touch the real /aws_dda."""
    root = os.path.join(str(tmp_path), "captures")
    with patch.object(pipeline_executor, "_WORKFLOW_CAPTURE_ROOT", root):
        yield root


@pytest.fixture
def server():
    with NibblerStandIn(QWEN_MODEL) as stand_in:
        yield stand_in


@pytest.fixture
def closed_base_url():
    """The address of a Nibbler server that is stopped. The port is bound
    for the length of the test, so that nothing else can take it, and
    nothing listens on it: a connection is refused."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reserved:
        reserved.bind(("127.0.0.1", 0))
        yield "http://127.0.0.1:{0}/v1".format(reserved.getsockname()[1])


def seed_run(session_factory, artifact_path):
    session = session_factory()
    try:
        session.add(WorkflowRegistration(
            id="wf-1:3", workflow_id="wf-1", version="3", arch=DEVICE_ARCH,
            artifact_path=str(artifact_path), status="registered",
            registered_at=int(time.time()),
        ))
        session.add(WorkflowExecution(
            id="exec-1", registration_id="wf-1:3",
            started_at=int(time.time()), status="pending",
        ))
        session.commit()
    finally:
        session.close()
    return "exec-1"


def get_execution(session_factory):
    session = session_factory()
    try:
        return session.get(WorkflowExecution, "exec-1")
    finally:
        session.close()


def run_executor(session_factory, artifact_root, document, manager=None,
                 post_run_handler=None, **processors):
    """Run ``document`` once. Without ``nibbler_processor`` the executor
    uses its own NibblerInferenceProcessor, the one a device runs."""
    artifact_path = write_artifact_set(artifact_root, compiled=document)
    execution_id = seed_run(session_factory, artifact_path)
    manager = manager or FakePipelineManager(
        tag_values={"is_anomalous": False})
    executor = WorkflowExecutor(
        session_factory=session_factory,
        pipeline_manager_factory=lambda: manager,
        post_run_handler=post_run_handler or (lambda reg, doc, tags: None),
        **processors
    )
    executor.execute(execution_id)


def output_dir_of(capture_root):
    return os.path.join(capture_root, "wf-1", "exec-1")


def run_metadata(capture_root):
    path = os.path.join(output_dir_of(capture_root), CAPTURE_ID + ".json")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def node_status(session_factory):
    return json.loads(get_execution(session_factory).node_status_json)


# ---------------------------------------------------------------------------
# The executor calls the processor after the LLM processor
# ---------------------------------------------------------------------------

class TestExecutorCallsTheNibblerProcessor:
    def test_it_runs_after_the_llm_processor_with_document_tags_and_work_dir(
        self, tmp_path, session_factory
    ):
        order = []
        llm_spy = SpyProcessor("llm_inference", order, merged={
            "llm": {"llm1": {"generated_text": "from the llm"}}})
        nibbler_spy = SpyProcessor("nibbler_inference", order, merged={
            "nibbler": {"nib1": {"generated_text": "from nibbler"}}})
        handled = []
        document = make_document([
            # Listed first: the order is the executor's, not the
            # document's.
            nibbler_binding(
                "nib1", "http://127.0.0.1:8085/v1",
                capture_paths={"in": CAPTURE_PATH, "reference": None}),
            llm_binding(),
        ])

        run_executor(
            session_factory, tmp_path, document,
            post_run_handler=lambda reg, doc, tags: (
                order.append("outputs"), handled.append(tags)),
            llm_processor=llm_spy, nibbler_processor=nibbler_spy)

        assert order == ["llm_inference", "nibbler_inference", "outputs"]
        assert len(nibbler_spy.process_calls) == 1
        call = nibbler_spy.process_calls[0]
        # Exactly process(document, tag_values, work_dir).
        assert len(call["args"]) == 3
        received_document, received_tags, received_work_dir = call["args"]
        assert received_document["workflowId"] == "wf-1"
        # The tag values are the ones the LLM processor returned.
        assert received_tags["is_anomalous"] is False
        assert received_tags["llm"] == {
            "llm1": {"generated_text": "from the llm"}}
        # The per-run work directory, a real directory at call time.
        assert isinstance(received_work_dir, str)
        assert call["work_dir_isdir"] is True
        # The output bindings get what the Nibbler processor returned.
        assert handled[0]["nibbler"] == {
            "nib1": {"generated_text": "from nibbler"}}
        assert get_execution(session_factory).status == \
            EXECUTION_STATUS_COMPLETED

    def test_a_document_without_work_dir_references_passes_none(
        self, tmp_path, session_factory
    ):
        nibbler_spy = SpyProcessor("nibbler_inference", [])
        document = make_document(
            [nibbler_binding("nib1", "http://127.0.0.1:8085/v1")])

        run_executor(session_factory, tmp_path, document,
                     nibbler_processor=nibbler_spy)

        args = nibbler_spy.process_calls[0]["args"]
        assert len(args) == 3
        assert args[2] is None

    def test_a_document_without_the_binding_does_not_call_the_processor(
        self, tmp_path, session_factory
    ):
        order = []
        llm_spy = SpyProcessor("llm_inference", order)
        nibbler_spy = SpyProcessor("nibbler_inference", order)

        run_executor(session_factory, tmp_path, make_document([llm_binding()]),
                     llm_processor=llm_spy, nibbler_processor=nibbler_spy)

        assert order == ["llm_inference"]
        assert nibbler_spy.process_calls == []
        assert get_execution(session_factory).status == \
            EXECUTION_STATUS_COMPLETED

    def test_the_processor_gets_the_runs_duration_sink(
        self, tmp_path, session_factory
    ):
        """A processor whose ``process`` takes ``duration_sink`` is given
        the run's sink, and what it reports is the node's duration."""
        received = []

        class TimedProcessor(SpyProcessor):
            def process(self, document, tag_values, work_dir=None,
                        duration_sink=None):
                received.append(duration_sink)
                duration_sink("nib1", 1234.4)
                return dict(tag_values)

        document = make_document(
            [nibbler_binding("nib1", "http://127.0.0.1:8085/v1")])

        run_executor(session_factory, tmp_path, document,
                     nibbler_processor=TimedProcessor("nibbler_inference", []))

        assert len(received) == 1 and callable(received[0])
        assert node_status(session_factory)["nib1"]["durationMs"] == 1234

    def test_the_processor_gets_the_runs_export_context(
        self, tmp_path, session_factory
    ):
        """A processor whose ``process`` takes ``export_context`` is given
        the run's export context: the workflow id, the version and the
        execution id that an exported tuning sample is attributed to."""
        received = []

        class ExportingProcessor(SpyProcessor):
            def process(self, document, tag_values, work_dir=None,
                        export_context=None):
                received.append(export_context)
                return dict(tag_values)

        document = make_document(
            [nibbler_binding("nib1", "http://127.0.0.1:8085/v1")])

        run_executor(
            session_factory, tmp_path, document,
            nibbler_processor=ExportingProcessor("nibbler_inference", []))

        assert len(received) == 1
        context = received[0]
        assert isinstance(context, ExportContext)
        assert (context.workflow_id, context.version,
                context.execution_id) == ("wf-1", "3", "exec-1")

    def test_the_executor_has_a_nibbler_processor_of_its_own(
        self, session_factory
    ):
        executor = WorkflowExecutor(session_factory=session_factory)

        assert isinstance(
            executor._nibbler_processor, NibblerInferenceProcessor)


# ---------------------------------------------------------------------------
# Runs with the executor's own processor against the stand-in
# ---------------------------------------------------------------------------

class TestRunAgainstTheStandIn:
    def test_a_run_completes_and_keeps_the_text_the_status_and_the_frame(
        self, tmp_path, session_factory, capture_root, server
    ):
        document = make_document(
            [nibbler_binding(
                "nib1", server.base_url,
                capture_paths={"in": CAPTURE_PATH, "reference": None})],
            capture=True)

        run_executor(session_factory, tmp_path, document,
                     manager=CapturingPipelineManager())

        row = get_execution(session_factory)
        assert row.status == EXECUTION_STATUS_COMPLETED
        status = node_status(session_factory)
        assert status["nib1"]["status"] == "success"
        assert status["cam"]["status"] == "success"
        # The run metadata file holds nibbler.<nodeId>.generated_text.
        metadata = run_metadata(capture_root)
        assert metadata["nibbler"]["nib1"]["generated_text"] == \
            DEFAULT_CONTENT
        assert "error" not in metadata["nibbler"]["nib1"]
        # The server was sent the frame the pipeline captured.
        assert len(server.requests) == 1
        content = server.requests[0].body["messages"][0]["content"]
        assert [part["type"] for part in content] == ["image_url", "text"]
        # The frame is kept as {capture_id}.node.<nodeId>.in.jpg and the
        # run is marked as having viewable image results.
        frame = os.path.join(
            output_dir_of(capture_root), CAPTURE_ID + ".node.nib1.in.jpg")
        with open(frame, "rb") as f:
            assert f.read() == JPEG_BYTES_IN
        assert row.has_image_results is True

    def test_a_stopped_server_fails_the_node_and_not_the_run(
        self, tmp_path, session_factory, capture_root, server,
        closed_base_url
    ):
        document = make_document([
            nibbler_binding("nib_down", closed_base_url),
            nibbler_binding("nib_up", server.base_url),
        ])

        run_executor(session_factory, tmp_path, document)

        # The run completes: the failure is the node's.
        assert get_execution(session_factory).status == \
            EXECUTION_STATUS_COMPLETED
        reason = (
            "could not connect to the Nibbler server at {0}: {1}. Check "
            "that the server is running and that this model is the one "
            "loaded in Nibbler.".format(
                closed_base_url, os.strerror(errno.ECONNREFUSED)))
        status = node_status(session_factory)
        assert status["nib_down"]["status"] == "failure"
        assert status["nib_down"]["detail"] == reason
        # The other binding's node, and the pipeline node, are success.
        assert status["nib_up"]["status"] == "success"
        assert status["cam"]["status"] == "success"
        metadata = run_metadata(capture_root)
        assert metadata["nibbler"]["nib_down"] == {"error": reason}
        assert metadata["nibbler"]["nib_up"]["generated_text"] == \
            DEFAULT_CONTENT

    def test_anomaly_mode_gives_the_post_run_handler_the_flat_verdict(
        self, tmp_path, session_factory, server
    ):
        server.script_completion(VERDICT_ANSWER)
        handled = []
        document = make_document(
            [nibbler_binding("nib1", server.base_url, anomaly_mode=True)])

        run_executor(
            session_factory, tmp_path, document,
            post_run_handler=lambda reg, doc, tags: handled.append(tags))

        assert len(handled) == 1
        tags = handled[0]
        # The pipeline's own verdict (False) is replaced by the node's.
        assert tags["is_anomalous"] is True
        assert tags["confidence"] == 0.98
        assert tags["nibbler"]["nib1"]["is_anomalous"] is True
        assert tags["nibbler"]["nib1"]["generated_text"] == VERDICT_ANSWER
        assert node_status(session_factory)["nib1"]["status"] == "success"

    def test_an_output_binding_behind_the_node_uses_its_text_and_verdict(
        self, tmp_path, session_factory, server, caplog
    ):
        """The real output bindings run after the node: a publish behind
        it renders the node's text, a filter gates on its flat verdict,
        and the output loop skips the node's own binding as one that
        already ran."""
        caplog.set_level(
            logging.DEBUG, logger="workflow_engine.output_bindings")
        server.script_completion(VERDICT_ANSWER)
        publisher = RecordingPublisher()
        nibbler = nibbler_binding("nib1", server.base_url, anomaly_mode=True)
        nibbler["downstreamNodeIds"] = ["filter1"]
        document = make_document([
            nibbler,
            {
                "nodeId": "filter1",
                "binding": "inference_filter",
                "parameters": {
                    "condition": "is_anomalous == true && confidence >= 0.9"},
                "upstreamNodeIds": ["nib1"],
                "downstreamNodeIds": ["mqtt1"],
            },
            mqtt_binding("mqtt1", "filter1", "{nibbler.nib1.generated_text}"),
        ])

        run_executor(
            session_factory, tmp_path, document,
            post_run_handler=OutputBindingProcessor(
                mqtt_publisher=publisher))

        assert get_execution(session_factory).status == \
            EXECUTION_STATUS_COMPLETED
        assert publisher.published == [
            ("plant/line1/result", VERDICT_ANSWER)]
        status = node_status(session_factory)
        assert status["nib1"]["status"] == "success"
        assert status["mqtt1"]["status"] == "success"
        assert not [
            record.getMessage() for record in caplog.records
            if "unknown executor binding" in record.getMessage()]

    def test_a_text_template_renders_a_verdict_answer_beside_other_text(
        self, tmp_path, session_factory, server
    ):
        """``{nibbler.<nodeId>.generated_text}`` beside other text, in the
        text ``payload_template`` of a publish behind the node, with an
        answer that holds a JSON object, as every answer does in which
        anomaly mode finds a verdict. The answer is published as it is,
        braces included. While ``render_template`` formatted the braces
        of a value as part of the template, this publish failed with
        ``Invalid format specifier`` and the run ended as failed."""
        server.script_completion(VERDICT_ANSWER)
        publisher = RecordingPublisher()
        nibbler = nibbler_binding("nib1", server.base_url, anomaly_mode=True)
        nibbler["downstreamNodeIds"] = ["mqtt1"]
        document = make_document([
            nibbler,
            mqtt_binding(
                "mqtt1", "nib1", "Verdict: {nibbler.nib1.generated_text}"),
        ])

        run_executor(
            session_factory, tmp_path, document,
            post_run_handler=OutputBindingProcessor(
                mqtt_publisher=publisher))

        assert get_execution(session_factory).status == \
            EXECUTION_STATUS_COMPLETED
        assert publisher.published == [
            ("plant/line1/result", "Verdict: " + VERDICT_ANSWER)]
        status = node_status(session_factory)
        assert status["nib1"]["status"] == "success"
        assert status["mqtt1"]["status"] == "success"
