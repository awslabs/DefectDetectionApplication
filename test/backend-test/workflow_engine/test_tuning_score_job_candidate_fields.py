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

"""Device half of the score job manifest cases: a Device_Score_Job sends
the Candidate's system prompt and ``max_tokens``.

The Portal delivers a Candidate in the manifest's ``promptSet``. The job
runner lays the node's parameters as this device has them REGISTERED over
the manifest's ``nodeParameters`` and then applies the Candidate. The
runner read the Candidate's system prompt and token budget by the node's
parameter names only, and the Portal's Tuning_API wrote them as
``systemPrompt`` and ``maxTokens``. On a device whose registration names
the two parameters, which a node made in the Workflow Builder always
does, the registered values stood in for the Candidate's: the run scored
the Candidate's prompt with the deployed system prompt and token budget.
The runner's other tests did not show it, because they write
``promptSet`` by the node's names.

So no manifest is written in this file. The cases are the committed
``edge-cv-portal/backend/tests/fixtures/
tuning_score_job_manifest_cases.json``, which the Portal's lane
(``tests/test_tuning_score_runs.py``) compares with what the Tuning_API
delivers. Each case runs twice:

- as the file holds it: the manifest of a Portal that writes the two
  fields under both pairs of names;
- as an older Portal wrote it: the same manifest without
  ``system_prompt`` and ``max_tokens`` in ``promptSet``, which is what
  the Tuning_API delivered until it added the node's names.

Each job runs through the real ``JobRunner`` on a device that has the
workflow registered with OTHER values: a ``WorkflowRegistration`` row in
a sqlite database and a ``workflow.json`` on disk. The request goes
through the executor's own transport with its sender,
``post_to_text_generation_api``, replaced by a recorder, so every
assertion reads the JSON body a Text_Generation_API would receive. No
AWS call, no device, no network.

At b639f66d the three cases of an older Portal's manifest fail: the
request carries the registered system prompt.

Requirements: 6.1, 6.2, 6.4.
"""

import copy
import json
import os

import pytest

import workflow_engine_test_utils  # noqa: F401 - sets COMPONENT_WORK_PATH
from workflow_engine import output_bindings
from workflow_engine.models import WorkflowRegistration
from workflow_engine.output_bindings import TEXT_GENERATION_URL
from workflow_engine.tuning.job_runner import (
    JobRunner,
    manifest_key,
    outcomes_key,
)
from workflow_engine.tuning.sample_export import ExportConfig
from workflow_engine_test_utils import DEVICE_ARCH, make_session_factory

FIXTURE_NAME = "tuning_score_job_manifest_cases.json"

BUCKET = "dda-inference-results-000000000000"
PREFIX = "workflow-tuning/samples/"
THING_NAME = "dda-edge-under-test"
WORKFLOW_ID = "wf-13579"
NODE_ID = "llm_1"
SESSION_ID = "sess-3c4d"
RUN_ID = "run-7a6b"
JOB_ID = "job-2e1f"
SAMPLE_ID = "dda-edge-under-test/exec-001"
INPUT_KEY = "{0}{1}/{2}/{3}.input.jpg".format(
    PREFIX, WORKFLOW_ID, NODE_ID, SAMPLE_ID)
PART = "P-7"

#: Restated here, never imported: the Verdict_Instruction and its
#: separator, which Anomaly_Mode appends to the rendered prompt.
VERDICT_INSTRUCTION = (
    'Respond with JSON: {"is_anomalous": true|false, "confidence": 0..1}.')
INSTRUCTION_SEPARATOR = "\n\n"

VERDICT_TRUE = '{"is_anomalous": true, "confidence": 0.91}'

#: The node as this device has it registered. Every value differs from
#: the nodes and the Candidates of the cases, so each assertion can tell
#: where a field of the request came from.
REGISTERED = {
    "modelName": "qwen2-vl-as-registered",
    "prompt_template": "The registered prompt.",
    "anomaly_mode": True,
    "max_tokens": 384,
    "temperature": 0.1,
    "top_p": 0.5,
    "system_prompt": "The registered system prompt.",
}

#: The names the job runner has always read the two fields by.
NODE_NAMES = ("system_prompt", "max_tokens")


def fixtures_dir():
    """``edge-cv-portal/backend/tests/fixtures``, found by walking up from
    this file to the repository root."""
    here = os.path.dirname(os.path.abspath(__file__))
    current = here
    while True:
        candidate = os.path.join(
            current, "edge-cv-portal", "backend", "tests", "fixtures")
        if os.path.isdir(candidate):
            return candidate
        parent = os.path.dirname(current)
        assert parent != current, (
            "no edge-cv-portal/backend/tests/fixtures above " + here)
        current = parent


def load_cases():
    with open(os.path.join(fixtures_dir(), FIXTURE_NAME), "r",
              encoding="utf-8") as handle:
        return json.load(handle)["cases"]


CASES = load_cases()


def as_the_portal_writes_it(members):
    return copy.deepcopy(members)


def as_an_older_portal_wrote_it(members):
    """The same manifest members without the node's names in
    ``promptSet``: the Candidate's system prompt and token budget are
    there as ``systemPrompt`` and ``maxTokens`` only."""
    older = copy.deepcopy(members)
    for name in NODE_NAMES:
        older["promptSet"].pop(name, None)
    return older


WRITERS = (as_the_portal_writes_it, as_an_older_portal_wrote_it)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class _Body:
    def __init__(self, data):
        self._data = data

    def read(self):
        return self._data


class FakeS3:
    """A dict-backed S3 client."""

    def __init__(self, objects):
        self.objects = dict(objects)

    def get_object(self, Bucket=None, Key=None, ExpectedBucketOwner=None):
        return {"Body": _Body(self.objects[Key])}

    def put_object(self, Bucket=None, Key=None, Body=None, ContentType=None,
                   ExpectedBucketOwner=None):
        self.objects[Key] = Body
        return {}


class _Response:
    """The Text_Generation_API's 200 answer."""

    status_code = 200

    @staticmethod
    def json():
        return {"generated_text": VERDICT_TRUE}


def registered_device(tmp_path, parameters):
    """A session factory over a device database in which the workflow is
    registered once, its ``workflow.json`` declaring ``NODE_ID`` with
    ``parameters``."""
    artifact_path = tmp_path / "registration"
    artifact_path.mkdir()
    (artifact_path / "workflow.json").write_text(json.dumps({
        "nodes": [{"id": NODE_ID, "type": "llm_inference",
                   "parameters": parameters}],
        "connections": []}))
    factory = make_session_factory()
    with factory() as session:
        session.add(WorkflowRegistration(
            id=WORKFLOW_ID + ":3", workflow_id=WORKFLOW_ID, version="3",
            arch=DEVICE_ARCH, artifact_path=str(artifact_path),
            status="registered", registered_at=1_000_000))
        session.commit()
    return factory


def run_job(tmp_path, monkeypatch, members):
    """Run one Device_Score_Job whose manifest holds ``members`` (its
    ``nodeType``, ``nodeParameters`` and ``promptSet``) on a device that
    has the node registered as :data:`REGISTERED`.

    Returns the requests the transport posted and the outcomes the job
    wrote.
    """
    manifest = dict(members)
    manifest.update({
        "jobId": JOB_ID,
        "sessionId": SESSION_ID,
        "runId": RUN_ID,
        "workflowId": WORKFLOW_ID,
        "nodeId": NODE_ID,
        "repeats": 1,
        "samples": [{
            "sampleId": SAMPLE_ID,
            "inputKey": INPUT_KEY,
            "label": "NOK",
            "metadataSnippet": {"trigger": {"payload_json": {"part": PART}}},
        }],
    })
    key = manifest_key(PREFIX, JOB_ID)
    s3 = FakeS3({key: json.dumps(manifest).encode("utf-8"),
                 INPUT_KEY: b"\xff\xd8input"})
    posted = []

    def fake_post(url, json=None, timeout=None):
        posted.append({"url": url, "body": json})
        return _Response()

    monkeypatch.setattr(
        output_bindings, "post_to_text_generation_api", fake_post)
    runner = JobRunner(
        ExportConfig(bucket=BUCKET, prefix=PREFIX),
        shadow_accessor=None, s3_factory=lambda: s3, thing_name=THING_NAME,
        session_factory=registered_device(tmp_path, REGISTERED),
        backoff_base_seconds=0.0, sleep=lambda _seconds: None)
    runner.run_job(JOB_ID, {"manifestKey": key})
    batch = json.loads(
        s3.objects[outcomes_key(PREFIX, SESSION_ID, RUN_ID, 1)].decode(
            "utf-8"))
    return posted, batch["outcomes"]


def assert_the_rest_is_the_registrations(request):
    """The model and the sampling parameters are the registered node's,
    as they always were. This also shows that the registration was read:
    no manifest here names these values."""
    assert request["url"] == TEXT_GENERATION_URL.format(
        model_name=REGISTERED["modelName"])
    assert request["body"]["temperature"] == REGISTERED["temperature"]
    assert request["body"]["top_p"] == REGISTERED["top_p"]


# ===========================================================================
# The Candidate's fields reach the request
# ===========================================================================

@pytest.mark.parametrize("writer", WRITERS, ids=lambda writer: writer.__name__)
@pytest.mark.parametrize("case", CASES, ids=lambda case: case["name"])
def test_the_request_carries_the_candidates_system_prompt_and_max_tokens(
        case, writer, tmp_path, monkeypatch):
    """Whatever the registration holds, the request carries the
    Candidate's prompt, its system prompt and its token budget."""
    candidate = case["candidate"]
    posted, outcomes = run_job(
        tmp_path, monkeypatch, writer(case["manifest"]))

    assert len(posted) == 1
    body = posted[0]["body"]
    assert body["prompt"] == (
        candidate["prompt"].replace("{trigger.payload_json.part}", PART)
        + INSTRUCTION_SEPARATOR + VERDICT_INSTRUCTION)
    if candidate["systemPrompt"]:
        assert body["system_prompt"] == candidate["systemPrompt"]
    else:
        # An empty system prompt is the Candidate's too: no system text,
        # although the registered node has one.
        assert "system_prompt" not in body
    if candidate["maxTokens"] is not None:
        assert body["max_tokens"] == candidate["maxTokens"]
    else:
        # A Candidate without a token budget keeps the one the device
        # resolves, as before.
        assert body["max_tokens"] == REGISTERED["max_tokens"]
    assert_the_rest_is_the_registrations(posted[0])
    assert [outcome["category"] for outcome in outcomes] == ["correct"]


def test_a_prompt_set_that_names_neither_field_keeps_the_registered_values(
        tmp_path, monkeypatch):
    """A manifest whose ``promptSet`` holds a prompt only is resolved as it
    always was: the registered system prompt and token budget stand."""
    posted, outcomes = run_job(tmp_path, monkeypatch, {
        "nodeType": "llm_inference",
        "nodeParameters": {"modelName": "qwen2-vl", "temperature": 0.7},
        "promptSet": {"prompt": "Inspect part {trigger.payload_json.part}."},
    })

    assert len(posted) == 1
    body = posted[0]["body"]
    assert body["prompt"] == (
        "Inspect part " + PART + "." + INSTRUCTION_SEPARATOR
        + VERDICT_INSTRUCTION)
    assert body["system_prompt"] == REGISTERED["system_prompt"]
    assert body["max_tokens"] == REGISTERED["max_tokens"]
    assert_the_rest_is_the_registrations(posted[0])
    assert [outcome["category"] for outcome in outcomes] == ["correct"]


def test_a_field_under_both_names_is_read_by_the_nodes_name(
        tmp_path, monkeypatch):
    """The Portal writes one value under both names of a field. Should the
    two ever differ, the node's name decides, as it did while it was the
    only name read."""
    posted, _outcomes = run_job(tmp_path, monkeypatch, {
        "nodeType": "llm_inference",
        "nodeParameters": {"modelName": "qwen2-vl"},
        "promptSet": {
            "prompt": "Inspect part {trigger.payload_json.part}.",
            "system_prompt": "By the node's name.",
            "systemPrompt": "By the Portal's name.",
            "max_tokens": 48,
            "maxTokens": 96,
        },
    })

    assert len(posted) == 1
    body = posted[0]["body"]
    assert body["system_prompt"] == "By the node's name."
    assert body["max_tokens"] == 48
