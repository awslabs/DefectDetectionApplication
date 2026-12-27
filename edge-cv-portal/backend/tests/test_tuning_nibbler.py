"""
Workflow Tuning for the Nibbler Inference node in the tuning API
(spec: .kiro/specs/nibbler-workflow-tuning, task 7.5).

Enumerated cases over the real ``functions/workflow_tuning.py`` handler
against moto, and property tests (Hypothesis) over the handler's pure
functions. The harness follows ``test_tuning_score_runs.py``: the tuning
single table and the Use_Case's Sample_Store are created here, and doubles
stand on the module's client seams: a recording ``dispatch_action`` (the
poll steps are driven inline, one at a time), a fake ``iot-data`` client
with the merge semantics of a named shadow, and a Bedrock client seam that
fails the test when it is used, because the Portal invokes Bedrock for no
Nibbler node. Every connection attempt fails the test as well: the Portal
sends no request to a Nibbler server.

What is asserted (Requirements 3.1 to 3.3, 4.1 to 4.10, 5.14, 7.2, 7.5,
7.6, 8.1 to 8.5, 9.1): the overview lists the node with the model a
request sends; a session's Baseline_Candidate has four fields and its node
view names the thinking levels, the default token budget, the bounds and
the path of the key file; a Candidate stores its thinking level, gets
``high`` without one, is refused with an unknown one and gets 1024 for an
empty ``maxTokens``; the preview is built by the node's own request
builder, also for an address that cannot be used, with the warnings of a
local node and the thinking warning on both sides of its threshold; a
score run is a Device_Score_Job with the documented manifest; the device
eligibility refusals, with the message for each kind of run; a job that
the device reports as failed after the early stop, and one that it
reports as failed because it has not registered the node; apply; the three
refusals that name the kinds of tunable node.

The correctness properties of the design that this file holds. Each test
of a property is named ``test_property_<N>_...``:

- **Feature: nibbler-workflow-tuning, Property 8: The key appears
  nowhere** (Portal side) — **Validates: Requirements 7.6, 11.1**
- **Feature: nibbler-workflow-tuning, Property 10: Applying changes
  exactly four settings** — **Validates: Requirements 8.1, 8.2, 8.3**
- **Feature: nibbler-workflow-tuning, Property 11: Nothing changes for the
  other node types** (the Tuning_API) — **Validates: Requirements 9.1**
- **Feature: nibbler-workflow-tuning, Property 12: The early stop**
  (Portal side) — **Validates: Requirements 5.14**
- **Feature: nibbler-workflow-tuning, Property 13: One fingerprint for one
  request** (the Baseline_Candidate) — **Validates: Requirements 4.4**

Expectations are restated in this file and never imported from the
handler: the Verdict_Instruction, the node's defaults and thinking levels,
the thinking warning, the manifest, the rule of the fingerprint and, for
Property 11, the rules the handler had for the other node types before
this feature. The shared package is imported for two things only: the
node's default address, so that this file writes no address, and the
fingerprint functions that a device calls, as the device side of
Property 13.

The parity fixture. ``tests/fixtures/nibbler_tuning_job_parity.json`` is
derived here from the handler (``validate_prompt_set``,
``candidate_fingerprint``, ``build_job_manifest``) and compared with the
file on disk; a second test shows that a score run started through the API
writes the same manifest. The device's score-job test reads the file, so
the device is tested with the manifest the Portal writes. Regenerate it
after an intentional change with::

    DDA_WRITE_NIBBLER_TUNING_PARITY_FIXTURE=1 \\
      python -m pytest tests/test_tuning_nibbler.py

Keys are obvious dummy values. The Portal never holds a key: the tests of
Property 8 put one into a file that only a device would read.
"""
import hashlib
import io
import json
import logging
import os
import socket
import sys
import time
import uuid

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from hypothesis import given, settings
from hypothesis import strategies as st
from dynamo_helpers import all_table_names

# The workflow_core layer is on sys.path via tests/conftest.py.
from workflow_core.anomaly_invocation import prompt_fingerprint
from workflow_core.catalog.nodes import get_node_type
from workflow_core.nibbler_invocation import (
    NIBBLER_DEFAULT_BASE_URL,
    NibblerRequestError,
    nibbler_prompt_fingerprint,
    resolve_nibbler_base_url,
)

REGION = "us-east-1"
ACCOUNT_ID = "123456789012"
TUNING_TABLE_NAME = "test-workflow-tuning"
SAMPLE_BUCKET = f"dda-inference-results-{ACCOUNT_ID}"
PORTAL_BUCKET = "test-portal-artifacts"
SAMPLES_PREFIX = "workflow-tuning/samples/"
JOBS_PREFIX = "workflow-tuning/jobs/"
SESSIONS_PREFIX = "workflow-tuning/sessions/"

ANOMALY = "/workflow-tuning/anomaly"
SESSIONS = ANOMALY + "/sessions"
SESSION = SESSIONS + "/{id}"
CANDIDATES = SESSION + "/candidates"
CANDIDATE = CANDIDATES + "/{cid}"
PREVIEW = ANOMALY + "/candidates/{cid}/preview"
SCORE_RUNS = SESSION + "/score-runs"
RUN = ANOMALY + "/score-runs/{rid}"


# ==========================================================================
# The contract under test, restated (never imported from the handler)
# ==========================================================================

#: The Verdict_Instruction the node's request builder appends to every
#: Anomaly_Mode prompt, and its separator.
VERDICT_INSTRUCTION = (
    'Respond with JSON: {"is_anomalous": true|false, "confidence": 0..1}.')
INSTRUCTION_SEPARATOR = "\n\n"

#: The named shadow Device_Score_Jobs travel on (the device's job runner).
TUNING_SHADOW = "dda-workflow-tuning"

NIBBLER = "nibbler_inference"
BEDROCK = "bedrock_inference"
LLM = "llm_inference"

#: The node's thinking levels and defaults (Requirements 4.3, 4.10, 7.2).
REF_LEVELS = ["off", "low", "high", "xhigh"]
REF_DEFAULT_LEVEL = "high"
REF_DEFAULT_MAX_TOKENS = 1024
REF_DEFAULT_MODEL = "qwen4-35b-a3b-nibbler"
#: The default token budget of the two older node types.
REF_OTHER_DEFAULT_MAX_TOKENS = 256
#: The catalog's example of a key file path: a path on a device, and only
#: the path travels (Requirement 7.6).
REF_KEY_FILE = "/aws_dda/nibbler/api_key"

#: The four settings an apply may write into a Nibbler node, and the names
#: the Tuning_API keeps a Candidate's fields under.
FOUR_SETTINGS = ("prompt_template", "system_prompt", "max_tokens",
                 "reasoning_effort")
FOUR_FIELDS = ("prompt", "systemPrompt", "maxTokens", "reasoningEffort")

#: Requirement 7.5: how each of the three refusals ends.
NOT_TUNABLE_ENDING = (
    "tuning needs a Bedrock node in anomaly mode or inspection format, or "
    "a VLM node or a Nibbler node in anomaly mode")

THINKING_WARNING_CODE = "reasoning_effort_shares_max_tokens"


def thinking_warning(level, budget):
    """Requirement 4.9: the warning of a Candidate whose level thinks and
    whose budget is below the node's default."""
    return {
        "code": THINKING_WARNING_CODE,
        "field": "maxTokens",
        "message": (
            f"reasoning_effort is {level} and max_tokens is {budget}: "
            f"thinking counts toward max_tokens, so the budget can be used "
            f"up before the verdict is complete. Raise max_tokens to at "
            f"least 1024, the node's default, or set reasoning_effort to "
            f"off."),
    }


#: What a device reports when its job ended by the Early_Stop, and what the
#: Tuning_API puts in front of a device's reason (Requirement 5.14).
EARLY_STOP_REASON = (
    "stopped after 5 consecutive failures to connect to the Nibbler "
    "server; the last one: ")
CONNECT_FAILURE = (
    "could not connect to the Nibbler server at "
    + NIBBLER_DEFAULT_BASE_URL + ": Connection refused")
DEVICE_FAILED_PREFIX = "The device reported the score job failed: "
#: What a device reports for a job whose node it has not registered: the
#: reason of the device's score-job runner, restated.
NOT_REGISTERED_REASON = (
    "node '{node}' of workflow '{workflow}' is not registered on this device "
    "as a Nibbler Inference node in anomaly mode. A score job takes the "
    "server address, the model and the key file from the device's "
    "registration of the node, so the job sent no request. Deploy the "
    "workflow version that holds the node to this device and start the "
    "score run again.")
#: The refusal of a score run without an eligible device, up to the kind
#: of run it names.
NO_ELIGIBLE_DEVICE_MESSAGE = (
    "No device both exported samples for this node and reports the "
    "workflow, so a {kind} score run cannot be executed")

#: The only keys a Device_Score_Job manifest may carry.
REF_MANIFEST_KEYS = {"schemaVersion", "jobId", "sessionId", "runId",
                     "workflowId", "nodeId", "nodeType", "nodeParameters",
                     "promptSet", "repeats", "samples"}

ANOMALOUS_ANSWER = '{"is_anomalous": true, "confidence": 0.9}'
NORMAL_ANSWER = '{"is_anomalous": false, "confidence": 0.8}'


class _Absent:
    """Marks a setting that a definition does not hold at all."""

    def __repr__(self):
        return "ABSENT"


ABSENT = _Absent()


def ref_level(raw):
    """The thinking level a ``reasoning_effort`` setting resolves to: one
    of the four as it is, anything else (an absent one too) the default."""
    if isinstance(raw, str) and raw in REF_LEVELS:
        return raw
    return REF_DEFAULT_LEVEL


def ref_max_tokens(raw):
    """The budget a ``max_tokens`` setting resolves to: an integral number
    from 1 upward (no bool), anything else the node's default."""
    if not isinstance(raw, bool):
        if isinstance(raw, int) and raw >= 1:
            return raw
        if isinstance(raw, float) and raw.is_integer() and raw >= 1:
            return int(raw)
    return REF_DEFAULT_MAX_TOKENS


def ref_system(raw):
    """The system text a request carries: none for a blank one."""
    if raw is None:
        return None
    text = str(raw)
    return text if text.strip() else None


def ref_fingerprint(prompt, system_prompt, max_tokens, reasoning_effort):
    """Requirement 4.4, restated: the sha256 over the canonical JSON of the
    four fields as a request carries them."""
    payload = {
        "prompt": str(prompt or ""),
        "system_prompt": ref_system(system_prompt),
        "max_tokens": ref_max_tokens(max_tokens),
        "reasoning_effort": ref_level(reasoning_effort),
    }
    canonical_json = json.dumps(payload, sort_keys=True,
                                separators=(",", ":"))
    return "sha256:" + hashlib.sha256(
        canonical_json.encode("utf-8")).hexdigest()


# ==========================================================================
# Node definitions and small helpers
# ==========================================================================

#: A Nibbler node with every setting of its catalog descriptor.
FULL_NODE = {
    "id": "nibbler_1",
    "type": NIBBLER,
    "position": {"x": 0, "y": 0},
    "parameters": {
        "base_url": NIBBLER_DEFAULT_BASE_URL,
        "model": "mistral-5-nano",
        "api_key_file": REF_KEY_FILE,
        "prompt_template": "Inspect part {part_id}. Is a defect visible?",
        "system_prompt": "You are a meticulous visual quality inspector.",
        "anomaly_mode": True,
        "send_images": True,
        "max_image_dimension": 1024,
        "reasoning_effort": "low",
        "max_tokens": 2048,
        "temperature": 0.2,
        "top_p": 0.9,
        "timeout_s": 20,
    },
}
#: A Nibbler node with only the settings the catalog requires, and
#: ``anomaly_mode``, without which it is not tunable.
MINIMAL_NODE = {
    "id": "nibbler_2",
    "type": NIBBLER,
    "position": {"x": 0, "y": 200},
    "parameters": {
        "base_url": NIBBLER_DEFAULT_BASE_URL,
        "model": REF_DEFAULT_MODEL,
        "prompt_template": "Is a defect visible on part {part_id}?",
        "anomaly_mode": True,
    },
}
FREEFORM_NODE = {
    "id": "nibbler_free",
    "type": NIBBLER,
    "position": {"x": 0, "y": 400},
    "parameters": {
        "base_url": NIBBLER_DEFAULT_BASE_URL,
        "model": REF_DEFAULT_MODEL,
        "prompt_template": "Describe the part in one sentence.",
        "anomaly_mode": False,
    },
}
BEDROCK_NODE = {
    "id": "bedrock_1",
    "type": BEDROCK,
    "position": {"x": 200, "y": 0},
    "parameters": {
        "model": "us.amazon.nova-lite-v1:0",
        "prompt": "Compare the plate to the reference.",
        "system_prompt": "You are a quality inspector.",
        "max_tokens": 256,
        "region": "us-west-2",
        "anomaly_mode": True,
    },
}
LLM_NODE = {
    "id": "llm_1",
    "type": LLM,
    "position": {"x": 200, "y": 200},
    "parameters": {
        "modelName": "qwen2-vl",
        "prompt_template": "Inspect {part_id}.",
        "system_prompt": "Answer strictly as JSON.",
        "max_tokens": 512,
        "temperature": 0.2,
        "anomaly_mode": True,
    },
}
CAMERA_NODE = {
    "id": "cam_1",
    "type": "camera_source",
    "position": {"x": 0, "y": 600},
    "parameters": {"camera_id": "cam-a"},
}
#: Feeds the node with every setting; use it with FULL_NODE and CAMERA_NODE.
CONNECTION = {
    "id": "c1",
    "from": {"node": "cam_1", "port": "out"},
    "to": {"node": "nibbler_1", "port": "in"},
}

CANDIDATE_PROMPT = "Compare part {part_id} with the reference. Is it whole?"
CANDIDATE_SYSTEM = "Answer strictly as an inspector."
#: A prompt without a placeholder. The older preview check takes the braces
#: of a placeholder for an answer schema, for a local node's template as
#: for this node's, so the tests of the warnings use a prompt without one.
PLAIN_PROMPT = "Compare the part with the reference. Is it whole?"

#: The settings the compiler lays under a node's own values in a binding
#: (the catalog defaults), which is the mapping a live export sees.
CATALOG_DEFAULTS = {parameter.name: parameter.default
                    for parameter in get_node_type(NIBBLER).parameters}


def clone(value):
    return json.loads(json.dumps(value))


def with_parameters(node, **changes):
    """A copy of ``node`` with settings replaced, or taken out when the
    value is :data:`ABSENT`."""
    copy = clone(node)
    for name, value in changes.items():
        if value is ABSENT:
            copy["parameters"].pop(name, None)
        else:
            copy["parameters"][name] = value
    return copy


def canonical(document):
    """The canonical serialization of a Workflow_Definition, restated:
    sorted keys, two spaces of indent, ASCII."""
    return json.dumps(document, sort_keys=True, indent=2, ensure_ascii=True)


def node_of(document, node_id):
    for node in document.get("nodes") or []:
        if node.get("id") == node_id:
            return node
    raise AssertionError(f"node {node_id} is not in the document")


def four_fields(candidate):
    """A Candidate's Prompt_Set as the API returns it."""
    return {name: candidate.get(name) for name in FOUR_FIELDS}


def without_four(document, node_id):
    """``document`` without the four settings of one node."""
    copy = clone(document)
    for name in FOUR_SETTINGS:
        node_of(copy, node_id)["parameters"].pop(name, None)
    return copy


def device_outcome(sample_id, label, category):
    """One Sample_Outcome as a device's score job writes it for a Nibbler
    node (design, Data Models)."""
    outcome = {"sampleId": sample_id, "repeat": 1, "label": label,
               "category": category, "isAnomalous": None,
               "confidence": None, "rawAnswer": None, "outputTokens": None,
               "latencyMs": 12, "error": None, "parseError": None}
    if category == "invocation_error":
        outcome["error"] = CONNECT_FAILURE
        return outcome
    anomalous = (label == "NOK") == (category == "correct")
    outcome.update(
        isAnomalous=anomalous, confidence=0.9, outputTokens=21,
        latencyMs=900,
        rawAnswer=ANOMALOUS_ANSWER if anomalous else NORMAL_ANSWER)
    return outcome


# ==========================================================================
# Doubles and harness
# ==========================================================================

class FakeIotData:
    """A named-shadow store with the merge semantics the real service has:
    a nested ``None`` deletes its key."""

    def __init__(self):
        self.shadows = {}
        self.updates = []

    @staticmethod
    def _merge(target, patch):
        for key, value in (patch or {}).items():
            if value is None:
                target.pop(key, None)
            elif isinstance(value, dict):
                child = target.get(key)
                if not isinstance(child, dict):
                    child = {}
                    target[key] = child
                FakeIotData._merge(child, value)
            else:
                target[key] = value

    def update_thing_shadow(self, thingName, shadowName, payload):
        document = json.loads(payload)
        self.updates.append({"thingName": thingName,
                             "shadowName": shadowName,
                             "document": document})
        state = self.shadows.setdefault((thingName, shadowName),
                                        {"desired": {}, "reported": {}})
        self._merge(state, (document.get("state") or {}))
        return {"payload": io.BytesIO(b"{}")}

    def get_thing_shadow(self, thingName, shadowName):
        state = self.shadows.get((thingName, shadowName))
        if state is None:
            raise ClientError(
                {"Error": {"Code": "ResourceNotFoundException",
                           "Message": "No shadow exists"}},
                "GetThingShadow")
        return {"payload": io.BytesIO(
            json.dumps({"state": state}).encode("utf-8"))}

    def desired_jobs(self, thing):
        state = self.shadows.get((thing, TUNING_SHADOW)) or {}
        return (state.get("desired") or {}).get("jobs") or {}

    def report(self, thing, job_id, entry):
        state = self.shadows.setdefault((thing, TUNING_SHADOW),
                                        {"desired": {}, "reported": {}})
        self._merge(state, {"reported": {"jobs": {job_id: entry}}})


@pytest.fixture(scope="module")
def tuning(aws_stack):
    """The real handler module against moto, with the tuning table and the
    Use_Case's Sample_Store bucket in place."""
    dynamodb = boto3.client("dynamodb", region_name=REGION)
    if TUNING_TABLE_NAME not in all_table_names(dynamodb):
        dynamodb.create_table(
            TableName=TUNING_TABLE_NAME,
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"},
                       {"AttributeName": "sk", "KeyType": "RANGE"}],
            AttributeDefinitions=[
                {"AttributeName": "pk", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
    s3 = boto3.client("s3", region_name=REGION)
    try:
        s3.create_bucket(Bucket=SAMPLE_BUCKET)
    except Exception:
        pass
    os.environ["WORKFLOW_TUNING_TABLE"] = TUNING_TABLE_NAME
    os.environ["WORKFLOW_TUNING_FUNCTION_NAME"] = "test-workflow-tuning-fn"
    sys.modules.pop("workflow_tuning", None)
    import workflow_tuning

    return workflow_tuning


class Env:
    """One Use_Case with a user who may read, edit and save, and the
    module's client seams replaced by doubles."""

    def __init__(self, stack, module, monkeypatch):
        self.stack = stack
        self.module = module
        self.s3 = boto3.client("s3", region_name=REGION)
        self.usecase_id = f"uc-{uuid.uuid4()}"
        self.stack.tables.usecases.put_item(Item={
            "usecase_id": self.usecase_id,
            "name": "Nibbler tuning use case",
            "account_id": ACCOUNT_ID,
            "tuning_sample_export": True,
        })
        user_id = f"user-{uuid.uuid4()}"
        self.user = {"user_id": user_id, "email": f"{user_id}@example.com",
                     "username": user_id, "role": "DataScientist"}
        self.workflow_id = None
        self.dispatched = []
        self.bedrock_uses = []
        self.connections = []
        self.responses = []
        self.iot = FakeIotData()

        monkeypatch.setattr(module, "dispatch_action",
                            lambda payload: self.dispatched.append(
                                dict(payload)))
        monkeypatch.setattr(module, "bedrock_client", self._bedrock_client)
        monkeypatch.setattr(module, "iot_data_client",
                            lambda usecase: self.iot)
        # Poll steps never wait in tests.
        monkeypatch.setattr(module, "POLL_INTERVAL_SECONDS", 0)
        # moto answers boto3 without a socket, so any connection attempt
        # is one the handler made itself: to a Nibbler server, which only
        # a device reaches (Requirement 3.2).
        monkeypatch.setattr(socket.socket, "connect", self._refuse)
        monkeypatch.setattr(socket.socket, "connect_ex", self._refuse)

    def _bedrock_client(self, *args, **kwargs):
        self.bedrock_uses.append(args)
        raise AssertionError("the Portal built a Bedrock client")

    def _refuse(self, address, *args, **kwargs):
        # A bound method set on the socket class: the socket itself is not
        # handed over, only what it was asked to connect to.
        self.connections.append(address)
        raise AssertionError(f"a connection was attempted: {address!r}")

    # ------------------------------------------------------------- setup
    def definition_key(self, version, workflow_id=None):
        return (f"workflows/{self.usecase_id}/"
                f"{workflow_id or self.workflow_id}/versions/{version}/"
                f"workflow.json")

    def put_workflow(self, nodes, connections=(), version=1,
                     workflow_id=None):
        """A stored workflow at ``version``, written in the canonical form
        of the designer's save path, so that an applied version can be
        compared with it byte for byte."""
        workflow_id = workflow_id or str(uuid.uuid4())
        document = {
            "schemaVersion": 1,
            "nodes": sorted((clone(node) for node in nodes),
                            key=lambda node: node["id"]),
            "connections": sorted((clone(c) for c in connections),
                                  key=lambda c: c["id"]),
        }
        key = self.definition_key(version, workflow_id)
        self.s3.put_object(Bucket=PORTAL_BUCKET, Key=key,
                           Body=canonical(document).encode("utf-8"))
        self.stack.tables.workflows.put_item(Item={
            "workflow_id": workflow_id,
            "usecase_id": self.usecase_id,
            "account_id": ACCOUNT_ID,
            "name": "Nibbler tuning workflow",
            "created_at": 1,
            "updated_at": version,
            "latest_version": version,
            "created_by": self.user["user_id"],
        })
        self.stack.tables.versions.put_item(Item={
            "workflow_id": workflow_id, "version": version,
            "s3_definition_key": key, "created_at": 1,
            "created_by": self.user["user_id"],
            "validation_status": {"status": "none"},
            "compiled_arch_keys": {}, "component_arn": None,
        })
        self.workflow_id = workflow_id
        return workflow_id

    def workflow_item(self):
        return self.stack.tables.workflows.get_item(
            Key={"workflow_id": self.workflow_id})["Item"]

    def version_item(self, version):
        return self.stack.tables.versions.get_item(
            Key={"workflow_id": self.workflow_id,
                 "version": version}).get("Item")

    def stored_json(self, version):
        item = self.version_item(version)
        assert item, f"no version item for v{version}"
        body = self.s3.get_object(Bucket=PORTAL_BUCKET,
                                  Key=item["s3_definition_key"])
        return body["Body"].read().decode("utf-8")

    def stored_definition(self, version):
        return json.loads(self.stored_json(version))

    def deploy(self, devices):
        """Record an active deployment of the workflow to devices: the
        Portal's own record of what a device runs."""
        self.stack.tables.deployments.put_item(Item={
            "deployment_id": f"dep-{uuid.uuid4()}",
            "usecase_id": self.usecase_id,
            "created_at": 1,
            "deployment_status": "IN_PROGRESS",
            "component_type": "workflow",
            "workflow_id": self.workflow_id,
            "target_devices": list(devices),
        })

    # ----------------------------------------------------- sample store
    def seed_sample(self, node, execution, thing="dev-1", reference=True,
                    snippet=None, fingerprint=None, exported_at=1000,
                    source="live"):
        """Write one Tuning_Sample to the Sample_Store exactly as a device
        writes it. For a Nibbler node the sidecar has the keys of an
        ``llm_inference`` sidecar (design, Data Models), and its
        fingerprint is, unless one is given, what a device computes from
        the node's settings."""
        base = (f"{SAMPLES_PREFIX}{self.workflow_id}/{node['id']}/"
                f"{thing}/{execution}")
        input_bytes = f"INPUT-BYTES-{execution}".encode()
        reference_bytes = f"REF-BYTES-{execution}".encode()
        if fingerprint is None:
            fingerprint = (nibbler_prompt_fingerprint(node["parameters"])
                           if node["type"] == NIBBLER else "sha256:deployed")
        sidecar = {
            "schemaVersion": 1, "source": source,
            "workflowId": self.workflow_id, "version": 1,
            "executionId": execution, "nodeId": node["id"],
            "nodeType": node["type"], "thingName": thing,
            "exportedAt": exported_at,
            "input": {"key": base + ".input.jpg",
                      "sha256": hashlib.sha256(input_bytes).hexdigest(),
                      "bytes": len(input_bytes)},
            "recorded": {"isAnomalous": False, "confidence": 0.8,
                         "answer": NORMAL_ANSWER, "parseError": None},
            "promptFingerprint": fingerprint,
            "detectionId": None, "detectionSlot": None,
        }
        self.s3.put_object(Bucket=SAMPLE_BUCKET, Key=base + ".input.jpg",
                           Body=input_bytes)
        if reference:
            sidecar["reference"] = {
                "key": base + ".reference.jpg",
                "sha256": hashlib.sha256(reference_bytes).hexdigest(),
                "bytes": len(reference_bytes)}
            self.s3.put_object(Bucket=SAMPLE_BUCKET,
                               Key=base + ".reference.jpg",
                               Body=reference_bytes)
        if snippet is not None:
            sidecar["metadataSnippet"] = snippet
        self.s3.put_object(Bucket=SAMPLE_BUCKET, Key=base + ".json",
                           Body=json.dumps(sidecar).encode("utf-8"))
        return {"sampleId": f"{thing}/{execution}", "base": base,
                "thingName": thing}

    def ready(self, node, others=(), connections=(),
              executions=("e1", "e2"), things=("dev-1",),
              devices=("dev-1",)):
        """A workflow with ``node``, its exported samples labelled OK and
        NOK in turn, a Tuning_Session on the node, and the workflow
        deployed to ``devices``. Returns the session id and the samples in
        the order a Score_Run plans them."""
        self.put_workflow([node, *others], connections)
        seeded = []
        for index, execution in enumerate(executions):
            sample = self.seed_sample(
                node, execution, thing=things[index % len(things)],
                reference=(index % 2 == 0),
                snippet={"part_id": f"P-{index}"},
                exported_at=1000 + index)
            sample["label"] = ("OK", "NOK")[index % 2]
            seeded.append(sample)
        session = self.session_id(node["id"])
        for label in ("OK", "NOK"):
            self.label(session, [sample["sampleId"] for sample in seeded
                                 if sample["label"] == label], label)
        if devices:
            self.deploy(devices)
        return session, seeded

    # ---------------------------------------------------------- invoke
    def call(self, method, resource, path_params=None, body=None,
             query=None):
        path = resource
        for key, value in (path_params or {}).items():
            path = path.replace("{" + key + "}", str(value))
        event = {
            "httpMethod": method,
            "resource": resource,
            "path": path,
            "pathParameters": path_params or None,
            "queryStringParameters": query,
            "body": json.dumps(body) if body is not None else None,
            "requestContext": {"authorizer": {"claims": {
                "sub": self.user["user_id"], "email": self.user["email"],
                "cognito:username": self.user["username"],
                "custom:role": self.user["role"]}}},
        }
        response = self.module.handler(event, None)
        result = (response["statusCode"],
                  json.loads(response["body"] or "{}"))
        self.responses.append((method, resource) + result)
        return result

    def overview(self):
        return self.call("GET", ANOMALY + "/workflows", query={
            "usecase_id": self.usecase_id,
            "workflow_id": self.workflow_id})

    def create_session(self, node_id):
        return self.call("POST", SESSIONS, body={
            "workflow_id": self.workflow_id, "node_id": node_id})

    def session_id(self, node_id):
        status, body = self.create_session(node_id)
        assert status in (200, 201), body
        return body["session"]["sessionId"]

    def view(self, session_id):
        status, body = self.call("GET", SESSION, {"id": session_id})
        assert status == 200, body
        return body

    def baseline(self, session_id):
        return [candidate for candidate in self.view(session_id)["candidates"]
                if candidate["isBaseline"]][0]

    def samples(self, session_id):
        status, body = self.call("GET", SESSION + "/samples",
                                 {"id": session_id})
        assert status == 200, body
        return body["samples"]

    def label(self, session_id, sample_ids, label):
        if not sample_ids:
            return
        status, body = self.call(
            "PUT", SESSION + "/samples/labels", {"id": session_id},
            body={"sampleIds": sample_ids, "label": label})
        assert status == 200 and body["missing"] == [], body

    def create_candidate(self, session_id, **fields):
        return self.call("POST", CANDIDATES, {"id": session_id}, body=fields)

    def candidate(self, session_id, **fields):
        """A new Candidate as the API returns it."""
        fields.setdefault("name", f"Candidate {uuid.uuid4()}")
        status, body = self.create_candidate(session_id, **fields)
        assert status == 201, body
        return body["candidate"]

    def update_candidate(self, session_id, candidate_id, **fields):
        return self.call("PUT", CANDIDATE,
                         {"id": session_id, "cid": candidate_id},
                         body=fields)

    def preview(self, session_id, candidate_id):
        return self.call("GET", PREVIEW, {"cid": candidate_id},
                         query={"session_id": session_id})

    def start_run(self, session_id, candidate_id, repeats=None,
                  device=None):
        body = {"candidateId": candidate_id}
        if repeats is not None:
            body["repeats"] = repeats
        if device is not None:
            body["deviceThingName"] = device
        return self.call("POST", SCORE_RUNS, {"id": session_id}, body=body)

    def get_run(self, run_id):
        return self.call("GET", RUN, {"rid": run_id})

    def outcomes(self, run_id, query=None):
        return self.call("GET", RUN + "/outcomes", {"rid": run_id},
                         query=query)

    def select(self, session_id, candidate_id):
        status, body = self.call("PUT", SESSION + "/selection",
                                 {"id": session_id},
                                 body={"candidateId": candidate_id})
        assert status == 200, body

    def apply(self, session_id):
        return self.call("POST", SESSION + "/apply", {"id": session_id},
                         body={})

    # ------------------------------------------------------------ steps
    def step(self):
        """Run the next dispatched action inline (as Lambda would)."""
        assert self.dispatched, "no action was dispatched"
        return self.module.handler(self.dispatched.pop(0), None)

    def table(self):
        return boto3.resource("dynamodb", region_name=REGION).Table(
            TUNING_TABLE_NAME)

    def run_item(self, session_id, run_id):
        return clone_item(self.table().get_item(
            Key={"pk": f"SESSION#{session_id}",
                 "sk": f"RUN#{run_id}"}).get("Item"))

    def session_items(self, session_id):
        """Every item of the session's partition: the session, its
        Candidates, samples, runs and run lock."""
        return [clone_item(item) for item in self.table().query(
            KeyConditionExpression=Key("pk").eq(f"SESSION#{session_id}"),
        ).get("Items", [])]

    def tuning_items(self):
        """Every item of the tuning table."""
        items, kwargs = [], {}
        while True:
            page = self.table().scan(**kwargs)
            items.extend(clone_item(item) for item in page.get("Items", []))
            if not page.get("LastEvaluatedKey"):
                return items
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def audit_events(self):
        """This Use_Case's audit events."""
        events = [clone_item(item) for item in
                  self.stack.tables.audit_log.scan().get("Items", [])]
        return [event for event in events
                if (event.get("details") or {}).get("usecase_id")
                == self.usecase_id]

    def manifest(self, session_id, run_id):
        """``(run item, manifest)`` of a started Device_Score_Job."""
        item = self.run_item(session_id, run_id)
        body = self.s3.get_object(Bucket=SAMPLE_BUCKET,
                                  Key=item["manifestKey"])["Body"].read()
        return item, json.loads(body)

    def write_batch(self, session_id, run_id, index, outcomes,
                    thing="dev-1"):
        """One outcome batch object exactly as a device writes it."""
        job_id = self.run_item(session_id, run_id)["jobId"]
        self.s3.put_object(
            Bucket=SAMPLE_BUCKET,
            Key=(f"{SESSIONS_PREFIX}{session_id}/runs/{run_id}/"
                 f"outcomes-{index}.json"),
            Body=json.dumps({
                "schemaVersion": 1, "jobId": job_id,
                "sessionId": session_id, "runId": run_id, "batch": index,
                "thingName": thing, "writtenAt": 1, "outcomes": outcomes,
            }).encode("utf-8"))
        return job_id

    def complete_run(self, session_id, candidate_id, seeded):
        """Score a Candidate to completion as a device would: the outcomes
        of the job arrive in one batch and the device reports the job
        completed."""
        status, body = self.start_run(session_id, candidate_id)
        assert status == 202, body
        run_id = body["runId"]
        job_id = self.write_batch(session_id, run_id, 1, [
            device_outcome(sample["sampleId"], sample["label"], "correct")
            for sample in seeded])
        self.iot.report(body["deviceThingName"], job_id, {
            "status": "completed", "done": len(seeded),
            "total": len(seeded), "updatedAt": int(time.time())})
        result = self.step()
        assert result["status"] == "completed", result
        return run_id

    def seed_completed_run(self, session_id, node_id, candidate_id):
        """A completed Score_Run item, written directly: for a node whose
        scorer this file does not drive (a Bedrock node)."""
        run_id = str(uuid.uuid4())
        self.table().put_item(Item={
            "pk": f"SESSION#{session_id}", "sk": f"RUN#{run_id}",
            "runId": run_id, "sessionId": session_id,
            "usecaseId": self.usecase_id, "workflowId": self.workflow_id,
            "nodeId": node_id, "candidateId": candidate_id,
            "status": "completed", "mode": "bedrock", "repeats": 1,
            "plannedInvocations": 2, "done": 2, "startedAt": 1000,
            "finishedAt": 1010,
            "summary": {"samples": 2, "invocations": 2, "correct": 2},
        })
        self.table().put_item(Item={"pk": f"RUN#{run_id}", "sk": "META",
                                    "runId": run_id,
                                    "sessionId": session_id})
        return run_id


def clone_item(item):
    """A DynamoDB item with native numbers, or None."""
    if item is None:
        return None
    return json.loads(json.dumps(item, default=_number))


def _number(value):
    number = float(value)
    return int(number) if number.is_integer() else number


@pytest.fixture
def env(aws_stack, tuning, monkeypatch):
    environment = Env(aws_stack, tuning, monkeypatch)
    yield environment
    # The Portal invokes Bedrock for no Nibbler node and sends no request
    # to a Nibbler server (Requirement 3.2). No test of this file runs a
    # Bedrock step for another node type either.
    assert environment.bedrock_uses == []
    assert environment.connections == []


# ==========================================================================
# 1. Overview (Requirement 7.2)
# ==========================================================================

class TestOverview:

    def test_lists_a_node_in_anomaly_mode_with_its_model(self, env):
        env.put_workflow([FULL_NODE, MINIMAL_NODE, FREEFORM_NODE,
                          CAMERA_NODE], [CONNECTION])
        env.seed_sample(FULL_NODE, "e1")
        env.seed_sample(FULL_NODE, "e2")
        status, body = env.overview()
        assert status == 200, body
        assert body["count"] == 1
        # The freeform Nibbler node and the camera are not tunable.
        assert body["workflows"][0]["nodes"] == [
            {"nodeId": "nibbler_1", "nodeType": NIBBLER,
             "model": "mistral-5-nano", "sampleCount": 2,
             "sessionId": None},
            {"nodeId": "nibbler_2", "nodeType": NIBBLER,
             "model": REF_DEFAULT_MODEL, "sampleCount": 0,
             "sessionId": None},
        ]

    @pytest.mark.parametrize("model, shown", [
        (ABSENT, REF_DEFAULT_MODEL),
        (None, REF_DEFAULT_MODEL),
        ("", REF_DEFAULT_MODEL),
        ("   ", REF_DEFAULT_MODEL),
        ("  mistral-5-nano \n", "mistral-5-nano"),
    ], ids=["absent", "null", "empty", "blank", "padded"])
    def test_the_model_is_the_name_a_request_sends(self, env, model, shown):
        env.put_workflow([with_parameters(MINIMAL_NODE, model=model)])
        status, body = env.overview()
        assert status == 200, body
        assert body["workflows"][0]["nodes"][0]["model"] == shown
        status, body = env.create_session("nibbler_2")
        assert status == 201, body
        assert body["node"]["model"] == shown


# ==========================================================================
# 2. Session and Baseline_Candidate (Requirements 4.1 to 4.3, 7.6)
# ==========================================================================

class TestSessionAndBaseline:

    def test_session_of_a_node_with_every_setting(self, env):
        env.put_workflow([FULL_NODE, CAMERA_NODE], [CONNECTION])
        status, body = env.create_session("nibbler_1")
        assert status == 201, body
        assert body["session"]["nodeType"] == NIBBLER
        assert body["session"]["baselineVersion"] == 1
        parameters = FULL_NODE["parameters"]
        assert body["node"] == {
            "nodeId": "nibbler_1",
            "nodeType": NIBBLER,
            "model": "mistral-5-nano",
            "parameters": parameters,
            "promptSet": {"prompt": parameters["prompt_template"],
                          "systemPrompt": parameters["system_prompt"],
                          "maxTokens": 2048, "reasoningEffort": "low"},
            "maxTokensBounds": {"min": 1, "max": None},
            "reasoningEfforts": REF_LEVELS,
            "defaultMaxTokens": REF_DEFAULT_MAX_TOKENS,
        }
        # The settings carry the path of the key file, which is all the
        # Portal has of the key (Requirement 7.6).
        assert body["node"]["parameters"]["api_key_file"] == REF_KEY_FILE

        session = body["session"]["sessionId"]
        assert env.view(session)["node"] == body["node"]
        baseline = env.baseline(session)
        assert baseline["candidateId"] == "baseline"
        assert baseline["baselineVersion"] == 1
        assert baseline["latestRun"] is None
        assert four_fields(baseline) == body["node"]["promptSet"]

    def test_baseline_of_a_node_with_only_the_required_settings(self, env):
        env.put_workflow([MINIMAL_NODE])
        status, body = env.create_session("nibbler_2")
        assert status == 201, body
        expected = {"prompt": MINIMAL_NODE["parameters"]["prompt_template"],
                    "systemPrompt": "", "maxTokens": None,
                    "reasoningEffort": REF_DEFAULT_LEVEL}
        assert body["node"]["promptSet"] == expected
        assert body["node"]["model"] == REF_DEFAULT_MODEL
        assert "api_key_file" not in body["node"]["parameters"]
        baseline = env.baseline(body["session"]["sessionId"])
        assert four_fields(baseline) == expected

    @pytest.mark.parametrize("raw", ["medium", "", "HIGH", 3, None],
                             ids=["unknown", "empty", "upper_case",
                                  "number", "null"])
    def test_an_unusable_level_of_the_definition_is_the_default(
            self, env, raw):
        """A request with such a setting thinks at the default level, so
        the Baseline_Candidate names that level."""
        env.put_workflow([with_parameters(MINIMAL_NODE,
                                          reasoning_effort=raw)])
        status, body = env.create_session("nibbler_2")
        assert status == 201, body
        assert body["node"]["promptSet"]["reasoningEffort"] == \
            REF_DEFAULT_LEVEL
        # The node's settings are shown as the definition holds them.
        assert body["node"]["parameters"]["reasoning_effort"] == raw

    def test_the_baseline_follows_a_new_version(self, env):
        env.put_workflow([FULL_NODE])
        session = env.session_id("nibbler_1")
        first = env.baseline(session)
        env.put_workflow([with_parameters(FULL_NODE,
                                          reasoning_effort="xhigh")],
                         version=2, workflow_id=env.workflow_id)
        status, body = env.create_session("nibbler_1")
        assert status == 200, body
        assert body["created"] is False
        assert body["session"]["sessionId"] == session
        assert body["session"]["baselineVersion"] == 2
        second = env.baseline(session)
        assert second["reasoningEffort"] == "xhigh"
        assert second["fingerprint"] != first["fingerprint"]
        assert body["session"]["baselineFingerprint"] == \
            second["fingerprint"]


# ==========================================================================
# 3. Candidates (Requirements 4.3, 4.10)
# ==========================================================================

class TestCandidates:

    @pytest.fixture
    def session(self, env):
        env.put_workflow([FULL_NODE, CAMERA_NODE], [CONNECTION])
        return env.session_id("nibbler_1")

    @pytest.mark.parametrize("level", REF_LEVELS)
    def test_a_candidate_stores_its_thinking_level(self, env, session,
                                                   level):
        candidate = env.candidate(
            session, prompt=CANDIDATE_PROMPT, systemPrompt=CANDIDATE_SYSTEM,
            maxTokens=512, reasoningEffort=level)
        assert four_fields(candidate) == {
            "prompt": CANDIDATE_PROMPT, "systemPrompt": CANDIDATE_SYSTEM,
            "maxTokens": 512, "reasoningEffort": level}
        assert candidate["isBaseline"] is False
        listed = [entry for entry in env.view(session)["candidates"]
                  if entry["candidateId"] == candidate["candidateId"]][0]
        assert four_fields(listed) == four_fields(candidate)

    @pytest.mark.parametrize("fields", [{}, {"reasoningEffort": None}],
                             ids=["not_named", "null"])
    def test_a_candidate_without_a_level_gets_high(self, env, session,
                                                   fields):
        candidate = env.candidate(session, prompt=CANDIDATE_PROMPT,
                                  **fields)
        assert candidate["reasoningEffort"] == REF_DEFAULT_LEVEL

    def test_the_level_is_read_under_the_setting_name_too(self, env,
                                                          session):
        candidate = env.candidate(session, prompt=CANDIDATE_PROMPT,
                                  reasoning_effort="low")
        assert candidate["reasoningEffort"] == "low"
        # The Tuning_API's own name is read first ...
        candidate = env.candidate(session, prompt=CANDIDATE_PROMPT,
                                  reasoningEffort="xhigh",
                                  reasoning_effort="off")
        assert candidate["reasoningEffort"] == "xhigh"
        # ... and a null under it counts as not named.
        candidate = env.candidate(session, prompt=CANDIDATE_PROMPT,
                                  reasoningEffort=None,
                                  reasoning_effort="off")
        assert candidate["reasoningEffort"] == "off"

    @pytest.mark.parametrize("level", [
        "medium", "", "HIGH", " high", "none", 3, True, ["off"],
        {"level": "off"}], ids=repr)
    def test_an_unknown_level_is_refused(self, env, session, level):
        status, body = env.create_candidate(
            session, name="Unknown level", prompt=CANDIDATE_PROMPT,
            reasoningEffort=level)
        assert status == 400, body
        assert body["error"]["code"] == "INVALID_REASONING_EFFORT"
        assert body["error"]["message"] == (
            "reasoningEffort must be one of off, low, high, xhigh")
        assert body["error"]["details"] == {"values": REF_LEVELS}
        # Nothing was stored: the session holds its baseline only.
        assert [entry["candidateId"]
                for entry in env.view(session)["candidates"]] == ["baseline"]

    @pytest.mark.parametrize("fields", [{}, {"maxTokens": None}],
                             ids=["not_named", "null"])
    def test_an_empty_max_tokens_is_the_nodes_default(self, env, session,
                                                      fields):
        candidate = env.candidate(session, prompt=CANDIDATE_PROMPT,
                                  **fields)
        assert candidate["maxTokens"] == REF_DEFAULT_MAX_TOKENS

    def test_max_tokens_is_bounded_from_below_only(self, env, session):
        status, body = env.create_candidate(
            session, name="No budget", prompt=CANDIDATE_PROMPT, maxTokens=0)
        assert status == 400, body
        assert body["error"]["code"] == "INVALID_MAX_TOKENS"
        assert body["error"]["details"] == {"min": 1, "max": None}
        assert env.candidate(session, prompt=CANDIDATE_PROMPT,
                             maxTokens=1)["maxTokens"] == 1
        assert env.candidate(session, prompt=CANDIDATE_PROMPT,
                             maxTokens=200000)["maxTokens"] == 200000

    def test_an_edit_keeps_the_level_unless_the_body_names_one(self, env,
                                                               session):
        candidate = env.candidate(session, prompt=CANDIDATE_PROMPT,
                                  maxTokens=4096, reasoningEffort="xhigh")
        candidate_id = candidate["candidateId"]

        status, body = env.update_candidate(session, candidate_id,
                                            name="Renamed")
        assert status == 200, body
        assert body["candidate"]["name"] == "Renamed"
        assert four_fields(body["candidate"]) == four_fields(candidate)
        assert body["candidate"]["fingerprint"] == candidate["fingerprint"]

        status, body = env.update_candidate(session, candidate_id,
                                            reasoningEffort="off")
        assert status == 200, body
        assert body["candidate"]["reasoningEffort"] == "off"
        assert body["candidate"]["fingerprint"] != candidate["fingerprint"]

        # A null is no level: the Candidate keeps its own.
        status, body = env.update_candidate(session, candidate_id,
                                            reasoningEffort=None,
                                            maxTokens=2048)
        assert status == 200, body
        assert body["candidate"]["reasoningEffort"] == "off"
        assert body["candidate"]["maxTokens"] == 2048

        status, body = env.update_candidate(session, candidate_id,
                                            reasoningEffort="medium")
        assert status == 400, body
        assert body["error"]["code"] == "INVALID_REASONING_EFFORT"
        listed = [entry for entry in env.view(session)["candidates"]
                  if entry["candidateId"] == candidate_id][0]
        assert listed["reasoningEffort"] == "off"

    def test_the_baseline_is_read_only(self, env, session):
        status, body = env.update_candidate(session, "baseline",
                                            reasoningEffort="off")
        assert status == 409, body
        assert body["error"]["code"] == "BASELINE_READ_ONLY"
        assert env.baseline(session)["reasoningEffort"] == "low"

    def test_a_stored_candidate_without_a_level_keeps_the_nodes_setting(
            self, tuning):
        """This API stores a level with every Candidate of a Nibbler node.
        An item without one makes a Prompt_Set whose level is null: a
        preview, a score run and an apply then leave the node's own
        setting as it is."""
        prompt_set = tuning.add_reasoning_effort(
            {"prompt": "p", "systemPrompt": "", "maxTokens": 512}, NIBBLER,
            {"candidateId": "c1"})
        assert prompt_set == {"prompt": "p", "systemPrompt": "",
                              "maxTokens": 512, "reasoningEffort": None}
        assert tuning.invocation_parameters(
            FULL_NODE, prompt_set)["reasoning_effort"] == "low"
        document = {"schemaVersion": 1, "nodes": [clone(FULL_NODE)],
                    "connections": []}
        patched = tuning.patch_prompt_set(document, "nibbler_1", prompt_set)
        assert node_of(patched, "nibbler_1")["parameters"][
            "reasoning_effort"] == "low"


# ==========================================================================
# 4. Preview (Requirements 4.6 to 4.9)
# ==========================================================================

#: Prompt_Sets with a parser-hostile setting, as (prompt, system prompt,
#: max_tokens), and the codes of the warnings a local node gets for them.
#: ``None``: the codes are not stated here, only compared with the local
#: node's.
OLDER_WARNING_CASES = [
    ("Is the plate defective?", "", 32, ["max_tokens_truncation"]),
    ('Answer as JSON {"defect": true}.', "", 256,
     ["answer_schema_missing_is_anomalous"]),
    ("Is the plate defective?", 'Reply in JSON: {"ok": bool}', 256,
     ["answer_schema_missing_is_anomalous"]),
    ("Answer as JSON with is_anomalous.", "", 256, []),
    ("Is the plate defective?", "", 2048, []),
    # A template with a placeholder: whatever a local node's gets.
    (CANDIDATE_PROMPT, CANDIDATE_SYSTEM, 256, None),
]


class TestPreview:

    def test_shows_the_request_as_the_nodes_builder_makes_it(self, env):
        env.put_workflow([FULL_NODE, CAMERA_NODE], [CONNECTION])
        session = env.session_id("nibbler_1")
        candidate = env.candidate(
            session, prompt=CANDIDATE_PROMPT, systemPrompt=CANDIDATE_SYSTEM,
            maxTokens=4096, reasoningEffort="xhigh")
        status, body = env.preview(session, candidate["candidateId"])
        assert status == 200, body
        # The warnings have tests of their own, below.
        assert isinstance(body.pop("warnings"), list)
        assert body == {
            # The template is shown unrendered, with the
            # Verdict_Instruction appended.
            "userMessage": (CANDIDATE_PROMPT + INSTRUCTION_SEPARATOR
                            + VERDICT_INSTRUCTION),
            "systemText": CANDIDATE_SYSTEM,
            "maxTokens": 4096,
            "model": "mistral-5-nano",
            "reasoningEffort": "xhigh",
            "templateRendered": False,
            "candidateId": candidate["candidateId"],
            "sessionId": session,
            "nodeType": NIBBLER,
        }
        assert "{part_id}" in body["userMessage"]

    def test_baseline_preview_of_a_node_with_only_the_required_settings(
            self, env):
        """The preview shows the budget and the level a request resolves
        to, and no system text for a blank one."""
        env.put_workflow([MINIMAL_NODE])
        session = env.session_id("nibbler_2")
        status, body = env.preview(session, "baseline")
        assert status == 200, body
        assert body["userMessage"] == (
            MINIMAL_NODE["parameters"]["prompt_template"]
            + INSTRUCTION_SEPARATOR + VERDICT_INSTRUCTION)
        assert body["systemText"] is None
        assert body["maxTokens"] == REF_DEFAULT_MAX_TOKENS
        assert body["reasoningEffort"] == REF_DEFAULT_LEVEL
        assert body["model"] == REF_DEFAULT_MODEL
        # The default budget is the threshold: no thinking warning.
        assert THINKING_WARNING_CODE not in [
            warning["code"] for warning in body["warnings"]]

    @pytest.mark.parametrize("base_url", ["not an address", "http://",
                                          "ftp://", 42], ids=repr)
    def test_an_address_that_cannot_be_used_does_not_fail_the_preview(
            self, env, base_url):
        # The premise: a request cannot be built for this address.
        with pytest.raises(NibblerRequestError):
            resolve_nibbler_base_url(base_url)
        env.put_workflow([with_parameters(FULL_NODE, base_url=base_url)])
        session = env.session_id("nibbler_1")
        status, body = env.preview(session, "baseline")
        assert status == 200, body
        assert body["userMessage"].endswith(VERDICT_INSTRUCTION)
        assert body["model"] == "mistral-5-nano"

    def test_a_node_removed_from_the_workflow_still_previews(self, env):
        env.put_workflow([FULL_NODE, CAMERA_NODE], [CONNECTION])
        session = env.session_id("nibbler_1")
        candidate = env.candidate(session, prompt=CANDIDATE_PROMPT,
                                  reasoningEffort="low")
        env.put_workflow([CAMERA_NODE], version=2,
                         workflow_id=env.workflow_id)
        status, body = env.preview(session, candidate["candidateId"])
        assert status == 200, body
        assert body["nodeType"] == NIBBLER
        assert body["userMessage"] == (
            CANDIDATE_PROMPT + INSTRUCTION_SEPARATOR + VERDICT_INSTRUCTION)
        assert body["reasoningEffort"] == "low"
        assert body["model"] == REF_DEFAULT_MODEL

    def test_the_older_warnings_are_those_of_a_local_node(self, env):
        """Requirement 4.8, with a level that does not think, so that the
        thinking warning plays no part."""
        env.put_workflow([FULL_NODE, LLM_NODE])
        nibbler = env.session_id("nibbler_1")
        local = env.session_id("llm_1")
        for prompt, system, budget, codes in OLDER_WARNING_CASES:
            fields = {"prompt": prompt, "systemPrompt": system,
                      "maxTokens": budget}
            ours = env.candidate(nibbler, reasoningEffort="off", **fields)
            theirs = env.candidate(local, **fields)
            status, body = env.preview(nibbler, ours["candidateId"])
            assert status == 200, body
            if codes is not None:
                assert [w["code"] for w in body["warnings"]] == codes
            assert body["warnings"] == env.preview(
                local, theirs["candidateId"])[1]["warnings"]

    @pytest.mark.parametrize("level, budget, warned", [
        ("high", 1023, True), ("high", 1024, False), ("high", 1025, False),
        ("low", 512, True), ("xhigh", 64, True), ("xhigh", 4096, False),
        ("off", 1023, False), ("off", 64, False),
    ])
    def test_the_thinking_warning_on_both_sides_of_its_threshold(
            self, env, level, budget, warned):
        env.put_workflow([FULL_NODE])
        session = env.session_id("nibbler_1")
        candidate = env.candidate(session, prompt=PLAIN_PROMPT,
                                  maxTokens=budget, reasoningEffort=level)
        status, body = env.preview(session, candidate["candidateId"])
        assert status == 200, body
        assert body["warnings"] == (
            [thinking_warning(level, budget)] if warned else [])

    def test_the_thinking_warning_follows_the_older_ones(self, env):
        env.put_workflow([FULL_NODE])
        session = env.session_id("nibbler_1")
        candidate = env.candidate(session, prompt=PLAIN_PROMPT,
                                  maxTokens=32, reasoningEffort="high")
        status, body = env.preview(session, candidate["candidateId"])
        assert status == 200, body
        assert [w["code"] for w in body["warnings"]] == [
            "max_tokens_truncation", THINKING_WARNING_CODE]
        assert body["warnings"][1] == thinking_warning("high", 32)

    def test_an_empty_max_tokens_is_not_warned_about(self, env):
        """The node's default budget is the threshold itself."""
        env.put_workflow([FULL_NODE])
        session = env.session_id("nibbler_1")
        candidate = env.candidate(session, prompt=PLAIN_PROMPT,
                                  reasoningEffort="xhigh")
        status, body = env.preview(session, candidate["candidateId"])
        assert status == 200, body
        assert body["maxTokens"] == REF_DEFAULT_MAX_TOKENS
        assert body["warnings"] == []


# ==========================================================================
# 5. Score run: a Device_Score_Job (Requirements 3.1 to 3.3)
# ==========================================================================

class TestScoreRun:

    def test_a_run_is_a_device_job_with_the_documented_manifest(self, env):
        session, seeded = env.ready(FULL_NODE, [CAMERA_NODE], [CONNECTION])
        candidate = env.candidate(
            session, prompt=CANDIDATE_PROMPT, systemPrompt=CANDIDATE_SYSTEM,
            maxTokens=512, reasoningEffort="off")
        status, body = env.start_run(session, candidate["candidateId"],
                                     repeats=2)
        assert status == 202, body
        assert body["mode"] == "device"
        assert body["deviceThingName"] == "dev-1"
        assert body["plannedInvocations"] == 4
        run_id = body["runId"]
        item, manifest = env.manifest(session, run_id)
        job_id = item["jobId"]
        key = f"{JOBS_PREFIX}{job_id}/manifest.json"
        assert item["manifestKey"] == key

        # The design's data model, restated: identifiers, the node's
        # settings with the Candidate's four fields laid over them, the
        # Prompt_Set, the repeats and the keys of the samples. The
        # Prompt_Set carries the system prompt and the token budget under
        # both names, as every Device_Score_Job manifest does.
        assert manifest == {
            "schemaVersion": 1,
            "jobId": job_id,
            "sessionId": session,
            "runId": run_id,
            "workflowId": env.workflow_id,
            "nodeId": "nibbler_1",
            "nodeType": NIBBLER,
            "nodeParameters": {
                "base_url": NIBBLER_DEFAULT_BASE_URL,
                "model": "mistral-5-nano",
                "api_key_file": REF_KEY_FILE,
                "prompt_template": CANDIDATE_PROMPT,
                "system_prompt": CANDIDATE_SYSTEM,
                "anomaly_mode": True,
                "send_images": True,
                "max_image_dimension": 1024,
                "reasoning_effort": "off",
                "max_tokens": 512,
                "temperature": 0.2,
                "top_p": 0.9,
                "timeout_s": 20,
            },
            "promptSet": {
                "prompt": CANDIDATE_PROMPT,
                "systemPrompt": CANDIDATE_SYSTEM,
                "maxTokens": 512,
                "reasoningEffort": "off",
                "system_prompt": CANDIDATE_SYSTEM,
                "max_tokens": 512,
            },
            "repeats": 2,
            "samples": [
                {"sampleId": "dev-1/e1",
                 "inputKey": seeded[0]["base"] + ".input.jpg",
                 "label": "OK",
                 "referenceKey": seeded[0]["base"] + ".reference.jpg",
                 "metadataSnippet": {"part_id": "P-0"}},
                {"sampleId": "dev-1/e2",
                 "inputKey": seeded[1]["base"] + ".input.jpg",
                 "label": "NOK",
                 "metadataSnippet": {"part_id": "P-1"}},
            ],
        }
        assert set(manifest) == REF_MANIFEST_KEYS

        # The Score_Run keeps the Prompt_Set as the API returns it.
        assert item["nodeType"] == NIBBLER
        assert item["mode"] == "device"
        assert item["attemptPolicy"] is None
        assert item["promptSet"] == four_fields(candidate)
        assert body["run"]["mode"] == "device"

        # desired.jobs[jobId] on the device's named shadow, and the poll
        # step as the one dispatched action: no Bedrock step.
        assert env.iot.updates[0]["thingName"] == "dev-1"
        assert env.iot.updates[0]["shadowName"] == TUNING_SHADOW
        assert env.iot.desired_jobs("dev-1") == {
            job_id: {"manifestKey": key, "cancel": False}}
        assert [action["action"] for action in env.dispatched] == [
            "poll_score_job"]

    def test_the_baseline_of_a_node_without_the_settings(self, env):
        """The Baseline_Candidate has no token budget of its own, so the
        manifest names none; its level is the one a request resolves to."""
        session, _seeded = env.ready(MINIMAL_NODE)
        status, body = env.start_run(session, "baseline")
        assert status == 202, body
        _item, manifest = env.manifest(session, body["runId"])
        template = MINIMAL_NODE["parameters"]["prompt_template"]
        assert manifest["promptSet"] == {
            "prompt": template, "systemPrompt": "", "maxTokens": None,
            "reasoningEffort": REF_DEFAULT_LEVEL, "system_prompt": ""}
        assert manifest["nodeParameters"] == {
            "base_url": NIBBLER_DEFAULT_BASE_URL,
            "model": REF_DEFAULT_MODEL,
            "prompt_template": template,
            "anomaly_mode": True,
            "system_prompt": "",
            "reasoning_effort": REF_DEFAULT_LEVEL,
        }

    def test_without_an_eligible_device_the_run_is_refused(self, env):
        session, _seeded = env.ready(FULL_NODE, devices=())
        status, body = env.start_run(session, "baseline")
        assert status == 400, body
        assert body["error"]["code"] == "NO_ELIGIBLE_DEVICE"
        # The message names the kind of run that cannot be executed.
        assert body["error"]["message"] == (
            "No device both exported samples for this node and reports the "
            "workflow, so a Nibbler score run cannot be executed")
        assert body["error"]["message"] == (
            NO_ELIGIBLE_DEVICE_MESSAGE.format(kind="Nibbler"))
        assert body["error"]["details"] == {
            "exported": ["dev-1"], "registered": [], "eligible": [],
            "ineligible": ["dev-1"]}
        assert not env.dispatched
        # No run slot is held: with a deployment the run starts.
        env.deploy(["dev-1"])
        assert env.start_run(session, "baseline")[0] == 202

    def test_more_than_one_eligible_device_requires_a_choice(self, env):
        session, _seeded = env.ready(FULL_NODE, things=("dev-1", "dev-2"),
                                     devices=("dev-1", "dev-2"))
        status, body = env.start_run(session, "baseline")
        assert status == 400, body
        assert body["error"]["code"] == "DEVICE_REQUIRED"
        assert body["error"]["details"]["eligible"] == ["dev-1", "dev-2"]
        status, body = env.start_run(session, "baseline", device="dev-2")
        assert status == 202, body
        assert body["deviceThingName"] == "dev-2"

    def test_a_device_that_exported_nothing_is_not_eligible(self, env):
        session, _seeded = env.ready(FULL_NODE, devices=("dev-1", "dev-9"))
        status, body = env.start_run(session, "baseline", device="dev-9")
        assert status == 400, body
        assert body["error"]["code"] == "DEVICE_NOT_ELIGIBLE"
        assert body["error"]["details"]["eligible"] == ["dev-1"]
        assert not env.dispatched


# ==========================================================================
# 6. Property 12, Portal side: a job that ended by the Early_Stop
# ==========================================================================

#: What the device wrote before it stopped, as the categories of its
#: outcomes in the order of the plan, and the number of planned samples.
#: Samples are labelled OK and NOK in turn, so a "correct" on an even
#: place is a pass and a "false_pass" stands on an odd place.
EARLY_STOP_CASES = [
    ("from_the_first_sample", ["invocation_error"] * 5, 6),
    ("after_two_answers",
     ["correct", "false_pass"] + ["invocation_error"] * 5, 9),
    ("four_failures_an_answer_and_five_more",
     ["invocation_error"] * 4 + ["correct"] + ["invocation_error"] * 5, 12),
]


@pytest.mark.parametrize("categories, planned",
                         [case[1:] for case in EARLY_STOP_CASES],
                         ids=[case[0] for case in EARLY_STOP_CASES])
def test_property_12_a_reported_early_stop_ends_the_run_as_failed(
        env, categories, planned):
    """Feature: nibbler-workflow-tuning, Property 12: The early stop
    (Portal side). Validates: Requirements 5.14.

    When the device reports the job failed with the reason of the
    Early_Stop, the Score_Run ends as failed with the device's reason and
    the Score_Summary of the outcomes that were ingested, the job leaves
    the shadow, and the session is free for another run."""
    session, seeded = env.ready(
        FULL_NODE, executions=[f"x{index:02d}" for index in range(planned)])
    status, body = env.start_run(session, "baseline")
    assert status == 202, body
    assert body["plannedInvocations"] == planned
    run_id = body["runId"]

    outcomes = [device_outcome(sample["sampleId"], sample["label"], category)
                for sample, category in zip(seeded, categories)]
    # The device wrote what it had, the five failures included, in two
    # batches, and then reported the job failed.
    half = len(outcomes) // 2
    job_id = env.write_batch(session, run_id, 1, outcomes[:half])
    env.write_batch(session, run_id, 2, outcomes[half:])
    reason = EARLY_STOP_REASON + CONNECT_FAILURE
    env.iot.report("dev-1", job_id, {
        "status": "failed", "done": len(outcomes), "total": planned,
        "error": reason, "updatedAt": int(time.time())})

    result = env.step()
    assert result["status"] == "failed", result
    item = env.run_item(session, run_id)
    assert item["status"] == "failed"
    assert item["error"] == DEVICE_FAILED_PREFIX + reason
    assert item["done"] == len(outcomes)
    expected = {"invocations": len(outcomes),
                "samples": len(outcomes),
                "correct": categories.count("correct"),
                "falsePass": categories.count("false_pass"),
                "falseFail": 0, "parseFailure": 0,
                "invocationError": categories.count("invocation_error")}
    assert {name: item["summary"][name] for name in expected} == expected

    # The run's view and its outcomes show the same.
    status, view = env.get_run(run_id)
    assert status == 200, view
    assert view["run"]["status"] == "failed"
    assert view["run"]["error"] == DEVICE_FAILED_PREFIX + reason
    assert view["run"]["summary"]["invocationError"] == \
        expected["invocationError"]
    status, listed = env.outcomes(run_id, {"category": "invocation_error"})
    assert status == 200, listed
    assert listed["matched"] == expected["invocationError"]
    assert all(outcome["error"] == CONNECT_FAILURE
               and outcome["rawAnswer"] is None
               for outcome in listed["outcomes"])

    # The job is taken off the shadow, polling stops, and the session is
    # free for another run.
    assert env.iot.desired_jobs("dev-1") == {}
    assert not env.dispatched
    status, again = env.start_run(session, "baseline")
    assert status == 202, again
    assert again["runId"] != run_id


def test_a_job_of_a_device_without_the_node_ends_the_run_as_failed(env):
    """Requirements 3.11 and 5.14, the Portal's side.

    A device that has not registered the node reports its job failed
    with nothing done: it sent no request and wrote no outcome. The
    Score_Run ends as failed with the device's reason and a summary of
    nothing, the job leaves the shadow, and the session is free for
    another run. The Tuning_API has no code of its own for this: it is
    what it does with every job that a device reports as failed."""
    session, _seeded = env.ready(
        FULL_NODE, executions=[f"x{index:02d}" for index in range(4)])
    status, body = env.start_run(session, "baseline")
    assert status == 202, body
    assert body["plannedInvocations"] == 4
    run_id = body["runId"]
    item, _manifest = env.manifest(session, run_id)
    job_id = item["jobId"]

    reason = NOT_REGISTERED_REASON.format(
        node="nibbler_1", workflow=env.workflow_id)
    # A device reports at most 512 characters of a reason.
    assert len(reason) <= 512
    env.iot.report("dev-1", job_id, {
        "status": "failed", "done": 0, "total": 4, "error": reason,
        "updatedAt": int(time.time())})

    result = env.step()
    assert result["status"] == "failed", result
    item = env.run_item(session, run_id)
    assert item["status"] == "failed"
    assert item["error"] == DEVICE_FAILED_PREFIX + reason
    assert "is not registered on this device" in item["error"]
    assert item["done"] == 0
    expected = {"invocations": 0, "samples": 0, "correct": 0,
                "falsePass": 0, "falseFail": 0, "parseFailure": 0,
                "invocationError": 0}
    assert {name: item["summary"][name] for name in expected} == expected

    # The run's view shows the same, and it has no outcome.
    status, view = env.get_run(run_id)
    assert status == 200, view
    assert view["run"]["status"] == "failed"
    assert view["run"]["error"] == DEVICE_FAILED_PREFIX + reason
    status, listed = env.outcomes(run_id)
    assert status == 200, listed
    assert listed["matched"] == 0
    assert listed["outcomes"] == []

    # The job is taken off the shadow, polling stops, and the session is
    # free for another run.
    assert env.iot.desired_jobs("dev-1") == {}
    assert not env.dispatched
    status, again = env.start_run(session, "baseline")
    assert status == 202, again
    assert again["runId"] != run_id


# ==========================================================================
# 7. The refusals that list the kinds of tunable node (Requirement 7.5)
# ==========================================================================

class TestRefusals:

    def test_a_session_on_a_freeform_node_is_refused(self, env):
        env.put_workflow([FREEFORM_NODE])
        status, body = env.create_session("nibbler_free")
        assert status == 400, body
        assert body["error"]["code"] == "NODE_NOT_TUNABLE"
        assert body["error"]["message"] == (
            "Node 'nibbler_free' is not tunable in version 1: "
            + NOT_TUNABLE_ENDING)
        assert body["error"]["details"] == {
            "nodeId": "nibbler_free", "nodeType": NIBBLER,
            "anomaly_mode": False, "answer_format": None, "version": 1}

    def test_a_score_run_of_a_node_switched_to_freeform_mode_is_refused(
            self, env):
        session, _seeded = env.ready(FULL_NODE)
        env.put_workflow([with_parameters(FULL_NODE, anomaly_mode=False)],
                         version=2, workflow_id=env.workflow_id)
        status, body = env.start_run(session, "baseline")
        assert status == 400, body
        assert body["error"]["code"] == "NODE_NOT_TUNABLE"
        assert body["error"]["message"] == (
            "Node 'nibbler_1' is not tunable in version 2: "
            + NOT_TUNABLE_ENDING)
        assert not env.dispatched


# ==========================================================================
# 8. Property 10: applying changes exactly four settings
# ==========================================================================

def scored(env, node, others=(), connections=(), **fields):
    """A session on ``node`` whose selected Candidate has a completed
    Score_Run: a new Candidate made from ``fields``, or the
    Baseline_Candidate without them. Returns ``(session, candidate id)``."""
    session, seeded = env.ready(node, others, connections)
    candidate_id = (env.candidate(session, **fields)["candidateId"]
                    if fields else "baseline")
    env.complete_run(session, candidate_id, seeded)
    env.select(session, candidate_id)
    return session, candidate_id


class TestApply:
    """Feature: nibbler-workflow-tuning, Property 10: Applying changes
    exactly four settings. Validates: Requirements 8.1, 8.2, 8.3 (and 8.4,
    8.5 for the refusal and for what an apply does not do)."""

    def test_property_10_apply_writes_the_four_settings_and_nothing_else(
            self, env):
        session, _candidate = scored(
            env, FULL_NODE, [MINIMAL_NODE, CAMERA_NODE], [CONNECTION],
            prompt=CANDIDATE_PROMPT, systemPrompt=CANDIDATE_SYSTEM,
            maxTokens=512, reasoningEffort="off")
        before = env.stored_definition(1)
        status, body = env.apply(session)
        assert status == 200, body
        assert body["newVersion"] == 2
        assert body["previousVersion"] == 1
        assert body["promptSet"] == {
            "prompt": CANDIDATE_PROMPT, "systemPrompt": CANDIDATE_SYSTEM,
            "maxTokens": 512, "reasoningEffort": "off"}

        after = env.stored_definition(2)
        parameters = node_of(after, "nibbler_1")["parameters"]
        assert {name: parameters[name] for name in FOUR_SETTINGS} == {
            "prompt_template": CANDIDATE_PROMPT,
            "system_prompt": CANDIDATE_SYSTEM,
            "max_tokens": 512, "reasoning_effort": "off"}
        # Putting the four settings back gives the previous document, so
        # no other setting, node or connection moved.
        reverted = clone(after)
        for name in FOUR_SETTINGS:
            node_of(reverted, "nibbler_1")["parameters"][name] = \
                FULL_NODE["parameters"][name]
        assert canonical(reverted) == canonical(before)
        assert node_of(after, "nibbler_2") == node_of(before, "nibbler_2")
        assert after["connections"] == before["connections"]
        # The stored document is the designer's canonical form, and the
        # apply validated, packaged and deployed nothing.
        assert env.stored_json(2) == canonical(after)
        item = clone_item(env.version_item(2))
        assert item["validation_status"] == {"status": "none"}
        assert item["compiled_arch_keys"] == {}
        assert item["component_arn"] is None
        # The Baseline_Candidate follows the new version.
        baseline = env.baseline(session)
        assert baseline["baselineVersion"] == 2
        assert four_fields(baseline) == body["promptSet"]

    @pytest.mark.parametrize("node", [
        FULL_NODE, MINIMAL_NODE,
        with_parameters(MINIMAL_NODE, reasoning_effort="medium"),
    ], ids=["every_setting", "required_settings_only", "unusable_level"])
    def test_property_10_an_equal_prompt_set_gives_an_identical_document(
            self, env, node):
        """The Baseline_Candidate is the node's own Prompt_Set. Applying
        it leaves a setting the definition does not hold absent, and a
        level that only resolves to the default as it is."""
        session, _candidate = scored(env, node)
        status, body = env.apply(session)
        assert status == 200, body
        assert body["newVersion"] == 2
        assert env.stored_json(2) == env.stored_json(1)

    @pytest.mark.parametrize("level, written", [
        ("high", False), ("off", True), ("low", True), ("xhigh", True)])
    def test_property_10_an_absent_level_is_written_only_for_another_level(
            self, env, level, written):
        session, _candidate = scored(
            env, MINIMAL_NODE,
            prompt=MINIMAL_NODE["parameters"]["prompt_template"],
            reasoningEffort=level)
        status, body = env.apply(session)
        assert status == 200, body
        parameters = node_of(env.stored_definition(2),
                             "nibbler_2")["parameters"]
        assert ("reasoning_effort" in parameters) is written
        if written:
            assert parameters["reasoning_effort"] == level
        # The other three: the prompt as it was, no empty system prompt
        # introduced, and the Candidate's budget, which is the default.
        assert parameters["prompt_template"] == \
            MINIMAL_NODE["parameters"]["prompt_template"]
        assert "system_prompt" not in parameters
        assert parameters["max_tokens"] == REF_DEFAULT_MAX_TOKENS

    def test_property_10_a_node_switched_to_freeform_mode_is_refused(
            self, env):
        session, _candidate = scored(
            env, FULL_NODE, prompt=CANDIDATE_PROMPT, reasoningEffort="off")
        env.put_workflow([with_parameters(FULL_NODE, anomaly_mode=False)],
                         version=2, workflow_id=env.workflow_id)
        status, body = env.apply(session)
        assert status == 409, body
        assert body["error"]["code"] == "NODE_NOT_TUNABLE"
        assert body["error"]["message"] == (
            "Node 'nibbler_1' is not tunable in version 2: "
            + NOT_TUNABLE_ENDING)
        assert body["error"]["details"] == {
            "nodeId": "nibbler_1", "nodeType": NIBBLER,
            "anomaly_mode": False, "answer_format": None, "version": 2}
        # No version was saved.
        assert int(env.workflow_item()["latest_version"]) == 2
        assert env.version_item(3) is None


PATCH_TEXTS = st.text(max_size=24)


@st.composite
def patchable_nodes(draw):
    """A Nibbler node that holds each of its four settings or not, with a
    level that may be one the node only resolves."""
    parameters = {"base_url": NIBBLER_DEFAULT_BASE_URL,
                  "model": REF_DEFAULT_MODEL, "anomaly_mode": True,
                  "temperature": 0.2, "timeout_s": 20}
    if draw(st.booleans()):
        parameters["prompt_template"] = draw(PATCH_TEXTS)
    if draw(st.booleans()):
        parameters["system_prompt"] = draw(PATCH_TEXTS)
    if draw(st.booleans()):
        parameters["max_tokens"] = draw(st.integers(1, 200000))
    if draw(st.booleans()):
        parameters["reasoning_effort"] = draw(
            st.sampled_from(REF_LEVELS + ["medium", "", "HIGH"]))
    return {"id": "target", "type": NIBBLER, "position": {"x": 1, "y": 2},
            "parameters": parameters}


PATCH_PROMPT_SETS = st.fixed_dictionaries({
    "prompt": PATCH_TEXTS,
    "systemPrompt": PATCH_TEXTS,
    "maxTokens": st.one_of(st.none(), st.integers(1, 200000)),
    "reasoningEffort": st.one_of(st.none(), st.sampled_from(REF_LEVELS)),
})


@settings(max_examples=300, deadline=None)
@given(node=patchable_nodes(), prompt_set=PATCH_PROMPT_SETS)
def test_property_10_a_patch_changes_exactly_the_four_settings(
        tuning, node, prompt_set):
    """Feature: nibbler-workflow-tuning, Property 10: Applying changes
    exactly four settings. Validates: Requirements 8.1, 8.2, 8.3.

    For any Nibbler node and any Prompt_Set, the patched document differs
    from the previous one in the node's four settings only, carries the
    Prompt_Set there, and is the previous document when the Prompt_Set is
    the node's own."""
    document = {
        "schemaVersion": 1,
        "nodes": [clone(BEDROCK_NODE), clone(CAMERA_NODE),
                  clone(MINIMAL_NODE), node],
        "connections": [{"id": "c9",
                         "from": {"node": "cam_1", "port": "out"},
                         "to": {"node": "target", "port": "in"}}],
    }
    before = clone(document)
    patched = tuning.patch_prompt_set(document, "target", prompt_set)
    assert document == before, "the previous document was changed in place"
    assert without_four(patched, "target") == without_four(before, "target")

    old = node_of(before, "target")["parameters"]
    new = node_of(patched, "target")["parameters"]
    # The prompt and the system prompt carry the Candidate's text. An
    # empty text does not introduce a setting the node did not hold.
    for setting, field in (("prompt_template", "prompt"),
                           ("system_prompt", "systemPrompt")):
        if prompt_set[field] or setting in old:
            assert new[setting] == prompt_set[field]
        else:
            assert setting not in new
    # A Prompt_Set without a budget leaves the node's alone.
    if prompt_set["maxTokens"] is not None:
        assert new["max_tokens"] == prompt_set["maxTokens"]
    else:
        assert new.get("max_tokens", ABSENT) == old.get("max_tokens", ABSENT)
    # The level is written only when it differs from the level the node's
    # setting resolves to; either way a request then thinks at it.
    level = prompt_set["reasoningEffort"]
    if level is None or level == ref_level(old.get("reasoning_effort")):
        assert new.get("reasoning_effort", ABSENT) == \
            old.get("reasoning_effort", ABSENT)
    else:
        assert new["reasoning_effort"] == level
    if level is not None:
        assert ref_level(new.get("reasoning_effort")) == level

    # The node's own Prompt_Set, as the Baseline_Candidate holds it.
    own = {"prompt": old.get("prompt_template") or "",
           "systemPrompt": old.get("system_prompt") or "",
           "maxTokens": old.get("max_tokens"),
           "reasoningEffort": ref_level(old.get("reasoning_effort"))}
    assert tuning.prompt_set_of_node(node_of(before, "target")) == own
    unchanged = tuning.patch_prompt_set(document, "target", own)
    assert canonical(unchanged) == canonical(before)


# ==========================================================================
# 9. Property 11: nothing changes for the other node types
# ==========================================================================

#: What a response or a stored item of another node type must never hold.
NEW_KEYS = ("reasoningEffort", "reasoningEfforts", "defaultMaxTokens")


def assert_no_new_key(what, value):
    text = json.dumps(value)
    for key in NEW_KEYS:
        assert f'"{key}"' not in text, f"{what} holds {key}"


@pytest.mark.parametrize("node, mode", [(BEDROCK_NODE, "bedrock"),
                                        (LLM_NODE, "device")],
                         ids=["bedrock", "llm"])
def test_property_11_a_session_of_another_node_type_gains_no_key(
        env, node, mode):
    """Feature: nibbler-workflow-tuning, Property 11: Nothing changes for
    the other node types. Validates: Requirements 9.1.

    Through a whole session of a Bedrock node and of a local node, no
    response and no stored item holds a thinking level, the list of the
    levels or the Nibbler node's default budget; a level in a request body
    is ignored as any unknown field is; an empty ``maxTokens`` is 256."""
    session, _seeded = env.ready(node, [CAMERA_NODE])
    env.overview()
    # A level in the body, also one that no Nibbler node takes.
    candidate = env.candidate(session, prompt="Is the plate defective?",
                              reasoningEffort="xhigh")
    assert candidate["maxTokens"] == REF_OTHER_DEFAULT_MAX_TOKENS
    env.candidate(session, prompt="Is the plate whole?",
                  reasoning_effort="no such level")
    status, updated = env.update_candidate(
        session, candidate["candidateId"], reasoningEffort="off",
        systemPrompt="Answer as an inspector.")
    assert status == 200, updated
    assert env.preview(session, candidate["candidateId"])[0] == 200
    assert env.preview(session, "baseline")[0] == 200

    status, run = env.start_run(session, candidate["candidateId"])
    assert status == 202, run
    assert run["mode"] == mode
    item = env.run_item(session, run["runId"])
    assert item["promptSet"] == {
        "prompt": "Is the plate defective?",
        "systemPrompt": "Answer as an inspector.",
        "maxTokens": REF_OTHER_DEFAULT_MAX_TOKENS}
    assert "reasoning_effort" not in item["nodeParameters"]
    if mode == "device":
        _item, manifest = env.manifest(session, run["runId"])
        assert manifest["nodeType"] == LLM
        # As main writes it since the fix of the local node's score jobs:
        # the three fields, and two of them under the node's names too.
        assert manifest["promptSet"] == {
            **item["promptSet"],
            "system_prompt": "Answer as an inspector.",
            "max_tokens": REF_OTHER_DEFAULT_MAX_TOKENS}
        assert "reasoning_effort" not in manifest["nodeParameters"]
        assert_no_new_key("the manifest", manifest)
    else:
        assert [action["action"] for action in env.dispatched] == [
            "execute_score_run"]
    env.get_run(run["runId"])
    env.view(session)

    for method, resource, status, body in env.responses:
        assert_no_new_key(f"{method} {resource} ({status})", body)
    for stored in env.session_items(session):
        assert_no_new_key(f"the item {stored['sk']}", stored)


def test_property_11_the_refusal_without_a_device_is_unchanged_for_a_vlm_node(
        env):
    """Feature: nibbler-workflow-tuning, Property 11: Nothing changes for
    the other node types. Validates: Requirements 7.10, 9.1.

    A score run of a local VLM/LLM node without an eligible device is
    refused with the message it had before this feature, character for
    character, and with the details it had."""
    session, _seeded = env.ready(LLM_NODE, devices=())
    status, body = env.start_run(session, "baseline")
    assert status == 400, body
    assert body["error"]["code"] == "NO_ELIGIBLE_DEVICE"
    assert body["error"]["message"] == (
        "No device both exported samples for this node and reports the "
        "workflow, so a VLM score run cannot be executed")
    assert body["error"]["message"] == (
        NO_ELIGIBLE_DEVICE_MESSAGE.format(kind="VLM"))
    assert body["error"]["details"] == {
        "exported": ["dev-1"], "registered": [], "eligible": [],
        "ineligible": ["dev-1"]}
    assert not env.dispatched
    # No run slot is held: with a deployment the run starts.
    env.deploy(["dev-1"])
    assert env.start_run(session, "baseline")[0] == 202


@pytest.mark.parametrize("node, prompt_key", [(BEDROCK_NODE, "prompt"),
                                              (LLM_NODE, "prompt_template")],
                         ids=["bedrock", "llm"])
def test_property_11_apply_writes_three_settings_for_another_node_type(
        env, node, prompt_key):
    """Feature: nibbler-workflow-tuning, Property 11. Validates:
    Requirements 9.1. Apply writes the prompt, the system prompt and
    ``max_tokens`` of such a node, and no ``reasoning_effort``."""
    session, _seeded = env.ready(node, [CAMERA_NODE])
    candidate = env.candidate(session, prompt="Is the plate defective?",
                              systemPrompt="Answer as an inspector.",
                              maxTokens=384, reasoningEffort="off")
    env.seed_completed_run(session, node["id"], candidate["candidateId"])
    env.select(session, candidate["candidateId"])
    before = env.stored_definition(1)
    status, body = env.apply(session)
    assert status == 200, body
    assert body["promptSet"] == {
        "prompt": "Is the plate defective?",
        "systemPrompt": "Answer as an inspector.", "maxTokens": 384}
    assert_no_new_key("the apply response", body)
    after = env.stored_definition(2)
    parameters = node_of(after, node["id"])["parameters"]
    assert "reasoning_effort" not in parameters
    reverted = clone(after)
    for name in (prompt_key, "system_prompt", "max_tokens"):
        node_of(reverted, node["id"])["parameters"][name] = \
            node["parameters"][name]
    assert canonical(reverted) == canonical(before)


@pytest.mark.parametrize("node_type", [BEDROCK, LLM])
@pytest.mark.parametrize("level", ["off", "xhigh", "no such level", None,
                                   7], ids=repr)
def test_property_11_validation_ignores_a_level_for_another_node_type(
        tuning, node_type, level):
    """Feature: nibbler-workflow-tuning, Property 11. Validates:
    Requirements 9.1."""
    prompt_set = tuning.validate_prompt_set(
        {"prompt": "p", "reasoningEffort": level,
         "reasoning_effort": level}, node_type)
    assert prompt_set == {"prompt": "p", "systemPrompt": "",
                          "maxTokens": REF_OTHER_DEFAULT_MAX_TOKENS}


# The handler's rules for a node of another type, as they were before
# this feature, copied here so that the comparison does not move with the
# handler.

def old_prompt_key(node_type):
    return "prompt_template" if node_type == LLM else "prompt"


def old_model(node):
    parameters = node.get("parameters") or {}
    if node.get("type") == LLM:
        return parameters.get("modelName")
    return parameters.get("model")


def old_prompt_set(node):
    parameters = node.get("parameters") or {}
    return {"prompt": parameters.get(old_prompt_key(node.get("type"))) or "",
            "systemPrompt": parameters.get("system_prompt") or "",
            "maxTokens": parameters.get("max_tokens")}


def old_invocation_parameters(node, prompt_set):
    parameters = dict(node.get("parameters") or {})
    parameters[old_prompt_key(node.get("type"))] = \
        prompt_set.get("prompt") or ""
    parameters["system_prompt"] = prompt_set.get("systemPrompt") or ""
    if prompt_set.get("maxTokens") is not None:
        parameters["max_tokens"] = prompt_set["maxTokens"]
    return parameters


def old_fingerprint(node_type, prompt_set):
    return prompt_fingerprint({
        old_prompt_key(node_type): prompt_set.get("prompt") or "",
        "system_prompt": prompt_set.get("systemPrompt") or "",
        "max_tokens": prompt_set.get("maxTokens")})


def old_patch(document, node_id, prompt_set):
    patched = clone(document)
    for node in patched["nodes"]:
        if node.get("id") != node_id:
            continue
        parameters = node["parameters"]
        key = old_prompt_key(node.get("type"))
        prompt = prompt_set.get("prompt") or ""
        if prompt or key in parameters:
            parameters[key] = prompt
        system_prompt = prompt_set.get("systemPrompt") or ""
        if system_prompt or "system_prompt" in parameters:
            parameters["system_prompt"] = system_prompt
        if prompt_set.get("maxTokens") is not None:
            parameters["max_tokens"] = int(prompt_set["maxTokens"])
        break
    return patched


#: Node types other than the Nibbler node: the two older Inspection_Node
#: types, other catalog types, near misses and free text.
OTHER_NODE_TYPES = st.one_of(
    st.sampled_from([BEDROCK, LLM, "camera_source", "mqtt_publish",
                     "Nibbler_Inference", "nibbler_inference ", ""]),
    st.text(max_size=12),
).filter(lambda node_type: node_type != NIBBLER)

OTHER_SETTINGS = st.fixed_dictionaries({}, optional={
    "prompt": st.text(max_size=12),
    "prompt_template": st.text(max_size=12),
    "system_prompt": st.text(max_size=12),
    "max_tokens": st.integers(1, 4096),
    "reasoning_effort": st.sampled_from(REF_LEVELS + ["medium"]),
    "model": st.text(max_size=8),
    "modelName": st.text(max_size=8),
    "anomaly_mode": st.booleans(),
})

#: Prompt_Sets that may hold a thinking level, which only a Nibbler node's
#: has: the helpers must not read it for another node type.
ANY_PROMPT_SETS = st.fixed_dictionaries({
    "prompt": st.text(max_size=12),
    "systemPrompt": st.text(max_size=12),
    "maxTokens": st.one_of(st.none(), st.integers(1, 4096)),
}, optional={"reasoningEffort": st.one_of(st.none(),
                                          st.sampled_from(REF_LEVELS))})


@settings(max_examples=300, deadline=None)
@given(node_type=OTHER_NODE_TYPES, parameters=OTHER_SETTINGS,
       prompt_set=ANY_PROMPT_SETS)
def test_property_11_the_helpers_keep_their_rules_for_other_node_types(
        tuning, node_type, parameters, prompt_set):
    """Feature: nibbler-workflow-tuning, Property 11: Nothing changes for
    the other node types. Validates: Requirements 9.1.

    For any node type but ``nibbler_inference``, each function this
    feature changed returns what its rule of before returns."""
    node = {"id": "n1", "type": node_type, "parameters": parameters}
    assert tuning.prompt_key_for(node_type) == old_prompt_key(node_type)
    assert tuning.node_model(node) == old_model(node)
    assert tuning.prompt_set_of_node(node) == old_prompt_set(node)
    assert tuning.invocation_parameters(node, prompt_set) == \
        old_invocation_parameters(node, prompt_set)
    assert tuning.candidate_fingerprint(node_type, prompt_set) == \
        old_fingerprint(node_type, prompt_set)
    document = {"schemaVersion": 1, "nodes": [node], "connections": []}
    assert tuning.patch_prompt_set(document, "n1", prompt_set) == \
        old_patch(document, "n1", prompt_set)

    three = {name: prompt_set[name]
             for name in ("prompt", "systemPrompt", "maxTokens")}
    assert tuning.add_reasoning_effort(
        dict(three), node_type, {"reasoningEffort": "xhigh"}) == three
    assert set(tuning.node_view(node)) == {
        "nodeId", "nodeType", "model", "parameters", "promptSet",
        "maxTokensBounds"}
    stored = {"candidateId": "c1", "name": "A candidate", **three}
    assert "reasoningEffort" not in tuning.candidate_summary(stored)


# ==========================================================================
# 10. Property 8, Portal side: the key appears nowhere
# ==========================================================================

#: Obvious dummy values, each of a form no fixed text of the Portal holds.
DUMMY_KEYS = [
    "dummy-nibbler-key-for-tests-only",
    'dummy key with "quotes", a \\ and {braces}',
    "dummy-" + "0123456789abcdef" * 16,
]


def key_forms(key):
    """The key as it is and as a JSON document would hold it."""
    return {key, json.dumps(key)[1:-1]}


@pytest.mark.parametrize("key", DUMMY_KEYS,
                         ids=["plain", "json_specials", "long"])
def test_property_8_the_portal_never_holds_the_key(env, tmp_path, caplog,
                                                   key):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere (Portal side). Validates: Requirements 7.6, 11.1.

    The node's ``api_key_file`` names a file that holds a key, as it does
    on a device. Through a whole session, from the overview to a score
    run, its early stop and an apply, the path is where the design says
    it is, and the key is in no response, no item of the Portal's tables,
    no manifest, no shadow document, no stored definition and no log
    line: the Portal does not read the file."""
    key_file = tmp_path / "api_key"
    key_file.write_text(key + "\n", encoding="utf-8")
    node = with_parameters(FULL_NODE, api_key_file=str(key_file))
    caplog.set_level(logging.INFO)

    session, seeded = env.ready(node, [CAMERA_NODE], [CONNECTION])
    env.overview()
    view = env.view(session)
    assert view["node"]["parameters"]["api_key_file"] == str(key_file)
    candidate = env.candidate(session, prompt=CANDIDATE_PROMPT,
                              systemPrompt=CANDIDATE_SYSTEM,
                              maxTokens=512, reasoningEffort="low")
    assert env.preview(session, candidate["candidateId"])[0] == 200
    env.samples(session)

    # A run that the device ends by the Early_Stop, then one it completes.
    status, run = env.start_run(session, candidate["candidateId"])
    assert status == 202, run
    item, manifest = env.manifest(session, run["runId"])
    assert manifest["nodeParameters"]["api_key_file"] == str(key_file)
    env.iot.report("dev-1", item["jobId"], {
        "status": "failed", "done": 0, "total": 2,
        "error": EARLY_STOP_REASON + CONNECT_FAILURE,
        "updatedAt": int(time.time())})
    assert env.step()["status"] == "failed"
    run_id = env.complete_run(session, candidate["candidateId"], seeded)
    env.get_run(run_id)
    env.outcomes(run_id)
    env.select(session, candidate["candidateId"])
    status, applied = env.apply(session)
    assert status == 200, applied
    assert node_of(env.stored_definition(2), "nibbler_1")["parameters"][
        "api_key_file"] == str(key_file)

    manifests = [
        env.s3.get_object(Bucket=SAMPLE_BUCKET, Key=entry["Key"])[
            "Body"].read().decode("utf-8")
        for entry in env.s3.list_objects_v2(
            Bucket=SAMPLE_BUCKET, Prefix=JOBS_PREFIX).get("Contents", [])]
    assert len(manifests) >= 2
    places = {
        "a response": json.dumps(env.responses),
        "the tuning table": json.dumps(env.tuning_items()),
        "a manifest": "\n".join(manifests),
        "a shadow document": json.dumps(
            [env.iot.updates, list(env.iot.shadows.values())]),
        "a stored definition": env.stored_json(1) + env.stored_json(2),
        "the audit log": json.dumps(env.audit_events()),
        "a log line": caplog.text,
    }
    # The path travels with the node's settings ...
    for place in ("a response", "the tuning table", "a manifest",
                  "a stored definition"):
        assert str(key_file) in places[place], f"{place} lacks the path"
    # ... and the key is nowhere.
    for place, text in places.items():
        for form in key_forms(key):
            assert form not in text, f"{place} holds the key"


# ==========================================================================
# 11. Property 13: one fingerprint for one request (the Baseline_Candidate)
# ==========================================================================

@pytest.mark.parametrize("node", [
    FULL_NODE, MINIMAL_NODE,
    with_parameters(MINIMAL_NODE, reasoning_effort="medium",
                    max_tokens="512", system_prompt="   "),
], ids=["every_setting", "required_settings_only", "unusable_settings"])
def test_property_13_the_baseline_fingerprint_is_the_nibbler_fingerprint(
        env, node):
    """Feature: nibbler-workflow-tuning, Property 13: One fingerprint for
    one request. Validates: Requirements 4.4.

    The session's baseline fingerprint is what a device computes from the
    node's settings, as the registration holds them (the Backfill) and as
    a compiled binding holds them (the live export), and it is the digest
    over the four fields as a request carries them."""
    env.put_workflow([node])
    status, body = env.create_session(node["id"])
    assert status == 201, body
    fingerprint = body["session"]["baselineFingerprint"]
    parameters = node["parameters"]
    assert fingerprint == nibbler_prompt_fingerprint(parameters)
    assert fingerprint == nibbler_prompt_fingerprint(
        {**CATALOG_DEFAULTS, **parameters})
    assert fingerprint == ref_fingerprint(
        parameters.get("prompt_template"), parameters.get("system_prompt"),
        parameters.get("max_tokens"), parameters.get("reasoning_effort"))
    session = body["session"]["sessionId"]
    assert env.baseline(session)["fingerprint"] == fingerprint
    # It is not the three-field fingerprint of the other node types.
    assert fingerprint != prompt_fingerprint(parameters)


def test_property_13_a_sample_of_the_deployed_prompt_set_is_not_flagged(
        env):
    """Feature: nibbler-workflow-tuning, Property 13. Validates:
    Requirements 4.4. A sample that a device exported live or backfilled
    under the node's Prompt_Set is not a "different prompt"; one that was
    exported under another thinking level is."""
    parameters = MINIMAL_NODE["parameters"]
    env.put_workflow([MINIMAL_NODE])
    live = env.seed_sample(
        MINIMAL_NODE, "live", fingerprint=nibbler_prompt_fingerprint(
            {**CATALOG_DEFAULTS, **parameters}))
    backfilled = env.seed_sample(
        MINIMAL_NODE, "backfill", source="backfill",
        fingerprint=nibbler_prompt_fingerprint(parameters))
    other = env.seed_sample(
        MINIMAL_NODE, "other", fingerprint=nibbler_prompt_fingerprint(
            {**parameters, "reasoning_effort": "off"}))
    session = env.session_id("nibbler_2")
    flags = {sample["sampleId"]: sample["differentPrompt"]
             for sample in env.samples(session)}
    assert flags == {live["sampleId"]: False,
                     backfilled["sampleId"]: False,
                     other["sampleId"]: True}


def test_property_13_candidates_of_one_request_share_a_fingerprint(env):
    """Feature: nibbler-workflow-tuning, Property 13. Validates:
    Requirements 4.4. A Candidate that names the defaults a node leaves
    out has the node's fingerprint; another level or budget has not."""
    env.put_workflow([MINIMAL_NODE])
    session = env.session_id("nibbler_2")
    baseline = env.baseline(session)["fingerprint"]
    template = MINIMAL_NODE["parameters"]["prompt_template"]
    same = env.candidate(session, prompt=template, systemPrompt="",
                         maxTokens=REF_DEFAULT_MAX_TOKENS,
                         reasoningEffort=REF_DEFAULT_LEVEL)
    assert same["fingerprint"] == baseline
    blank = env.candidate(session, prompt=template, systemPrompt="  \n")
    assert blank["fingerprint"] == baseline
    for fields in ({"reasoningEffort": "off"}, {"maxTokens": 512},
                   {"systemPrompt": "Answer as an inspector."},
                   {"prompt": template + " Look closely."}):
        other = env.candidate(session, **{"prompt": template, **fields})
        assert other["fingerprint"] != baseline, fields


RAW_PROMPTS = st.one_of(st.just(ABSENT), st.none(), st.text(max_size=30))
RAW_SYSTEMS = st.one_of(st.just(ABSENT), st.none(),
                        st.sampled_from(["", " ", "\n\t"]),
                        st.text(max_size=30))
RAW_BUDGETS = st.one_of(
    st.just(ABSENT), st.none(), st.integers(1, 200000),
    st.integers(1, 4096).map(float),
    st.sampled_from([0, -3, 1.5, "512", True, False, float("inf")]))
RAW_LEVELS = st.one_of(
    st.just(ABSENT), st.none(), st.sampled_from(REF_LEVELS),
    st.sampled_from(["medium", "", "HIGH", " high", 3, True]))


@st.composite
def nibbler_settings(draw):
    """The four settings of a Nibbler node as a definition may hold them:
    absent, null, usable or unusable."""
    parameters = {"model": REF_DEFAULT_MODEL, "anomaly_mode": True}
    for name, values in (("prompt_template", RAW_PROMPTS),
                         ("system_prompt", RAW_SYSTEMS),
                         ("max_tokens", RAW_BUDGETS),
                         ("reasoning_effort", RAW_LEVELS)):
        value = draw(values)
        if value is not ABSENT:
            parameters[name] = value
    return parameters


@settings(max_examples=300, deadline=None)
@given(parameters=nibbler_settings())
def test_property_13_the_portal_and_a_device_compute_one_fingerprint(
        tuning, parameters):
    """Feature: nibbler-workflow-tuning, Property 13: One fingerprint for
    one request. Validates: Requirements 4.4.

    For any settings of a Nibbler node, the fingerprint of the Portal's
    Baseline_Candidate equals the fingerprint a device computes from the
    registration's parameters (the Backfill) and from a compiled binding's
    parameters (the live export), whatever the definition leaves out or
    holds in a form a request cannot use."""
    node = {"id": "n1", "type": NIBBLER, "parameters": parameters}
    portal = tuning.candidate_fingerprint(
        NIBBLER, tuning.prompt_set_of_node(node))
    assert portal == nibbler_prompt_fingerprint(parameters)
    assert portal == nibbler_prompt_fingerprint(
        {**CATALOG_DEFAULTS, **parameters})
    assert portal == ref_fingerprint(
        parameters.get("prompt_template"), parameters.get("system_prompt"),
        parameters.get("max_tokens"), parameters.get("reasoning_effort"))


#: Small domains, so that two drawn Prompt_Sets often make one request.
CANDIDATE_PROMPT_SETS = st.fixed_dictionaries({
    "prompt": st.sampled_from(["Is it whole?", "Is it bent?"]),
    "systemPrompt": st.sampled_from(["", "  ", "Be terse."]),
    "maxTokens": st.sampled_from([None, 1024, 1024.0, 512]),
    "reasoningEffort": st.sampled_from([None, "high", "off", "medium"]),
})


def request_fields(prompt_set):
    """The four fields of a Prompt_Set as a request carries them."""
    return (str(prompt_set["prompt"] or ""),
            ref_system(prompt_set["systemPrompt"]),
            ref_max_tokens(prompt_set["maxTokens"]),
            ref_level(prompt_set["reasoningEffort"]))


@settings(max_examples=300, deadline=None)
@given(first=CANDIDATE_PROMPT_SETS, second=CANDIDATE_PROMPT_SETS)
def test_property_13_one_fingerprint_exactly_when_the_requests_agree(
        tuning, first, second):
    """Feature: nibbler-workflow-tuning, Property 13. Validates:
    Requirements 4.4. Two Prompt_Sets have one fingerprint exactly when
    their prompt, their normalized system prompt, their resolved
    ``max_tokens`` and their resolved thinking level are equal."""
    same = request_fields(first) == request_fields(second)
    assert (tuning.candidate_fingerprint(NIBBLER, first)
            == tuning.candidate_fingerprint(NIBBLER, second)) is same


# ==========================================================================
# 12. The parity fixture: the manifest the Portal writes, for the device
# ==========================================================================

PARITY_FIXTURE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "fixtures",
    "nibbler_tuning_job_parity.json")
PARITY_SWITCH = "DDA_WRITE_NIBBLER_TUNING_PARITY_FIXTURE"

#: Fixed identifiers, so that the published document does not change from
#: one run to the next.
PARITY_SESSION = "session-parity"
PARITY_RUN = "run-parity"
PARITY_JOB = "job-parity"
PARITY_WORKFLOW = "workflow-parity"
PARITY_REPEATS = 2

#: Two node definitions, each with two Candidates that differ in the
#: thinking level, as the bodies a client sends to create them.
PARITY_CASES = [
    {"name": "every_setting", "node": FULL_NODE, "candidates": [
        {"name": "thinking_off",
         "body": {"prompt": CANDIDATE_PROMPT,
                  "systemPrompt": CANDIDATE_SYSTEM,
                  "maxTokens": 512, "reasoningEffort": "off"}},
        {"name": "thinking_xhigh",
         "body": {"prompt": CANDIDATE_PROMPT, "systemPrompt": "",
                  "maxTokens": 4096, "reasoningEffort": "xhigh"}},
    ]},
    {"name": "required_settings_only", "node": MINIMAL_NODE, "candidates": [
        # The node's own prompt and nothing else: the Tuning_API fills in
        # the defaults, which the node's definition leaves out.
        {"name": "defaults_named",
         "body": {"prompt": MINIMAL_NODE["parameters"]["prompt_template"]}},
        {"name": "thinking_low",
         "body": {"prompt": CANDIDATE_PROMPT,
                  "systemPrompt": CANDIDATE_SYSTEM,
                  "maxTokens": 256, "reasoningEffort": "low"}},
    ]},
]


def parity_samples(node_id):
    """Two indexed samples as a Score_Run hands them to the manifest: one
    with a reference picture, one without, each with the value its
    template's placeholder reads."""
    base = f"{SAMPLES_PREFIX}{PARITY_WORKFLOW}/{node_id}/device-1/"
    return [
        {"sampleId": "device-1/exec-0001",
         "inputKey": base + "exec-0001.input.jpg",
         "referenceKey": base + "exec-0001.reference.jpg",
         "label": "OK",
         "sidecar": {"metadataSnippet": {"part_id": "A-17"}}},
        {"sampleId": "device-1/exec-0002",
         "inputKey": base + "exec-0002.input.jpg",
         "referenceKey": None,
         "label": "NOK",
         "sidecar": {"metadataSnippet": {"part_id": "B-04"}}},
    ]


def derive_parity_fixture(module):
    """The fixture document, from the handler's own functions: what
    ``create_candidate`` stores for each body, its fingerprint, and the
    manifest a score run of it writes."""
    cases = []
    for case in PARITY_CASES:
        node = clone(case["node"])
        candidates = []
        for candidate in case["candidates"]:
            prompt_set = module.validate_prompt_set(
                clone(candidate["body"]), node["type"])
            manifest = module.build_job_manifest(
                {"sessionId": PARITY_SESSION, "workflowId": PARITY_WORKFLOW,
                 "nodeId": node["id"]},
                {"runId": PARITY_RUN, "jobId": PARITY_JOB,
                 "nodeType": node["type"],
                 "nodeParameters": clone(node["parameters"]),
                 "promptSet": prompt_set, "repeats": PARITY_REPEATS},
                parity_samples(node["id"]))
            candidates.append({
                "name": candidate["name"],
                "promptSet": prompt_set,
                "fingerprint": module.candidate_fingerprint(
                    node["type"], prompt_set),
                "manifest": manifest,
            })
        cases.append({"name": case["name"], "node": node,
                      "candidates": candidates})
    return {
        "feature": "nibbler-workflow-tuning",
        "generatedBy": "edge-cv-portal/backend/tests/test_tuning_nibbler.py",
        "regenerateWith": (
            PARITY_SWITCH + "=1 python -m pytest "
            "tests/test_tuning_nibbler.py"),
        "consumedBy": [
            "edge-cv-portal/backend/tests/test_tuning_nibbler.py",
            "test/backend-test/workflow_engine/"
            "test_nibbler_tuning_job_runner.py",
        ],
        "cases": cases,
    }


def serialize_fixture(document):
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def load_parity_fixture():
    assert os.path.exists(PARITY_FIXTURE_PATH), (
        f"missing fixture {PARITY_FIXTURE_PATH}; write it with "
        f"{PARITY_SWITCH}=1")
    with open(PARITY_FIXTURE_PATH, "r", encoding="utf-8") as handle:
        return json.load(handle)


def named(entries, name):
    return [entry for entry in entries if entry["name"] == name][0]


def test_the_published_parity_fixture_is_what_the_handler_derives(tuning):
    """The fixture on disk is exactly the derived document. The device's
    score-job test reads the file, so the two may not drift apart."""
    serialized = serialize_fixture(derive_parity_fixture(tuning))
    if os.environ.get(PARITY_SWITCH) == "1":
        with open(PARITY_FIXTURE_PATH, "w", encoding="utf-8") as handle:
            handle.write(serialized)
    assert os.path.exists(PARITY_FIXTURE_PATH), (
        f"missing fixture {PARITY_FIXTURE_PATH}; write it with "
        f"{PARITY_SWITCH}=1")
    with open(PARITY_FIXTURE_PATH, "r", encoding="utf-8") as handle:
        on_disk = handle.read()
    assert on_disk == serialized, (
        "the published parity fixture differs from what the handler "
        f"derives; regenerate it with {PARITY_SWITCH}=1, review the diff "
        "and run the device's score-job test")


def test_the_parity_fixture_holds_what_the_device_test_needs():
    """The shape the device's test relies on, and what the file may not
    hold: an address other than the node's default, or a key."""
    document = load_parity_fixture()
    assert set(document) == {"feature", "generatedBy", "regenerateWith",
                             "consumedBy", "cases"}
    cases = document["cases"]
    assert [case["name"] for case in cases] == [
        "every_setting", "required_settings_only"]
    settings_of_the_node = {parameter.name for parameter
                            in get_node_type(NIBBLER).parameters}
    assert set(cases[0]["node"]["parameters"]) == settings_of_the_node
    required = {parameter.name for parameter
                in get_node_type(NIBBLER).parameters if parameter.required}
    assert set(cases[1]["node"]["parameters"]) == required | {
        "anomaly_mode"}

    for case in cases:
        candidates = case["candidates"]
        assert len(candidates) == 2
        assert candidates[0]["promptSet"]["reasoningEffort"] != \
            candidates[1]["promptSet"]["reasoningEffort"]
        for candidate in candidates:
            assert set(candidate) == {"name", "promptSet", "fingerprint",
                                      "manifest"}
            assert set(candidate["promptSet"]) == set(FOUR_FIELDS)
            manifest = candidate["manifest"]
            assert set(manifest) == REF_MANIFEST_KEYS
            assert manifest["nodeType"] == NIBBLER
            assert manifest["nodeId"] == case["node"]["id"]
            assert len(manifest["samples"]) == 2
            # The manifest's settings resolve to the Candidate's four
            # fields: a device that has the node registered as the
            # manifest names it computes the Candidate's fingerprint.
            assert nibbler_prompt_fingerprint(
                manifest["nodeParameters"]) == candidate["fingerprint"]
            assert four_fields(manifest["promptSet"]) == \
                candidate["promptSet"]

    # The Candidate that names the defaults a node leaves out has the
    # fingerprint of the node's own Prompt_Set (Property 13).
    assert named(cases[1]["candidates"], "defaults_named")["fingerprint"] \
        == nibbler_prompt_fingerprint(MINIMAL_NODE["parameters"])

    text = serialize_fixture(document)
    # No address but the node's default, the catalog's example path as
    # the key file and no key.
    assert text.count("://") == text.count(NIBBLER_DEFAULT_BASE_URL) > 0
    assert cases[0]["node"]["parameters"]["api_key_file"] == REF_KEY_FILE
    assert "api_key_file" not in cases[1]["node"]["parameters"]
    for word in ("Bearer", "Authorization"):
        assert word not in text


@pytest.mark.parametrize("case_name, candidate_name", [
    (case["name"], candidate["name"])
    for case in PARITY_CASES for candidate in case["candidates"]])
def test_a_started_run_writes_the_manifest_of_the_parity_fixture(
        env, case_name, candidate_name):
    """A score run started through the API, for the fixture's node and
    Candidate, writes the fixture's manifest members: the device's test
    replays what the Tuning_API really delivers."""
    case = named(load_parity_fixture()["cases"], case_name)
    expected = named(case["candidates"], candidate_name)
    body = named(named(PARITY_CASES, case_name)["candidates"],
                 candidate_name)["body"]

    session, _seeded = env.ready(case["node"])
    status, created = env.create_candidate(session, name=candidate_name,
                                           **body)
    assert status == 201, created
    assert four_fields(created["candidate"]) == expected["promptSet"]
    assert created["candidate"]["fingerprint"] == expected["fingerprint"]

    status, run = env.start_run(session,
                                created["candidate"]["candidateId"],
                                repeats=PARITY_REPEATS)
    assert status == 202, run
    _item, manifest = env.manifest(session, run["runId"])
    assert set(manifest) == set(expected["manifest"])
    for member in ("schemaVersion", "nodeId", "nodeType", "nodeParameters",
                   "promptSet", "repeats"):
        assert manifest[member] == expected["manifest"][member], member
    # The samples are this run's own, with the members of the fixture's.
    assert [set(entry) for entry in manifest["samples"]] == [
        set(entry) for entry in expected["manifest"]["samples"]]
