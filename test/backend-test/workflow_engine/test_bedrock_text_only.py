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

"""bedrock-text-only-requests: the device half.

A ``bedrock_inference`` node with ``send_images`` unchecked sends the
prompt alone, for a model that accepts no image (Amazon Ergo-1.0), and
nothing changes for a node that leaves it checked:

- ``_default_bedrock_invoker`` given no image sends one text block, the
  request the shared Invocation_Builder builds, and returns only the
  answer's text blocks (a reasoning block is skipped);
- the legacy (``anomaly_mode`` / freeform) path reads no frame, hands
  the invoker an empty image list and parses the answer as before;
- an option that needs an image (inspection format, a detection crop, a
  fed reference port, reference files, ``annotate``) fails the node
  naming it, before any Bedrock call;
- a text-only invocation exports no tuning sample (there is no image to
  replay).
"""

import pytest

import workflow_engine_test_utils  # noqa: F401 - sets COMPONENT_WORK_PATH
from test_bedrock_attempt_policy import (  # noqa: F401 - stub_boto3 is a fixture
    stub_boto3,
    write_frame,
)

from workflow_engine.output_bindings import (
    BedrockInferenceError,
    BedrockInferenceProcessor,
    _default_bedrock_invoker,
)
from workflow_engine.tuning.sample_export import (
    ExportContext,
    export_bedrock_sample,
)
from workflow_engine.vendor.workflow_core.anomaly_invocation import (
    BEDROCK_JSON_INSTRUCTION,
    build_bedrock_invocation,
)

ERGO = "us.amazon.ergo-1.0"
VERDICT = '{"is_anomalous": true, "confidence": 0.99}'
PROMPT = "Three bolts were detected; the spec requires four."


class RecordingInvoker:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.answer


def run_node(tmp_path, invoker, frame=False, reference=None, **parameters):
    """One legacy-path run of node ``check``. Without ``frame`` no frame
    file exists at the capture path, so a run that reads it fails."""
    if frame:
        write_frame(tmp_path)
    params = {"prompt": PROMPT, "model": ERGO, "send_images": False}
    params.update(parameters)
    binding = {
        "nodeId": "check", "binding": "bedrock_inference", "parameters": params,
        "upstreamNodeIds": ["cam"], "downstreamNodeIds": [],
        "capturePaths": {"in": "{work_dir}/bedrock_frame_camera.jpg",
                         "reference": reference},
    }
    processor = BedrockInferenceProcessor(invoker=invoker)
    return processor.process({"schemaVersion": 1, "executorBindings": [binding]},
                             {}, str(tmp_path))


class TestDefaultInvoker:
    def test_no_image_sends_the_builders_text_only_request(self, stub_boto3):
        invocation = build_bedrock_invocation(
            {"model": ERGO, "prompt": PROMPT, "send_images": False,
             "system_prompt": "Be terse.", "max_tokens": 1024}, None)
        _default_bedrock_invoker(
            invocation.model, invocation.prompt, list(invocation.images),
            invocation.region, invocation.max_tokens, invocation.system_prompt)
        sent = stub_boto3["client"].kwargs[0]
        assert sent == invocation.converse_kwargs()
        assert sent["messages"] == [{"role": "user", "content": [
            {"text": PROMPT + "\n\n" + BEDROCK_JSON_INSTRUCTION}]}]
        assert sent["system"] == [{"text": "Be terse."}]

    def test_a_reasoning_block_is_not_part_of_the_answer(self, stub_boto3):
        def converse(**kwargs):
            return {"output": {"message": {"content": [
                {"reasoningContent": {"reasoningText": {"text": "Four needed."}}},
                {"text": VERDICT}]}}}
        stub_boto3["client"].converse = converse
        assert _default_bedrock_invoker(
            ERGO, PROMPT, [], "us-east-1", 256) == VERDICT


class TestLegacyPath:
    def test_anomaly_mode_sends_no_image_and_parses_the_verdict(self, tmp_path):
        invoker = RecordingInvoker(VERDICT)
        metadata = run_node(tmp_path, invoker)
        (args, kwargs), = invoker.calls
        assert args == (ERGO, PROMPT + "\n\n" + BEDROCK_JSON_INSTRUCTION, [],
                        "us-east-1", 256)
        assert kwargs == {}
        assert metadata["is_anomalous"] is True
        assert metadata["confidence"] == 0.99
        assert metadata["bedrock"]["check"]["text"] == VERDICT

    def test_freeform_records_the_text(self, tmp_path):
        invoker = RecordingInvoker("Line 2 ran 412 parts.")
        metadata = run_node(tmp_path, invoker, anomaly_mode=False,
                            prompt="Summarize the shift.")
        (args, _), = invoker.calls
        assert args[1] == "Summarize the shift."
        assert args[2] == []
        assert metadata["bedrock_text"] == "Line 2 ran 412 parts."

    def test_system_prompt_and_string_false_are_honoured(self, tmp_path):
        invoker = RecordingInvoker(VERDICT)
        run_node(tmp_path, invoker, send_images="false",
                 system_prompt="Answer as a QA engineer.")
        (args, _), = invoker.calls
        assert args[2] == []
        assert args[5] == "Answer as a QA engineer."

    def test_an_existing_frame_is_not_sent(self, tmp_path):
        invoker = RecordingInvoker(VERDICT)
        run_node(tmp_path, invoker, frame=True)
        (args, _), = invoker.calls
        assert args[2] == []

    def test_checked_still_reads_and_sends_the_frame(self, tmp_path):
        invoker = RecordingInvoker(VERDICT)
        run_node(tmp_path, invoker, frame=True, send_images=True)
        (args, _), = invoker.calls
        assert [label for label, _ in args[2]] == ["Input image"]

    def test_checked_without_a_frame_still_fails_as_before(self, tmp_path):
        invoker = RecordingInvoker(VERDICT)
        with pytest.raises(BedrockInferenceError) as caught:
            run_node(tmp_path, invoker, send_images=True)
        assert "could not read the captured 'in' frame" in str(caught.value)
        assert invoker.calls == []

    @pytest.mark.parametrize("parameters, reference, phrase", [
        ({"answer_format": "inspection"}, None,
         "'answer_format' is inspection"),
        ({"crop_detection_index": 0}, None, "'crop_detection_index' is set"),
        ({}, "{work_dir}/bedrock_frame_reference.jpg",
         "the 'reference' input port is connected"),
        ({"reference_payload_path": "refs.0.image"}, None,
         "'reference_payload_path' is set"),
        ({"annotate": True}, None, "'annotate' is checked"),
    ])
    def test_an_image_option_fails_the_node_without_a_call(
            self, tmp_path, parameters, reference, phrase):
        invoker = RecordingInvoker(VERDICT)
        with pytest.raises(BedrockInferenceError) as caught:
            run_node(tmp_path, invoker, frame=True, reference=reference,
                     **parameters)
        assert caught.value.node_id == "check"
        assert phrase in str(caught.value)
        assert "'send_images' is unchecked" in str(caught.value)
        assert invoker.calls == []

    def test_disabled_still_wins(self, tmp_path):
        invoker = RecordingInvoker(VERDICT)
        metadata = run_node(tmp_path, invoker, enabled=False,
                            answer_format="inspection")
        assert invoker.calls == []
        assert metadata["bedrock"]["check"]["error"]


class _RecordingExporter:
    def __init__(self):
        self.samples = []

    def enqueue(self, sample):
        self.samples.append(sample)


def test_a_text_only_invocation_exports_no_tuning_sample():
    exporter = _RecordingExporter()
    parameters = {"prompt": PROMPT, "model": ERGO, "send_images": False}
    invocation = build_bedrock_invocation(parameters, None)
    export_bedrock_sample(
        ExportContext(workflow_id="wf", version=1, execution_id="run"),
        "check", invocation, parameters, VERDICT,
        verdict={"is_anomalous": True, "confidence": 0.99}, exporter=exporter)
    assert exporter.samples == []
    # The same call with an image does export: the exporter is live.
    with_image = build_bedrock_invocation(
        dict(parameters, send_images=True), b"\xff\xd8\xff")
    export_bedrock_sample(
        ExportContext(workflow_id="wf", version=1, execution_id="run"),
        "check", with_image, parameters, VERDICT,
        verdict={"is_anomalous": True, "confidence": 0.99}, exporter=exporter)
    assert len(exporter.samples) == 1
