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
"""Device tests of the ``nibbler_inference`` node
(``workflow_engine.nibbler_inference``).

The tests run ``NibblerInferenceProcessor().process(...)``, the call the
WorkflowExecutor makes, with the default HTTP transport against a local
stand-in for the Nibbler API (``nibbler_stand_in.py``). A few call the
transport or the key file reader directly, or inject an invoker, where
that is what they pin. Nothing here needs a Nibbler server, the network
or a GPU.

- Both models (``qwen4-35b-a3b-nibbler``, ``mistral-5-nano``): a text-only
  binding and a binding with a captured picture give a valid node result,
  and the request has the documented shape.
- The request: picture and reference, the system prompt, the thinking
  levels, ``send_images``, ``max_image_dimension``.
- Anomaly mode, prompt placeholders and the API key file.
- Every failure the node records, with its text. A failure never raises
  and never keeps another binding of the document from its result.
- The API key is in no result and in no log line.
- The module imports and runs with six files on the path, without
  ``workflow_engine.output_bindings``.
"""
import base64
import errno
import http.client
import io
import json
import logging
import os
import shutil
import socket
import subprocess
import sys

import pytest
from PIL import Image

from nibbler_stand_in import (
    CHAT_COMPLETIONS_PATH,
    DEFAULT_CONTENT,
    MISTRAL_MODEL,
    QWEN_MODEL,
    NibblerStandIn,
)

from workflow_engine import nibbler_inference
from workflow_engine.nibbler_inference import (
    BINDING_NIBBLER_INFERENCE,
    METADATA_SECTION,
    NIBBLER_MAX_RESPONSE_BYTES,
    NibblerInferenceProcessor,
    NibblerTransportError,
    _default_nibbler_invoker,
    read_api_key,
)
from workflow_engine.vendor.workflow_core.anomaly_invocation import (
    ANOMALY_INSTRUCTION_SEPARATOR,
    BEDROCK_JSON_INSTRUCTION,
)
from workflow_engine.vendor.workflow_core.compiler import (
    CompiledPipelineDocument,
)
from workflow_engine.vendor.workflow_core.compiler import (
    compile as vendored_compile,
)
from workflow_engine.vendor.workflow_core.nibbler_invocation import (
    NIBBLER_CONNECT_TIMEOUT_SEC,
    NODE_TYPE_NIBBLER_INFERENCE,
    NibblerInvocation,
    NibblerRequestError,
)
from workflow_engine.vendor.workflow_core.serializer import (
    Connection,
    Node,
    PortEndpoint,
    Position,
    WorkflowGraph,
)

MODELS = (QWEN_MODEL, MISTRAL_MODEL)

PROMPT = "Describe any visible defect on the part in one sentence."

#: An obvious dummy value. No test may find it in a result, a log line or
#: the test output.
DUMMY_KEY = "dummy-nibbler-key-for-tests-only"

#: The verdict the real Qwen4 server gave to an anomaly prompt.
VERDICT_ANSWER = '{"is_anomalous": true, "confidence": 0.98}'

#: An answer the real Qwen4 server gave with thinking ``high``: a verdict
#: object, a paragraph, and the same verdict object again.
REPEATED_VERDICT_ANSWER = (
    '{"is_anomalous": false, "confidence": 0.95}\n\n'
    'The image is a standard red field with a centered white disc, matching '
    'the normal design of the Japanese flag (Hinomaru). There are no '
    'deviations such as an off\u2011center, misshapen, or discolored circle, '
    'so nothing is anomalous.\n\n'
    '{"is_anomalous": false, "confidence": 0.95}')

LOGGER_NAME = "workflow_engine.nibbler_inference"

NOT_A_CHAT_COMPLETION = "the Nibbler server's answer is not a chat completion"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def nibbler_binding(node_id, base_url, capture_paths=None, **parameters):
    """A ``nibbler_inference`` executor binding as the compiler emits it:
    the node's 13 effective parameters (the catalog defaults under the
    node's own values) and the ``capturePaths`` of its two input ports."""
    effective = {
        "base_url": base_url,
        "model": QWEN_MODEL,
        "api_key_file": "",
        "prompt_template": PROMPT,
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
        "binding": BINDING_NIBBLER_INFERENCE,
        "parameters": effective,
        "upstreamNodeIds": ["cam"],
        "downstreamNodeIds": [],
        "capturePaths": dict(
            capture_paths or {"in": None, "reference": None}),
    }


def make_document(*bindings):
    return {
        "schemaVersion": 1,
        "workflowId": "wf-1",
        "workflowVersion": "3",
        "targetArch": "arm64_jp7",
        "segments": [],
        "executorBindings": list(bindings),
        "pluginDependencies": [],
    }


def run(document, tag_values=None, work_dir=None, **keywords):
    return NibblerInferenceProcessor().process(
        document, dict(tag_values or {}), work_dir, **keywords)


def run_beside_a_healthy_binding(failing, healthy_server, tag_values=None,
                                 work_dir=None, processor=None):
    """Run ``failing`` and, after it, a healthy binding of the same
    document. ``process`` returning shows that the failure was not raised;
    the healthy binding must still have its result. Returns the failing
    node's result."""
    document = make_document(
        failing,
        nibbler_binding("after", healthy_server.base_url,
                        model=healthy_server.model_id),
    )
    metadata = (processor or NibblerInferenceProcessor()).process(
        document, dict(tag_values or {}), work_dir)
    assert_valid_result(metadata[METADATA_SECTION]["after"])
    return metadata[METADATA_SECTION][failing["nodeId"]]


def assert_valid_result(result, anomaly=False):
    """A valid node result: no error and a non-empty text; in anomaly mode
    a verdict as well."""
    assert "error" not in result
    assert isinstance(result["generated_text"], str)
    assert result["generated_text"]
    if anomaly:
        assert isinstance(result["is_anomalous"], bool)
        confidence = result["confidence"]
        assert isinstance(confidence, (int, float))
        assert not isinstance(confidence, bool)
        assert 0 <= confidence <= 1


def jpeg_bytes(width=64, height=48, color=(200, 30, 30)):
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="JPEG")
    return buffer.getvalue()


def png_bytes(width=32, height=32, color=(30, 90, 160)):
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def decoded_size(data):
    with Image.open(io.BytesIO(data)) as image:
        return image.size


def write_frame(work_dir, name, data):
    """Write a captured frame into the run's work directory and return its
    capture path as a compiled document names it."""
    with open(os.path.join(work_dir, name), "wb") as frame_file:
        frame_file.write(data)
    return "{work_dir}/" + name


def data_uri(data, media_type="image/jpeg"):
    return "data:{0};base64,{1}".format(
        media_type, base64.b64encode(data).decode("ascii"))


def picture_part(data, media_type="image/jpeg"):
    return {"type": "image_url",
            "image_url": {"url": data_uri(data, media_type)}}


def text_part(text):
    return {"type": "text", "text": text}


def user_content(request):
    """The content of the user message of a recorded request."""
    return request.body["messages"][-1]["content"]


def sent_pictures(request):
    """The picture bytes of a recorded request, in the order sent."""
    content = user_content(request)
    if not isinstance(content, list):
        return []
    return [
        base64.b64decode(part["image_url"]["url"].split(",", 1)[1])
        for part in content if part["type"] == "image_url"
    ]


def write_key_file(tmp_path, content=DUMMY_KEY + "\n", name="api_key"):
    path = tmp_path / name
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return str(path)


def node_log(caplog, level):
    return [record.getMessage() for record in caplog.records
            if record.name == LOGGER_NAME and record.levelno == level]


def could_not_connect(base_url, reason):
    return (
        "could not connect to the Nibbler server at {0}: {1}. Check that "
        "the server is running and that this model is the one loaded in "
        "Nibbler.".format(base_url, reason))


def http_error(base_url, status, model, detail):
    return "Nibbler server at {0} returned HTTP {1} for model '{2}': {3}" \
        .format(base_url, status, model, detail)


def connection_failed(base_url, class_name):
    return (
        "the connection to the Nibbler server at {0} failed before the "
        "answer was complete ({1})".format(base_url, class_name))


@pytest.fixture
def stand_ins():
    """Starts stand-ins for a test and stops them after it."""
    started = []

    def start(model_id=QWEN_MODEL, **settings):
        stand_in = NibblerStandIn(model_id, **settings).start()
        started.append(stand_in)
        return stand_in

    yield start
    for stand_in in started:
        stand_in.stop()


@pytest.fixture
def qwen(stand_ins):
    return stand_ins(QWEN_MODEL)


@pytest.fixture
def work_dir(tmp_path):
    path = tmp_path / "work"
    path.mkdir()
    return str(path)


@pytest.fixture
def closed_base_url():
    """The address of a server that is not running. The port is bound for
    the length of the test, so that nothing else can take it, and nothing
    listens on it: a connection is refused, as on the port of a stopped
    server."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reserved:
        reserved.bind(("127.0.0.1", 0))
        yield "http://127.0.0.1:{0}/v1".format(reserved.getsockname()[1])


# ---------------------------------------------------------------------------
# Both models, text only and with a captured picture
# ---------------------------------------------------------------------------

class TestBothModels:
    @pytest.mark.parametrize("model", MODELS)
    def test_a_text_only_binding_gives_a_valid_result(self, stand_ins, model):
        server = stand_ins(model)
        binding = nibbler_binding("nib1", server.base_url, model=model)

        metadata = run(make_document(binding), {"capture_id": "c-1"})

        result = metadata[METADATA_SECTION]["nib1"]
        assert_valid_result(result)
        assert result["generated_text"] == DEFAULT_CONTENT
        assert result["model"] == model
        # The run's own metadata is kept, and a freeform node merges
        # nothing flat.
        assert metadata["capture_id"] == "c-1"
        assert "is_anomalous" not in metadata
        assert "confidence" not in metadata
        # One request, with the documented path and body.
        assert len(server.requests) == 1
        request = server.requests[0]
        assert request.path == CHAT_COMPLETIONS_PATH
        assert request.body == {
            "model": model,
            "messages": [{"role": "user", "content": PROMPT}],
            "max_tokens": 1024,
            "temperature": 0.7,
            "top_p": 1.0,
            "stream": False,
            "reasoning_effort": "high",
        }
        assert list(request.body) == [
            "model", "messages", "max_tokens", "temperature", "top_p",
            "stream", "reasoning_effort",
        ]

    @pytest.mark.parametrize("model", MODELS)
    def test_a_binding_with_a_captured_picture_gives_a_valid_result(
        self, stand_ins, work_dir, model
    ):
        server = stand_ins(model)
        picture = jpeg_bytes()
        binding = nibbler_binding(
            "nib1", server.base_url, model=model,
            capture_paths={
                "in": write_frame(work_dir, "bedrock_frame_cam.jpg", picture),
                "reference": None,
            })

        metadata = run(make_document(binding), work_dir=work_dir)

        assert_valid_result(metadata[METADATA_SECTION]["nib1"])
        assert len(server.requests) == 1
        request = server.requests[0]
        assert request.path == CHAT_COMPLETIONS_PATH
        # The picture first, then the prompt.
        assert request.body == {
            "model": model,
            "messages": [{"role": "user", "content": [
                picture_part(picture), text_part(PROMPT)]}],
            "max_tokens": 1024,
            "temperature": 0.7,
            "top_p": 1.0,
            "stream": False,
            "reasoning_effort": "high",
        }

    @pytest.mark.parametrize("model", MODELS)
    @pytest.mark.parametrize("with_picture", [False, True])
    def test_anomaly_mode_gives_the_verdict_in_the_record_and_flat(
        self, stand_ins, work_dir, model, with_picture
    ):
        server = stand_ins(model)
        server.script_completion(VERDICT_ANSWER)
        capture_paths = None
        if with_picture:
            capture_paths = {
                "in": write_frame(
                    work_dir, "bedrock_frame_cam.jpg", jpeg_bytes()),
                "reference": None,
            }
        binding = nibbler_binding(
            "nib1", server.base_url, model=model, anomaly_mode=True,
            capture_paths=capture_paths)

        metadata = run(make_document(binding), work_dir=work_dir)

        result = metadata[METADATA_SECTION]["nib1"]
        assert_valid_result(result, anomaly=True)
        assert result["generated_text"] == VERDICT_ANSWER
        assert result["is_anomalous"] is True
        assert result["confidence"] == 0.98
        # Flat as well, where filters, conditionals and outputs read them.
        assert metadata["is_anomalous"] is True
        assert metadata["confidence"] == 0.98
        assert len(sent_pictures(server.requests[0])) == int(with_picture)


# ---------------------------------------------------------------------------
# The request
# ---------------------------------------------------------------------------

class TestRequest:
    def test_picture_and_reference_are_sent_labelled_in_order(
        self, qwen, work_dir
    ):
        picture = jpeg_bytes(color=(200, 30, 30))
        reference = jpeg_bytes(color=(30, 200, 30))
        binding = nibbler_binding("nib1", qwen.base_url, capture_paths={
            "in": write_frame(work_dir, "bedrock_frame_cam.jpg", picture),
            "reference": write_frame(
                work_dir, "bedrock_frame_golden.jpg", reference),
        })

        metadata = run(make_document(binding), work_dir=work_dir)

        assert_valid_result(metadata[METADATA_SECTION]["nib1"])
        assert user_content(qwen.requests[0]) == [
            text_part("Input image:"),
            picture_part(picture),
            text_part("Reference image:"),
            picture_part(reference),
            text_part(PROMPT),
        ]

    def test_a_png_picture_is_sent_as_png(self, qwen, work_dir):
        picture = png_bytes()
        binding = nibbler_binding("nib1", qwen.base_url, capture_paths={
            "in": write_frame(work_dir, "bedrock_frame_cam.jpg", picture),
            "reference": None,
        })

        run(make_document(binding), work_dir=work_dir)

        assert user_content(qwen.requests[0]) == [
            picture_part(picture, "image/png"), text_part(PROMPT)]

    def test_a_system_prompt_is_the_first_message(self, qwen):
        binding = nibbler_binding(
            "nib1", qwen.base_url,
            system_prompt="You are a quality inspector. {not_rendered}")

        metadata = run(make_document(binding))

        assert_valid_result(metadata[METADATA_SECTION]["nib1"])
        assert qwen.requests[0].body["messages"] == [
            {"role": "system",
             "content": "You are a quality inspector. {not_rendered}"},
            {"role": "user", "content": PROMPT},
        ]

    @pytest.mark.parametrize("level, wire_word", [
        ("off", "none"), ("low", "low"), ("high", "high"), ("xhigh", "xhigh"),
    ])
    def test_each_thinking_level_sends_its_wire_word(
        self, qwen, level, wire_word
    ):
        binding = nibbler_binding(
            "nib1", qwen.base_url, reasoning_effort=level)

        metadata = run(make_document(binding))

        assert_valid_result(metadata[METADATA_SECTION]["nib1"])
        assert qwen.requests[0].body["reasoning_effort"] == wire_word

    def test_the_reasoning_is_not_part_of_the_result(self, qwen):
        qwen.script_completion(
            "391", reasoning_content="17 times 23 is 391 because")
        binding = nibbler_binding(
            "nib1", qwen.base_url, reasoning_effort="xhigh")

        metadata = run(make_document(binding))

        result = metadata[METADATA_SECTION]["nib1"]
        assert result["generated_text"] == "391"
        assert "because" not in json.dumps(metadata)

    @pytest.mark.parametrize("send_images", [False, "false"])
    def test_send_images_off_sends_no_picture_and_reads_no_file(
        self, qwen, work_dir, send_images
    ):
        # The capture files do not exist: reading them would fail the
        # node.
        binding = nibbler_binding(
            "nib1", qwen.base_url, send_images=send_images,
            capture_paths={
                "in": "{work_dir}/never_written_in.jpg",
                "reference": "{work_dir}/never_written_reference.jpg",
            })

        metadata = run(make_document(binding), work_dir=work_dir)

        assert_valid_result(metadata[METADATA_SECTION]["nib1"])
        assert user_content(qwen.requests[0]) == PROMPT

    def test_max_image_dimension_sends_smaller_pictures(
        self, qwen, work_dir
    ):
        picture = jpeg_bytes(640, 480)
        reference = jpeg_bytes(320, 640)
        binding = nibbler_binding(
            "nib1", qwen.base_url, max_image_dimension=64,
            capture_paths={
                "in": write_frame(work_dir, "bedrock_frame_cam.jpg", picture),
                "reference": write_frame(
                    work_dir, "bedrock_frame_golden.jpg", reference),
            })

        metadata = run(make_document(binding), work_dir=work_dir)

        assert_valid_result(metadata[METADATA_SECTION]["nib1"])
        sent = sent_pictures(qwen.requests[0])
        assert [decoded_size(data) for data in sent] == [(64, 48), (32, 64)]
        assert len(sent[0]) < len(picture)

    def test_a_picture_within_max_image_dimension_is_sent_unchanged(
        self, qwen, work_dir
    ):
        picture = jpeg_bytes(64, 48)
        binding = nibbler_binding(
            "nib1", qwen.base_url, max_image_dimension=1024,
            capture_paths={
                "in": write_frame(work_dir, "bedrock_frame_cam.jpg", picture),
                "reference": None,
            })

        run(make_document(binding), work_dir=work_dir)

        assert sent_pictures(qwen.requests[0]) == [picture]

    def test_a_picture_that_cannot_be_downscaled_is_sent_as_captured(
        self, qwen, work_dir, caplog
    ):
        not_a_picture = b"\xff\xd8 these bytes are not a picture \xff\xd9"
        binding = nibbler_binding(
            "nib1", qwen.base_url, max_image_dimension=64,
            capture_paths={
                "in": write_frame(
                    work_dir, "bedrock_frame_cam.jpg", not_a_picture),
                "reference": None,
            })

        metadata = run(make_document(binding), work_dir=work_dir)

        assert_valid_result(metadata[METADATA_SECTION]["nib1"])
        assert sent_pictures(qwen.requests[0]) == [not_a_picture]
        warnings = node_log(caplog, logging.WARNING)
        assert len(warnings) == 1
        assert warnings[0].startswith(
            "Nibbler inference node 'nib1': downscaling the captured 'in' "
            "frame to max_image_dimension 64 failed (")
        assert warnings[0].endswith("; sending the original image")

    def test_the_generation_settings_are_forwarded(self, qwen):
        binding = nibbler_binding(
            "nib1", qwen.base_url, max_tokens=512, temperature=0.2,
            top_p=0.9)

        run(make_document(binding))

        body = qwen.requests[0].body
        assert (body["max_tokens"], body["temperature"], body["top_p"]) == (
            512, 0.2, 0.9)

    def test_only_the_documented_headers_are_sent(self, qwen):
        run(make_document(nibbler_binding("nib1", qwen.base_url)))

        headers = qwen.requests[0].headers
        # The node's two headers, and the three ``http.client`` adds.
        assert sorted(headers) == [
            "accept", "accept-encoding", "content-length", "content-type",
            "host",
        ]
        assert headers["content-type"] == "application/json"
        assert headers["accept"] == "application/json"
        assert headers["accept-encoding"] == "identity"
        assert headers["host"] == qwen.base_url[len("http://"):-len("/v1")]

    def test_the_binding_the_compiler_emits_runs(self, qwen, work_dir):
        """The binding is taken from a document compiled by the vendored
        compiler, so it is what a device gets."""
        def node(node_id, type_id, **parameters):
            return Node(id=node_id, type=type_id,
                        position=Position(0.0, 0.0), parameters=parameters)

        def connect(connection_id, source, target):
            return Connection(
                id=connection_id,
                source=PortEndpoint(node=source[0], port=source[1]),
                target=PortEndpoint(node=target[0], port=target[1]))

        graph = WorkflowGraph(
            nodes=[
                node("source", "folder_source", location="/data/images"),
                node("nibbler", NODE_TYPE_NIBBLER_INFERENCE,
                     prompt_template=PROMPT, base_url=qwen.base_url),
                node("publish", "mqtt_publish", broker_host="broker.example",
                     topic="plant/line1/result"),
            ],
            connections=[
                connect("c1", ("source", "out"), ("nibbler", "in")),
                connect("c2", ("nibbler", "out"), ("publish", "in")),
            ],
        )
        compiled = vendored_compile(graph, "arm64_jp7")
        assert isinstance(compiled, CompiledPipelineDocument), compiled
        # The JSON a Workflow_Component delivers as compiled_pipeline.json.
        document = json.loads(compiled.to_json())
        processor = NibblerInferenceProcessor()
        (binding,) = processor.bindings(document)
        assert binding["capturePaths"] == {
            "in": "{work_dir}/bedrock_frame_source.jpg", "reference": None}
        picture = jpeg_bytes()
        write_frame(work_dir, "bedrock_frame_source.jpg", picture)

        metadata = processor.process(document, {}, work_dir)

        assert_valid_result(metadata[METADATA_SECTION]["nibbler"])
        assert sent_pictures(qwen.requests[0]) == [picture]
        assert qwen.requests[0].body["model"] == QWEN_MODEL


# ---------------------------------------------------------------------------
# Anomaly mode
# ---------------------------------------------------------------------------

class TestAnomalyMode:
    def test_the_verdict_instruction_is_appended_to_the_prompt(self, qwen):
        qwen.script_completion(VERDICT_ANSWER)
        binding = nibbler_binding(
            "nib1", qwen.base_url, anomaly_mode=True,
            system_prompt="You are a quality inspector.")

        run(make_document(binding))

        messages = qwen.requests[0].body["messages"]
        assert messages[-1]["content"] == (
            PROMPT + ANOMALY_INSTRUCTION_SEPARATOR + BEDROCK_JSON_INSTRUCTION)
        # The system prompt is not touched.
        assert messages[0] == {
            "role": "system", "content": "You are a quality inspector."}

    def test_freeform_mode_sends_the_prompt_as_it_is(self, qwen):
        run(make_document(nibbler_binding("nib1", qwen.base_url)))

        assert user_content(qwen.requests[0]) == PROMPT

    def test_an_answer_without_a_verdict_gives_error_and_generated_text(
        self, qwen, caplog
    ):
        qwen.script_completion("The part looks fine to me.")
        failing = nibbler_binding("nib1", qwen.base_url, anomaly_mode=True)
        document = make_document(
            failing, nibbler_binding("after", qwen.base_url))

        metadata = run(document, {"is_anomalous": False, "confidence": 0.5})

        result = metadata[METADATA_SECTION]["nib1"]
        # The node's own reason, not the verdict parser's message, with
        # an excerpt of the answer; the answer is kept.
        assert result["error"].startswith(
            "the model's answer did not contain the expected JSON object "
            '{"is_anomalous": ..., "confidence": ...}: ')
        assert "The part looks fine to me." in result["error"]
        assert "Bedrock" not in result["error"]
        assert result["generated_text"] == "The part looks fine to me."
        assert "is_anomalous" not in result
        assert "confidence" not in result
        # Nothing is merged flat: an upstream verdict stays as it was.
        assert metadata["is_anomalous"] is False
        assert metadata["confidence"] == 0.5
        assert_valid_result(metadata[METADATA_SECTION]["after"])
        assert node_log(caplog, logging.ERROR) == [
            "Nibbler inference node nib1 failed: {0}; other bindings are "
            "unaffected".format(result["error"])]

    def test_a_verdict_followed_by_text_with_a_brace_gives_the_verdict(
            self, qwen):
        # The span from the first "{" to the last "}" holds the object,
        # the paragraph and the object again, which is not one JSON value.
        qwen.script_completion(REPEATED_VERDICT_ANSWER)

        metadata = run(make_document(
            nibbler_binding("nib1", qwen.base_url, anomaly_mode=True)))

        result = metadata[METADATA_SECTION]["nib1"]
        assert "error" not in result
        assert result["generated_text"] == REPEATED_VERDICT_ANSWER
        assert result["is_anomalous"] is False
        assert result["confidence"] == 0.95
        assert metadata["is_anomalous"] is False
        assert metadata["confidence"] == 0.95

    def test_the_last_verdict_wins_flat(self, qwen):
        qwen.script_completion('{"is_anomalous": true, "confidence": 0.9}')
        qwen.script_completion('{"is_anomalous": false, "confidence": 0.7}')
        document = make_document(
            nibbler_binding("first", qwen.base_url, anomaly_mode=True),
            nibbler_binding("second", qwen.base_url, anomaly_mode=True),
        )

        metadata = run(document)

        assert metadata[METADATA_SECTION]["first"]["is_anomalous"] is True
        assert metadata[METADATA_SECTION]["second"]["is_anomalous"] is False
        assert metadata["is_anomalous"] is False
        assert metadata["confidence"] == 0.7


# ---------------------------------------------------------------------------
# Prompt placeholders
# ---------------------------------------------------------------------------

class TestPlaceholders:
    def test_placeholders_are_rendered_from_the_run_metadata(self, qwen):
        binding = nibbler_binding(
            "nib1", qwen.base_url,
            prompt_template=(
                "Model verdict {is_anomalous} at {confidence}. The local "
                "model said: {llm.llm1.generated_text} Use {{braces}}."))
        tag_values = {
            "is_anomalous": True,
            "confidence": 0.91,
            "llm": {"llm1": {"generated_text": "a scratch."}},
        }

        metadata = run(make_document(binding), tag_values)

        assert_valid_result(metadata[METADATA_SECTION]["nib1"])
        assert user_content(qwen.requests[0]) == (
            "Model verdict True at 0.91. The local model said: a scratch. "
            "Use {braces}.")

    def test_a_later_binding_can_use_an_earlier_nodes_text(self, qwen):
        qwen.script_completion("a dent on the left edge")
        qwen.script_completion("reject")
        document = make_document(
            nibbler_binding("first", qwen.base_url),
            nibbler_binding(
                "second", qwen.base_url,
                prompt_template=(
                    "Decide for: {nibbler.first.generated_text}")),
        )

        metadata = run(document)

        assert metadata[METADATA_SECTION]["first"]["generated_text"] == \
            "a dent on the left edge"
        assert metadata[METADATA_SECTION]["second"]["generated_text"] == \
            "reject"
        # In executorBindings order, the second after the first.
        assert [user_content(request) for request in qwen.requests] == [
            PROMPT, "Decide for: a dent on the left edge"]

    def test_an_unresolved_placeholder_gives_the_error_and_no_request(
        self, qwen, caplog
    ):
        failing = nibbler_binding(
            "nib1", qwen.base_url,
            prompt_template="Inspect part {part_number}.")

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {"error": "unresolved placeholder part_number"}
        # The one request is the healthy binding's.
        assert [user_content(request) for request in qwen.requests] == [
            PROMPT]
        assert node_log(caplog, logging.ERROR) == [
            "Nibbler inference node nib1 failed: unresolved placeholder "
            "part_number; other bindings are unaffected"]

    def test_the_text_of_a_failed_earlier_node_is_an_unresolved_placeholder(
        self, qwen, closed_base_url
    ):
        document = make_document(
            nibbler_binding("first", closed_base_url),
            nibbler_binding(
                "second", qwen.base_url,
                prompt_template="Decide: {nibbler.first.generated_text}"),
        )

        metadata = run(document)

        assert metadata[METADATA_SECTION]["second"] == {
            "error": "unresolved placeholder nibbler.first.generated_text"}
        assert qwen.requests == []


# ---------------------------------------------------------------------------
# The API key file
# ---------------------------------------------------------------------------

class TestApiKeyFile:
    def test_the_key_is_sent_as_the_bearer_token_and_nowhere_else(
        self, stand_ins, tmp_path, caplog, capsys
    ):
        caplog.set_level(logging.DEBUG)
        server = stand_ins(QWEN_MODEL, api_key=DUMMY_KEY)
        binding = nibbler_binding(
            "nib1", server.base_url,
            api_key_file=write_key_file(tmp_path))

        metadata = run(make_document(binding))

        assert_valid_result(metadata[METADATA_SECTION]["nib1"])
        headers = server.requests[0].headers
        assert headers["authorization"] == "Bearer " + DUMMY_KEY
        assert sorted(headers) == [
            "accept", "accept-encoding", "authorization", "content-length",
            "content-type", "host",
        ]
        # The key is not part of the body, the result or a log line.
        assert DUMMY_KEY not in json.dumps(server.requests[0].body)
        assert DUMMY_KEY not in json.dumps(metadata)
        assert DUMMY_KEY not in caplog.text
        captured = capsys.readouterr()
        assert DUMMY_KEY not in captured.out + captured.err

    def test_no_key_file_sends_no_authorization_header(self, qwen):
        run(make_document(nibbler_binding("nib1", qwen.base_url)))

        assert "authorization" not in qwen.requests[0].headers

    @pytest.mark.parametrize("configured", ["", "   ", None])
    def test_a_blank_key_file_setting_reads_no_file(self, qwen, configured):
        binding = nibbler_binding(
            "nib1", qwen.base_url, api_key_file=configured)

        metadata = run(make_document(binding))

        assert_valid_result(metadata[METADATA_SECTION]["nib1"])
        assert "authorization" not in qwen.requests[0].headers

    def test_the_key_file_is_read_at_each_run(self, qwen, tmp_path):
        key_file = write_key_file(tmp_path, "dummy-first-key\n")
        document = make_document(nibbler_binding(
            "nib1", qwen.base_url, api_key_file=key_file))

        run(document)
        write_key_file(tmp_path, "  dummy-second-key  \n")
        run(document)

        # A server without a key ignores the header; white space around
        # the key is not sent.
        assert [request.headers["authorization"]
                for request in qwen.requests] == [
            "Bearer dummy-first-key", "Bearer dummy-second-key"]

    def test_a_missing_key_file_gives_the_error_and_no_request(
        self, qwen, tmp_path
    ):
        key_file = str(tmp_path / "no_such_key")
        failing = nibbler_binding(
            "nib1", qwen.base_url, api_key_file=key_file)

        result = run_beside_a_healthy_binding(failing, qwen)

        assert set(result) == {"error"}
        assert result["error"].startswith(
            "could not read the API key file {0}: ".format(key_file))
        assert os.strerror(errno.ENOENT) in result["error"]
        assert len(qwen.requests) == 1  # the healthy binding's

    def test_a_key_file_that_is_a_directory_gives_the_error(
        self, qwen, tmp_path
    ):
        failing = nibbler_binding(
            "nib1", qwen.base_url, api_key_file=str(tmp_path))

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result["error"].startswith(
            "could not read the API key file {0}: ".format(tmp_path))
        assert len(qwen.requests) == 1

    @pytest.mark.parametrize("content, rule", [
        ("", "the key is empty"),
        ("  \n\t\n", "the key is empty"),
        ("dummy-" + "x" * 4091,
         "the key is longer than 4096 characters"),
        ("dummy-" + "x" * (16 * 1024),
         "the file is larger than 16384 bytes"),
        ("dummy\x07key",
         "the key holds a character that is not printable ASCII, for "
         "example a control character, a line break or a byte order mark"),
        ("dummy-first-line\ndummy-second-line",
         "the key holds a character that is not printable ASCII, for "
         "example a control character, a line break or a byte order mark"),
        (b"\xff\xfedummy-not-utf-8", "the key is not text"),
    ], ids=["empty", "white-space", "too-long", "file-too-large",
            "control-character", "two-lines", "not-text"])
    def test_a_key_file_that_holds_no_key_gives_the_error_and_no_request(
        self, qwen, tmp_path, caplog, content, rule
    ):
        caplog.set_level(logging.DEBUG)
        key_file = write_key_file(tmp_path, content)
        failing = nibbler_binding(
            "nib1", qwen.base_url, api_key_file=key_file)

        result = run_beside_a_healthy_binding(failing, qwen)

        # The reason names the path and the rule, never the content.
        assert result == {
            "error": "API key file {0}: {1}".format(key_file, rule)}
        assert "dummy" not in result["error"]
        assert "dummy" not in caplog.text
        assert len(qwen.requests) == 1
        assert "authorization" not in qwen.requests[0].headers

    def test_a_server_with_a_key_and_a_node_without_one_records_the_401(
        self, stand_ins
    ):
        server = stand_ins(QWEN_MODEL, api_key=DUMMY_KEY)
        healthy = stand_ins(QWEN_MODEL)
        failing = nibbler_binding("nib1", server.base_url)

        result = run_beside_a_healthy_binding(failing, healthy)

        # The server's own message.
        assert result == {"error": http_error(
            server.base_url, 401, QWEN_MODEL, "missing or wrong API key")}

    def test_a_wrong_key_records_the_401_without_the_key(
        self, stand_ins, tmp_path, caplog
    ):
        caplog.set_level(logging.DEBUG)
        server = stand_ins(QWEN_MODEL, api_key="dummy-key-of-the-server")
        healthy = stand_ins(QWEN_MODEL)
        failing = nibbler_binding(
            "nib1", server.base_url, api_key_file=write_key_file(tmp_path))

        result = run_beside_a_healthy_binding(failing, healthy)

        assert result == {"error": http_error(
            server.base_url, 401, QWEN_MODEL, "missing or wrong API key")}
        assert DUMMY_KEY not in caplog.text

    @pytest.mark.parametrize("body", [
        {"error": {"message": "the key '" + DUMMY_KEY + "' is not valid"}},
        "the key '" + DUMMY_KEY + "' is not valid",
    ], ids=["json", "text"])
    def test_a_server_that_repeats_the_key_does_not_get_it_recorded(
        self, qwen, tmp_path, caplog, body
    ):
        caplog.set_level(logging.DEBUG)
        qwen.script_status(403, body)
        failing = nibbler_binding(
            "nib1", qwen.base_url, api_key_file=write_key_file(tmp_path))

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {"error": http_error(
            qwen.base_url, 403, QWEN_MODEL, "the key '***' is not valid")}
        assert DUMMY_KEY not in caplog.text

    def test_a_repeated_key_is_not_recorded_in_part_either(
        self, qwen, tmp_path, caplog
    ):
        """The reason cuts the server's words at 300 characters. The key
        is replaced before that, so no cut piece of it is left."""
        caplog.set_level(logging.DEBUG)
        long_key = "dummy-long-key-" + "k" * 500
        qwen.script_status(403, {"error": {
            "message": "x" * 200 + " refused the key " + long_key}})
        failing = nibbler_binding(
            "nib1", qwen.base_url,
            api_key_file=write_key_file(tmp_path, long_key))

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {"error": http_error(
            qwen.base_url, 403, QWEN_MODEL,
            "x" * 200 + " refused the key ***")}
        assert "dummy-long-key" not in caplog.text

    def test_the_key_of_a_refused_answer_is_not_recorded(
        self, stand_ins, tmp_path, caplog
    ):
        """A reason that quotes the answer of an HTTP 200, here the model
        name the server reports, has the key replaced as well."""
        caplog.set_level(logging.DEBUG)
        server = stand_ins("served-with-" + DUMMY_KEY)
        healthy = stand_ins(QWEN_MODEL)
        failing = nibbler_binding(
            "nib1", server.base_url, api_key_file=write_key_file(tmp_path))

        result = run_beside_a_healthy_binding(failing, healthy)

        assert result == {"error": (
            "the server at {0} answered for model 'served-with-***', not "
            "the configured 'qwen4-35b-a3b-nibbler'".format(server.base_url))}
        assert DUMMY_KEY not in caplog.text

    def test_an_invokers_error_is_named_by_its_class_only(
        self, qwen, tmp_path, caplog
    ):
        """The text of an exception raised while the key is part of the
        request can quote the key, as ``http.client`` does for a header
        value it refuses."""
        caplog.set_level(logging.DEBUG)

        def invoker(invocation, api_key=None, timeout_s=None):
            if api_key is None:
                return _default_nibbler_invoker(
                    invocation, api_key=api_key, timeout_s=timeout_s)
            raise ValueError(
                "Invalid header value b'Bearer {0}'".format(api_key))

        failing = nibbler_binding(
            "nib1", qwen.base_url, api_key_file=write_key_file(tmp_path))

        result = run_beside_a_healthy_binding(
            failing, qwen, processor=NibblerInferenceProcessor(invoker))

        assert result == {
            "error": connection_failed(qwen.base_url, "ValueError")}
        assert DUMMY_KEY not in caplog.text

    def test_the_transport_does_not_quote_a_key_it_cannot_send(self, qwen):
        invocation = NibblerInvocation(
            base_url=qwen.base_url, model=QWEN_MODEL, prompt=PROMPT)

        with pytest.raises(NibblerTransportError) as raised:
            _default_nibbler_invoker(
                invocation, api_key="dummy-key\nwith a line break")

        assert str(raised.value) == connection_failed(
            qwen.base_url, "ValueError")
        assert qwen.requests == []


class TestReadApiKey:
    def test_the_key_is_returned_without_surrounding_white_space(
        self, tmp_path
    ):
        key_file = write_key_file(tmp_path, "\n  " + DUMMY_KEY + " \r\n")

        assert read_api_key(key_file) == DUMMY_KEY

    def test_a_key_of_the_longest_length_is_accepted(self, tmp_path):
        key = "k" * 4096

        assert read_api_key(write_key_file(tmp_path, key + "\n")) == key

    @pytest.mark.parametrize("content", [
        "", "dummy\x00key", "dummy-" + "x" * 5000, b"\xffdummy",
        "\ufeffdummy-key-after-a-byte-order-mark",
    ], ids=["empty", "null", "too-long", "not-text", "byte-order-mark"])
    def test_every_failure_names_the_path_and_never_the_content(
        self, tmp_path, content
    ):
        key_file = write_key_file(tmp_path, content)

        with pytest.raises(NibblerRequestError) as raised:
            read_api_key(key_file)

        message = str(raised.value)
        assert message.startswith("API key file {0}: ".format(key_file))
        assert "dummy" not in message

    def test_a_missing_file_names_the_path(self, tmp_path):
        key_file = str(tmp_path / "no_such_key")

        with pytest.raises(NibblerRequestError) as raised:
            read_api_key(key_file)

        assert str(raised.value).startswith(
            "could not read the API key file {0}: ".format(key_file))


# ---------------------------------------------------------------------------
# Failures: recorded with their text, never raised, and the other binding
# of the document still gets its result
# ---------------------------------------------------------------------------

class TestFailuresBeforeTheRequest:
    @pytest.mark.parametrize("port", ["in", "reference"])
    def test_a_fed_frame_that_cannot_be_read(
        self, qwen, work_dir, caplog, port
    ):
        capture_paths = {
            "in": write_frame(
                work_dir, "bedrock_frame_cam.jpg", jpeg_bytes()),
            "reference": None,
        }
        capture_paths[port] = "{work_dir}/never_written.jpg"
        failing = nibbler_binding(
            "nib1", qwen.base_url, capture_paths=capture_paths)
        path = os.path.join(work_dir, "never_written.jpg")

        result = run_beside_a_healthy_binding(
            failing, qwen, work_dir=work_dir)

        assert set(result) == {"error"}
        assert result["error"].startswith(
            "Nibbler inference node 'nib1' could not read the captured "
            "'{0}' frame from {1}: ".format(port, path))
        assert os.strerror(errno.ENOENT) in result["error"]
        # No request for the failed node: the model would answer about a
        # picture it never saw.
        assert len(qwen.requests) == 1
        assert user_content(qwen.requests[0]) == PROMPT
        assert node_log(caplog, logging.ERROR) == [
            "Nibbler inference node nib1 failed: {0}; other bindings are "
            "unaffected".format(result["error"])]

    @pytest.mark.parametrize("base_url, shown", [
        ("ftp://127.0.0.1:8085/v1", "ftp://127.0.0.1:8085/v1"),
        ("127.0.0.1:8085/v1", "127.0.0.1:8085/v1"),
        ("http://127.0.0.1:8085/v1?model=qwen",
         "http://127.0.0.1:8085/v1?***"),
        ("http://dummy-user:dummy-password@127.0.0.1:8085/v1",
         "http://***@127.0.0.1:8085/v1"),
    ], ids=["scheme", "no-scheme", "query", "user-name"])
    def test_an_address_that_cannot_be_used(self, qwen, base_url, shown):
        failing = nibbler_binding("nib1", base_url)

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {"error": (
            "invalid base_url {0!r}: expected http(s)://host[:port]/v1 "
            "with no user name, query or fragment".format(shown))}
        assert len(qwen.requests) == 1


class TestFailuresOfTheConnection:
    def test_a_closed_port(self, qwen, closed_base_url, caplog):
        failing = nibbler_binding("nib1", closed_base_url)

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {"error": could_not_connect(
            closed_base_url, os.strerror(errno.ECONNREFUSED))}
        assert node_log(caplog, logging.ERROR) == [
            "Nibbler inference node nib1 failed: {0}; other bindings are "
            "unaffected".format(result["error"])]

    def test_a_server_that_does_not_accept_the_connection(
        self, qwen, monkeypatch
    ):
        """A stopped server's port may let a connection time out instead
        of refusing it. The node waits NIBBLER_CONNECT_TIMEOUT_SEC for
        it, whatever ``timeout_s`` is."""
        silent_host = "192.0.2.1"  # TEST-NET-1, never routed
        waited = []
        create_connection = socket.create_connection

        def fake_create_connection(address, timeout=None, *args, **kwargs):
            if address[0] != silent_host:
                return create_connection(address, timeout, *args, **kwargs)
            waited.append(timeout)
            raise socket.timeout("timed out")

        monkeypatch.setattr(
            socket, "create_connection", fake_create_connection)
        base_url = "http://{0}:8085/v1".format(silent_host)
        failing = nibbler_binding("nib1", base_url, timeout_s=600)

        result = run_beside_a_healthy_binding(failing, qwen)

        assert NIBBLER_CONNECT_TIMEOUT_SEC == 5
        assert waited == [5]
        assert result == {"error": could_not_connect(
            base_url, "the server did not accept the connection within 5 s")}

    def test_a_host_name_that_is_not_found(self, qwen, monkeypatch):
        getaddrinfo = socket.getaddrinfo

        def fake_getaddrinfo(host, *args, **kwargs):
            if host != "nibbler.invalid":
                return getaddrinfo(host, *args, **kwargs)
            raise socket.gaierror(
                socket.EAI_NONAME, "Name or service not known")

        monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
        base_url = "http://nibbler.invalid:8085/v1"
        failing = nibbler_binding("nib1", base_url)

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {"error": could_not_connect(
            base_url, "Name or service not known")}

    def test_a_tls_failure(self, stand_ins, qwen):
        # The stand-in speaks plain HTTP, so the TLS handshake fails.
        plain = stand_ins(QWEN_MODEL)
        base_url = plain.base_url.replace("http://", "https://")
        failing = nibbler_binding("nib1", base_url)

        result = run_beside_a_healthy_binding(failing, qwen)

        assert set(result) == {"error"}
        assert result["error"].startswith(
            "could not connect to the Nibbler server at {0}: ".format(
                base_url))
        assert result["error"].endswith(
            ". Check that the server is running and that this model is "
            "the one loaded in Nibbler.")
        assert plain.requests == []

    def test_a_host_name_that_cannot_be_used(self, qwen):
        # An empty label: the name cannot be encoded for the resolver,
        # which is not an OSError.
        base_url = "http://nibbler..invalid:8085/v1"
        failing = nibbler_binding("nib1", base_url)

        result = run_beside_a_healthy_binding(failing, qwen)

        # Named by its class, which is UnicodeError or a subclass of it,
        # depending on the Python version.
        assert result in (
            {"error": could_not_connect(base_url, "UnicodeError")},
            {"error": could_not_connect(base_url, "UnicodeEncodeError")},
        )

    def test_no_answer_within_timeout_s(self, qwen):
        qwen.script_completion(delay_s=30)
        failing = nibbler_binding("nib1", qwen.base_url, timeout_s=1)

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {"error": (
            "the Nibbler server at {0} did not answer within 1 s".format(
                qwen.base_url))}

    def test_the_server_gets_timeout_s_to_answer(self, qwen, monkeypatch):
        """The connection is opened with the 5 s the server has to accept
        it; the request then waits ``timeout_s`` for the answer."""
        waits = []
        request = http.client.HTTPConnection.request

        def recording_request(connection, *args, **kwargs):
            waits.append((connection.timeout, connection.sock.gettimeout()))
            return request(connection, *args, **kwargs)

        monkeypatch.setattr(
            http.client.HTTPConnection, "request", recording_request)
        document = make_document(
            nibbler_binding("first", qwen.base_url, timeout_s=20),
            nibbler_binding("second", qwen.base_url),
        )

        metadata = run(document)

        assert_valid_result(metadata[METADATA_SECTION]["first"])
        assert_valid_result(metadata[METADATA_SECTION]["second"])
        assert waits == [(5, 20.0), (5, 60.0)]

    def test_a_connection_closed_without_an_answer(self, qwen):
        qwen.script_closed_connection()
        failing = nibbler_binding("nib1", qwen.base_url)

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {"error": connection_failed(
            qwen.base_url, "RemoteDisconnected")}

    def test_a_connection_lost_in_the_middle_of_the_answer(self, qwen):
        qwen.script_raw(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"Content-Length: 500\r\n\r\n{\"id\": \"chatcmpl-cut")
        failing = nibbler_binding("nib1", qwen.base_url)

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {"error": connection_failed(
            qwen.base_url, "IncompleteRead")}

    def test_an_answer_that_is_not_http(self, qwen):
        qwen.script_raw(b"this is not an HTTP answer\r\n\r\n")
        failing = nibbler_binding("nib1", qwen.base_url)

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {"error": connection_failed(
            qwen.base_url, "BadStatusLine")}


class TestFailuresOfTheAnswer:
    def test_a_picture_refused_by_a_server_without_picture_input(
        self, stand_ins, qwen, work_dir
    ):
        mistral = stand_ins(MISTRAL_MODEL, images=False)
        capture_paths = {
            "in": write_frame(
                work_dir, "bedrock_frame_cam.jpg", jpeg_bytes()),
            "reference": None,
        }
        failing = nibbler_binding(
            "nib1", mistral.base_url, model=MISTRAL_MODEL,
            capture_paths=capture_paths)

        result = run_beside_a_healthy_binding(
            failing, qwen, work_dir=work_dir)

        assert result == {"error": http_error(
            mistral.base_url, 400, MISTRAL_MODEL,
            "image input is not enabled on this server")}

        # The remedy the node offers: the same binding with send_images
        # unchecked is answered.
        text_only = nibbler_binding(
            "nib1", mistral.base_url, model=MISTRAL_MODEL,
            send_images=False, capture_paths=capture_paths)
        metadata = run(make_document(text_only), work_dir=work_dir)
        assert_valid_result(metadata[METADATA_SECTION]["nib1"])

    def test_a_base_url_without_v1(self, qwen):
        base_url = qwen.base_url[:-len("/v1")]
        failing = nibbler_binding("nib1", base_url)

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {
            "error": http_error(base_url, 404, QWEN_MODEL, "not found")}
        assert qwen.requests[0].path == "/chat/completions"

    def test_a_redirect_is_not_followed(self, stand_ins, qwen):
        elsewhere = stand_ins(QWEN_MODEL)
        qwen.script_raw(
            "HTTP/1.1 307 Temporary Redirect\r\nLocation: {0}/chat/"
            "completions\r\nContent-Length: 0\r\n\r\n".format(
                elsewhere.base_url).encode("ascii"))
        failing = nibbler_binding("nib1", qwen.base_url)

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {"error": http_error(
            qwen.base_url, 307, QWEN_MODEL, "(empty body)")}
        assert elsewhere.requests == []

    @pytest.mark.parametrize("body, detail", [
        ({"error": {"type": "server_error",
                    "message": "the model  ran out\nof memory"}},
         "the model ran out of memory"),
        ("Internal Server Error", "Internal Server Error"),
        ("", "(empty body)"),
        ("x" * 400, "x" * 297 + "..."),
    ], ids=["json", "text", "empty", "long"])
    def test_an_http_500(self, qwen, caplog, body, detail):
        qwen.script_status(500, body)
        failing = nibbler_binding("nib1", qwen.base_url)

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {
            "error": http_error(qwen.base_url, 500, QWEN_MODEL, detail)}
        assert node_log(caplog, logging.ERROR) == [
            "Nibbler inference node nib1 failed: {0}; other bindings are "
            "unaffected".format(result["error"])]

    @pytest.mark.parametrize("body", [
        "this is not JSON",
        b"\xff\xfe\x00not text",
        "",
        "[1, 2, 3]",
        "null",
    ], ids=["text", "not-utf-8", "empty", "list", "null"])
    def test_a_body_that_is_not_a_json_object(self, qwen, body):
        qwen.script_status(200, body)
        failing = nibbler_binding("nib1", qwen.base_url)

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {"error": NOT_A_CHAT_COMPLETION}

    @pytest.mark.parametrize("body", [
        {"id": "chatcmpl-1", "object": "chat.completion",
         "model": QWEN_MODEL},
        {"model": QWEN_MODEL, "choices": []},
        {"model": QWEN_MODEL, "choices": [{"finish_reason": "stop"}]},
        {"model": QWEN_MODEL,
         "choices": [{"message": {"role": "assistant", "content": 7}}]},
    ], ids=["no-choices", "empty-choices", "no-message", "content-not-text"])
    def test_a_body_without_a_chat_completion(self, qwen, body):
        qwen.script_status(200, body)
        failing = nibbler_binding("nib1", qwen.base_url)

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {"error": NOT_A_CHAT_COMPLETION}

    def test_a_body_longer_than_the_limit(self, qwen, monkeypatch):
        assert NIBBLER_MAX_RESPONSE_BYTES == 8 * 1024 * 1024
        qwen.script_completion("a text that is longer than the limit " * 8)
        document = make_document(nibbler_binding("nib1", qwen.base_url))
        invocation = NibblerInvocation(
            base_url=qwen.base_url, model=QWEN_MODEL, prompt=PROMPT)
        with monkeypatch.context() as patched:
            patched.setattr(
                nibbler_inference, "NIBBLER_MAX_RESPONSE_BYTES", 64)
            metadata = run(document)
            status, body = _default_nibbler_invoker(invocation)

        assert metadata[METADATA_SECTION]["nib1"] == {
            "error": NOT_A_CHAT_COMPLETION}
        # The transport stops reading one byte past the limit, which is
        # how the processor tells a body that is too long.
        assert (status, len(body)) == (200, 65)

    def test_null_content_with_finish_reason_length(self, qwen):
        # What the real server answered to max_tokens 8 with thinking on.
        qwen.script_completion(
            None, reasoning_content="The user wants one word, so",
            finish_reason="length")
        failing = nibbler_binding(
            "nib1", qwen.base_url, max_tokens=8, reasoning_effort="high")

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {"error": (
            "max_tokens 8 was used up before the answer began "
            "(reasoning_effort high); raise max_tokens or lower "
            "reasoning_effort")}

    def test_another_served_model(self, stand_ins, qwen):
        """A Nibbler server answers whatever name it is sent: a base_url
        that points at the other model's server shows in the name the
        answer reports."""
        mistral = stand_ins(MISTRAL_MODEL)
        failing = nibbler_binding("nib1", mistral.base_url, model=QWEN_MODEL)

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {"error": (
            "the server at {0} answered for model 'mistral-5-nano', not "
            "the configured 'qwen4-35b-a3b-nibbler'".format(
                mistral.base_url))}
        # The request did name the configured model.
        assert mistral.requests[0].body["model"] == QWEN_MODEL

    def test_an_empty_answer_with_another_finish_reason_is_a_success(
        self, qwen
    ):
        qwen.script_completion(None, finish_reason="stop")

        metadata = run(make_document(nibbler_binding("nib1", qwen.base_url)))

        result = metadata[METADATA_SECTION]["nib1"]
        assert "error" not in result
        assert result["generated_text"] == ""


class TestNeverRaises:
    def test_a_binding_that_cannot_be_read_is_recorded(self, qwen, caplog):
        failing = nibbler_binding("nib1", qwen.base_url)
        failing["parameters"] = "not a parameter map"

        result = run_beside_a_healthy_binding(failing, qwen)

        assert result == {"error": "unexpected failure (ValueError)"}
        assert node_log(caplog, logging.ERROR) == [
            "Nibbler inference node nib1 failed: unexpected failure "
            "(ValueError); other bindings are unaffected"]

    def test_an_invoker_that_raises_is_recorded(self, qwen):
        def invoker(invocation, api_key=None, timeout_s=None):
            if invocation.prompt != PROMPT:
                raise RuntimeError("the invoker broke")
            return _default_nibbler_invoker(
                invocation, api_key=api_key, timeout_s=timeout_s)

        failing = nibbler_binding(
            "nib1", qwen.base_url, prompt_template="Break the invoker.")

        result = run_beside_a_healthy_binding(
            failing, qwen, processor=NibblerInferenceProcessor(invoker))

        assert result == {
            "error": connection_failed(qwen.base_url, "RuntimeError")}

    def test_a_metadata_section_that_is_not_a_map_is_replaced(self, qwen):
        metadata = run(
            make_document(nibbler_binding("nib1", qwen.base_url)),
            {"nibbler": "a tag of that name"})

        assert_valid_result(metadata[METADATA_SECTION]["nib1"])


# ---------------------------------------------------------------------------
# The processor's contract with the executor
# ---------------------------------------------------------------------------

class TestProcessContract:
    def test_a_document_without_the_binding_is_returned_as_it_came(self):
        tag_values = {"is_anomalous": True, "llm": {"llm1": {}}}
        document = make_document({
            "nodeId": "llm1", "binding": "llm_inference",
            "parameters": {}, "upstreamNodeIds": [], "downstreamNodeIds": [],
        })
        processor = NibblerInferenceProcessor()

        metadata = processor.process(document, tag_values)

        assert processor.bindings(document) == []
        assert metadata == {"is_anomalous": True, "llm": {"llm1": {}}}
        assert metadata is not tag_values
        assert METADATA_SECTION not in metadata

    def test_bindings_are_the_nibbler_bindings_in_document_order(self):
        first = nibbler_binding("first", "http://127.0.0.1:8085/v1")
        second = nibbler_binding("second", "http://127.0.0.1:8086/v1")
        document = make_document(
            first,
            {"nodeId": "llm1", "binding": "llm_inference"},
            {"nodeId": "sim1", "binding": "sim_nibbler_inference"},
            second,
        )

        assert NibblerInferenceProcessor().bindings(document) == [
            first, second]
        assert NibblerInferenceProcessor().bindings({}) == []

    def test_the_tag_values_passed_in_are_not_changed(self, qwen):
        tag_values = {"nibbler": {"earlier": {"generated_text": "kept"}}}

        metadata = NibblerInferenceProcessor().process(
            make_document(nibbler_binding("nib1", qwen.base_url)),
            tag_values)

        assert tag_values == {
            "nibbler": {"earlier": {"generated_text": "kept"}}}
        assert set(metadata[METADATA_SECTION]) == {"earlier", "nib1"}

    def test_the_invoker_is_called_with_the_invocation_key_and_timeout(
        self, tmp_path
    ):
        calls = []

        def invoker(invocation, **keywords):
            calls.append((invocation, keywords))
            return 200, json.dumps({
                "model": invocation.model,
                "choices": [{"message": {"content": "from the invoker"},
                             "finish_reason": "stop"}],
            }).encode("utf-8")

        document = make_document(
            nibbler_binding(
                "with_key", "http://127.0.0.1:8085/v1/", timeout_s=20,
                api_key_file=write_key_file(tmp_path)),
            nibbler_binding(
                "without_key", "http://127.0.0.1:8086/v1",
                model=MISTRAL_MODEL, timeout_s="not a number"),
        )

        metadata = NibblerInferenceProcessor(invoker).process(document, {})

        assert metadata[METADATA_SECTION] == {
            "with_key": {"generated_text": "from the invoker",
                         "model": QWEN_MODEL,
                         "generation_metrics": {"truncated": False}},
            "without_key": {"generated_text": "from the invoker",
                            "model": MISTRAL_MODEL,
                            "generation_metrics": {"truncated": False}},
        }
        (first, first_keywords), (second, second_keywords) = calls
        assert isinstance(first, NibblerInvocation)
        assert first.url() == "http://127.0.0.1:8085/v1/chat/completions"
        assert first_keywords == {"api_key": DUMMY_KEY, "timeout_s": 20}
        assert second.url() == "http://127.0.0.1:8086/v1/chat/completions"
        # A timeout the Portal would have refused falls back to 60 s.
        assert second_keywords == {"api_key": None, "timeout_s": 60}

    def test_a_timeout_that_cannot_be_used_falls_back_with_a_warning(
        self, caplog
    ):
        calls = []

        def invoker(invocation, **keywords):
            calls.append(keywords)
            return 200, json.dumps({
                "model": invocation.model,
                "choices": [{"message": {"content": "from the invoker"},
                             "finish_reason": "stop"}],
            }).encode("utf-8")

        document = make_document(
            nibbler_binding(
                "nib1", "http://127.0.0.1:8085/v1", timeout_s="soon"))

        metadata = NibblerInferenceProcessor(invoker).process(document, {})

        assert_valid_result(metadata[METADATA_SECTION]["nib1"])
        assert calls == [{"api_key": None, "timeout_s": 60}]
        warnings = node_log(caplog, logging.WARNING)
        assert len(warnings) == 1
        assert warnings[0].startswith(
            "Nibbler inference node nib1: invalid timeout_s value 'soon' ")

    def test_a_setting_the_portal_would_refuse_falls_back_with_a_warning(
        self, qwen, caplog
    ):
        binding = nibbler_binding(
            "nib1", qwen.base_url, max_image_dimension=0, max_tokens="many",
            reasoning_effort="maximum")

        metadata = run(make_document(binding))

        assert_valid_result(metadata[METADATA_SECTION]["nib1"])
        body = qwen.requests[0].body
        assert body["max_tokens"] == 1024
        assert body["reasoning_effort"] == "high"
        warnings = node_log(caplog, logging.WARNING)
        assert len(warnings) == 3
        assert warnings[0].startswith(
            "Nibbler inference node nib1: invalid max_image_dimension "
            "value 0 ")
        assert warnings[1].startswith(
            "Nibbler inference node nib1: invalid max_tokens value 'many' ")
        assert warnings[2].startswith(
            "Nibbler inference node nib1: invalid reasoning_effort value "
            "'maximum' ")

    def test_the_default_transport_returns_status_and_body(self, qwen):
        invocation = NibblerInvocation(
            base_url=qwen.base_url, model=QWEN_MODEL, prompt=PROMPT)

        status, body = _default_nibbler_invoker(invocation)

        assert status == 200
        assert isinstance(body, bytes)
        assert json.loads(body)["choices"][0]["message"]["content"] == \
            DEFAULT_CONTENT

        # Any status is returned, not raised.
        qwen.script_status(503, "busy")
        assert _default_nibbler_invoker(invocation) == (503, b"busy")


class TestDurationAndMetrics:
    def test_duration_sink_is_called_once_per_binding(
        self, qwen, closed_base_url
    ):
        reported = []
        document = make_document(
            nibbler_binding("first", qwen.base_url),
            nibbler_binding("failing", closed_base_url),
            nibbler_binding("last", qwen.base_url),
        )

        run(document,
            duration_sink=lambda node_id, elapsed_ms: reported.append(
                (node_id, elapsed_ms)))

        assert [node_id for node_id, _ in reported] == [
            "first", "failing", "last"]
        assert all(isinstance(elapsed_ms, float) and elapsed_ms >= 0
                   for _, elapsed_ms in reported)

    def test_a_duration_sink_that_raises_changes_nothing(self, qwen):
        def sink(node_id, elapsed_ms):
            raise RuntimeError("the sink broke")

        metadata = run(
            make_document(nibbler_binding("nib1", qwen.base_url)),
            duration_sink=sink)

        assert_valid_result(metadata[METADATA_SECTION]["nib1"])

    def test_generation_metrics_are_recorded(self, qwen, caplog):
        caplog.set_level(logging.INFO, logger=LOGGER_NAME)

        metadata = run(make_document(nibbler_binding("nib1", qwen.base_url)))

        # From usage.prompt_tokens, usage.completion_tokens,
        # timings.prompt_ms, timings.predicted_ms and finish_reason.
        assert metadata[METADATA_SECTION]["nib1"] == {
            "generated_text": DEFAULT_CONTENT,
            "model": QWEN_MODEL,
            "generation_metrics": {
                "prompt_tokens": 30,
                "output_tokens": 2,
                "prefill_ms": 47.0,
                "decode_ms": 28.2,
                "truncated": False,
            },
        }
        # One INFO line per answered request, with the metrics.
        assert node_log(caplog, logging.INFO) == [
            "Nibbler inference node nib1 answered (model "
            "qwen4-35b-a3b-nibbler): prompt tokens 30, output tokens 2, "
            "prefill 47.0 ms, decode 28.2 ms, output not truncated"]

    def test_a_text_cut_at_max_tokens_is_reported_as_truncated(
        self, qwen, caplog
    ):
        caplog.set_level(logging.INFO, logger=LOGGER_NAME)
        qwen.script_completion("The part has", finish_reason="length")

        metadata = run(make_document(nibbler_binding("nib1", qwen.base_url)))

        result = metadata[METADATA_SECTION]["nib1"]
        assert result["generated_text"] == "The part has"
        assert result["generation_metrics"]["truncated"] is True
        assert node_log(caplog, logging.INFO)[0].endswith(
            "output truncated at max_tokens")

    def test_an_answer_without_metrics_or_model_records_neither(
        self, qwen, caplog
    ):
        caplog.set_level(logging.INFO, logger=LOGGER_NAME)
        qwen.script_status(200, {"choices": [{"message": {
            "role": "assistant", "content": "a bare answer"}}]})

        metadata = run(make_document(nibbler_binding("nib1", qwen.base_url)))

        assert metadata[METADATA_SECTION]["nib1"] == {
            "generated_text": "a bare answer"}
        assert node_log(caplog, logging.INFO) == [
            "Nibbler inference node nib1 answered (model "
            "qwen4-35b-a3b-nibbler): the server reported no generation "
            "metrics"]


# ---------------------------------------------------------------------------
# The import surface
# ---------------------------------------------------------------------------

#: The files the node needs, relative to ``src/backend``. The live
#: validation ships exactly these to a machine without DDA.
NODE_FILES = (
    "workflow_engine/__init__.py",
    "workflow_engine/nibbler_inference.py",
    "workflow_engine/vendor/__init__.py",
    "workflow_engine/vendor/workflow_core/__init__.py",
    "workflow_engine/vendor/workflow_core/anomaly_invocation.py",
    "workflow_engine/vendor/workflow_core/nibbler_invocation.py",
)

_BUNDLE_DRIVER = """
import json
import sys

import workflow_engine.nibbler_inference as module


def loaded():
    return sorted(name for name in sys.modules
                  if name.split(".")[0] == "workflow_engine")


at_import = loaded()
document = json.loads(sys.argv[1])
metadata = module.NibblerInferenceProcessor().process(
    document, {}, sys.argv[2])
print(json.dumps({
    "at_import": at_import,
    "after_the_run": loaded(),
    "metadata": metadata,
}))
"""


class TestImportSurface:
    def test_the_module_imports_and_runs_with_six_files(
        self, qwen, tmp_path, work_dir
    ):
        """A Python started without site-packages, with copies of exactly
        the six files on its path, imports the module and runs bindings
        with it. ``workflow_engine.output_bindings`` is never loaded."""
        backend = os.path.dirname(
            os.path.dirname(os.path.abspath(nibbler_inference.__file__)))
        bundle = tmp_path / "bundle"
        for relative in NODE_FILES:
            target = bundle / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(os.path.join(backend, relative), str(target))
        copied = sorted(
            os.path.relpath(os.path.join(folder, name), str(bundle))
            for folder, _, names in os.walk(str(bundle)) for name in names)
        assert copied == sorted(NODE_FILES)

        picture = jpeg_bytes(640, 480)
        capture_paths = {
            "in": write_frame(work_dir, "bedrock_frame_cam.jpg", picture),
            "reference": None,
        }
        document = make_document(
            nibbler_binding("text", qwen.base_url),
            nibbler_binding(
                "picture", qwen.base_url, capture_paths=capture_paths),
            # Downscaling needs output_bindings and Pillow, which the six
            # files do not bring: the picture goes out as captured.
            nibbler_binding(
                "downscaled", qwen.base_url, max_image_dimension=64,
                capture_paths=capture_paths),
        )

        completed = subprocess.run(
            [sys.executable, "-S", "-c", _BUNDLE_DRIVER,
             json.dumps(document), work_dir],
            env={"PYTHONPATH": str(bundle), "PYTHONDONTWRITEBYTECODE": "1"},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True, timeout=120,
        )

        assert completed.returncode == 0, completed.stderr
        report = json.loads(completed.stdout)
        assert report["at_import"] == [
            "workflow_engine",
            "workflow_engine.nibbler_inference",
            "workflow_engine.vendor",
            "workflow_engine.vendor.workflow_core",
            "workflow_engine.vendor.workflow_core.anomaly_invocation",
            "workflow_engine.vendor.workflow_core.nibbler_invocation",
        ]
        assert "workflow_engine.output_bindings" not in report["after_the_run"]
        results = report["metadata"][METADATA_SECTION]
        for node_id in ("text", "picture", "downscaled"):
            assert_valid_result(results[node_id])
        assert [sent_pictures(request) for request in qwen.requests] == [
            [], [picture], [picture]]
        assert "downscaling the captured 'in' frame" in completed.stderr
