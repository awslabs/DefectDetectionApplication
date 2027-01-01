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
"""Device tests of the tuning backfill for the ``nibbler_inference`` node
(spec nibbler-workflow-tuning, task 5.2).

``backfill.build_sample`` and ``tunable_nodes`` run on temporary
run-artifact trees: node frames and the run metadata a run persisted.
``run_backfill`` walks a device database, with an exporter that keeps
what the walk offers, or the real ``SampleExporter`` over a dict-backed
S3 client where the uploaded objects matter. No Nibbler server, no AWS
call and no network are involved, and every key is an obvious dummy
value.

- **Property 9: Backfill pairs a Nibbler run by the local node's
  rules.** One sample for an execution whose ``nibbler.{nodeId}``
  outcome has no error, whose ``in`` frame is readable and whose
  recorded answer and metadata do not hold the key of a readable key
  file; with the frame bytes, the reference frame when one was
  persisted, the recorded answer and verdict and source ``backfill``.
  None for a freeform node and for a node with ``send_images`` off, and
  none at a second start.
- **Property 13: One fingerprint for one request** (the backfilled
  sample). The sample carries ``nibbler_prompt_fingerprint`` of the
  registered settings, which is the fingerprint of a live sample of the
  same node.
- **Property 11: Nothing changes for the other node types** (the
  backfill). A Bedrock node and a local node of the same registration
  are backfilled as before.
"""
import json
import logging
import os
import pathlib
import tempfile

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import workflow_engine_test_utils  # noqa: F401 - sets COMPONENT_WORK_PATH

from dao.sqlite_db.sqlite_db_operations import Base
from test_nibbler_inference_processor import DUMMY_KEY, write_key_file
from test_nibbler_tuning_sample_export import (
    PICTURE,
    REFERENCE,
    SIDECAR_KEYS,
    FakeS3,
    compiled_document,
    key_shape,
    log_text,
    recorded_logs,
)

from workflow_engine import run_artifacts
from workflow_engine.models import WorkflowExecution, WorkflowRegistration
from workflow_engine.tuning import backfill as backfill_module
from workflow_engine.tuning.backfill import (
    SKIP_ANSWER_HOLDS_API_KEY,
    SKIP_ERROR_OUTCOME,
    SKIP_MISSING_INPUT,
    SKIP_NO_OUTCOME,
    SKIP_REASONS,
    TunableNode,
    build_sample,
    run_backfill,
    tunable_nodes,
)
from workflow_engine.tuning.sample_export import (
    SOURCE_BACKFILL,
    ExportConfig,
    SampleExporter,
    build_sidecar,
)
from workflow_engine.vendor.workflow_core.anomaly_invocation import (
    prompt_fingerprint,
)
from workflow_engine.vendor.workflow_core.nibbler_invocation import (
    NIBBLER_DEFAULT_BASE_URL,
    NIBBLER_REASONING_EFFORTS,
    nibbler_prompt_fingerprint,
)

BUCKET = "dda-inference-results-000000000000"
PREFIX = "workflow-tuning/samples/"
THING_NAME = "device-under-test"
CONFIG = ExportConfig(bucket=BUCKET, prefix=PREFIX)

WORKFLOW_ID = "wf-nibbler"
VERSION = "3"
NODE_ID = "nibbler_1"
NODE_TYPE = "nibbler_inference"
CAPTURE_ID = "cap-1"

FRAME_TEMPLATE = "{capture_id}.node.{node_id}.{port}.jpg"

PROMPT = "Is part {part_id} whole?"
VERDICT_ANSWER = '{"is_anomalous": true, "confidence": 0.98}'
NO_VERDICT_ANSWER = "The part looks fine to me."

#: The reason the node records when its server is stopped. The address
#: in it is the node's default.
NOT_REACHABLE = (
    "could not connect to the Nibbler server at {0}: Connection refused. "
    "Check that the server is running and that this model is the one "
    "loaded in Nibbler.".format(NIBBLER_DEFAULT_BASE_URL))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def node_settings(**settings_of_the_node):
    """The settings of a Nibbler node in anomaly mode, as a registration's
    ``workflow.json`` holds them: raw, without the catalog defaults."""
    parameters = {
        "base_url": NIBBLER_DEFAULT_BASE_URL,
        "prompt_template": PROMPT,
        "anomaly_mode": True,
    }
    parameters.update(settings_of_the_node)
    return parameters


def nibbler_node(node_id=NODE_ID, **settings_of_the_node):
    return TunableNode(
        node_id=node_id, node_type=NODE_TYPE,
        parameters=node_settings(**settings_of_the_node))


def answered(answer=VERDICT_ANSWER, **members):
    """The outcome a run of the node records for an answer with a
    verdict."""
    outcome = {
        "generated_text": answer,
        "is_anomalous": True,
        "confidence": 0.98,
        "model": "qwen4-35b-a3b-nibbler",
        "generation_metrics": {
            "prompt_tokens": 30, "output_tokens": 2, "truncated": False},
    }
    outcome.update(members)
    return outcome


def without_a_verdict(answer=NO_VERDICT_ANSWER):
    """The outcome a run records for an answer without a verdict: the
    node's reason, and the answer."""
    return {
        "error": (
            "the model's answer did not contain the expected JSON object "
            '{"is_anomalous": ..., "confidence": ...}: ' + repr(answer)),
        "generated_text": answer,
    }


def write_run(folder, frames, outcomes, capture_id=CAPTURE_ID, **metadata):
    """Persist what a run leaves: each node's frames (``{node id: {port:
    bytes}}``) and the run metadata with each node's outcome under
    ``nibbler``. Returns the output directory and the metadata as the
    backfill reads it back."""
    output_dir = os.path.join(str(folder), "run-" + capture_id)
    os.makedirs(output_dir, exist_ok=True)
    for node_id, ports in frames.items():
        for port, data in ports.items():
            name = FRAME_TEMPLATE.format(
                capture_id=capture_id, node_id=node_id, port=port)
            with open(os.path.join(output_dir, name), "wb") as handle:
                handle.write(data)
    document = {"part_id": "A-17"}
    document.update(metadata)
    for section, entries in outcomes.items():
        document[section] = entries
    with open(os.path.join(output_dir, capture_id + ".json"), "w") as handle:
        json.dump(document, handle)
    return output_dir, run_artifacts.read_run_metadata(output_dir, capture_id)


def build(node, output_dir, metadata, section="nibbler",
          capture_id=CAPTURE_ID):
    """``build_sample`` for ``node`` in the one run of ``output_dir``."""
    return build_sample(
        node, WORKFLOW_ID, VERSION, "exec-1", output_dir, capture_id,
        metadata, metadata[section][node.node_id], started_at=1794510000)


def one_run(folder, outcome, frames=None, node=None, **metadata):
    """Persist one run of ``node`` with ``outcome`` and build its sample:
    ``(sample, skip_reason)``."""
    node = node or nibbler_node()
    frames = {"in": PICTURE} if frames is None else frames
    output_dir, read_back = write_run(
        folder, {node.node_id: frames}, {"nibbler": {node.node_id: outcome}},
        **metadata)
    return build(node, output_dir, read_back)


def sidecar_of(sample):
    return build_sidecar(sample, THING_NAME, PREFIX)


class RecordingExporter:
    """An exporter double that keeps what the walk offers."""

    enabled = True
    config = CONFIG

    def __init__(self):
        self.samples = []

    def enqueue(self, sample):
        self.samples.append(sample)


def device(folder, nodes, executions):
    """A device database with one registration, whose ``workflow.json``
    declares ``nodes``, and its ``executions`` (``(id, output_dir)``),
    the first being the newest."""
    artifact_path = os.path.join(str(folder), "registration")
    os.makedirs(artifact_path, exist_ok=True)
    with open(os.path.join(artifact_path, "workflow.json"), "w") as handle:
        json.dump({"nodes": nodes, "connections": []}, handle)
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False},
        poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as session:
        session.add(WorkflowRegistration(
            id="reg-1", workflow_id=WORKFLOW_ID, version=VERSION,
            arch="aarch64", artifact_path=artifact_path,
            status="registered", registered_at=1000000))
        for index, (execution_id, output_dir) in enumerate(executions):
            session.add(WorkflowExecution(
                id=execution_id, registration_id="reg-1",
                started_at=2000000 - index, finished_at=None,
                status="success", capture_id=execution_id,
                output_dir=output_dir))
        session.commit()
    return factory


def definition_node(node_id, node_type, parameters):
    return {"id": node_id, "type": node_type, "parameters": parameters}


# ---------------------------------------------------------------------------
# Property 9: backfill pairs a Nibbler run by the local node's rules
# ---------------------------------------------------------------------------

def test_property_9_an_execution_with_a_verdict_is_one_sample(tmp_path):
    """Feature: nibbler-workflow-tuning, Property 9: Backfill pairs a
    Nibbler run by the local node's rules.

    The node's outcome is read from ``nibbler.{nodeId}`` of the run
    metadata, the answer from its ``generated_text``, the verdict from
    its ``is_anomalous`` and ``confidence``, and the picture from the
    persisted ``in`` frame.

    Validates: Requirements 6.1, 6.2, 6.3."""
    sample, reason = one_run(
        tmp_path, answered(), is_anomalous=True, confidence=0.98,
        operator="not named by the template")

    assert reason is None
    assert sample.node_type == "nibbler_inference"
    assert (sample.workflow_id, sample.version, sample.execution_id,
            sample.node_id) == (WORKFLOW_ID, VERSION, "exec-1", NODE_ID)
    assert sample.source == SOURCE_BACKFILL
    assert sample.input_bytes == PICTURE
    assert sample.reference_bytes is None
    assert sample.answer == VERDICT_ANSWER
    assert sample.verdict == {"is_anomalous": True, "confidence": 0.98}
    assert sample.parse_error is None
    # The run metadata that the registered template names.
    assert sample.metadata_snippet == {"part_id": "A-17"}
    # Dated by its run, as every backfilled sample is.
    assert sample.exported_at == 1794510000
    assert sample.detection_id is None
    assert sample.answer_format is None
    sidecar = sidecar_of(sample)
    assert set(sidecar) == SIDECAR_KEYS | {"metadataSnippet"}
    assert sidecar["nodeType"] == "nibbler_inference"
    assert sidecar["source"] == "backfill"
    assert sidecar["recorded"] == {
        "isAnomalous": True, "confidence": 0.98, "answer": VERDICT_ANSWER,
        "parseError": None}


def test_property_9_the_reference_frame_is_paired_when_one_was_persisted(
        tmp_path):
    """Feature: nibbler-workflow-tuning, Property 9: Backfill pairs a
    Nibbler run by the local node's rules.

    Validates: Requirements 6.2."""
    sample, reason = one_run(
        tmp_path, answered(), frames={"in": PICTURE, "reference": REFERENCE})

    assert reason is None
    assert sample.input_bytes == PICTURE
    assert sample.reference_bytes == REFERENCE
    assert set(sidecar_of(sample)) == SIDECAR_KEYS | {
        "reference", "metadataSnippet"}


def test_property_9_the_sample_is_paired_as_a_local_nodes_sample(tmp_path):
    """Feature: nibbler-workflow-tuning, Property 9: Backfill pairs a
    Nibbler run by the local node's rules.

    The same frames, answer and metadata under ``llm.{nodeId}`` for a
    local node and under ``nibbler.{nodeId}`` for a Nibbler node: the
    two samples have the same bytes, answer, verdict and snippet, and
    their sidecars the same keys. The node type and the fingerprint are
    each node's own.

    Validates: Requirements 6.2, 6.3."""
    outcome = answered()
    frames = {"in": PICTURE, "reference": REFERENCE}
    local = TunableNode(
        node_id="llm_1", node_type="llm_inference",
        parameters={"modelName": "a-local-model", "prompt_template": PROMPT,
                    "anomaly_mode": True})
    nibbler = nibbler_node()
    output_dir, metadata = write_run(
        tmp_path, {"llm_1": frames, NODE_ID: frames},
        {"llm": {"llm_1": outcome}, "nibbler": {NODE_ID: outcome}})

    local_sample, local_reason = build(local, output_dir, metadata, "llm")
    nibbler_sample, nibbler_reason = build(nibbler, output_dir, metadata)

    assert (local_reason, nibbler_reason) == (None, None)
    for name in ("input_bytes", "reference_bytes", "answer", "verdict",
                 "metadata_snippet", "source", "exported_at",
                 "detection_id", "detection_slot", "parse_error"):
        assert getattr(nibbler_sample, name) == getattr(local_sample, name)
    assert key_shape(sidecar_of(nibbler_sample)) == key_shape(
        sidecar_of(local_sample))
    assert (local_sample.node_type, nibbler_sample.node_type) == (
        "llm_inference", "nibbler_inference")


@pytest.mark.parametrize("outcome, frames, expected", [
    ({"error": NOT_REACHABLE}, {"in": PICTURE}, SKIP_ERROR_OUTCOME),
    (without_a_verdict(), {"in": PICTURE}, SKIP_ERROR_OUTCOME),
    (answered(), {}, SKIP_MISSING_INPUT),
    (answered(), {"reference": REFERENCE}, SKIP_MISSING_INPUT),
    (answered(), {"in": b""}, SKIP_MISSING_INPUT),
], ids=["a-failure-of-the-server", "an-answer-without-a-verdict",
        "no-frame", "only-a-reference-frame", "an-empty-frame"])
def test_property_9_an_execution_is_skipped_under_the_existing_reason(
        tmp_path, outcome, frames, expected):
    """Feature: nibbler-workflow-tuning, Property 9: Backfill pairs a
    Nibbler run by the local node's rules.

    An outcome that holds ``error`` and an ``in`` frame that is missing
    are skipped under the reasons the backfill already has.

    Validates: Requirements 6.4."""
    sample, reason = one_run(tmp_path, outcome, frames=frames)

    assert sample is None
    assert reason == expected
    assert reason in SKIP_REASONS


def test_property_9_only_a_nibbler_node_in_anomaly_mode_is_backfilled():
    """Feature: nibbler-workflow-tuning, Property 9: Backfill pairs a
    Nibbler run by the local node's rules.

    The backfill selects its nodes with the shared rule, so a freeform
    Nibbler node is not walked at all.

    Validates: Requirements 6.1."""
    graph = {"nodes": [
        definition_node("anomaly", NODE_TYPE, node_settings()),
        definition_node("anomaly_as_text", NODE_TYPE,
                        node_settings(anomaly_mode="true")),
        definition_node("freeform", NODE_TYPE,
                        node_settings(anomaly_mode=False)),
        definition_node("freeform_as_text", NODE_TYPE,
                        node_settings(anomaly_mode="false")),
        definition_node("mode_not_named", NODE_TYPE,
                        {"prompt_template": PROMPT}),
        # ``answer_format`` plays no part for the node.
        definition_node("inspection_format", NODE_TYPE, node_settings(
            anomaly_mode=False, answer_format="inspection")),
    ]}

    selected = tunable_nodes(graph)

    assert [(node.node_id, node.node_type) for node in selected] == [
        ("anomaly", NODE_TYPE), ("anomaly_as_text", NODE_TYPE)]


@pytest.mark.parametrize("send_images", [False, "false"])
def test_property_9_a_node_that_sends_no_pictures_exports_nothing(
        tmp_path, monkeypatch, send_images):
    """Feature: nibbler-workflow-tuning, Property 9: Backfill pairs a
    Nibbler run by the local node's rules.

    The node's frames are persisted whatever ``send_images`` says, but
    the model did not see them. The node gives no sample, under the
    reason ``missing_input``, and no frame is read for it.

    Validates: Requirements 6.5."""

    def no_frame_is_read(path):
        raise AssertionError("a frame was read: " + str(path))

    monkeypatch.setattr(backfill_module, "_read_frame", no_frame_is_read)

    sample, reason = one_run(
        tmp_path, answered(),
        frames={"in": PICTURE, "reference": REFERENCE},
        node=nibbler_node(send_images=send_images))

    assert (sample, reason) == (None, SKIP_MISSING_INPUT)


def test_property_9_a_node_that_sends_no_pictures_still_counts_its_error(
        tmp_path):
    """Feature: nibbler-workflow-tuning, Property 9: Backfill pairs a
    Nibbler run by the local node's rules.

    The check of the error outcome comes first, as for every node.

    Validates: Requirements 6.4, 6.5."""
    sample, reason = one_run(
        tmp_path, {"error": NOT_REACHABLE},
        node=nibbler_node(send_images=False))

    assert (sample, reason) == (None, SKIP_ERROR_OUTCOME)


KEY_CASES = {
    "the-answer": dict(
        outcome=answered(VERDICT_ANSWER + " My key is " + DUMMY_KEY)),
    "a-metadata-value": dict(
        outcome=answered(), metadata={"part_id": "part " + DUMMY_KEY}),
    "a-metadata-value-in-a-list": dict(
        outcome=answered(),
        metadata={"part_id": {"seen": ["a", {"by": DUMMY_KEY}]}}),
    "a-metadata-name": dict(
        outcome=answered(), metadata={"part_id": {DUMMY_KEY: 1}}),
    "the-text-of-another-node": dict(
        outcome=answered(),
        prompt="Judge: {nibbler.describe.generated_text}",
        others={"describe": {"generated_text": "My key is " + DUMMY_KEY}}),
}


def run_with_the_key(folder, case, key_file):
    """One run of a node whose settings name ``key_file``, with the key
    in the place ``case`` names."""
    node = nibbler_node(
        api_key_file=key_file,
        prompt_template=case.get("prompt", PROMPT))
    entries = dict(case.get("others", {}))
    entries[NODE_ID] = case["outcome"]
    output_dir, metadata = write_run(
        folder, {NODE_ID: {"in": PICTURE}}, {"nibbler": entries},
        **case.get("metadata", {}))
    return build(node, output_dir, metadata)


@pytest.mark.parametrize("case", list(KEY_CASES.values()),
                         ids=list(KEY_CASES))
def test_property_9_an_execution_that_holds_the_key_is_skipped(
        tmp_path, caplog, case):
    """Feature: nibbler-workflow-tuning, Property 9: Backfill pairs a
    Nibbler run by the local node's rules.

    The recorded answer, or a text of the recorded metadata that the
    sample would carry, holds the key that the node's key file holds
    when the backfill runs: the execution is skipped under the reason
    ``answer_holds_api_key``, which is not one of the older reasons, and
    the key is in no log line.

    Validates: Requirements 6.8, 11.1."""
    caplog.set_level(logging.DEBUG)

    sample, reason = run_with_the_key(
        tmp_path, case, write_key_file(tmp_path))

    assert sample is None
    assert reason == SKIP_ANSWER_HOLDS_API_KEY == "answer_holds_api_key"
    assert reason not in SKIP_REASONS
    assert "SKIP_ANSWER_HOLDS_API_KEY" in backfill_module.__all__
    assert DUMMY_KEY not in caplog.text


#: A dummy key made of digits, and what a run recorded with those
#: digits in a number.
DIGIT_KEY = "1234567890123456"

NUMBER_CASES = {
    "a-metadata-number": dict(
        outcome=answered(), metadata={"part_id": 1234567890123456}),
    "a-metadata-float": dict(
        outcome=answered(), metadata={"part_id": 0.1234567890123456}),
    "a-metadata-number-in-a-list": dict(
        outcome=answered(),
        metadata={"part_id": {"seen": [7, [1234567890123456]]}}),
    "an-answer-that-is-a-number": dict(
        outcome=answered(1234567890123456)),
    # The recorded confidence of the verdict, which the answer wrote in
    # another notation than the sidecar writes the number.
    "a-confidence": dict(
        outcome=answered(
            '{"is_anomalous": true, "confidence": 1.234567890123456e15}',
            confidence=1234567890123456.0)),
    "a-confidence-below-one": dict(
        outcome=answered(
            '{"is_anomalous": true, "confidence": 1.234567890123456e-1}',
            confidence=0.1234567890123456)),
}


@pytest.mark.parametrize("case", list(NUMBER_CASES.values()),
                         ids=list(NUMBER_CASES))
def test_property_9_an_execution_with_the_key_in_a_number_is_skipped(
        tmp_path, caplog, case):
    """Feature: nibbler-workflow-tuning, Property 9: Backfill pairs a
    Nibbler run by the local node's rules.

    The node's key file holds a key made of digits. A number of the
    recorded metadata that the sample would carry, an answer that was
    recorded as a number, or the recorded confidence of the verdict
    holds those digits. The sidecar would write the number with the
    key's characters in it, so the execution is skipped under the reason
    ``answer_holds_api_key``, as it is for a text.

    Validates: Requirements 6.8, 11.1."""
    caplog.set_level(logging.DEBUG)

    sample, reason = run_with_the_key(
        tmp_path, case, write_key_file(tmp_path, DIGIT_KEY + "\n"))

    assert sample is None
    assert reason == SKIP_ANSWER_HOLDS_API_KEY == "answer_holds_api_key"
    assert DIGIT_KEY not in caplog.text


def test_property_9_an_execution_with_another_number_is_exported(tmp_path):
    """Feature: nibbler-workflow-tuning, Property 9: Backfill pairs a
    Nibbler run by the local node's rules.

    With a key made of digits too, a number that does not hold the
    key's digits is exported as the number it is.

    Validates: Requirements 6.8."""
    sample, reason = run_with_the_key(
        tmp_path,
        dict(outcome=answered(), metadata={"part_id": 1234567890123455}),
        write_key_file(tmp_path, DIGIT_KEY + "\n"))

    assert reason is None
    assert sample.answer == VERDICT_ANSWER
    assert sample.metadata_snippet == {"part_id": 1234567890123455}


@pytest.mark.parametrize("key_file", [
    "none", "blank", "missing", "empty", "not-a-key", "another-key"])
@pytest.mark.parametrize("case", list(KEY_CASES.values()),
                         ids=list(KEY_CASES))
def test_property_9_without_the_key_to_compare_the_execution_is_exported(
        tmp_path, case, key_file):
    """Feature: nibbler-workflow-tuning, Property 9: Backfill pairs a
    Nibbler run by the local node's rules.

    A node without a key file has no key. A key file that cannot be
    read, or holds no key, gives nothing to compare with, and the
    backfill exports without the comparison. A key file with another
    key finds nothing.

    Validates: Requirements 6.8."""
    if key_file == "none":
        configured = None
    elif key_file == "blank":
        configured = "   "
    elif key_file == "missing":
        configured = str(tmp_path / "no_such_key")
    elif key_file == "empty":
        configured = write_key_file(tmp_path, "")
    elif key_file == "not-a-key":
        configured = write_key_file(tmp_path, "dummy\x07key")
    else:
        configured = write_key_file(tmp_path, "dummy-key-of-another-day\n")

    sample, reason = run_with_the_key(tmp_path, case, configured)

    assert reason is None
    assert sample.answer == case["outcome"]["generated_text"]
    assert sample.input_bytes == PICTURE


def test_property_9_an_execution_without_the_key_is_exported(tmp_path):
    """Feature: nibbler-workflow-tuning, Property 9: Backfill pairs a
    Nibbler run by the local node's rules.

    Validates: Requirements 6.8."""
    sample, reason = one_run(
        tmp_path, answered(),
        node=nibbler_node(api_key_file=write_key_file(tmp_path)))

    assert reason is None
    assert sample.answer == VERDICT_ANSWER


def test_property_9_the_walk_exports_each_usable_execution_once(
        tmp_path, caplog):
    """Feature: nibbler-workflow-tuning, Property 9: Backfill pairs a
    Nibbler run by the local node's rules.

    A registration with a Nibbler node in anomaly mode, a freeform one,
    one that sends no pictures and a local node; six executions. The
    walk uploads the samples of the two usable executions through the
    real exporter, counts every other one under its reason, writes the
    marker, and exports nothing at a second start.

    Validates: Requirements 6.1, 6.2, 6.3, 6.4, 6.5, 6.6, 6.7, 6.8."""
    caplog.set_level(logging.DEBUG)
    nibbler_parameters = node_settings(api_key_file=write_key_file(tmp_path))
    local_parameters = {
        "modelName": "a-local-model", "prompt_template": PROMPT,
        "anomaly_mode": True, "max_tokens": 128}
    nodes = [
        definition_node(NODE_ID, NODE_TYPE, nibbler_parameters),
        definition_node(
            "nibbler_free", NODE_TYPE, node_settings(anomaly_mode=False)),
        definition_node(
            "nibbler_text", NODE_TYPE, node_settings(send_images=False)),
        definition_node("llm_1", "llm_inference", local_parameters),
    ]
    both = {"in": PICTURE, "reference": REFERENCE}
    runs = [
        # The newest: every node ran.
        ("exec-0", {NODE_ID: {"in": PICTURE}, "nibbler_free": both,
                    "nibbler_text": both, "llm_1": {"in": PICTURE}},
         {"nibbler": {NODE_ID: answered(), "nibbler_free": answered(),
                      "nibbler_text": answered()},
          "llm": {"llm_1": answered()}}),
        ("exec-1", {NODE_ID: both}, {"nibbler": {NODE_ID: answered(
            '{"is_anomalous": false, "confidence": 0.7}',
            is_anomalous=False, confidence=0.7)}}),
        ("exec-2", {NODE_ID: {"in": PICTURE}},
         {"nibbler": {NODE_ID: {"error": NOT_REACHABLE}}}),
        ("exec-3", {}, {"nibbler": {NODE_ID: answered()}}),
        ("exec-4", {NODE_ID: {"in": PICTURE}}, {"nibbler": {NODE_ID: answered(
            VERDICT_ANSWER + " My key is " + DUMMY_KEY)}}),
        ("exec-5", {NODE_ID: {"in": PICTURE}}, {"nibbler": {}}),
    ]
    executions = []
    for execution_id, frames, outcomes in runs:
        output_dir, _metadata = write_run(
            tmp_path, frames, outcomes, capture_id=execution_id)
        executions.append((execution_id, output_dir))
    factory = device(tmp_path, nodes, executions)
    marker_path = str(tmp_path / "state" / "backfilled.json")
    s3 = FakeS3()
    exporter = SampleExporter(
        CONFIG, s3_factory=lambda: s3, thing_name=THING_NAME)
    try:
        summary = run_backfill(
            exporter, session_factory=factory, marker_path=marker_path,
            sleep=lambda _seconds: None)
        assert exporter.wait_idle(15.0)
    finally:
        exporter.stop(2.0)

    assert summary.ran is True
    assert (summary.registrations, summary.nodes,
            summary.executions_scanned, summary.exported) == (1, 3, 6, 3)
    assert summary.skipped == {
        SKIP_ERROR_OUTCOME: 1,
        # exec-3 of the node, and exec-0 of the node that sends no
        # pictures.
        SKIP_MISSING_INPUT: 2,
        SKIP_ANSWER_HOLDS_API_KEY: 1,
        # exec-5 of the node, and the five runs in which the other two
        # tunable nodes did not run.
        SKIP_NO_OUTCOME: 11,
    }
    base = PREFIX + WORKFLOW_ID + "/{0}/" + THING_NAME + "/{1}"
    first = base.format(NODE_ID, "exec-0")
    second = base.format(NODE_ID, "exec-1")
    local = base.format("llm_1", "exec-0")
    assert sorted(s3.objects) == sorted([
        first + ".json", first + ".input.jpg",
        second + ".json", second + ".input.jpg", second + ".reference.jpg",
        local + ".json", local + ".input.jpg"])
    assert s3.objects[first + ".input.jpg"] == PICTURE
    assert s3.objects[second + ".reference.jpg"] == REFERENCE
    sidecars = {
        stem: json.loads(s3.objects[stem + ".json"].decode("utf-8"))
        for stem in (first, second, local)}
    for stem in (first, second):
        sidecar = sidecars[stem]
        assert sidecar["nodeType"] == "nibbler_inference"
        assert sidecar["source"] == "backfill"
        assert sidecar["promptFingerprint"] == nibbler_prompt_fingerprint(
            nibbler_parameters)
        assert sidecar["metadataSnippet"] == {"part_id": "A-17"}
    assert sidecars[first]["recorded"]["isAnomalous"] is True
    assert sidecars[second]["recorded"] == {
        "isAnomalous": False, "confidence": 0.7,
        "answer": '{"is_anomalous": false, "confidence": 0.7}',
        "parseError": None}
    # Dated by their runs: the first is the newer one.
    assert (sidecars[first]["exportedAt"],
            sidecars[second]["exportedAt"]) == (2000000, 1999999)
    # The local node's sample is what it was before this feature.
    assert sidecars[local]["nodeType"] == "llm_inference"
    assert sidecars[local]["promptFingerprint"] == prompt_fingerprint(
        local_parameters)
    # The key is in no object and no log line.
    for name, body in s3.objects.items():
        assert DUMMY_KEY not in name
        assert DUMMY_KEY.encode("utf-8") not in body
    assert DUMMY_KEY not in caplog.text
    # The marker records the walk, with the new reason among the others.
    with open(marker_path) as handle:
        marker = json.load(handle)
    assert marker["exported"] == 3
    assert marker["skipped"] == summary.skipped
    assert DUMMY_KEY not in json.dumps(marker)

    # A second start exports nothing: the marker is the one-shot guard.
    again_s3 = FakeS3()
    again_exporter = SampleExporter(
        CONFIG, s3_factory=lambda: again_s3, thing_name=THING_NAME)
    try:
        again = run_backfill(
            again_exporter, session_factory=factory,
            marker_path=marker_path, sleep=lambda _seconds: None)
    finally:
        again_exporter.stop(2.0)
    assert again.already_done is True
    assert again.exported == 0
    assert again_s3.objects == {}


#: What one execution of the drawn walks left behind.
EXECUTION_KINDS = (
    "verdict", "verdict_and_reference", "failure", "no_verdict", "no_frame",
    "empty_frame", "no_outcome", "key_in_the_answer", "key_in_the_metadata",
)

#: The kinds that are a usable execution of a node that sends pictures.
USABLE = ("verdict", "verdict_and_reference")
HOLDS_THE_KEY = ("key_in_the_answer", "key_in_the_metadata")


def persist(folder, execution_id, kind, index):
    """Persist one execution of the kind ``kind``. Returns its output
    directory, and the picture, the reference, the answer and the
    snippet a sample of it has."""
    picture = PICTURE + bytes([index])
    part = "A-{0}".format(index)
    answer = '{{"is_anomalous": {0}, "confidence": 0.{1}}}'.format(
        "true" if index % 2 else "false", 10 + index)
    outcome = answered(
        answer, is_anomalous=bool(index % 2),
        confidence=float("0.{0}".format(10 + index)))
    frames = {"in": picture}
    reference = None
    if kind == "verdict_and_reference":
        reference = REFERENCE + bytes([index])
        frames["reference"] = reference
    elif kind == "failure":
        outcome = {"error": NOT_REACHABLE}
    elif kind == "no_verdict":
        outcome = without_a_verdict()
    elif kind == "no_frame":
        frames = {}
    elif kind == "empty_frame":
        frames = {"in": b""}
    elif kind == "key_in_the_answer":
        answer = answer + " My key is " + DUMMY_KEY
        outcome["generated_text"] = answer
    elif kind == "key_in_the_metadata":
        part = "part " + DUMMY_KEY
    entries = {} if kind == "no_outcome" else {NODE_ID: outcome}
    output_dir, _metadata = write_run(
        folder, {NODE_ID: frames}, {"nibbler": entries},
        capture_id=execution_id, part_id=part)
    return output_dir, {
        "execution_id": execution_id, "input_bytes": picture,
        "reference_bytes": reference, "answer": answer,
        "verdict": {"is_anomalous": outcome.get("is_anomalous"),
                    "confidence": outcome.get("confidence")},
        "metadata_snippet": {"part_id": part},
    }


@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    kinds=st.lists(st.sampled_from(EXECUTION_KINDS), max_size=8),
    send_images=st.sampled_from([True, True, "true", False, "false"]),
    key_file=st.sampled_from(["none", "valid", "valid", "missing"]),
)
@example(kinds=list(EXECUTION_KINDS), send_images=True, key_file="valid")
@example(kinds=list(EXECUTION_KINDS), send_images=True, key_file="missing")
@example(kinds=list(EXECUTION_KINDS), send_images=True, key_file="none")
@example(kinds=list(EXECUTION_KINDS), send_images=False, key_file="valid")
def test_property_9_any_set_of_executions_is_backfilled_once(
        kinds, send_images, key_file):
    """**Feature: nibbler-workflow-tuning, Property 9: Backfill pairs a
    Nibbler run by the local node's rules**

    For any registration with a Nibbler node in anomaly mode and any
    set of executions, the backfill produces one sample per execution
    whose ``nibbler.{nodeId}`` outcome has no ``error``, whose ``in``
    frame is readable, and whose recorded answer and metadata do not
    contain the key of a readable key file, with the frame bytes, the
    recorded answer and verdict, the fingerprint of the registered
    Prompt_Set and source ``backfill``. It produces none for a node
    with ``send_images`` off, and a second start produces none.

    **Validates: Requirements 6.1, 6.2, 6.3, 6.4, 6.5, 6.6, 6.8**
    """
    with tempfile.TemporaryDirectory() as folder:
        parameters = node_settings(send_images=send_images)
        if key_file == "valid":
            parameters["api_key_file"] = write_key_file(pathlib.Path(folder))
        elif key_file == "missing":
            parameters["api_key_file"] = os.path.join(folder, "no_such_key")
        executions = []
        expected = []
        for index, kind in enumerate(kinds):
            execution_id = "exec-{0}".format(index)
            output_dir, fields = persist(folder, execution_id, kind, index)
            executions.append((execution_id, output_dir))
            usable = kind in USABLE or (
                kind in HOLDS_THE_KEY and key_file != "valid")
            if usable and send_images in (True, "true"):
                expected.append(fields)
        factory = device(
            folder, [definition_node(NODE_ID, NODE_TYPE, parameters)],
            executions)
        marker_path = os.path.join(folder, "state", "backfilled.json")
        exporter = RecordingExporter()

        with recorded_logs() as records:
            summary = run_backfill(
                exporter, session_factory=factory, marker_path=marker_path,
                sleep=lambda _seconds: None)
            again_exporter = RecordingExporter()
            again = run_backfill(
                again_exporter, session_factory=factory,
                marker_path=marker_path, sleep=lambda _seconds: None)

    assert summary.exported == len(expected) == len(exporter.samples)
    assert summary.error is None
    assert [{name: getattr(sample, name) for name in fields}
            for sample, fields in zip(exporter.samples, expected)] == expected
    for sample in exporter.samples:
        assert sample.node_type == "nibbler_inference"
        assert sample.source == SOURCE_BACKFILL
        assert sample.prompt_fingerprint == nibbler_prompt_fingerprint(
            parameters)
    assert sum(summary.skipped.values()) == len(kinds) - len(expected)
    # A second start exports nothing.
    assert again.already_done is True
    assert again_exporter.samples == []
    assert DUMMY_KEY not in log_text(records)


# ---------------------------------------------------------------------------
# Property 13: one fingerprint for one request (the backfilled sample)
# ---------------------------------------------------------------------------

def test_property_13_a_backfilled_sample_carries_the_nibbler_fingerprint(
        tmp_path):
    """Feature: nibbler-workflow-tuning, Property 13: One fingerprint for
    one request.

    The fingerprint of the registered settings, by the node's own
    function, over the four settings of the Prompt_Set and nothing else
    of the node.

    Validates: Requirements 4.4, 6.3."""
    node = nibbler_node(
        system_prompt="You are an inspector.", max_tokens=512,
        reasoning_effort="low", model="mistral-5-nano", temperature=0.2)

    sample, reason = one_run(tmp_path, answered(), node=node)

    assert reason is None
    assert sample.prompt_fingerprint == nibbler_prompt_fingerprint(
        node.parameters)
    assert sample.prompt_fingerprint == nibbler_prompt_fingerprint({
        "prompt": PROMPT, "system_prompt": "You are an inspector.",
        "max_tokens": 512, "reasoning_effort": "low"})
    assert sidecar_of(sample)["promptFingerprint"] == (
        sample.prompt_fingerprint)
    # Not the fingerprint of the other node types, which has no
    # thinking level and no default.
    assert sample.prompt_fingerprint != prompt_fingerprint(node.parameters)


def test_property_13_a_backfilled_and_a_live_sample_have_one_fingerprint(
        tmp_path):
    """Feature: nibbler-workflow-tuning, Property 13: One fingerprint for
    one request.

    A definition that names only what it must. The backfill reads the
    registration's raw settings; a live sample is made from the binding
    the compiler emits, with the catalog defaults under the node's
    values; the Portal reads the raw definition. All three give one
    fingerprint.

    Validates: Requirements 4.4, 6.3."""
    raw = node_settings()
    _document, binding = compiled_document(raw)
    assert "max_tokens" not in raw and "reasoning_effort" not in raw
    assert (binding["parameters"]["max_tokens"],
            binding["parameters"]["reasoning_effort"],
            binding["parameters"]["system_prompt"]) == (1024, "high", "")

    sample, reason = one_run(
        tmp_path, answered(),
        node=TunableNode(node_id=NODE_ID, node_type=NODE_TYPE,
                         parameters=raw))

    assert reason is None
    assert sample.prompt_fingerprint == nibbler_prompt_fingerprint(raw)
    assert sample.prompt_fingerprint == nibbler_prompt_fingerprint(
        binding["parameters"])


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
def test_property_13_any_registration_and_its_binding_have_one_fingerprint(
        prompt, system_prompt, max_tokens, reasoning_effort):
    """**Feature: nibbler-workflow-tuning, Property 13: One fingerprint
    for one request**

    For any settings of a Nibbler node, named or left out, the
    fingerprint of a backfilled sample (the registration's settings)
    equals the fingerprint of a live sample (the compiled binding's
    parameters), which equals ``nibbler_prompt_fingerprint`` of the
    four fields as a request carries them.

    **Validates: Requirements 4.4, 6.3**
    """
    raw = {"prompt_template": prompt, "anomaly_mode": True,
           "base_url": NIBBLER_DEFAULT_BASE_URL}
    for name, value in (("system_prompt", system_prompt),
                        ("max_tokens", max_tokens),
                        ("reasoning_effort", reasoning_effort)):
        if value is not None:
            raw[name] = value
    _document, binding = compiled_document(raw)
    with tempfile.TemporaryDirectory() as folder:
        sample, reason = one_run(
            folder, answered(),
            node=TunableNode(node_id=NODE_ID, node_type=NODE_TYPE,
                             parameters=raw))

    assert reason is None
    assert sample.prompt_fingerprint == nibbler_prompt_fingerprint(
        binding["parameters"])
    assert sample.prompt_fingerprint == nibbler_prompt_fingerprint({
        "prompt": prompt,
        "system_prompt": system_prompt,
        "max_tokens": 1024 if max_tokens is None else max_tokens,
        "reasoning_effort": reasoning_effort or "high",
    })


# ---------------------------------------------------------------------------
# Property 11: nothing changes for the other node types (the backfill)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("node_type, section, answer_key", [
    ("bedrock_inference", "bedrock", "text"),
    ("llm_inference", "llm", "generated_text"),
])
def test_property_11_other_node_types_are_backfilled_as_before(
        tmp_path, node_type, section, answer_key):
    """Feature: nibbler-workflow-tuning, Property 11: Nothing changes for
    the other node types.

    A Bedrock node and a local node keep the fingerprint of their three
    fields, and what is the Nibbler node's own does not reach them:
    ``send_images`` off does not skip them, and no key file is read for
    them, whatever their settings and their answer hold.

    Validates: Requirements 6.7."""
    answer = VERDICT_ANSWER + " My key is " + DUMMY_KEY
    parameters = {
        "prompt": PROMPT, "prompt_template": PROMPT, "anomaly_mode": True,
        "max_tokens": 128, "modelName": "a-local-model",
        "send_images": False, "reasoning_effort": "xhigh",
        "api_key_file": write_key_file(tmp_path)}
    node = TunableNode(
        node_id="other_1", node_type=node_type, parameters=parameters)
    outcome = {answer_key: answer, "is_anomalous": True, "confidence": 0.9}
    output_dir, metadata = write_run(
        tmp_path, {"other_1": {"in": PICTURE}},
        {section: {"other_1": outcome}})

    sample, reason = build(node, output_dir, metadata, section)

    assert reason is None
    assert sample.node_type == node_type
    assert sample.input_bytes == PICTURE
    assert sample.answer == answer
    assert sample.prompt_fingerprint == prompt_fingerprint(parameters)
    assert sample.prompt_fingerprint != nibbler_prompt_fingerprint(parameters)
    # The snippet is the local node's, as before.
    assert sample.metadata_snippet == (
        {"part_id": "A-17"} if node_type == "llm_inference" else None)
