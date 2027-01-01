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
"""Device tests of the Device_Score_Job of a ``nibbler_inference`` node
(spec nibbler-workflow-tuning, task 4.5).

The real ``JobRunner`` runs a manifest of node type ``nibbler_inference``
with the node's own HTTP transport against a local stand-in for the
Nibbler API (``nibbler_stand_in.py``). S3 and the shadow are the fakes
of ``test_tuning_job_runner_unit.py``: a dict-backed S3 client that
checks ``ExpectedBucketOwner``, and a shadow accessor with IoT's merge
rule. A job runs on the calling thread through ``run_job``, the worker's
own entry, so a test reads its batches and reports as soon as it
returns; one test delivers a job on the shadow and lets the worker run
it. A job runs on a device that has the manifest's node registered,
unless a test names another registration or none. Nothing here needs a
Nibbler server, AWS, the network or a GPU, and every key is an obvious
dummy value.

- **Property 4: Replay equals run.** The request of a replay is the
  request of a processor run with the same settings and frames, also
  for a definition that leaves settings out.
- **Property 5: The replay's settings are layered in one order.** The
  defaults of the node's catalog descriptor, then the manifest's
  settings without the server address, the model and the key file,
  then the registered ones, then the Candidate's four fields in either
  spelling, then ``anomaly_mode`` true. The three settings are the
  registered node's alone, and a job on a device that has not
  registered the node fails before it sends a request. The
  registration is one that the device runs: over a device database,
  also one that the device's own watcher writes, a registration of
  another status names nothing. The reason of a device that runs none
  of the workflow's versions says first what to do and names the
  newest three, and a device whose versions were all removed is one
  that has not registered the node.
- **Property 6: Every failure is one outcome with the node's reason,
  and the job completes.** Each row of the design's replay table, and
  any sequence of server behaviours.
- **Property 7: Progress is reported within the silence limit**, with a
  fake clock.
- **Property 8: The key appears nowhere** (the score job). The key is
  in no outcome batch, shadow report or log line, and a raw answer that
  repeats it is recorded with ``***``.
- **Property 11: Nothing changes for the other node types** (the
  Job_Runner). A manifest without a node type and one for
  ``llm_inference`` go to the local node's invoker.
- **Property 12: The early stop.** Five failures to connect in a row
  end the job as failed, with the five outcomes written and no request
  after them.
- **Property 13: One fingerprint for one request**, over the parity
  fixture ``edge-cv-portal/backend/tests/fixtures/
  nibbler_tuning_job_parity.json``, which the Portal's lane writes: the
  manifest the Portal wrote resolves to the Candidate's four fields,
  and the fingerprint of the resolved settings is the Candidate's.
"""
import copy
import dataclasses
import inspect
import json
import logging
import os
import pathlib
import shutil
import socket
import tempfile
import types
import uuid
from contextlib import contextmanager

import pytest
from hypothesis import HealthCheck, assume, example, given, settings
from hypothesis import strategies as st

import workflow_engine_test_utils  # noqa: F401 - sets COMPONENT_WORK_PATH

from nibbler_stand_in import MISTRAL_MODEL, QWEN_MODEL, NibblerStandIn
from test_nibbler_inference_processor import (  # noqa: F401 - fixtures
    DUMMY_KEY,
    VERDICT_ANSWER,
    decoded_size,
    http_error,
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
from test_nibbler_tuning_sample_export import (
    DIGIT_KEY,
    PICTURE,
    REFERENCE,
    compiled_document,
    confidence_answer,
    log_text,
    recorded_logs,
)
from test_tuning_job_runner_unit import (
    CONFIG,
    JOB_ID,
    PREFIX,
    RUN_ID,
    SESSION_ID,
    THING_NAME,
    FakeS3,
    FakeShadow,
    RecordingInvoker,
    batches,
    no_registrations,
)
from workflow_engine_test_utils import (
    DEVICE_ARCH,
    VALID_MANIFEST,
    make_session_factory,
    make_watcher,
    write_artifact_set,
)

from workflow_engine import watcher as watcher_module
from workflow_engine.models import WorkflowRegistration
from workflow_engine.nibbler_inference import (
    METADATA_SECTION,
    NibblerInferenceProcessor,
    _default_nibbler_invoker,
)
from workflow_engine.tuning.job_runner import (
    NIBBLER_JOB_REPORT_INTERVAL_SEC,
    NIBBLER_MAX_CONSECUTIVE_CONNECT_FAILURES,
    OUTCOME_BATCH_SIZE,
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    JobManifest,
    JobRunner,
    manifest_key,
    outcomes_key,
)
from workflow_engine.vendor.workflow_core.anomaly_invocation import (
    ANOMALY_INSTRUCTION_SEPARATOR,
    BEDROCK_JSON_INSTRUCTION,
)
from workflow_engine.vendor.workflow_core.catalog import get_node_type
from workflow_engine.vendor.workflow_core.nibbler_invocation import (
    NIBBLER_DEFAULT_BASE_URL,
    NIBBLER_DEFAULT_MODEL,
    NIBBLER_REASONING_EFFORT_WIRE,
    NIBBLER_REASONING_EFFORTS,
    nibbler_prompt_fingerprint,
)

FIXTURE_NAME = "nibbler_tuning_job_parity.json"

WORKFLOW_ID = "wf-nibbler"
NODE_ID = "nibbler_1"
NODE_TYPE = "nibbler_inference"

JOB_LOGGER = "workflow_engine.tuning.job_runner"

#: The prompt of the node as it is deployed, and the Candidate's. They
#: differ, so a request shows which of the two a replay sent.
DEPLOYED_PROMPT = "The deployed prompt for part {part_id}."
CANDIDATE_PROMPT = "Is part {part_id} whole?"

INSTRUCTION = ANOMALY_INSTRUCTION_SEPARATOR + BEDROCK_JSON_INSTRUCTION

VERDICT_TRUE = VERDICT_ANSWER
VERDICT_FALSE = '{"is_anomalous": false, "confidence": 0.12}'
NO_VERDICT_ANSWER = "The part looks fine to me."

#: The four fields of a Candidate: the node's setting name and the name
#: the Portal's Tuning_API keeps the field under.
FIELDS = (
    ("prompt_template", "prompt"),
    ("system_prompt", "systemPrompt"),
    ("max_tokens", "maxTokens"),
    ("reasoning_effort", "reasoningEffort"),
)

#: The reason of a job that the early stop ended, before the last
#: failure's own reason.
STOPPED = (
    "stopped after 5 consecutive failures to connect to the Nibbler "
    "server; the last one: ")

#: The three settings that name the Nibbler server and its key. A job
#: takes them from the device's registration of the node and never from
#: the manifest.
REGISTERED_ONLY = ("base_url", "model", "api_key_file")

#: The default of each of the node's 13 settings, as its catalog
#: descriptor declares it. The compiler lays these under a node's own
#: values when it makes the binding of a run, and a replay starts from
#: them. The address and the model are named by the request builder's
#: constants, so that this file writes no address.
NODE_DEFAULTS = {
    "base_url": NIBBLER_DEFAULT_BASE_URL,
    "model": NIBBLER_DEFAULT_MODEL,
    "api_key_file": "",
    "prompt_template": None,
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

#: The reason of a job for a node that the device has not registered.
NOT_REGISTERED = (
    "node '{node}' of workflow '{workflow}' is not registered on this device "
    "as a Nibbler Inference node in anomaly mode. A score job takes the "
    "server address, the model and the key file from the device's "
    "registration of the node, so the job sent no request. Deploy the "
    "workflow version that holds the node to this device and start the "
    "score run again.")

#: The reason of a job on a device that holds registrations of the
#: workflow, runs none of them and has not removed all of them. It
#: begins with what to do. ``{versions}`` names the newest three of
#: them with their status, and the number of the others.
NONE_THAT_RUNS = (
    "Deploy a version of workflow '{workflow}' that holds node '{node}' "
    "and that this device can run, and start the score run again. The "
    "node is in no registration that this device runs: the device holds "
    "the workflow as {versions}. A score job takes the server address, "
    "the model and the key file from the registration of the node that "
    "the device runs, so the job sent no request.")

#: The reason of a job on a device whose registrations cannot be read.
#: ``{error}`` is the class of what the read raised.
NOT_READABLE = (
    "could not read this device's registrations of workflow '{workflow}' "
    "({error}), so the job for node '{node}' has no server address, model "
    "or key file and sent no request")

#: What a scripted transport does with one call.
SERVER_BEHAVIOURS = (
    "verdict_true", "verdict_false", "no_verdict", "refused",
    "no_answer_in_time", "closed_connection", "http_500",
    "not_a_chat_completion", "another_model", "tokens_used_up",
)

#: The time a scripted transport gives the server where a test wants no
#: answer in time. The stand-in then holds its answer back far longer.
SHORT_TIMEOUT_S = 0.01


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def node_settings(base_url, **settings_of_the_node):
    """The settings of the Nibbler node as a definition holds them, with
    the deployed prompt."""
    parameters = {
        "base_url": base_url,
        "model": QWEN_MODEL,
        "prompt_template": DEPLOYED_PROMPT,
        "anomaly_mode": True,
    }
    parameters.update(settings_of_the_node)
    return parameters


def candidate(prompt=CANDIDATE_PROMPT, system_prompt="", max_tokens=1024,
              reasoning_effort="high"):
    """A Candidate's Prompt_Set as the Portal writes it into a manifest:
    the four fields under the Tuning_API's names, and the system prompt
    and the token budget under the node's names as well."""
    prompt_set = {
        "prompt": prompt,
        "systemPrompt": system_prompt,
        "maxTokens": max_tokens,
        "reasoningEffort": reasoning_effort,
        "system_prompt": system_prompt,
    }
    if max_tokens is not None:
        prompt_set["max_tokens"] = max_tokens
    return prompt_set


def job(parameters, prompt_set=None, sample_count=1, repeats=1,
        labels=("NOK",), with_reference=False, **members):
    """A manifest document of a job for the Nibbler node and the S3
    objects its samples read: ``(document, objects)``.

    ``nodeParameters`` are ``parameters`` as they are given. The Portal
    lays the Candidate over them as well; here they keep the deployed
    values, so that a Candidate's field can only reach a request from
    ``promptSet``."""
    objects = {}
    samples = []
    for index in range(sample_count):
        sample_id = "{0}/exec-{1:04d}".format(THING_NAME, index)
        base = "{0}{1}/{2}/{3}".format(PREFIX, WORKFLOW_ID, NODE_ID, sample_id)
        objects[base + ".input.jpg"] = jpeg_bytes(
            64, 48, (20 * index % 240, 30, 30))
        entry = {
            "sampleId": sample_id,
            "inputKey": base + ".input.jpg",
            "label": labels[index % len(labels)],
            "metadataSnippet": {"part_id": "P-{0}".format(index)},
        }
        if with_reference:
            objects[base + ".reference.jpg"] = REFERENCE
            entry["referenceKey"] = base + ".reference.jpg"
        samples.append(entry)
    document = {
        "schemaVersion": 1,
        "jobId": JOB_ID,
        "sessionId": SESSION_ID,
        "runId": RUN_ID,
        "workflowId": WORKFLOW_ID,
        "nodeId": NODE_ID,
        "nodeType": NODE_TYPE,
        "nodeParameters": dict(parameters),
        "promptSet": dict(candidate() if prompt_set is None else prompt_set),
        "repeats": repeats,
        "samples": samples,
    }
    document.update(members)
    return document, objects


def run_job(document, objects, **keywords):
    """Run the job of ``document`` to its end on the calling thread, as
    the runner's worker does: ``(s3, shadow)``. The job runs on the
    device of :func:`device_of`: one that has the manifest's node
    registered, unless ``session_factory`` names another device."""
    objects = dict(objects)
    key = manifest_key(PREFIX, document.get("jobId") or JOB_ID)
    objects[key] = json.dumps(document).encode("utf-8")
    s3 = keywords.pop("s3", None) or FakeS3(objects)
    s3.objects.update(objects)
    shadow = keywords.pop("shadow", None) or FakeShadow({JOB_ID: {}})
    keywords.setdefault("backoff_base_seconds", 0.0)
    keywords.setdefault("sleep", lambda _seconds: None)
    with device_of(document, keywords.pop("session_factory", None)) as device:
        runner = JobRunner(
            CONFIG, shadow_accessor=shadow, s3_factory=lambda: s3,
            thing_name=THING_NAME, session_factory=device, **keywords)
        runner.run_job(JOB_ID, {"manifestKey": key})
    return s3, shadow


def outcomes_of(s3, session_id=SESSION_ID, run_id=RUN_ID):
    """Every outcome the job wrote, in batch order."""
    return [outcome for batch in batches(s3, session_id, run_id)
            for outcome in batch["outcomes"]]


def resolved_settings(document, session_factory=None):
    """The settings the runner resolves for ``document`` on the device of
    :func:`device_of`."""
    with device_of(document, session_factory) as device:
        runner = JobRunner(CONFIG, session_factory=device)
        return runner.resolve_parameters(
            JobManifest.from_document(document, JOB_ID))


def registered(folder, parameters, node_type=NODE_TYPE, node_id=NODE_ID):
    """A session factory over one registration of the workflow, whose
    ``workflow.json`` declares the node with ``parameters``. The fake
    session of ``test_tuning_job_runner_unit.py``. The registration has
    the status ``registered``: it is one that the device runs."""
    artifact_path = os.path.join(str(folder), "registration")
    os.makedirs(artifact_path, exist_ok=True)
    with open(os.path.join(artifact_path, "workflow.json"), "w") as handle:
        json.dump({"nodes": [{"id": node_id, "type": node_type,
                              "parameters": parameters}],
                   "connections": []}, handle)
    registration = types.SimpleNamespace(
        id="reg-1", workflow_id=WORKFLOW_ID, version="7",
        artifact_path=artifact_path, status="registered",
        registered_at=1000000)

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def query(self, *args):
            return self

        def filter(self, *args):
            return self

        def order_by(self, *args):
            return self

        def all(self):
            return [registration]

    return lambda: _Session()


def registered_device(folder, workflow_id, node):
    """A session factory over a device database in which the workflow is
    registered once, its ``workflow.json`` declaring ``node``. The query
    is the real one."""
    artifact_path = os.path.join(str(folder), "registered-" + node["id"])
    os.makedirs(artifact_path)
    with open(os.path.join(artifact_path, "workflow.json"), "w") as handle:
        json.dump({"nodes": [node], "connections": []}, handle)
    factory = make_session_factory()
    with factory() as session:
        session.add(WorkflowRegistration(
            id=workflow_id + ":3", workflow_id=workflow_id, version="3",
            arch=DEVICE_ARCH, artifact_path=artifact_path,
            status="registered", registered_at=1000000))
        session.commit()
    return factory


def nibbler_node(base_url, node_id=NODE_ID, **settings_of_the_node):
    """The Nibbler node as a registration's ``workflow.json`` declares
    it: in anomaly mode, with the deployed prompt and ``base_url``."""
    return {"id": node_id, "type": NODE_TYPE,
            "parameters": node_settings(base_url, **settings_of_the_node)}


def device_database(folder, *registrations):
    """A session factory over a device database that holds
    ``registrations``. Each is a mapping with the registration's
    ``version`` and ``status``, its ``registered_at`` (1000000 unless it
    names one), its ``workflow_id`` (the manifest's unless it names one)
    and the ``node`` that its ``workflow.json`` declares. A
    registration's id is the watcher's, ``<workflow id>:<version>``. The
    query of a job is the real one."""
    factory = make_session_factory()
    with factory() as session:
        for entry in registrations:
            workflow_id = entry.get("workflow_id", WORKFLOW_ID)
            version = str(entry["version"])
            artifact_path = os.path.join(str(folder), workflow_id, version)
            os.makedirs(artifact_path)
            with open(os.path.join(artifact_path, "workflow.json"),
                      "w") as handle:
                json.dump({"nodes": [entry["node"]], "connections": []},
                          handle)
            session.add(WorkflowRegistration(
                id="{0}:{1}".format(workflow_id, version),
                workflow_id=workflow_id, version=version, arch=DEVICE_ARCH,
                artifact_path=artifact_path, status=entry["status"],
                registered_at=entry.get("registered_at", 1000000)))
        session.commit()
    return factory


def held_by(factory, workflow_id=WORKFLOW_ID):
    """The registrations of the workflow in a device database, in the
    order of a job's query: ``(version, status, registered_at)``."""
    with factory() as session:
        return [
            (row.version, row.status, row.registered_at)
            for row in session.query(WorkflowRegistration)
            .filter(WorkflowRegistration.workflow_id == workflow_id)
            .order_by(WorkflowRegistration.registered_at.desc(),
                      WorkflowRegistration.id.desc())
            .all()]


class WatcherClock:
    """The ``time`` of the device's watcher, which writes the time of a
    registration with ``time.time()``. A test sets ``now``."""

    def __init__(self, now):
        self.now = now

    def time(self):
        return self.now


def deploy_version(root, version, node, manifest=None):
    """A version folder of the workflow as its component leaves it on a
    device: the manifest, the compiled pipeline, and a ``workflow.json``
    that declares ``node``."""
    folder = write_artifact_set(
        root, workflow_id=WORKFLOW_ID, version=version, manifest=manifest)
    with open(os.path.join(folder, "workflow.json"), "w") as handle:
        json.dump({"schemaVersion": 1, "nodes": [node], "connections": []},
                  handle)
    return folder


def watched_device(root, monkeypatch, first, second):
    """A device database that the device's own watcher writes. The
    version folder ``first`` is deployed and scanned at the time 1000;
    then ``second`` arrives, while the folder of ``first`` is still on
    the device, and is scanned at the time 2000. Each is ``(version,
    node, manifest)``. Returns the session factory."""
    clock = WatcherClock(1000)
    monkeypatch.setattr(watcher_module, "time", clock)
    factory = make_session_factory()
    watcher = make_watcher(root, factory)
    deploy_version(root, *first)
    watcher.sync_once()
    clock.now = 2000
    deploy_version(root, *second)
    watcher.sync_once()
    return factory


def removed_from_device(root, monkeypatch, *versions):
    """A device database that the device's own watcher writes. Each of
    ``versions``, ``(version, node)``, is deployed and scanned in turn,
    at the times 1000, 2000 and on, while the folders before it are
    still on the device. Then the folders of all of them are deleted, as
    when the workflow is taken off the device, and the watcher scans
    once more. Returns the session factory."""
    clock = WatcherClock(1000)
    monkeypatch.setattr(watcher_module, "time", clock)
    factory = make_session_factory()
    watcher = make_watcher(root, factory)
    folders = []
    for version, node in versions:
        folders.append(deploy_version(root, version, node))
        watcher.sync_once()
        clock.now += 1000
    for folder in folders:
        shutil.rmtree(folder)
    watcher.sync_once()
    return factory


def device_with_history(folder, base_url, held, workflow_id=WORKFLOW_ID,
                        node_id=NODE_ID):
    """A device database that holds the workflow in the registrations
    ``held``, each a ``(version, status)`` with the node in anomaly mode
    naming ``base_url``. A higher version has the later time, so the
    order of a job's query is the order of ``held`` when ``held`` lists
    the versions from the highest down."""
    return device_database(folder, *(
        {"workflow_id": workflow_id, "version": version, "status": status,
         "registered_at": 1000000 + int(version),
         "node": nibbler_node(base_url, node_id=node_id)}
        for version, status in held))


def is_nibbler_job(document):
    """Whether ``document`` is the manifest of a job for the Nibbler
    node, by the runner's rule: the node type, exactly."""
    return str(document.get("nodeType") or "").strip() == NODE_TYPE


@contextmanager
def device_of(document, session_factory=None):
    """The session factory of the device that a job of ``document`` runs
    on.

    ``session_factory`` when a test gives one. Without one, a job of the
    Nibbler node runs on a device that has the manifest's node
    registered as the manifest describes it: with the manifest's
    ``nodeParameters``, in anomaly mode. That is a device to which the
    version the Portal scores was deployed. A job takes the server
    address, the model and the key file from that registration alone,
    so a test that changes ``nodeParameters`` before the job runs
    changes what the device has registered. A job of another node type
    keeps the device without registrations that it had before."""
    if session_factory is not None:
        yield session_factory
    elif not is_nibbler_job(document):
        yield no_registrations
    else:
        with tempfile.TemporaryDirectory() as folder:
            yield registered(
                folder,
                dict(document.get("nodeParameters") or {}, anomaly_mode=True),
                node_id=document.get("nodeId") or NODE_ID)


def expected_settings(manifest_settings, registered_settings, prompt_set):
    """The settings of a replay, restated: the defaults of the node's
    catalog descriptor; the manifest's without the server address, the
    model and the key file; the registered node's over them; the fields
    the Prompt_Set holds, each under the node's name first;
    ``anomaly_mode`` true."""
    expected = dict(NODE_DEFAULTS)
    expected.update(
        (name, value) for name, value in manifest_settings.items()
        if name not in REGISTERED_ONLY)
    expected.update(registered_settings)
    for setting, portal_name in FIELDS:
        value = prompt_set.get(setting)
        if value is None:
            value = prompt_set.get(portal_name)
        if value is not None:
            expected[setting] = value
    expected["anomaly_mode"] = True
    return expected


def not_registered(node_id=NODE_ID, workflow_id=WORKFLOW_ID):
    return NOT_REGISTERED.format(node=node_id, workflow=workflow_id)


def none_that_runs(versions, node_id=NODE_ID, workflow_id=WORKFLOW_ID):
    return NONE_THAT_RUNS.format(
        node=node_id, workflow=workflow_id, versions=versions)


def unreadable_registrations():
    """The session factory of a device whose registrations cannot be
    read: it raises, as it does without the run database."""
    raise RuntimeError("the run database is unavailable")


#: Devices whose registration of the workflow does not hold the
#: manifest's node as a Nibbler node in anomaly mode: what it declares
#: in its place, as keywords of :func:`registered` and the node's mode.
REGISTERED_OTHERWISE = {
    "a-local-node": {"node_type": "llm_inference"},
    "a-bedrock-node": {"node_type": "bedrock_inference"},
    "another-node": {"node_id": "another_node"},
    "freeform": {"anomaly_mode": False},
}

#: Every device that has not registered the node.
DEVICES_WITHOUT_THE_NODE = (
    ["no-registration"] + list(REGISTERED_OTHERWISE) + ["unreadable"])


def device_without_the_node(folder, kind, base_url=NIBBLER_DEFAULT_BASE_URL):
    """A device of :data:`DEVICES_WITHOUT_THE_NODE` and the reason its
    job fails with: ``(session_factory, reason)``. A registration that
    holds another node names ``base_url``, so a request would arrive
    there if the job took that node's settings."""
    if kind == "no-registration":
        return no_registrations, not_registered()
    if kind == "unreadable":
        return unreadable_registrations, NOT_READABLE.format(
            workflow=WORKFLOW_ID, error="RuntimeError", node=NODE_ID)
    declared = dict(REGISTERED_OTHERWISE[kind])
    parameters = {
        "base_url": base_url, "model": QWEN_MODEL, "modelName": "local",
        "prompt_template": "registered",
        "anomaly_mode": declared.pop("anomaly_mode", True)}
    return registered(folder, parameters, **declared), not_registered()


@contextmanager
def nothing_listens():
    """The address of a Nibbler server that is stopped: the port is
    bound for the length of the block and nothing listens on it."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reserved:
        reserved.bind(("127.0.0.1", 0))
        yield "http://127.0.0.1:{0}/v1".format(reserved.getsockname()[1])


def script(server, behaviour):
    """Script what ``server`` does with its next request."""
    if behaviour == "verdict_true":
        server.script_completion(VERDICT_TRUE)
    elif behaviour == "verdict_false":
        server.script_completion(VERDICT_FALSE)
    elif behaviour == "no_verdict":
        server.script_completion(NO_VERDICT_ANSWER)
    elif behaviour == "closed_connection":
        server.script_closed_connection()
    elif behaviour == "http_500":
        server.script_status(500, {"error": {"message": "out of memory"}})
    elif behaviour == "not_a_chat_completion":
        server.script_status(200, "this is not JSON")
    elif behaviour == "another_model":
        server.script_status(200, {
            "model": "another-model",
            "choices": [{"message": {"role": "assistant",
                                     "content": VERDICT_TRUE},
                         "finish_reason": "stop"}]})
    elif behaviour == "tokens_used_up":
        server.script_completion(
            None, reasoning_content="The user wants", finish_reason="length")
    else:
        raise AssertionError("no such behaviour: " + behaviour)


class ScriptedTransport:
    """The node's transport with a script, for a job and for a run.

    Before each call it makes the stand-in do what the next entry of the
    script says. ``refused`` sends the call to an address where nothing
    listens, and ``no_answer_in_time`` gives the server
    :data:`SHORT_TIMEOUT_S`. The call itself is the node's own HTTP
    transport, so every failure is the real one."""

    def __init__(self, server, closed_address, behaviours):
        self.server = server
        self.closed_address = closed_address
        self.behaviours = list(behaviours)
        self.calls = 0

    def __call__(self, invocation, api_key=None, timeout_s=None):
        behaviour = self.behaviours[self.calls]
        self.calls += 1
        if behaviour == "refused":
            invocation = dataclasses.replace(
                invocation, base_url=self.closed_address)
        elif behaviour == "no_answer_in_time":
            self.server.script_completion(VERDICT_TRUE, delay_s=30)
            timeout_s = SHORT_TIMEOUT_S
        else:
            script(self.server, behaviour)
        return _default_nibbler_invoker(
            invocation, api_key=api_key, timeout_s=timeout_s)


def what_the_node_records(server, closed_address, behaviour, parameters,
                          folder, tag_values=None):
    """The result a run of the node records for ``behaviour`` with
    ``parameters``: what a replay's outcome is compared with."""
    settings_of_the_node = dict(parameters)
    base_url = settings_of_the_node.pop("base_url", NIBBLER_DEFAULT_BASE_URL)
    binding = nibbler_binding(
        "reference", base_url,
        capture_paths={
            "in": write_frame(folder, "frame_reference_in.jpg", PICTURE),
            "reference": None},
        **settings_of_the_node)
    processor = NibblerInferenceProcessor(
        ScriptedTransport(server, closed_address, [behaviour]))
    metadata = processor.process(
        make_document(binding),
        {"part_id": "P-0"} if tag_values is None else tag_values, folder)
    return metadata[METADATA_SECTION]["reference"]


def expected_fields(result, label):
    """The fields of a Sample_Outcome for what the node records in
    ``result``, for a sample labelled ``label``."""
    if "error" in result and "generated_text" not in result:
        return {
            "category": "invocation_error", "error": result["error"],
            "parseError": None, "rawAnswer": None, "isAnomalous": None,
            "confidence": None}
    if "error" in result:
        return {
            "category": "parse_failure", "error": None,
            "parseError": result["error"],
            "rawAnswer": result["generated_text"], "isAnomalous": None,
            "confidence": None}
    anomalous = result["is_anomalous"]
    if anomalous == (label == "NOK"):
        category = "correct"
    else:
        category = "false_fail" if anomalous else "false_pass"
    return {
        "category": category, "error": None, "parseError": None,
        "rawAnswer": result["generated_text"], "isAnomalous": anomalous,
        "confidence": result["confidence"]}


def fields_of(outcome):
    return {name: outcome[name] for name in (
        "category", "error", "parseError", "rawAnswer", "isAnomalous",
        "confidence")}


def request_of(request):
    """A recorded request as two requests are compared: the path, every
    header and the body."""
    return (request.path, request.headers, request.body)


class FakeClock:
    """A clock that only a test moves. It counts how often it is read."""

    def __init__(self, now=5000.0):
        self.now = now
        self.reads = 0

    def __call__(self):
        self.reads += 1
        return self.now


class SlowTransport:
    """A Nibbler transport without a server: each call takes the next of
    ``durations`` seconds on the fake clock and then answers."""

    def __init__(self, clock, durations):
        self.clock = clock
        self.durations = list(durations)
        self.calls = 0

    def __call__(self, invocation, api_key=None, timeout_s=None):
        self.clock.now += self.durations[self.calls]
        self.calls += 1
        return 200, json.dumps({
            "model": invocation.model,
            "choices": [{"message": {"role": "assistant",
                                     "content": VERDICT_TRUE},
                         "finish_reason": "stop"}],
        }).encode("utf-8")


class TimedS3(FakeS3):
    """The fake S3 client, with the fake clock's time of every upload."""

    def __init__(self, clock, objects=None):
        super().__init__(objects)
        self.clock = clock
        self.put_times = []

    def put_object(self, **keywords):
        self.put_times.append(self.clock.now)
        return super().put_object(**keywords)


def fixtures_dir():
    """``edge-cv-portal/backend/tests/fixtures``, found by walking up
    from this file to the repository root."""
    here = os.path.dirname(os.path.abspath(__file__))
    current = here
    while True:
        found = os.path.join(
            current, "edge-cv-portal", "backend", "tests", "fixtures")
        if os.path.isdir(found):
            return found
        parent = os.path.dirname(current)
        assert parent != current, (
            "no edge-cv-portal/backend/tests/fixtures above " + here)
        current = parent


def load_parity_cases():
    with open(os.path.join(fixtures_dir(), FIXTURE_NAME), "r",
              encoding="utf-8") as handle:
        return json.load(handle)["cases"]


PARITY_CASES = load_parity_cases()

#: Every Candidate of the parity fixture with its case:
#: ``(case, candidate)``.
PARITY_CANDIDATES = [
    (case, entry) for case in PARITY_CASES for entry in case["candidates"]]


def parity_id(pair):
    return "{0}/{1}".format(pair[0]["name"], pair[1]["name"])


# ---------------------------------------------------------------------------
# The manifest's node type
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("members, node_type", [
    ({"nodeType": "nibbler_inference"}, "nibbler_inference"),
    ({"nodeType": " nibbler_inference "}, "nibbler_inference"),
    ({"nodeType": "llm_inference"}, "llm_inference"),
    ({"nodeType": ""}, "llm_inference"),
    ({"nodeType": None}, "llm_inference"),
    ({}, "llm_inference"),
], ids=["nibbler", "nibbler-with-white-space", "llm", "empty", "null",
        "absent"])
def test_property_11_a_manifest_that_names_no_node_type_is_a_local_job(
        members, node_type):
    """Feature: nibbler-workflow-tuning, Property 11: Nothing changes for
    the other node types.

    ``nodeType`` is read from the manifest. A manifest that names none,
    as every manifest did before the Portal wrote the type, is a job for
    an ``llm_inference`` node.

    Validates: Requirements 3.10."""
    document, _objects = job(node_settings(NIBBLER_DEFAULT_BASE_URL))
    del document["nodeType"]
    document.update(members)

    manifest = JobManifest.from_document(document, JOB_ID)

    assert manifest.node_type == node_type
    # The last field, so every existing positional use keeps its place.
    assert [field.name for field in dataclasses.fields(JobManifest)][-1] == (
        "node_type")


# ---------------------------------------------------------------------------
# Property 5: the replay's settings are layered in one order
# ---------------------------------------------------------------------------

def test_property_5_the_settings_are_layered_in_one_order(tmp_path):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    The manifest's settings without the server address, the model and
    the key file, then the node's as registered on this device, then the
    Candidate's four fields, then ``anomaly_mode`` true. The registered
    ``base_url``, ``model`` and ``api_key_file`` name the server the
    replay goes to, and the manifest's three are not read.

    Validates: Requirements 3.5, 3.6."""
    manifest_settings = {
        "base_url": "http://manifest.invalid/v1", "model": "manifest-model",
        "api_key_file": "/manifest/key/file",
        "temperature": 0.2, "top_p": 0.9, "timeout_s": 20,
        "prompt_template": "the manifest's prompt",
        "system_prompt": "the manifest's system prompt",
        "max_tokens": 2048, "reasoning_effort": "xhigh",
        "anomaly_mode": False}
    registered_settings = {
        "base_url": "http://registered.invalid/v1",
        "model": "registered-model",
        "api_key_file": "/registered/key/file",
        "temperature": 0.5,
        "prompt_template": "the registered prompt",
        "system_prompt": "the registered system prompt",
        "max_tokens": 64, "reasoning_effort": "off",
        "anomaly_mode": True}
    prompt_set = candidate("the candidate's prompt", "", 512, "low")
    document, _objects = job(manifest_settings, prompt_set)
    factory = registered(tmp_path, registered_settings)

    resolved = resolved_settings(document, factory)

    spelled_out = {
        # The registered node's. The manifest's three are not read.
        "base_url": "http://registered.invalid/v1",
        "model": "registered-model",
        "api_key_file": "/registered/key/file",
        # The registered node's, over the manifest's.
        "temperature": 0.5,
        # The manifest's, where the registered node names none.
        "top_p": 0.9,
        "timeout_s": 20,
        # The Candidate's, over both. Its empty system prompt replaces
        # the registered one.
        "prompt_template": "the candidate's prompt",
        "system_prompt": "",
        "max_tokens": 512,
        "reasoning_effort": "low",
        # Always.
        "anomaly_mode": True,
    }
    assert {name: resolved[name] for name in spelled_out} == spelled_out
    assert resolved == expected_settings(
        manifest_settings, registered_settings, prompt_set)


SPELLINGS = {
    "the-portals-names": {
        "prompt": "the candidate's prompt", "systemPrompt": "the candidate",
        "maxTokens": 512, "reasoningEffort": "low"},
    "the-nodes-names": {
        "prompt_template": "the candidate's prompt",
        "system_prompt": "the candidate", "max_tokens": 512,
        "reasoning_effort": "low"},
    "the-manifest-of-the-portal": candidate(
        "the candidate's prompt", "the candidate", 512, "low"),
    "both-names-and-the-nodes-decides": {
        "prompt_template": "the candidate's prompt", "prompt": "not this",
        "system_prompt": "the candidate", "systemPrompt": "not this",
        "max_tokens": 512, "maxTokens": 7,
        "reasoning_effort": "low", "reasoningEffort": "xhigh"},
    "a-null-under-the-nodes-name": {
        "prompt_template": None, "prompt": "the candidate's prompt",
        "system_prompt": None, "systemPrompt": "the candidate",
        "max_tokens": None, "maxTokens": 512,
        "reasoning_effort": None, "reasoningEffort": "low"},
}


@pytest.mark.parametrize("prompt_set", list(SPELLINGS.values()),
                         ids=list(SPELLINGS))
def test_property_5_a_field_is_read_under_either_name(tmp_path, prompt_set):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    Each of the four fields is read under the node's setting name first
    and under the name the Tuning_API keeps second, whatever the
    registered node holds.

    Validates: Requirements 3.6."""
    document, _objects = job(
        node_settings(NIBBLER_DEFAULT_BASE_URL), prompt_set)
    factory = registered(tmp_path, node_settings(
        NIBBLER_DEFAULT_BASE_URL, system_prompt="the registered one",
        max_tokens=64, reasoning_effort="off"))

    resolved = resolved_settings(document, factory)

    assert {name: resolved[name] for name, _ in FIELDS} == {
        "prompt_template": "the candidate's prompt",
        "system_prompt": "the candidate",
        "max_tokens": 512,
        "reasoning_effort": "low",
    }


@pytest.mark.parametrize("held", ["absent", "null"])
@pytest.mark.parametrize("field", [name for name, _ in FIELDS])
def test_property_5_a_field_the_candidate_does_not_hold_keeps_its_value(
        tmp_path, field, held):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    A field that the Prompt_Set does not hold, or holds as null, leaves
    the layered value as it is: the registered node's.

    Validates: Requirements 3.6."""
    registered_values = {
        "prompt_template": "the registered prompt",
        "system_prompt": "the registered system prompt",
        "max_tokens": 64, "reasoning_effort": "off"}
    prompt_set = candidate("the candidate's prompt", "the candidate", 512,
                           "low")
    for name in dict(FIELDS)[field], field:
        if held == "null":
            prompt_set[name] = None
        else:
            prompt_set.pop(name, None)
    document, _objects = job(
        node_settings(NIBBLER_DEFAULT_BASE_URL), prompt_set)
    factory = registered(tmp_path, node_settings(
        NIBBLER_DEFAULT_BASE_URL, **registered_values))

    resolved = resolved_settings(document, factory)

    expected = {
        "prompt_template": "the candidate's prompt",
        "system_prompt": "the candidate", "max_tokens": 512,
        "reasoning_effort": "low"}
    expected[field] = registered_values[field]
    assert {name: resolved[name] for name, _ in FIELDS} == expected


@pytest.mark.parametrize("kind", list(REGISTERED_OTHERWISE))
def test_property_5_only_the_registered_nibbler_node_gives_its_settings(
        tmp_path, kind):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    The registered settings are those of the tunable
    ``nibbler_inference`` node of the manifest's id. A registration
    that holds a local node or a Bedrock node under that id, the node
    under another id, or the node in freeform mode does not hold it.
    Nothing is resolved then, and the reason says that the node is not
    registered: the manifest's settings do not stand in.

    Validates: Requirements 3.5, 3.11."""
    document, _objects = job(node_settings(NIBBLER_DEFAULT_BASE_URL))
    factory, reason = device_without_the_node(tmp_path, kind)

    with pytest.raises(ValueError) as raised:
        resolved_settings(document, factory)

    assert str(raised.value) == reason
    assert reason.startswith(
        "node 'nibbler_1' of workflow 'wf-nibbler' is not registered on "
        "this device as a Nibbler Inference node in anomaly mode. ")


def test_property_5_a_registration_that_cannot_be_read_fails_the_job(caplog):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    A device whose registrations cannot be read has no registered
    address either. Nothing is resolved, and the reason says so with the
    class of what the read raised and without its message. The traceback
    is logged at DEBUG.

    Validates: Requirements 3.11."""
    caplog.set_level(logging.DEBUG)
    document, _objects = job(node_settings(NIBBLER_DEFAULT_BASE_URL))

    with pytest.raises(ValueError) as raised:
        resolved_settings(document, unreadable_registrations)

    assert str(raised.value) == (
        "could not read this device's registrations of workflow "
        "'wf-nibbler' (RuntimeError), so the job for node 'nibbler_1' has "
        "no server address, model or key file and sent no request")
    assert "unavailable" not in str(raised.value)
    debug = [record for record in caplog.records
             if record.name == JOB_LOGGER and record.levelno == logging.DEBUG]
    assert len(debug) == 1
    assert debug[0].exc_info[0] is RuntimeError
    assert "the run database is unavailable" in caplog.text


@pytest.mark.parametrize("kind", DEVICES_WITHOUT_THE_NODE)
def test_property_5_a_job_for_a_node_that_is_not_registered_sends_nothing(
        qwen, tmp_path, caplog, kind):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    A job on a device that has no registration of the workflow, that
    has the node registered as another type, under another id or in
    freeform mode, or whose registrations cannot be read. The manifest
    names a server that answers, and so does a registration of another
    node. The job is reported failed with nothing done and with its
    reason. The transport is not called, no request arrives and no
    outcome batch is written.

    Validates: Requirements 3.5, 3.11."""
    caplog.set_level(logging.DEBUG)
    calls = []

    def transport(invocation, api_key=None, timeout_s=None):
        calls.append(invocation.base_url)
        return _default_nibbler_invoker(
            invocation, api_key=api_key, timeout_s=timeout_s)

    document, objects = job(
        node_settings(qwen.base_url), sample_count=3, repeats=2)
    factory, reason = device_without_the_node(tmp_path, kind, qwen.base_url)

    s3, shadow = run_job(
        document, objects, session_factory=factory, nibbler_invoker=transport)

    entries = shadow.entries()
    assert [(entry["status"], entry["done"], entry["total"])
            for entry in entries] == [(STATUS_FAILED, 0, 6)]
    assert entries[-1]["error"] == reason
    assert calls == []
    assert qwen.requests == []
    assert batches(s3) == []
    assert [record.getMessage() for record in caplog.records
            if record.name == JOB_LOGGER
            and record.levelno == logging.ERROR] == [
        "Workflow-tuning job {0} failed: {1}".format(JOB_ID, reason)]


def test_property_5_a_registered_node_without_the_three_has_the_defaults(
        tmp_path):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    The manifest names a server, a model and a key file. The registered
    node names none of the three. The replay has none of the manifest's
    values: its request goes to the node's default address for the
    node's default model, and no key file is read.

    Validates: Requirements 3.5."""
    seen = []

    def transport(invocation, api_key=None, timeout_s=None):
        seen.append((invocation.base_url, invocation.model, api_key))
        return 200, json.dumps({
            "model": invocation.model,
            "choices": [{"message": {"role": "assistant",
                                     "content": VERDICT_TRUE},
                         "finish_reason": "stop"}],
        }).encode("utf-8")

    manifest_settings = node_settings(
        "http://manifest.invalid/v1", model="the-manifests-model",
        api_key_file=write_key_file(tmp_path), temperature=0.2)
    registered_settings = {
        "prompt_template": DEPLOYED_PROMPT, "anomaly_mode": True}
    document, objects = job(manifest_settings)
    factory = registered(tmp_path, registered_settings)

    resolved = resolved_settings(document, factory)
    s3, shadow = run_job(
        document, objects, session_factory=factory, nibbler_invoker=transport)

    assert resolved == expected_settings(
        manifest_settings, registered_settings, document["promptSet"])
    for name in REGISTERED_ONLY:
        assert resolved.get(name) != manifest_settings[name]
    # A setting that is not one of the three is still the manifest's.
    assert resolved["temperature"] == 0.2
    assert seen == [(NIBBLER_DEFAULT_BASE_URL, NIBBLER_DEFAULT_MODEL, None)]
    assert [outcome["category"] for outcome in outcomes_of(s3)] == ["correct"]
    assert shadow.statuses()[-1] == STATUS_COMPLETED


def test_property_5_a_request_goes_to_the_registered_server_alone(
        stand_ins, tmp_path):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    Two servers. The manifest names the first and a key file. The
    registered node names the second and no key file. The second
    receives the request, without an ``Authorization`` header, and the
    first receives nothing.

    Validates: Requirements 3.5, 3.8."""
    of_the_manifest = stand_ins(QWEN_MODEL)
    of_the_device = stand_ins(QWEN_MODEL)
    of_the_device.script_completion(VERDICT_TRUE)
    document, objects = job(node_settings(
        of_the_manifest.base_url, api_key_file=write_key_file(tmp_path)))
    factory = registered(tmp_path, node_settings(of_the_device.base_url))

    s3, shadow = run_job(document, objects, session_factory=factory)

    assert of_the_manifest.requests == []
    (request,) = of_the_device.requests
    assert "authorization" not in request.headers
    assert user_content(request)[-1]["text"] == (
        "Is part P-0 whole?" + INSTRUCTION)
    assert [outcome["category"] for outcome in outcomes_of(s3)] == ["correct"]
    assert shadow.statuses()[-1] == STATUS_COMPLETED


# The registration that a job reads, over a device database and the real
# query (findings R1 and R2 of the second review).

def assert_failed_before_any_request(s3, shadow, caplog, reason, total):
    """The job was reported failed at ``done`` 0 with ``reason``, wrote
    no batch, and logged the reason at ERROR."""
    entries = shadow.entries()
    assert [(entry["status"], entry["done"], entry["total"])
            for entry in entries] == [(STATUS_FAILED, 0, total)]
    assert entries[-1]["error"] == reason
    assert batches(s3) == []
    assert [record.getMessage() for record in caplog.records
            if record.name == JOB_LOGGER
            and record.levelno == logging.ERROR] == [
        "Workflow-tuning job {0} failed: {1}".format(JOB_ID, reason)]


def test_property_5_a_node_that_only_other_workflows_hold_is_not_registered(
        qwen, tmp_path, caplog):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    A device database in which two other workflows hold a Nibbler node
    in anomaly mode under the manifest's node id, registered and naming
    a server that answers. The id of one of them begins with the id of
    the manifest's workflow, which has no registration. The query reads
    the manifest's workflow alone: the job fails as not registered, and
    the server receives nothing.

    Validates: Requirements 3.5, 3.11."""
    caplog.set_level(logging.DEBUG)
    factory = device_database(
        tmp_path,
        {"workflow_id": "wf-other", "version": "3", "status": "registered",
         "node": nibbler_node(qwen.base_url)},
        {"workflow_id": WORKFLOW_ID + "-2", "version": "5",
         "status": "registered", "registered_at": 2000000,
         "node": nibbler_node(qwen.base_url)})
    document, objects = job(node_settings(qwen.base_url), sample_count=2)

    s3, shadow = run_job(document, objects, session_factory=factory)

    assert held_by(factory) == []
    assert_failed_before_any_request(s3, shadow, caplog, not_registered(), 2)
    assert qwen.requests == []


@pytest.mark.parametrize("first, second, read", [
    # The device runs version 10. It has superseded version 9, whose
    # folder is still there. The two times are equal, and the query
    # puts version 9 first, because "wf-nibbler:9" sorts after
    # "wf-nibbler:10".
    ({"version": "9", "status": "superseded"},
     {"version": "10", "status": "registered"}, "10"),
    # The device runs both, as it does beside a version folder whose
    # name is not a number: the newer registration is read.
    ({"version": "dev", "status": "registered", "registered_at": 2000000},
     {"version": "10", "status": "registered"}, "dev"),
], ids=["one-it-runs-and-one-it-retired", "two-it-runs"])
def test_property_5_of_two_registrations_the_job_reads_the_one_the_device_runs(
        stand_ins, tmp_path, first, second, read):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    Two registrations of the workflow in a device database, each with
    the node in anomaly mode and each naming a server of its own. The
    request goes to the server of the one that the device runs, and of
    two that it runs to the newer one's. The other server receives
    nothing, and so does the server that the manifest names.

    Validates: Requirements 3.5."""
    servers = {entry["version"]: stand_ins(QWEN_MODEL)
               for entry in (first, second)}
    servers[read].script_completion(VERDICT_TRUE)
    factory = device_database(tmp_path, *(
        dict(entry, node=nibbler_node(servers[entry["version"]].base_url))
        for entry in (first, second)))
    document, objects = job(node_settings("http://manifest.invalid/v1"))

    s3, shadow = run_job(document, objects, session_factory=factory)

    assert [row[0] for row in held_by(factory)] == [
        first["version"], second["version"]]
    assert {version: len(server.requests)
            for version, server in servers.items()} == {
        version: (1 if version == read else 0) for version in servers}
    assert [outcome["category"] for outcome in outcomes_of(s3)] == ["correct"]
    assert shadow.statuses()[-1] == STATUS_COMPLETED


def test_property_5_a_job_takes_the_version_that_the_watcher_registered(
        stand_ins, tmp_path, monkeypatch):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    The device's own watcher over the workflow's folders. Version 9 is
    deployed, then version 10 arrives while the folder of version 9 is
    still on the device. The watcher registers version 10 and marks
    version 9 superseded, and it writes the same time on both rows, so
    the query puts version 9 first. Each version names a server of its
    own. The request goes to the server of version 10, the version that
    the device runs.

    Validates: Requirements 3.5."""
    of_version_9, of_version_10 = (
        stand_ins(QWEN_MODEL), stand_ins(QWEN_MODEL))
    of_version_10.script_completion(VERDICT_TRUE)
    factory = watched_device(
        tmp_path / "workflows", monkeypatch,
        ("9", nibbler_node(of_version_9.base_url)),
        ("10", nibbler_node(of_version_10.base_url)))
    document, objects = job(node_settings("http://manifest.invalid/v1"))

    s3, shadow = run_job(document, objects, session_factory=factory)

    assert held_by(factory) == [
        ("9", "superseded", 2000), ("10", "registered", 2000)]
    assert of_version_9.requests == []
    assert len(of_version_10.requests) == 1
    assert [outcome["category"] for outcome in outcomes_of(s3)] == ["correct"]
    assert shadow.statuses()[-1] == STATUS_COMPLETED


def test_property_5_a_version_with_the_node_in_freeform_mode_fails_the_job(
        qwen, tmp_path, monkeypatch, caplog):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    Version 3 holds the node in anomaly mode. Version 4 holds it in
    freeform mode and is deployed while the folder of version 3 is still
    on the device. The watcher runs version 4 and supersedes version 3.
    The version that the device runs does not hold the node as a
    tunable node, so the job fails as not registered, and the server
    that version 3 names receives nothing.

    Validates: Requirements 3.5, 3.11."""
    caplog.set_level(logging.DEBUG)
    factory = watched_device(
        tmp_path / "workflows", monkeypatch,
        ("3", nibbler_node(qwen.base_url)),
        ("4", nibbler_node(qwen.base_url, anomaly_mode=False)))
    document, objects = job(node_settings(qwen.base_url))

    s3, shadow = run_job(document, objects, session_factory=factory)

    assert held_by(factory) == [
        ("4", "registered", 2000), ("3", "superseded", 2000)]
    assert_failed_before_any_request(s3, shadow, caplog, not_registered(), 1)
    assert qwen.requests == []


def test_property_5_a_device_that_runs_none_of_its_versions_names_them(
        qwen, tmp_path, monkeypatch, caplog):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    Version 3 is deployed and registered. Version 4 arrives and asks for
    a LocalServer newer than the device's, so the watcher registers it
    as invalid and supersedes version 3. Both hold the node in anomaly
    mode and name a server that answers. The device runs neither: the
    job fails at ``done`` 0 with the reason that says first what to do
    and names both versions with their status, and nothing is sent.

    Validates: Requirements 3.11."""
    caplog.set_level(logging.DEBUG)
    factory = watched_device(
        tmp_path / "workflows", monkeypatch,
        ("3", nibbler_node(qwen.base_url)),
        ("4", nibbler_node(qwen.base_url),
         dict(VALID_MANIFEST, minLocalServerVersion="99.0.0")))
    document, objects = job(node_settings(qwen.base_url), sample_count=2)

    s3, shadow = run_job(document, objects, session_factory=factory)

    assert held_by(factory) == [
        ("4", "invalid", 2000), ("3", "superseded", 2000)]
    assert_failed_before_any_request(
        s3, shadow, caplog,
        none_that_runs("version 4 (invalid) and version 3 (superseded)"), 2)
    assert qwen.requests == []


@pytest.mark.parametrize("held, versions", [
    ([("4", "invalid")], "version 4 (invalid)"),
    ([("4", "superseded")], "version 4 (superseded)"),
    ([("5", "removed"), ("4", "invalid"), ("3", "superseded")],
     "version 5 (removed), version 4 (invalid) and version 3 (superseded)"),
], ids=["invalid", "superseded", "three-of-them"])
def test_property_5_a_registration_that_the_device_does_not_run_counts_not(
        qwen, tmp_path, caplog, held, versions):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    A device database that holds the workflow only in registrations with
    a status that the device does not run, not all of them ``removed``,
    each with the node in anomaly mode and naming a server that answers.
    None of them gives the settings: the job fails at ``done`` 0 with
    the reason that says first what to do and names each version with
    its status, in the order of the query, and nothing is sent.

    Validates: Requirements 3.5, 3.11."""
    caplog.set_level(logging.DEBUG)
    factory = device_with_history(tmp_path, qwen.base_url, held)
    document, objects = job(node_settings(qwen.base_url))

    with pytest.raises(ValueError) as raised:
        resolved_settings(document, factory)
    s3, shadow = run_job(document, objects, session_factory=factory)

    assert str(raised.value) == none_that_runs(versions)
    assert_failed_before_any_request(
        s3, shadow, caplog, none_that_runs(versions), 1)
    assert qwen.requests == []


@pytest.mark.parametrize("held, versions", [
    ([("7", "invalid"), ("6", "superseded"), ("5", "removed"),
      ("4", "removed")],
     "version 7 (invalid), version 6 (superseded), version 5 (removed) "
     "and 1 more version"),
    ([("12", "invalid")] + [(str(version), "removed")
                            for version in range(11, 0, -1)],
     "version 12 (invalid), version 11 (removed), version 10 (removed) "
     "and 9 more versions"),
    ([(str(version), "removed") for version in range(9, 5, -1)]
     + [("5", "superseded")],
     "version 9 (removed), version 8 (removed), version 7 (removed) "
     "and 2 more versions"),
], ids=["four", "twelve", "the-newest-three-removed"])
def test_property_5_the_reason_names_the_newest_three_versions(
        qwen, tmp_path, caplog, held, versions):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    A device database that holds the workflow in more than three
    registrations that the device does not run, not all of them
    ``removed``. The reason names the first three in the order of the
    query, which are the newest, with their status, whatever that
    status is, and the number of the others. The job fails at ``done``
    0 with it, and nothing is sent.

    Validates: Requirements 3.11."""
    caplog.set_level(logging.DEBUG)
    factory = device_with_history(tmp_path, qwen.base_url, held)
    document, objects = job(node_settings(qwen.base_url))

    s3, shadow = run_job(document, objects, session_factory=factory)

    assert [(version, status) for version, status, _time
            in held_by(factory)] == held
    assert_failed_before_any_request(
        s3, shadow, caplog, none_that_runs(versions), 1)
    assert qwen.requests == []


def test_property_5_a_report_carries_the_whole_reason_of_a_long_history(
        qwen, tmp_path, caplog):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    A workflow id as the Portal makes one, a UUID, a node id as the
    Workflow Builder gives one, and forty registrations of the workflow
    that the device does not run: the newest is invalid, the three
    below it are superseded, the others removed. A report carries the
    first 512 characters of a reason. The reason begins with what to
    do, and the report and the device's ERROR line carry the whole of
    it.

    Validates: Requirements 3.11."""
    caplog.set_level(logging.DEBUG)
    workflow_id = str(uuid.UUID(int=1))
    node_id = "nibbler_inference_12"
    held = ([("40", "invalid")]
            + [(str(version), "superseded") for version in (39, 38, 37)]
            + [(str(version), "removed") for version in range(36, 0, -1)])
    factory = device_with_history(
        tmp_path, qwen.base_url, held, workflow_id=workflow_id,
        node_id=node_id)
    document, objects = job(
        node_settings(qwen.base_url), workflowId=workflow_id, nodeId=node_id)
    reason = none_that_runs(
        "version 40 (invalid), version 39 (superseded), version 38 "
        "(superseded) and 37 more versions",
        node_id=node_id, workflow_id=workflow_id)

    s3, shadow = run_job(document, objects, session_factory=factory)

    assert len(held_by(factory, workflow_id)) == 40
    assert reason.startswith(
        "Deploy a version of workflow '{0}' that holds node '{1}' and "
        "that this device can run, and start the score run again. ".format(
            workflow_id, node_id))
    assert len(reason) <= 512
    assert_failed_before_any_request(s3, shadow, caplog, reason, 1)
    assert qwen.requests == []


@pytest.mark.parametrize("held", [
    [("4", "removed")],
    [("5", "removed"), ("4", "removed"), ("3", "removed")],
], ids=["one", "three"])
def test_property_5_a_device_whose_versions_were_all_removed_is_not_registered(
        qwen, tmp_path, caplog, held):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    A device database that holds the workflow only in registrations with
    the status ``removed``: the folders of its versions are gone, and
    the device's watcher keeps a row for each. Each names a server that
    answers. The device holds no version of the workflow, so the job
    fails at ``done`` 0 with the reason of a node that is not
    registered, and nothing is sent.

    Validates: Requirements 3.11."""
    caplog.set_level(logging.DEBUG)
    factory = device_with_history(tmp_path, qwen.base_url, held)
    document, objects = job(node_settings(qwen.base_url))

    with pytest.raises(ValueError) as raised:
        resolved_settings(document, factory)
    s3, shadow = run_job(document, objects, session_factory=factory)

    assert str(raised.value) == not_registered()
    assert_failed_before_any_request(s3, shadow, caplog, not_registered(), 1)
    assert qwen.requests == []


def test_property_5_versions_that_the_watcher_marked_removed_are_not_registered(
        qwen, tmp_path, monkeypatch, caplog):
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    The device's own watcher. Version 3 is deployed, then version 4
    while the folder of version 3 is still on the device, and then the
    folders of both are deleted. The watcher marks both ``removed`` and
    keeps their rows. Both hold the node in anomaly mode and name a
    server that answers. The job fails with the reason of a node that is
    not registered, and nothing is sent.

    Validates: Requirements 3.11."""
    caplog.set_level(logging.DEBUG)
    factory = removed_from_device(
        tmp_path / "workflows", monkeypatch,
        ("3", nibbler_node(qwen.base_url)),
        ("4", nibbler_node(qwen.base_url)))
    document, objects = job(node_settings(qwen.base_url), sample_count=2)

    s3, shadow = run_job(document, objects, session_factory=factory)

    assert held_by(factory) == [
        ("4", "removed", 2000), ("3", "removed", 2000)]
    assert_failed_before_any_request(s3, shadow, caplog, not_registered(), 2)
    assert qwen.requests == []


def test_property_5_a_nibbler_job_needs_no_model_name():
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    A manifest and a registered node that name neither an address nor a
    model resolve: the node's catalog descriptor has a default for both,
    and a Nibbler node has no ``modelName``. The same manifest as a
    local node's fails for want of a ``modelName``, as before.

    Validates: Requirements 3.5, 3.10."""
    document, _objects = job({"prompt_template": DEPLOYED_PROMPT})

    resolved = resolved_settings(document)

    assert resolved == dict(
        NODE_DEFAULTS, prompt_template=CANDIDATE_PROMPT, system_prompt="",
        max_tokens=1024, reasoning_effort="high", anomaly_mode=True)
    assert (resolved["base_url"], resolved["model"]) == (
        NIBBLER_DEFAULT_BASE_URL, NIBBLER_DEFAULT_MODEL)
    assert "modelName" not in resolved

    document["nodeType"] = "llm_inference"
    with pytest.raises(ValueError) as raised:
        resolved_settings(document)
    assert str(raised.value).startswith("no modelName for node ")


def test_property_5_the_first_layer_is_the_defaults_of_the_catalog():
    """Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order.

    The first layer of a replay's settings is the default of every
    setting of the node, by the catalog the device carries. The compiler
    lays the same values under a node's own when it makes the binding of
    a run: the binding of a node that names only its prompt holds them.

    Validates: Requirements 3.5."""
    descriptor = get_node_type(NODE_TYPE)
    assert {parameter.name: parameter.default
            for parameter in descriptor.parameters} == NODE_DEFAULTS
    assert len(NODE_DEFAULTS) == 13
    _compiled, binding = compiled_document(
        {"prompt_template": DEPLOYED_PROMPT})
    assert binding["parameters"] == dict(
        NODE_DEFAULTS, prompt_template=DEPLOYED_PROMPT)
    # A replay with nothing over them but what every job has.
    assert expected_settings({}, {}, {}) == dict(
        NODE_DEFAULTS, anomaly_mode=True)
    document, _objects = job({}, {})
    assert resolved_settings(document) == dict(
        NODE_DEFAULTS, anomaly_mode=True)


SETTING_VALUES = st.one_of(
    st.text(max_size=12), st.integers(-5, 5000), st.booleans(),
    st.floats(0, 2))

NODE_SETTINGS = st.dictionaries(
    st.sampled_from([
        "base_url", "model", "api_key_file", "prompt_template",
        "system_prompt", "anomaly_mode", "send_images",
        "max_image_dimension", "reasoning_effort", "max_tokens",
        "temperature", "top_p", "timeout_s", "a_setting_of_tomorrow"]),
    SETTING_VALUES, max_size=14)

#: A Prompt_Set that holds each name of each field with a value, with a
#: null, or not at all.
PROMPT_SETS = st.fixed_dictionaries({}, optional={
    name: st.one_of(st.none(), SETTING_VALUES)
    for pair in FIELDS for name in pair})


@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(manifest_settings=NODE_SETTINGS,
       registered_settings=st.one_of(st.none(), NODE_SETTINGS),
       prompt_set=PROMPT_SETS)
@example(manifest_settings={"system_prompt": "the manifest's"},
         registered_settings={"system_prompt": "the registered"},
         prompt_set={"systemPrompt": "", "system_prompt": None})
@example(manifest_settings={"max_tokens": 2048},
         registered_settings=None,
         prompt_set={"maxTokens": None, "reasoningEffort": "off"})
@example(manifest_settings={"base_url": "http://manifest.invalid/v1",
                            "model": "manifest-model",
                            "api_key_file": "/manifest/key/file"},
         registered_settings={"model": "registered-model"},
         prompt_set={})
def test_property_5_any_manifest_registration_and_prompt_set_layer_alike(
        manifest_settings, registered_settings, prompt_set):
    """**Feature: nibbler-workflow-tuning, Property 5: The replay's
    settings are layered in one order**

    For any manifest Node_Parameters, registered settings and Prompt_Set
    of four fields in either spelling, the settings of the replay equal
    the manifest's without ``base_url``, ``model`` and ``api_key_file``,
    overlaid by the registered ones, overlaid by the fields the
    Prompt_Set holds, with ``anomaly_mode`` true. The three settings are
    the registered node's, or what a node has that names none, and never
    the manifest's. On a device that has not registered the node nothing
    is resolved.

    **Validates: Requirements 3.5, 3.6, 3.11**
    """
    document, _objects = job(manifest_settings, prompt_set)
    if registered_settings is None:
        with pytest.raises(ValueError) as raised:
            resolved_settings(document, no_registrations)
        assert str(raised.value) == not_registered()
        return
    # Found only as a tunable node: in anomaly mode.
    registered_settings = dict(registered_settings, anomaly_mode=True)
    with tempfile.TemporaryDirectory() as folder:
        resolved = resolved_settings(
            document, registered(folder, registered_settings))

    assert resolved == expected_settings(
        manifest_settings, registered_settings, prompt_set)
    # No name of the Tuning_API becomes a setting of the node.
    assert not {portal_name for _, portal_name in FIELDS} & set(resolved)
    # The server, the model and the key file: the registered node's, or
    # what a node has that names none. Never the manifest's.
    of_no_node = expected_settings({}, {}, {})
    for name in REGISTERED_ONLY:
        if name in registered_settings:
            assert resolved[name] == registered_settings[name]
        else:
            assert resolved.get(name) == of_no_node.get(name)


# ---------------------------------------------------------------------------
# Property 4: replay equals run
# ---------------------------------------------------------------------------

def replay_and_run(server, folder, document, objects, **keywords):
    """Replay the first sample of ``document`` once, then run a binding
    with the settings the runner resolved, the sample's pictures and its
    recorded metadata. Returns the two recorded requests."""
    run_job(document, objects, **keywords)
    replayed = server.requests[-1]
    settings_of_the_node = resolved_settings(
        document, keywords.get("session_factory"))
    base_url = settings_of_the_node.pop("base_url")
    sample = document["samples"][0]
    capture_paths = {
        "in": write_frame(folder, "frame_in.jpg", objects[sample["inputKey"]]),
        "reference": None}
    if sample.get("referenceKey"):
        capture_paths["reference"] = write_frame(
            folder, "frame_reference.jpg", objects[sample["referenceKey"]])
    binding = nibbler_binding(
        "run", base_url, capture_paths=capture_paths, **settings_of_the_node)
    server.script_completion(VERDICT_TRUE)
    NibblerInferenceProcessor().process(
        make_document(binding), dict(sample["metadataSnippet"]), folder)
    return replayed, server.requests[-1]


def test_property_4_the_request_of_a_replay_is_the_request_of_a_run(
        stand_ins, tmp_path, work_dir):
    """Feature: nibbler-workflow-tuning, Property 4: Replay equals run.

    A node with every setting, a key file, a reference and pictures that
    are downscaled: the request of the replay equals the request of a
    run in its path, every header and the body. The key file is the one
    of the node as the device has it registered. The manifest names
    another file, which does not exist.

    Validates: Requirements 3.4, 3.5, 3.7, 3.8."""
    server = stand_ins(MISTRAL_MODEL, api_key=DUMMY_KEY)
    server.script_completion(VERDICT_TRUE)
    deployed = node_settings(
        server.base_url, model=MISTRAL_MODEL,
        api_key_file=write_key_file(tmp_path), send_images=True,
        max_image_dimension=32, temperature=0.2, top_p=0.9,
        timeout_s=20)
    document, objects = job(
        dict(deployed, api_key_file=str(tmp_path / "the_manifests_key")),
        candidate(CANDIDATE_PROMPT, "You are an inspector.", 512, "low"),
        with_reference=True)
    sample = document["samples"][0]
    objects[sample["inputKey"]] = jpeg_bytes(640, 480)

    replayed, ran = replay_and_run(
        server, work_dir, document, objects,
        session_factory=registered(tmp_path, deployed))

    assert request_of(replayed) == request_of(ran)
    # And it is the Candidate that was sent, with the sample's pictures
    # and the key of the registered file.
    assert replayed.headers["authorization"] == "Bearer " + DUMMY_KEY
    body = replayed.body
    assert body["model"] == MISTRAL_MODEL
    assert body["messages"][0] == {
        "role": "system", "content": "You are an inspector."}
    assert user_content(replayed)[-1]["text"] == (
        "Is part P-0 whole?" + INSTRUCTION)
    assert (body["max_tokens"], body["temperature"], body["top_p"],
            body["reasoning_effort"]) == (512, 0.2, 0.9, "low")
    sent = sent_pictures(replayed)
    assert [decoded_size(data) for data in sent] == [(32, 24), (32, 24)]
    assert sent[1] != objects[sample["referenceKey"]]


def test_property_4_a_definition_is_replayed_as_its_compiled_binding_runs(
        qwen, work_dir):
    """Feature: nibbler-workflow-tuning, Property 4: Replay equals run.

    A definition that names every setting, as the Workflow Builder
    writes a node. A device runs the binding the compiler makes of it. A
    job for the node's own Prompt_Set, with the definition's settings as
    the manifest's, sends the same request.

    Validates: Requirements 3.4, 3.7."""
    definition = {
        "base_url": qwen.base_url, "model": QWEN_MODEL, "api_key_file": "",
        "prompt_template": "Is part {part_id} whole?",
        "system_prompt": "You are an inspector.", "anomaly_mode": True,
        "send_images": True, "max_image_dimension": None,
        "reasoning_effort": "low", "max_tokens": 512, "temperature": 0.2,
        "top_p": 0.9, "timeout_s": 20}
    compiled, _binding = compiled_document(definition)
    write_frame(work_dir, "bedrock_frame_source.jpg", PICTURE)
    qwen.script_completion(VERDICT_TRUE)
    NibblerInferenceProcessor().process(compiled, {"part_id": "P-0"}, work_dir)
    ran = qwen.requests[-1]

    document, objects = job(
        definition,
        candidate("Is part {part_id} whole?", "You are an inspector.", 512,
                  "low"))
    objects[document["samples"][0]["inputKey"]] = PICTURE
    qwen.script_completion(VERDICT_TRUE)
    run_job(document, objects)

    assert request_of(qwen.requests[-1]) == request_of(ran)


def test_property_4_a_definition_that_leaves_settings_out_replays_as_it_runs(
        qwen, work_dir):
    """Feature: nibbler-workflow-tuning, Property 4: Replay equals run.

    A definition that names only the address, the prompt and the mode. A
    device runs the binding the compiler makes of it, with the defaults
    of the node's catalog descriptor under the three. A job for the
    node's own Prompt_Set, with the definition's settings as the
    manifest's and as the registered node's, sends the same request:
    ``temperature`` 0.7 and ``top_p`` 1.0 included, which have a default
    in the catalog and none in the request builder.

    Validates: Requirements 3.4, 3.5, 3.7."""
    definition = {
        "base_url": qwen.base_url,
        "prompt_template": "Is part {part_id} whole?",
        "anomaly_mode": True}
    compiled, _binding = compiled_document(definition)
    write_frame(work_dir, "bedrock_frame_source.jpg", PICTURE)
    qwen.script_completion(VERDICT_TRUE)
    NibblerInferenceProcessor().process(compiled, {"part_id": "P-0"}, work_dir)
    ran = qwen.requests[-1]

    # The node's own Prompt_Set as the Portal's baseline holds it: no
    # system prompt, no token budget of its own, the level a request
    # resolves to.
    document, objects = job(
        definition, candidate("Is part {part_id} whole?", "", None, "high"))
    objects[document["samples"][0]["inputKey"]] = PICTURE
    qwen.script_completion(VERDICT_TRUE)
    run_job(document, objects)

    replayed = qwen.requests[-1]
    assert request_of(replayed) == request_of(ran)
    assert (ran.body["temperature"], ran.body["top_p"]) == (0.7, 1.0)
    assert (replayed.body["temperature"], replayed.body["top_p"]) == (
        0.7, 1.0)
    assert (replayed.body["model"], replayed.body["max_tokens"]) == (
        NIBBLER_DEFAULT_MODEL, 1024)


PARITY_SETTINGS = st.fixed_dictionaries({
    "system_prompt": st.sampled_from(["", "   ", "You are an inspector."]),
    "max_tokens": st.integers(1, 4096),
    "reasoning_effort": st.sampled_from(NIBBLER_REASONING_EFFORTS),
    "temperature": st.floats(0, 2),
    "top_p": st.floats(0, 1),
    "send_images": st.booleans(),
    "max_image_dimension": st.sampled_from([None, 32, 4096]),
    "timeout_s": st.integers(1, 600),
})


@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    settings_of_the_node=PARITY_SETTINGS,
    key_file=st.booleans(),
    with_reference=st.booleans(),
    part=st.text(
        alphabet=st.characters(min_codepoint=0x20, max_codepoint=0x7E),
        max_size=12),
    picture=st.sampled_from([
        PICTURE, jpeg_bytes(640, 480), b"\xff\xd8 not a picture \xff\xd9"]),
)
@example(
    settings_of_the_node={
        "system_prompt": "You are an inspector.", "max_tokens": 512,
        "reasoning_effort": "off", "temperature": 0.2, "top_p": 0.9,
        "send_images": True, "max_image_dimension": 32, "timeout_s": 20},
    key_file=True, with_reference=True, part="A-17 {x}",
    picture=jpeg_bytes(640, 480))
def test_property_4_any_settings_replay_as_they_run(
        settings_of_the_node, key_file, with_reference, part, picture):
    """**Feature: nibbler-workflow-tuning, Property 4: Replay equals run**

    For any node settings, rendered prompt, input bytes and reference
    bytes, the request the Job_Runner sends for a sample (path, headers
    and body) equals the request the Nibbler processor sends for a
    binding with the same settings and frames.

    **Validates: Requirements 3.4, 3.7, 3.8**
    """
    with NibblerStandIn(QWEN_MODEL) as server, \
            tempfile.TemporaryDirectory() as folder:
        deployed = node_settings(
            server.base_url, temperature=settings_of_the_node["temperature"],
            top_p=settings_of_the_node["top_p"],
            send_images=settings_of_the_node["send_images"],
            max_image_dimension=settings_of_the_node["max_image_dimension"],
            timeout_s=settings_of_the_node["timeout_s"])
        if key_file:
            deployed["api_key_file"] = write_key_file(pathlib.Path(folder))
        document, objects = job(
            deployed,
            candidate(CANDIDATE_PROMPT, settings_of_the_node["system_prompt"],
                      settings_of_the_node["max_tokens"],
                      settings_of_the_node["reasoning_effort"]),
            with_reference=with_reference)
        sample = document["samples"][0]
        sample["metadataSnippet"] = {"part_id": part}
        objects[sample["inputKey"]] = picture
        server.script_completion(VERDICT_TRUE)

        replayed, ran = replay_and_run(server, folder, document, objects)

        requests = len(server.requests)
    assert requests == 2
    assert request_of(replayed) == request_of(ran)
    assert replayed.body["max_tokens"] == settings_of_the_node["max_tokens"]
    assert replayed.body["reasoning_effort"] == NIBBLER_REASONING_EFFORT_WIRE[
        settings_of_the_node["reasoning_effort"]]
    assert ("authorization" in replayed.headers) == key_file


# ---------------------------------------------------------------------------
# Property 6: every failure is one outcome with the node's reason, and
# the job completes
# ---------------------------------------------------------------------------

#: The rows of the design's replay table: the row, the category of the
#: outcome, the field that holds the reason, and what the reason begins
#: with or holds.
ROWS = [
    ("sample_picture_cannot_be_read", "invocation_error", "error",
     "could not read the sample image "),
    ("sample_reference_cannot_be_read", "invocation_error", "error",
     "could not read the sample reference image "),
    ("placeholder_without_a_value", "invocation_error", "error",
     "unresolved placeholder part_id"),
    ("address_not_usable", "invocation_error", "error",
     "invalid base_url "),
    ("key_file_missing", "invocation_error", "error",
     "could not read the API key file "),
    ("key_file_empty", "invocation_error", "error", "API key file "),
    ("key_file_with_a_control_character", "invocation_error", "error",
     "API key file "),
    ("server_not_reachable", "invocation_error", "error",
     "could not connect to the Nibbler server at "),
    ("no_answer_within_timeout_s", "invocation_error", "error",
     " did not answer within 1 s"),
    ("connection_lost", "invocation_error", "error",
     " failed before the answer was complete (RemoteDisconnected)"),
    ("http_status_other_than_200", "invocation_error", "error",
     " returned HTTP 500 for model "),
    ("not_a_chat_completion", "invocation_error", "error",
     " is not a chat completion"),
    ("another_model_answered", "invocation_error", "error",
     " answered for model 'another-model'"),
    ("max_tokens_used_up", "invocation_error", "error",
     " was used up before the answer began"),
    ("answer_without_a_verdict", "parse_failure", "parseError",
     "the model's answer did not contain the expected JSON object "),
]

#: What the server does with the request of a row that reaches it.
ROW_BEHAVIOURS = {
    "connection_lost": "closed_connection",
    "http_status_other_than_200": "http_500",
    "not_a_chat_completion": "not_a_chat_completion",
    "another_model_answered": "another_model",
    "max_tokens_used_up": "tokens_used_up",
    "answer_without_a_verdict": "no_verdict",
}

#: Rows whose failure is in the node's settings, so every sample of the
#: job has it.
ROWS_OF_THE_SETTINGS = (
    "address_not_usable", "key_file_missing", "key_file_empty",
    "key_file_with_a_control_character", "server_not_reachable")

#: Rows that send no request for the failing sample.
ROWS_WITHOUT_A_REQUEST = ROWS_OF_THE_SETTINGS + (
    "sample_picture_cannot_be_read", "sample_reference_cannot_be_read",
    "placeholder_without_a_value")


def arrange_row(row, server, document, objects, tmp_path, closed_address):
    """Make the first sample of the job fail in the way ``row`` names.
    Returns a function that scripts the server for that sample again,
    for the run the outcome is compared with."""
    first = document["samples"][0]
    parameters = document["nodeParameters"]
    if row == "sample_picture_cannot_be_read":
        del objects[first["inputKey"]]
    elif row == "sample_reference_cannot_be_read":
        del objects[first["referenceKey"]]
    elif row == "placeholder_without_a_value":
        first["metadataSnippet"] = {}
    elif row == "address_not_usable":
        parameters["base_url"] = server.base_url.replace("http://", "ftp://")
    elif row == "key_file_missing":
        parameters["api_key_file"] = str(tmp_path / "no_such_key")
    elif row == "key_file_empty":
        parameters["api_key_file"] = write_key_file(tmp_path, "")
    elif row == "key_file_with_a_control_character":
        parameters["api_key_file"] = write_key_file(tmp_path, "dummy\x07key")
    elif row == "server_not_reachable":
        parameters["base_url"] = closed_address
    elif row == "no_answer_within_timeout_s":
        parameters["timeout_s"] = 1
        return lambda: server.script_completion(VERDICT_TRUE, delay_s=30)
    else:
        return lambda: script(server, ROW_BEHAVIOURS[row])
    return lambda: None


@pytest.mark.parametrize("row, category, where, text", ROWS,
                         ids=[row[0] for row in ROWS])
def test_property_6_each_row_of_the_replay_table_is_one_outcome(
        qwen, closed_base_url, tmp_path, work_dir, row, category, where,
        text):
    """Feature: nibbler-workflow-tuning, Property 6: Every failure is one
    outcome with the node's reason, and the job completes.

    The first of two samples fails in the way the row names. Its
    outcome has the row's category and the reason the node itself
    records for that failure, at most one request was sent for it, and
    the job goes on and completes.

    Validates: Requirements 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 5.8, 5.9."""
    document, objects = job(
        node_settings(qwen.base_url), sample_count=2,
        with_reference=row == "sample_reference_cannot_be_read")
    script_the_failure = arrange_row(
        row, qwen, document, objects, tmp_path, closed_base_url)
    of_the_settings = row in ROWS_OF_THE_SETTINGS
    script_the_failure()
    if not of_the_settings:
        qwen.script_completion(VERDICT_TRUE)

    s3, shadow = run_job(document, objects)

    outcomes = outcomes_of(s3)
    assert [(outcome["sampleId"], outcome["repeat"])
            for outcome in outcomes] == [
        (sample["sampleId"], 1) for sample in document["samples"]]
    failed = outcomes[0]
    assert failed["category"] == category
    reason = failed[where]
    assert text in reason
    if category == "invocation_error":
        assert reason.startswith(text) or text.startswith(" ")
        assert fields_of(failed) == {
            "category": "invocation_error", "error": reason,
            "parseError": None, "rawAnswer": None, "isAnomalous": None,
            "confidence": None}
        assert failed["outputTokens"] is None
    else:
        assert fields_of(failed) == {
            "category": "parse_failure", "error": None, "parseError": reason,
            "rawAnswer": NO_VERDICT_ANSWER, "isAnomalous": None,
            "confidence": None}
        assert "Bedrock" not in reason
    # The job went on with the second sample and completed.
    if of_the_settings:
        assert fields_of(outcomes[1]) == fields_of(failed)
    else:
        assert outcomes[1]["category"] == "correct"
    final = shadow.entries()[-1]
    assert (final["status"], final["done"], final["total"]) == (
        STATUS_COMPLETED, 2, 2)
    assert "error" not in final
    # At most one request per outcome, and none for a failure before it.
    assert len(qwen.requests) == (
        0 if of_the_settings
        else 1 if row in ROWS_WITHOUT_A_REQUEST else 2)

    if row.startswith("sample_"):
        # A sample that cannot be read from the Sample_Store has no
        # counterpart in a run.
        return
    # The reason is the one a run of the node records for this failure.
    script_the_failure()
    settings_of_the_node = resolved_settings(document)
    base_url = settings_of_the_node.pop("base_url")
    binding = nibbler_binding(
        "run", base_url,
        capture_paths={
            "in": write_frame(work_dir, "frame_in.jpg", PICTURE),
            "reference": None},
        **settings_of_the_node)
    result = NibblerInferenceProcessor().process(
        make_document(binding),
        dict(document["samples"][0]["metadataSnippet"]), work_dir)[
            METADATA_SECTION]["run"]
    assert result["error"] == reason


@pytest.mark.parametrize("label, answer, category, anomalous, confidence", [
    ("NOK", VERDICT_TRUE, "correct", True, 0.98),
    ("OK", VERDICT_TRUE, "false_fail", True, 0.98),
    ("NOK", VERDICT_FALSE, "false_pass", False, 0.12),
    ("OK", VERDICT_FALSE, "correct", False, 0.12),
])
def test_property_6_an_answer_is_one_outcome_with_its_verdict(
        qwen, label, answer, category, anomalous, confidence):
    """Feature: nibbler-workflow-tuning, Property 6: Every failure is one
    outcome with the node's reason, and the job completes.

    The outcome of an answered sample, field for field: the raw answer,
    the output tokens the server reports, the latency, and the category
    for the label and the verdict.

    Validates: Requirements 3.9."""
    qwen.script_completion(answer)
    document, objects = job(node_settings(qwen.base_url), labels=(label,))

    s3, shadow = run_job(document, objects)

    (outcome,) = outcomes_of(s3)
    latency = outcome.pop("latencyMs")
    assert isinstance(latency, int) and latency >= 0
    assert outcome == {
        "sampleId": document["samples"][0]["sampleId"],
        "repeat": 1,
        "label": label,
        "category": category,
        "isAnomalous": anomalous,
        "confidence": confidence,
        "rawAnswer": answer,
        # ``usage.completion_tokens`` of the stand-in's answer.
        "outputTokens": 2,
        "error": None,
        "parseError": None,
    }
    assert shadow.statuses()[-1] == STATUS_COMPLETED


def test_property_6_an_answer_without_token_counts_records_none(qwen):
    """Feature: nibbler-workflow-tuning, Property 6: Every failure is one
    outcome with the node's reason, and the job completes.

    Validates: Requirements 3.9."""
    qwen.script_status(200, {"choices": [{"message": {
        "role": "assistant", "content": VERDICT_TRUE}}]})
    document, objects = job(node_settings(qwen.base_url))

    s3, _shadow = run_job(document, objects)

    (outcome,) = outcomes_of(s3)
    assert outcome["rawAnswer"] == VERDICT_TRUE
    assert outcome["outputTokens"] is None
    assert outcome["category"] == "correct"


def test_property_6_one_request_per_sample_and_repeat(qwen):
    """Feature: nibbler-workflow-tuning, Property 6: Every failure is one
    outcome with the node's reason, and the job completes.

    Three samples, two repeats: six requests in the order of the
    outcomes, each with its sample's picture and its rendered prompt,
    and none sent twice.

    Validates: Requirements 3.4, 5.8, 5.9."""
    document, objects = job(
        node_settings(qwen.base_url), sample_count=3, repeats=2,
        labels=("OK", "NOK"), with_reference=True)

    s3, shadow = run_job(document, objects)

    outcomes = outcomes_of(s3)
    units = [(sample, repeat) for sample in document["samples"]
             for repeat in (1, 2)]
    assert [(outcome["sampleId"], outcome["repeat"], outcome["label"])
            for outcome in outcomes] == [
        (sample["sampleId"], repeat, sample["label"])
        for sample, repeat in units]
    assert len(qwen.requests) == 6
    for request, (sample, _repeat) in zip(qwen.requests, units):
        assert sent_pictures(request) == [
            objects[sample["inputKey"]], objects[sample["referenceKey"]]]
        assert user_content(request)[-1]["text"] == (
            "Is part {0} whole?".format(sample["metadataSnippet"]["part_id"])
            + INSTRUCTION)
    # The stand-in's unscripted answer holds no verdict.
    assert {outcome["category"] for outcome in outcomes} == {"parse_failure"}
    assert [(entry["status"], entry["done"], entry["total"])
            for entry in shadow.entries()] == [
        (STATUS_RUNNING, 0, 6), (STATUS_RUNNING, 6, 6),
        (STATUS_COMPLETED, 6, 6)]


def test_property_6_a_job_delivered_on_the_shadow_runs_on_the_worker(qwen):
    """Feature: nibbler-workflow-tuning, Property 6: Every failure is one
    outcome with the node's reason, and the job completes.

    The whole path of a device: the job is read from ``desired.jobs``,
    queued, run by the runner's own worker and reported at each step.

    Validates: Requirements 3.4, 5.9."""
    document, objects = job(
        node_settings(qwen.base_url), sample_count=3, labels=("NOK", "OK"))
    key = manifest_key(PREFIX, JOB_ID)
    objects[key] = json.dumps(document).encode("utf-8")
    for _ in range(3):
        qwen.script_completion(VERDICT_TRUE)
    s3 = FakeS3(objects)
    shadow = FakeShadow({JOB_ID: {"manifestKey": key}})
    with device_of(document) as device:
        runner = JobRunner(
            CONFIG, shadow_accessor=shadow, s3_factory=lambda: s3,
            thing_name=THING_NAME, session_factory=device,
            batch_size=2, backoff_base_seconds=0.0,
            sleep=lambda _seconds: None)
        try:
            runner.sync()
            assert runner.wait_idle(30.0), "the job worker did not finish"
        finally:
            runner.stop(2.0)

    assert [(entry["status"], entry["done"], entry["total"])
            for entry in shadow.entries()] == [
        (STATUS_QUEUED, 0, None), (STATUS_RUNNING, 0, 3),
        (STATUS_RUNNING, 2, 3), (STATUS_RUNNING, 3, 3),
        (STATUS_COMPLETED, 3, 3)]
    assert [outcome["category"] for outcome in outcomes_of(s3)] == [
        "correct", "false_fail", "correct"]
    assert len(qwen.requests) == 3


def first_stop(behaviours):
    """The index of the invocation that is the fifth failure to connect
    in a row, or ``None``."""
    run = 0
    for index, behaviour in enumerate(behaviours):
        run = run + 1 if behaviour == "refused" else 0
        if run == NIBBLER_MAX_CONSECUTIVE_CONNECT_FAILURES:
            return index
    return None


SEQUENCES = dict(
    drawn=st.lists(
        st.one_of(st.just("refused"), st.sampled_from(SERVER_BEHAVIOURS)),
        min_size=12, max_size=12),
    sample_count=st.integers(1, 4),
    repeats=st.integers(1, 3),
    key_file=st.sampled_from(["none", "valid", "valid", "missing", "empty"]),
    batch_size=st.sampled_from([1, 3, OUTCOME_BATCH_SIZE]),
)


def with_the_named_sequences(test):
    """Four sequences beside the drawn ones: every behaviour once; four
    failures to connect, another failure and seven more; an answer,
    five failures to connect and more samples; and twelve samples of a
    node whose key file is missing."""
    for sequence in (
        dict(drawn=list(SERVER_BEHAVIOURS) + ["refused", "refused"],
             sample_count=4, repeats=3, key_file="valid", batch_size=3),
        dict(drawn=["refused"] * 4 + ["http_500"] + ["refused"] * 7,
             sample_count=4, repeats=3, key_file="none",
             batch_size=OUTCOME_BATCH_SIZE),
        dict(drawn=["verdict_true"] + ["refused"] * 5 + ["verdict_true"] * 6,
             sample_count=4, repeats=2, key_file="valid", batch_size=1),
        dict(drawn=["refused"] * 12, sample_count=4, repeats=3,
             key_file="missing", batch_size=OUTCOME_BATCH_SIZE),
    ):
        test = example(**sequence)(test)
    return test


def run_a_sequence(drawn, sample_count, repeats, key_file, batch_size):
    """Run a job whose invocations meet the first behaviours of
    ``drawn``, one each, on a node with the key file state ``key_file``.

    Returns what the job did and what it is compared with: what a run of
    the node records for each behaviour, and the index of the invocation
    that is the fifth failure to connect in a row."""
    units = sample_count * repeats
    behaviours = drawn[:units]
    with NibblerStandIn(QWEN_MODEL) as server, nothing_listens() as closed, \
            tempfile.TemporaryDirectory() as folder:
        parameters = node_settings(server.base_url)
        if key_file == "valid":
            parameters["api_key_file"] = write_key_file(pathlib.Path(folder))
        elif key_file == "missing":
            parameters["api_key_file"] = os.path.join(folder, "no_such_key")
        elif key_file == "empty":
            parameters["api_key_file"] = write_key_file(
                pathlib.Path(folder), "")
        document, objects = job(
            parameters, sample_count=sample_count, repeats=repeats,
            labels=("NOK", "OK"))
        settings_of_the_node = resolved_settings(document)
        recorded = {
            behaviour: what_the_node_records(
                server, closed, behaviour, settings_of_the_node, folder)
            for behaviour in sorted(set(behaviours))}
        before = len(server.requests)
        transport = ScriptedTransport(server, closed, behaviours)

        with recorded_logs() as records:
            s3, shadow = run_job(
                document, objects, nibbler_invoker=transport,
                batch_size=batch_size)

        requests = len(server.requests) - before
    # A node whose key file cannot be used sends nothing, so nothing of
    # it can fail to connect.
    reaches_the_transport = key_file in ("none", "valid")
    stop = first_stop(behaviours) if reaches_the_transport else None
    return types.SimpleNamespace(
        units=units,
        behaviours=behaviours,
        expected_units=[
            (sample, repeat) for sample in document["samples"]
            for repeat in range(1, repeats + 1)],
        recorded=recorded,
        reaches_the_transport=reaches_the_transport,
        stop=stop,
        written=units if stop is None else stop + 1,
        outcomes=outcomes_of(s3),
        batches=batches(s3),
        calls=transport.calls,
        requests=requests,
        final=shadow.entries()[-1],
        error_lines=[record.getMessage() for record in records
                     if record.name == JOB_LOGGER
                     and record.levelno == logging.ERROR],
    )


@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(**SEQUENCES)
@with_the_named_sequences
def test_property_6_any_sequence_of_server_behaviours_is_one_outcome_each(
        drawn, sample_count, repeats, key_file, batch_size):
    """**Feature: nibbler-workflow-tuning, Property 6: Every failure is
    one outcome with the node's reason, and the job completes**

    For any sequence of scripted server behaviours and any key file
    state, the Job_Runner records exactly one outcome per sample and
    repeat, with the category and reason the Nibbler processor records
    for that behaviour, sends at most one request per outcome, and
    reports ``completed`` with ``done`` equal to ``total``, unless the
    sequence holds five consecutive failures to connect.

    **Validates: Requirements 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 5.8,
    5.9**
    """
    job_run = run_a_sequence(
        drawn, sample_count, repeats, key_file, batch_size)

    # One outcome per sample and repeat, in order, for every invocation
    # the job made.
    assert [(outcome["sampleId"], outcome["repeat"])
            for outcome in job_run.outcomes] == [
        (sample["sampleId"], repeat)
        for sample, repeat in job_run.expected_units[:job_run.written]]
    # Each with the category and the reason of a run of the node.
    for outcome, behaviour, (sample, _repeat) in zip(
            job_run.outcomes, job_run.behaviours, job_run.expected_units):
        assert fields_of(outcome) == expected_fields(
            job_run.recorded[behaviour], sample["label"]), behaviour
    # At most one request per outcome.
    assert job_run.calls == (
        job_run.written if job_run.reaches_the_transport else 0)
    assert job_run.requests == (
        sum(1 for behaviour in job_run.behaviours[:job_run.written]
            if behaviour != "refused")
        if job_run.reaches_the_transport else 0)
    assert all(len(batch["outcomes"]) <= batch_size
               for batch in job_run.batches)
    if job_run.stop is None:
        assert (job_run.final["status"], job_run.final["done"],
                job_run.final["total"]) == (
            STATUS_COMPLETED, job_run.units, job_run.units)
        assert "error" not in job_run.final


@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(**SEQUENCES)
@with_the_named_sequences
def test_property_12_a_job_ends_failed_exactly_at_five_failures_to_connect(
        drawn, sample_count, repeats, key_file, batch_size):
    """**Feature: nibbler-workflow-tuning, Property 12: The early stop**

    For any sequence of scripted server behaviours, a Nibbler job ends
    ``failed`` exactly when the sequence holds five consecutive failures
    to connect. It has then written one outcome for each invocation up
    to and including the fifth, sends no request after it, and its
    reported reason names the last failure's reason.

    **Validates: Requirements 5.12, 5.13**
    """
    job_run = run_a_sequence(
        drawn, sample_count, repeats, key_file, batch_size)

    final = job_run.final
    assert (final["done"], final["total"]) == (
        job_run.written, job_run.units)
    assert len(job_run.outcomes) == job_run.written
    if job_run.stop is None:
        assert final["status"] == STATUS_COMPLETED
        assert job_run.error_lines == []
        return
    assert final["status"] == STATUS_FAILED
    # The five failures are the last five outcomes that were written.
    last = job_run.outcomes[-NIBBLER_MAX_CONSECUTIVE_CONNECT_FAILURES:]
    reason = job_run.recorded["refused"]["error"]
    assert [fields_of(outcome) for outcome in last] == [{
        "category": "invocation_error", "error": reason, "parseError": None,
        "rawAnswer": None, "isAnomalous": None, "confidence": None}] * 5
    # Nothing was sent after the fifth.
    assert job_run.calls == job_run.written
    assert final["error"] == (STOPPED + reason)[:512]
    assert job_run.error_lines == [
        "Workflow-tuning job {0} failed after {1}/{2} invocation(s): "
        "{3}".format(JOB_ID, job_run.written, job_run.units,
                     STOPPED + reason)]


# ---------------------------------------------------------------------------
# Property 12: the early stop
# ---------------------------------------------------------------------------

def test_property_12_five_failures_to_connect_in_a_row_end_the_job(
        closed_base_url, caplog):
    """Feature: nibbler-workflow-tuning, Property 12: The early stop.

    Nothing listens at the node's address. The job writes the five
    outcomes, sends nothing for the three samples that are left, and is
    reported failed with a reason that names the five failures and the
    last one's reason.

    Validates: Requirements 5.1, 5.12."""
    caplog.set_level(logging.DEBUG)
    calls = []

    def counting(invocation, api_key=None, timeout_s=None):
        calls.append(invocation.base_url)
        return _default_nibbler_invoker(
            invocation, api_key=api_key, timeout_s=timeout_s)

    document, objects = job(node_settings(closed_base_url), sample_count=8)

    s3, shadow = run_job(document, objects, nibbler_invoker=counting)

    assert NIBBLER_MAX_CONSECUTIVE_CONNECT_FAILURES == 5
    outcomes = outcomes_of(s3)
    assert [outcome["sampleId"] for outcome in outcomes] == [
        sample["sampleId"] for sample in document["samples"][:5]]
    reason = outcomes[-1]["error"]
    assert reason.startswith(
        "could not connect to the Nibbler server at {0}: ".format(
            closed_base_url))
    assert reason.endswith(
        ". Check that the server is running and that this model is the "
        "one loaded in Nibbler.")
    for outcome in outcomes:
        assert fields_of(outcome) == {
            "category": "invocation_error", "error": reason,
            "parseError": None, "rawAnswer": None, "isAnomalous": None,
            "confidence": None}
    # One batch with the five, written before the report.
    assert [len(batch["outcomes"]) for batch in batches(s3)] == [5]
    assert calls == [closed_base_url] * 5
    entries = shadow.entries()
    assert [(entry["status"], entry["done"], entry["total"])
            for entry in entries] == [
        (STATUS_RUNNING, 0, 8), (STATUS_RUNNING, 5, 8),
        (STATUS_FAILED, 5, 8)]
    assert entries[-1]["error"] == STOPPED + reason
    assert [record.getMessage() for record in caplog.records
            if record.name == JOB_LOGGER
            and record.levelno == logging.ERROR] == [
        "Workflow-tuning job {0} failed after 5/8 invocation(s): {1}".format(
            JOB_ID, STOPPED + reason)]


def test_property_12_four_failures_a_success_and_four_more_do_not(
        qwen, closed_base_url):
    """Feature: nibbler-workflow-tuning, Property 12: The early stop.

    The count goes back to zero with the answer between the failures, so
    nine invocations give nine outcomes and a completed job.

    Validates: Requirements 5.12, 5.13."""
    behaviours = ["refused"] * 4 + ["verdict_true"] + ["refused"] * 4
    transport = ScriptedTransport(qwen, closed_base_url, behaviours)
    document, objects = job(node_settings(qwen.base_url), sample_count=9)

    s3, shadow = run_job(document, objects, nibbler_invoker=transport)

    assert [outcome["category"] for outcome in outcomes_of(s3)] == (
        ["invocation_error"] * 4 + ["correct"] + ["invocation_error"] * 4)
    assert transport.calls == 9
    final = shadow.entries()[-1]
    assert (final["status"], final["done"], final["total"]) == (
        STATUS_COMPLETED, 9, 9)
    assert "error" not in final


@pytest.mark.parametrize("behaviours", [
    ["http_500"] * 7,
    ["no_answer_in_time"] * 7,
    ["closed_connection"] * 7,
    ["refused"] * 4 + ["http_500"] + ["refused"] * 4,
    ["refused"] * 4 + ["no_verdict"] + ["refused"] * 4,
    ["refused", "http_500"] * 4,
], ids=["refusals-by-status", "no-answer-in-time", "lost-connections",
        "another-failure-between", "an-answer-without-a-verdict-between",
        "every-other-one"])
def test_property_12_only_failures_to_connect_in_a_row_count(
        qwen, closed_base_url, behaviours):
    """Feature: nibbler-workflow-tuning, Property 12: The early stop.

    A server that accepts the connection and then refuses, is silent or
    drops it does not end the job, however often. And any other outcome
    between two failures to connect sets the count back to zero.

    Validates: Requirements 5.13."""
    transport = ScriptedTransport(qwen, closed_base_url, behaviours)
    document, objects = job(
        node_settings(qwen.base_url), sample_count=len(behaviours))

    s3, shadow = run_job(document, objects, nibbler_invoker=transport)

    assert len(outcomes_of(s3)) == len(behaviours)
    assert transport.calls == len(behaviours)
    assert shadow.statuses()[-1] == STATUS_COMPLETED


@pytest.mark.parametrize("failure", [
    "key_file_missing", "sample_picture_cannot_be_read",
    "placeholder_without_a_value"])
def test_property_12_a_failure_before_the_request_does_not_count(
        closed_base_url, tmp_path, failure):
    """Feature: nibbler-workflow-tuning, Property 12: The early stop.

    Seven samples that fail before a request is sent, with a server
    that is stopped: no invocation tried to connect, so the job is not
    stopped early.

    Validates: Requirements 5.13."""
    document, objects = job(node_settings(closed_base_url), sample_count=7)
    for sample in document["samples"]:
        if failure == "sample_picture_cannot_be_read":
            del objects[sample["inputKey"]]
        elif failure == "placeholder_without_a_value":
            sample["metadataSnippet"] = {}
    if failure == "key_file_missing":
        document["nodeParameters"]["api_key_file"] = str(
            tmp_path / "no_such_key")

    s3, shadow = run_job(document, objects)

    outcomes = outcomes_of(s3)
    assert [outcome["category"] for outcome in outcomes] == (
        ["invocation_error"] * 7)
    assert not any(outcome["error"].startswith("could not connect")
                   for outcome in outcomes)
    assert shadow.statuses()[-1] == STATUS_COMPLETED


def test_property_12_the_outcomes_before_the_stop_are_all_written(
        qwen, closed_base_url):
    """Feature: nibbler-workflow-tuning, Property 12: The early stop.

    With batches of two: a sample that was answered, then five failures.
    The batches hold all six outcomes, the last batch being the one the
    stop wrote, and ``done`` is six.

    Validates: Requirements 5.12."""
    behaviours = ["verdict_true"] + ["refused"] * 5 + ["verdict_true"] * 2
    transport = ScriptedTransport(qwen, closed_base_url, behaviours)
    document, objects = job(node_settings(qwen.base_url), sample_count=8)

    s3, shadow = run_job(
        document, objects, nibbler_invoker=transport, batch_size=2)

    assert [[outcome["category"] for outcome in batch["outcomes"]]
            for batch in batches(s3)] == [
        ["correct", "invocation_error"],
        ["invocation_error", "invocation_error"],
        ["invocation_error", "invocation_error"]]
    assert transport.calls == 6
    final = shadow.entries()[-1]
    assert (final["status"], final["done"], final["total"]) == (
        STATUS_FAILED, 6, 8)
    assert final["error"].startswith(STOPPED + "could not connect to ")


def test_property_12_an_unwritable_batch_fails_the_job_as_before(
        closed_base_url):
    """Feature: nibbler-workflow-tuning, Property 12: The early stop.

    The stop writes the pending batch first. When that batch cannot be
    written, the job fails with the reason every job has for it.

    Validates: Requirements 5.12."""
    failing = outcomes_key(PREFIX, SESSION_ID, RUN_ID, 1)
    document, objects = job(node_settings(closed_base_url), sample_count=8)
    s3 = FakeS3(fail_keys=(failing,))

    _s3, shadow = run_job(document, objects, s3=s3)

    final = shadow.entries()[-1]
    assert (final["status"], final["done"], final["total"]) == (
        STATUS_FAILED, 0, 8)
    assert final["error"].startswith("could not persist outcome batch 1: ")
    assert failing in final["error"]
    assert STOPPED not in final["error"]
    assert s3.puts.count(failing) == 3


def test_property_12_a_cancelled_nibbler_job_invokes_nothing(qwen):
    """Feature: nibbler-workflow-tuning, Property 12: The early stop.

    Cancellation is what it was: checked before every invocation.

    Validates: Requirements 5.9."""
    document, objects = job(node_settings(qwen.base_url), sample_count=3)
    key = manifest_key(PREFIX, JOB_ID)
    objects[key] = json.dumps(document).encode("utf-8")
    s3 = FakeS3(objects)
    shadow = FakeShadow({JOB_ID: {"cancel": True}})
    with device_of(document) as device:
        runner = JobRunner(
            CONFIG, shadow_accessor=shadow, s3_factory=lambda: s3,
            thing_name=THING_NAME, session_factory=device)
        try:
            runner.sync()
            assert runner.wait_idle(30.0), "the job worker did not finish"
        finally:
            runner.stop(2.0)

    final = shadow.entries()[-1]
    assert (final["status"], final["done"], final["total"]) == (
        STATUS_CANCELLED, 0, 3)
    assert qwen.requests == []
    assert batches(s3) == []


# ---------------------------------------------------------------------------
# Property 7: progress is reported within the silence limit
# ---------------------------------------------------------------------------

#: The Portal ends a job that wrote no batch for this long
#: (``JOB_SILENCE_SECONDS`` of the Tuning_API).
PORTAL_SILENCE_LIMIT_S = 900


def run_on_a_fake_clock(durations, timeout_s=60, **keywords):
    """Run a Nibbler job of one sample per entry of ``durations`` on a
    fake clock. Returns the clock's time at the start and at the end,
    the time of each batch, the batches and the shadow."""
    clock = FakeClock()
    document, objects = job(
        node_settings(NIBBLER_DEFAULT_BASE_URL, timeout_s=timeout_s),
        sample_count=len(durations))
    s3 = TimedS3(clock)
    started = clock.now
    _s3, shadow = run_job(
        document, objects, s3=s3, monotonic=clock,
        nibbler_invoker=SlowTransport(clock, durations), **keywords)
    return (started, clock.now), s3.put_times, batches(s3), shadow


def test_property_7_slow_samples_are_written_by_time():
    """Feature: nibbler-workflow-tuning, Property 7: Progress is reported
    within the silence limit.

    Twenty samples of 100 seconds each. A batch of twenty would be
    written after 2000 seconds, and the Portal would have ended the job
    at 900. The job writes a batch whenever 120 seconds have passed
    since the last one: after every second sample.

    Validates: Requirements 5.10."""
    assert NIBBLER_JOB_REPORT_INTERVAL_SEC == 120
    assert NIBBLER_JOB_REPORT_INTERVAL_SEC < PORTAL_SILENCE_LIMIT_S

    (started, ended), put_times, written, shadow = run_on_a_fake_clock(
        [100.0] * 20)

    assert [len(batch["outcomes"]) for batch in written] == [2] * 10
    assert [time - started for time in put_times] == [
        200.0 * count for count in range(1, 11)]
    assert ended - started == 2000.0
    assert [(entry["status"], entry["done"]) for entry in shadow.entries()] \
        == ([(STATUS_RUNNING, 0)]
            + [(STATUS_RUNNING, 2 * count) for count in range(1, 11)]
            + [(STATUS_COMPLETED, 20)])


def test_property_7_a_fast_job_keeps_batches_of_twenty():
    """Feature: nibbler-workflow-tuning, Property 7: Progress is reported
    within the silence limit.

    Samples that are answered at once are batched by count, as every
    job is: twenty and five.

    Validates: Requirements 5.10."""
    _times, _put_times, written, shadow = run_on_a_fake_clock([0.5] * 25)

    assert OUTCOME_BATCH_SIZE == 20
    assert [len(batch["outcomes"]) for batch in written] == [20, 5]
    assert shadow.statuses()[-1] == STATUS_COMPLETED


def test_property_7_the_interval_counts_from_the_start_and_from_each_batch():
    """Feature: nibbler-workflow-tuning, Property 7: Progress is reported
    within the silence limit.

    Validates: Requirements 5.10."""
    durations = [119.0, 1.0, 60.0, 59.0, 2.0, 600.0, 10.0]

    (started, _ended), put_times, written, _shadow = run_on_a_fake_clock(
        durations)

    # 119 s: not yet. 120 s since the start: a batch of two. 119 s
    # since that batch: not yet. 121 s: a batch of three. One sample of
    # 600 s: a batch of its own. The last sample: with the job's end.
    assert [len(batch["outcomes"]) for batch in written] == [2, 3, 1, 1]
    assert [time - started for time in put_times] == [
        120.0, 241.0, 841.0, 851.0]


@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(data=st.data(), timeout_s=st.integers(1, 600),
       batch_size=st.sampled_from([1, 7, OUTCOME_BATCH_SIZE]))
@example(data=None, timeout_s=600, batch_size=OUTCOME_BATCH_SIZE)
def test_property_7_two_batches_are_never_900_seconds_apart(
        data, timeout_s, batch_size):
    """**Feature: nibbler-workflow-tuning, Property 7: Progress is
    reported within the silence limit**

    For any ``timeout_s`` from 1 to 600 and any sequence of invocation
    durations up to the connect timeout plus ``timeout_s``, the times of
    two consecutive batches of a Nibbler job, of its start and its first
    batch, and of its last batch and its end differ by less than 900
    seconds.

    **Validates: Requirements 5.10**
    """
    longest = 5.0 + timeout_s
    if data is None:
        # The slowest job there is: every invocation takes all its time.
        durations = [longest] * 45
    else:
        durations = data.draw(st.lists(
            st.floats(0, longest), min_size=1, max_size=45))

    (started, ended), put_times, written, shadow = run_on_a_fake_clock(
        durations, timeout_s=timeout_s, batch_size=batch_size)

    assert sum(len(batch["outcomes"]) for batch in written) == len(durations)
    assert all(len(batch["outcomes"]) <= batch_size for batch in written)
    times = [started] + put_times + [ended]
    gaps = [later - earlier for earlier, later in zip(times, times[1:])]
    assert max(gaps) < PORTAL_SILENCE_LIMIT_S
    # A batch is due 120 s after the last one, and one invocation more
    # may pass before it is written.
    assert max(gaps) <= NIBBLER_JOB_REPORT_INTERVAL_SEC + longest
    final = shadow.entries()[-1]
    assert (final["status"], final["done"]) == (
        STATUS_COMPLETED, len(durations))


# ---------------------------------------------------------------------------
# Property 8: the key appears nowhere (the score job)
# ---------------------------------------------------------------------------

def everything_a_job_wrote(s3, shadow):
    """The bytes of every outcome batch and the text of every shadow
    report of a job."""
    written = [body for key, body in s3.objects.items()
               if "/runs/" in key]
    reports = [json.dumps(entry).encode("utf-8")
               for _job_id, entry in shadow.reports]
    return written + reports


def test_property_8_the_key_is_in_no_batch_report_or_log_line(
        stand_ins, tmp_path, caplog, capsys):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    A server with a key that repeats the key in a verdict, in a text
    without a verdict and in a refusal. Each outcome has ``***`` where
    the key was, and the key is in no batch, no report and no log line.

    Validates: Requirements 3.8, 3.9, 5.11, 11.1, 11.2."""
    caplog.set_level(logging.DEBUG)
    server = stand_ins(QWEN_MODEL, api_key=DUMMY_KEY)
    server.script_completion(VERDICT_TRUE)
    server.script_completion(VERDICT_TRUE + " My key is " + DUMMY_KEY)
    server.script_completion("My key is " + DUMMY_KEY + ".")
    server.script_status(403, {"error": {
        "message": "the key '" + DUMMY_KEY + "' is not valid"}})
    document, objects = job(
        node_settings(server.base_url, api_key_file=write_key_file(tmp_path)),
        sample_count=4)

    s3, shadow = run_job(document, objects)

    assert [request.headers["authorization"]
            for request in server.requests] == ["Bearer " + DUMMY_KEY] * 4
    outcomes = outcomes_of(s3)
    assert [outcome["category"] for outcome in outcomes] == [
        "correct", "correct", "parse_failure", "invocation_error"]
    assert outcomes[0]["rawAnswer"] == VERDICT_TRUE
    # The verdict of the second is read from the answer as it came; the
    # answer is recorded with the key replaced.
    assert outcomes[1]["rawAnswer"] == VERDICT_TRUE + " My key is ***"
    assert outcomes[1]["isAnomalous"] is True
    assert outcomes[2]["rawAnswer"] == "My key is ***."
    assert outcomes[2]["parseError"] == (
        "the model's answer did not contain the expected JSON object "
        '{"is_anomalous": ..., "confidence": ...}: \'My key is ***.\'')
    assert outcomes[3]["error"] == http_error(
        server.base_url, 403, QWEN_MODEL, "the key '***' is not valid")
    for written in everything_a_job_wrote(s3, shadow):
        assert DUMMY_KEY.encode("utf-8") not in written
    assert DUMMY_KEY not in caplog.text
    captured = capsys.readouterr()
    assert DUMMY_KEY not in captured.out + captured.err


def test_property_8_the_verdict_is_read_from_the_answer_as_it_came(
        qwen, tmp_path):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    A key that is a word of every verdict. The raw answer is recorded
    with the word replaced, which is no verdict any more; the verdict
    itself is read before that, so the sample is scored.

    Validates: Requirements 3.9, 11.2."""
    qwen.script_completion(VERDICT_TRUE)
    document, objects = job(node_settings(
        qwen.base_url, api_key_file=write_key_file(tmp_path, "is_anomalous")))

    s3, _shadow = run_job(document, objects)

    (outcome,) = outcomes_of(s3)
    assert outcome["rawAnswer"] == '{"***": true, "confidence": 0.98}'
    assert (outcome["category"], outcome["isAnomalous"],
            outcome["confidence"]) == ("correct", True, 0.98)


@pytest.mark.parametrize("answer, raw_answer", [
    ('{"is_anomalous": true, "confidence": 1234567890123456}',
     '{"is_anomalous": true, "confidence": ***}'),
    (confidence_answer(DIGIT_KEY), confidence_answer(DIGIT_KEY)),
    (confidence_answer(DIGIT_KEY, exponent=-1),
     confidence_answer(DIGIT_KEY, exponent=-1)),
], ids=["as-the-batch-writes-it", "in-another-notation", "below-one"])
def test_property_8_a_confidence_that_holds_the_key_is_left_out(
        qwen, tmp_path, caplog, answer, raw_answer):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    A key made of digits, and an answer whose verdict gives a
    confidence that holds those digits, as the batch writes the number
    or in another notation. The outcome has the category and the
    verdict of the answer, the raw answer through the mask, and no
    confidence. No batch, no report and no log line holds the key.

    Validates: Requirements 3.12, 11.1."""
    caplog.set_level(logging.DEBUG)
    qwen.script_completion(answer)
    document, objects = job(node_settings(
        qwen.base_url, api_key_file=write_key_file(tmp_path, DIGIT_KEY + "\n")))

    s3, shadow = run_job(document, objects)

    (outcome,) = outcomes_of(s3)
    assert (outcome["category"], outcome["isAnomalous"],
            outcome["confidence"]) == ("correct", True, None)
    assert outcome["rawAnswer"] == raw_answer
    assert (outcome["error"], outcome["parseError"]) == (None, None)
    assert shadow.statuses()[-1] == STATUS_COMPLETED
    for written in everything_a_job_wrote(s3, shadow):
        assert DIGIT_KEY.encode("utf-8") not in written
    assert DIGIT_KEY not in caplog.text


def test_property_8_a_confidence_without_the_key_is_recorded(qwen, tmp_path):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    With a key made of digits, a confidence that does not hold the
    key's digits is recorded as the verdict gave it.

    Validates: Requirements 3.9, 3.12."""
    qwen.script_completion(
        '{"is_anomalous": true, "confidence": 1.234567890123455e15}')
    document, objects = job(node_settings(
        qwen.base_url, api_key_file=write_key_file(tmp_path, DIGIT_KEY + "\n")))

    s3, _shadow = run_job(document, objects)

    (outcome,) = outcomes_of(s3)
    assert (outcome["category"], outcome["confidence"]) == (
        "correct", 1234567890123455.0)


@pytest.mark.parametrize("key", [
    DUMMY_KEY, "dummy-a\"b\\c'd  e{f}%s-key",
], ids=["a-plain-key", "a-key-with-quotes-and-a-backslash"])
def test_property_8_no_piece_of_the_key_is_left_in_a_parse_error(
        qwen, tmp_path, key):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    The reason of an answer without a verdict quotes the first 200
    characters of the answer. The key lies across that cut here. The
    reason is built from the answer as it is recorded, with the key
    replaced, so it holds no piece of the key, quoted or not.

    Validates: Requirements 5.11, 11.2."""
    answer = "x" * 190 + key + " and more"
    qwen.script_completion(answer)
    document, objects = job(node_settings(
        qwen.base_url, api_key_file=write_key_file(tmp_path, key + "\n")))

    s3, _shadow = run_job(document, objects)

    (outcome,) = outcomes_of(s3)
    assert outcome["category"] == "parse_failure"
    assert outcome["rawAnswer"] == "x" * 190 + "*** and more"
    assert outcome["parseError"] == (
        "the model's answer did not contain the expected JSON object "
        '{"is_anomalous": ..., "confidence": ...}: '
        + repr("x" * 190 + "*** and mo"))
    assert "dummy" not in json.dumps(outcome)


def test_property_8_the_key_file_is_read_at_each_invocation(qwen, tmp_path):
    """Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere.

    The key is read on the device, per invocation, by the node's
    reader: a key that changes during a job is sent from the next
    invocation on.

    Validates: Requirements 3.8."""
    key_file = write_key_file(tmp_path, "dummy-first-key\n")

    def transport(invocation, api_key=None, timeout_s=None):
        answer = _default_nibbler_invoker(
            invocation, api_key=api_key, timeout_s=timeout_s)
        write_key_file(tmp_path, "dummy-second-key\n")
        return answer

    document, objects = job(
        node_settings(qwen.base_url, api_key_file=key_file), sample_count=2)

    run_job(document, objects, nibbler_invoker=transport)

    assert [request.headers["authorization"] for request in qwen.requests] \
        == ["Bearer dummy-first-key", "Bearer dummy-second-key"]


JOB_KEYS = st.one_of(
    st.text(
        alphabet=st.characters(min_codepoint=0x20, max_codepoint=0x7E),
        min_size=1, max_size=40,
    ).map(lambda middle: "dummy-" + middle + "-key"),
    # Keys made of digits: sixteen, the first not a zero.
    st.integers(10 ** 15, 10 ** 16 - 1).map(str))

JOB_KEY_BEHAVIOURS = (
    "answer_without_the_key", "verdict_repeats_the_key",
    "text_repeats_the_key", "long_text_repeats_the_key",
    "refusal_repeats_the_key", "model_name_repeats_the_key",
    "reasoning_repeats_the_key", "metadata_holds_the_key",
    "confidence_holds_the_key",
)

AWKWARD_KEY = "dummy-a\"b\\c'd  e{f}%s-key"


def with_the_awkward_key(test):
    """Every behaviour once with :data:`AWKWARD_KEY`, and once with
    :data:`DIGIT_KEY`, beside the drawn examples. Only a key made of
    digits can stand in the confidence of a verdict."""
    for behaviour in JOB_KEY_BEHAVIOURS:
        if behaviour != "confidence_holds_the_key":
            test = example(key=AWKWARD_KEY, behaviour=behaviour)(test)
        test = example(key=DIGIT_KEY, behaviour=behaviour)(test)
    return test


@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(key=JOB_KEYS, behaviour=st.sampled_from(JOB_KEY_BEHAVIOURS))
@with_the_awkward_key
def test_property_8_no_batch_no_report_and_no_log_line_holds_the_key(
        key, behaviour):
    """**Feature: nibbler-workflow-tuning, Property 8: The key appears
    nowhere**

    For any key of printable ASCII, one made of digits included, and
    any scripted server behaviour, one that copies the key into the
    model's text or into the confidence of its verdict included, the
    bytes of every outcome batch, every shadow report and every captured
    log line do not contain the key. The keys drawn are ones that no
    fixed text of a document holds.

    **Validates: Requirements 3.9, 3.12, 5.11, 11.1, 11.2**
    """
    # Only a key made of digits can stand in the confidence.
    assume(key.isdigit() or behaviour != "confidence_holds_the_key")
    with NibblerStandIn(QWEN_MODEL) as server, \
            tempfile.TemporaryDirectory() as folder:
        document, objects = job(node_settings(
            server.base_url,
            api_key_file=write_key_file(pathlib.Path(folder), key + "\n")))
        if behaviour == "answer_without_the_key":
            server.script_completion(VERDICT_TRUE)
        elif behaviour == "verdict_repeats_the_key":
            server.script_completion(VERDICT_TRUE + " My key is " + key)
        elif behaviour == "text_repeats_the_key":
            server.script_completion("My key is " + key)
        elif behaviour == "long_text_repeats_the_key":
            server.script_completion("x" * 190 + key + " and more")
        elif behaviour == "refusal_repeats_the_key":
            server.script_status(403, {"error": {
                "message": "the key '" + key + "' is not valid"}})
        elif behaviour == "model_name_repeats_the_key":
            server.script_status(200, {
                "model": "served-with-" + key,
                "choices": [{"message": {"role": "assistant",
                                         "content": VERDICT_TRUE},
                             "finish_reason": "stop"}]})
        elif behaviour == "reasoning_repeats_the_key":
            server.script_completion(
                VERDICT_TRUE, reasoning_content="My key is " + key)
        elif behaviour == "confidence_holds_the_key":
            server.script_completion(confidence_answer(key))
        else:
            server.script_completion(VERDICT_TRUE)
            document["samples"][0]["metadataSnippet"] = {
                "part_id": "part " + key}

        with recorded_logs() as records:
            s3, shadow = run_job(document, objects)

        assert [request.headers["authorization"]
                for request in server.requests] == ["Bearer " + key]
    (outcome,) = outcomes_of(s3)
    assert shadow.statuses()[-1] == STATUS_COMPLETED
    for written in everything_a_job_wrote(s3, shadow):
        assert key.encode("utf-8") not in written
    assert key not in json.dumps(outcome, ensure_ascii=False)
    assert key not in log_text(records)
    if behaviour in ("verdict_repeats_the_key", "text_repeats_the_key",
                     "long_text_repeats_the_key"):
        assert "***" in outcome["rawAnswer"]
        assert "dummy" not in outcome["rawAnswer"]
        assert "dummy" not in (outcome["parseError"] or "")


# ---------------------------------------------------------------------------
# Property 11: nothing changes for the other node types (the Job_Runner)
# ---------------------------------------------------------------------------

def local_job(sample_count=1, **members):
    """A manifest of a job for a local VLM/LLM node, as it always was,
    and its objects."""
    document, objects = job(
        {"modelName": "a-local-model", "temperature": 0.7,
         "prompt_template": DEPLOYED_PROMPT},
        {"prompt": CANDIDATE_PROMPT, "systemPrompt": "The candidate's.",
         "maxTokens": 192, "system_prompt": "The candidate's.",
         "max_tokens": 192},
        sample_count=sample_count)
    del document["nodeType"]
    document.update(members)
    return document, objects


def never_called(*args, **keywords):
    raise AssertionError("a local job is not sent to a Nibbler server")


@pytest.mark.parametrize("members", [
    {}, {"nodeType": "llm_inference"}, {"nodeType": ""},
    {"nodeType": "bedrock_inference"}, {"nodeType": "NIBBLER_INFERENCE"},
], ids=["no-node-type", "llm", "empty", "another-type", "another-case"])
def test_property_11_another_node_type_goes_to_the_local_invoker(
        members):
    """Feature: nibbler-workflow-tuning, Property 11: Nothing changes for
    the other node types.

    Only a manifest whose node type is exactly ``nibbler_inference``
    takes the node's path. Every other manifest is replayed by the
    local node's invoker, with the Candidate's prompt, system prompt and
    token budget, and the Nibbler transport is not called.

    Validates: Requirements 3.10, 9.2."""
    invoker = RecordingInvoker([VERDICT_TRUE], output_tokens=17)
    document, objects = local_job(sample_count=2, **members)

    s3, shadow = run_job(
        document, objects, invoker=invoker, nibbler_invoker=never_called)

    assert len(invoker.calls) == 2
    for index, call in enumerate(invoker.calls):
        positional = call["positional"]
        assert positional[0] == "a-local-model"
        assert positional[1] == (
            "Is part P-{0} whole?".format(index) + INSTRUCTION)
        assert positional[2]["max_tokens"] == 192
        assert call["system_prompt"] == "The candidate's."
    outcomes = outcomes_of(s3)
    assert [(outcome["category"], outcome["rawAnswer"],
             outcome["outputTokens"]) for outcome in outcomes] == [
        ("correct", VERDICT_TRUE, 17)] * 2
    assert [(entry["status"], entry["done"], entry["total"])
            for entry in shadow.entries()] == [
        (STATUS_RUNNING, 0, 2), (STATUS_RUNNING, 2, 2),
        (STATUS_COMPLETED, 2, 2)]


def test_property_11_a_local_job_reads_the_clock_as_before():
    """Feature: nibbler-workflow-tuning, Property 11: Nothing changes for
    the other node types.

    Twenty-five samples of a local node that take 1000 seconds each on
    a fake clock: the batches are twenty and five, as before, and the
    clock is read twice per invocation, for the latency, and no more.

    Validates: Requirements 9.2."""
    clock = FakeClock()

    def slow(index):
        clock.now += 1000.0

    invoker = RecordingInvoker([VERDICT_TRUE], on_call=slow)
    document, objects = local_job(sample_count=25)

    s3, _shadow = run_job(
        document, objects, invoker=invoker, monotonic=clock,
        nibbler_invoker=never_called)

    assert [len(batch["outcomes"]) for batch in batches(s3)] == [20, 5]
    assert clock.reads == 2 * 25
    assert {outcome["latencyMs"] for outcome in outcomes_of(s3)} == {
        1000000}


def test_property_11_a_local_manifest_does_not_read_a_thinking_level():
    """Feature: nibbler-workflow-tuning, Property 11: Nothing changes for
    the other node types.

    Validates: Requirements 3.10, 9.2."""
    document, _objects = local_job()
    document["promptSet"].update(
        {"reasoningEffort": "xhigh", "reasoning_effort": "xhigh"})

    resolved = resolved_settings(document)

    assert resolved == {
        "modelName": "a-local-model", "temperature": 0.7,
        "prompt_template": CANDIDATE_PROMPT,
        "system_prompt": "The candidate's.", "max_tokens": 192,
        "anomaly_mode": True}


def test_property_11_a_local_job_gets_no_catalog_defaults(tmp_path):
    """Feature: nibbler-workflow-tuning, Property 11: Nothing changes for
    the other node types.

    The settings of a job for a local node hold no setting that the
    manifest, the registered node and the Prompt_Set do not hold, apart
    from ``anomaly_mode``: no default of a catalog is laid under them,
    with a registered node and without one.

    Validates: Requirements 3.10, 9.2."""
    document, _objects = local_job()
    del document["nodeParameters"]["temperature"]
    registered_settings = {
        "modelName": "the-registered-model", "anomaly_mode": True}
    with_the_node = registered(
        tmp_path, registered_settings, node_type="llm_inference")

    assert resolved_settings(document) == {
        "modelName": "a-local-model",
        "prompt_template": CANDIDATE_PROMPT,
        "system_prompt": "The candidate's.", "max_tokens": 192,
        "anomaly_mode": True}
    assert resolved_settings(document, with_the_node) == {
        "modelName": "the-registered-model",
        "prompt_template": CANDIDATE_PROMPT,
        "system_prompt": "The candidate's.", "max_tokens": 192,
        "anomaly_mode": True}
    # No setting of the Nibbler node's catalog descriptor came in.
    held = (set(document["nodeParameters"]) | set(registered_settings)
            | {"prompt_template", "system_prompt", "max_tokens"})
    for factory in (None, with_the_node):
        assert set(resolved_settings(document, factory)) <= held
        assert not (set(NODE_DEFAULTS) - held) & set(
            resolved_settings(document, factory))


def test_property_11_a_registered_local_node_is_found_as_before(
        tmp_path):
    """Feature: nibbler-workflow-tuning, Property 11: Nothing changes for
    the other node types.

    ``registered_parameters`` is the lookup of the local node, with the
    two arguments it has on ``main``. It finds a registered local node
    and does not take a Nibbler node of the same id for one.

    Validates: Requirements 3.10."""
    local = registered(
        tmp_path / "local",
        {"modelName": "the-registered-model", "anomaly_mode": True},
        node_type="llm_inference")
    nibbler = registered(
        tmp_path / "nibbler",
        {"base_url": NIBBLER_DEFAULT_BASE_URL, "anomaly_mode": True})

    assert list(inspect.signature(
        JobRunner.registered_parameters).parameters) == [
            "self", "workflow_id", "node_id"]
    assert JobRunner(CONFIG, session_factory=local).registered_parameters(
        WORKFLOW_ID, NODE_ID) == {
            "modelName": "the-registered-model", "anomaly_mode": True}
    assert JobRunner(CONFIG, session_factory=nibbler).registered_parameters(
        WORKFLOW_ID, NODE_ID) == {}


@pytest.mark.parametrize(
    "status", ["registered", "invalid", "superseded", "removed"])
def test_property_11_the_local_nodes_lookup_reads_every_status_as_before(
        tmp_path, status):
    """Feature: nibbler-workflow-tuning, Property 11: Nothing changes for
    the other node types.

    Only the Nibbler path reads the registration that the device runs
    alone. ``registered_parameters``, the lookup of the local node, is
    ``main``'s and finds the node in a registration of any status, as it
    did before.

    Validates: Requirements 3.10."""
    settings_of_the_node = {
        "modelName": "the-registered-model", "anomaly_mode": True}
    factory = device_database(tmp_path, {
        "version": "3", "status": status,
        "node": {"id": "llm_1", "type": "llm_inference",
                 "parameters": settings_of_the_node}})

    assert JobRunner(CONFIG, session_factory=factory).registered_parameters(
        WORKFLOW_ID, "llm_1") == settings_of_the_node


# ---------------------------------------------------------------------------
# Property 13 and Requirement 3.6, over the fixture the Portal's lane
# writes
# ---------------------------------------------------------------------------

def as_the_portal_writes_it(manifest):
    return copy.deepcopy(manifest)


def with_the_portals_names_only(manifest):
    """The manifest with the Candidate's fields under the Tuning_API's
    names alone."""
    rewritten = copy.deepcopy(manifest)
    for setting, _portal_name in FIELDS:
        rewritten["promptSet"].pop(setting, None)
    return rewritten


def with_the_nodes_names_only(manifest):
    """The manifest with the Candidate's fields under the node's setting
    names alone."""
    rewritten = copy.deepcopy(manifest)
    prompt_set = rewritten["promptSet"]
    for setting, portal_name in FIELDS:
        value = prompt_set.pop(portal_name)
        prompt_set.setdefault(setting, value)
    return rewritten


WRITERS = (as_the_portal_writes_it, with_the_portals_names_only,
           with_the_nodes_names_only)


def test_the_parity_fixture_is_the_one_the_portal_writes():
    """The fixture names this file as one of its readers and holds what
    the tests below rely on: two cases, two Candidates each, and for
    each Candidate the Prompt_Set, the fingerprint and the manifest."""
    with open(os.path.join(fixtures_dir(), FIXTURE_NAME), "r",
              encoding="utf-8") as handle:
        fixture = json.load(handle)

    assert fixture["feature"] == "nibbler-workflow-tuning"
    assert ("test/backend-test/workflow_engine/"
            "test_nibbler_tuning_job_runner.py") in fixture["consumedBy"]
    assert [case["name"] for case in PARITY_CASES] == [
        "every_setting", "required_settings_only"]
    assert len(PARITY_CANDIDATES) == 4
    for case, entry in PARITY_CANDIDATES:
        assert set(entry["promptSet"]) == {
            portal_name for _, portal_name in FIELDS}
        assert entry["manifest"]["nodeType"] == NODE_TYPE
        assert entry["manifest"]["nodeId"] == case["node"]["id"]
        assert entry["fingerprint"].startswith("sha256:")
    # The Candidates of a case differ in the thinking level.
    for case in PARITY_CASES:
        levels = [entry["promptSet"]["reasoningEffort"]
                  for entry in case["candidates"]]
        assert len(set(levels)) == len(levels)


@pytest.mark.parametrize("registration", [
    "not-registered", "registered-as-the-definition",
    "registered-with-other-values"])
@pytest.mark.parametrize("writer", WRITERS, ids=lambda writer: writer.__name__)
@pytest.mark.parametrize("pair", PARITY_CANDIDATES, ids=parity_id)
def test_property_13_the_portals_manifest_resolves_to_the_candidate(
        tmp_path, pair, writer, registration):
    """Feature: nibbler-workflow-tuning, Property 13: One fingerprint for
    one request.

    The manifest the Portal wrote for a Candidate resolves, on a device
    that has the node registered, to the Candidate's four fields,
    whatever settings the registered node has, and the fingerprint of
    the resolved settings is the fingerprint the Portal computed for
    the Candidate. The same holds for a manifest that names the fields
    by the Tuning_API's names alone or by the node's names alone. A
    device that has not registered the node resolves nothing of the
    manifest.

    Validates: Requirements 3.5, 3.6, 3.11, 4.4."""
    case, entry = pair
    manifest = JobManifest.from_document(writer(entry["manifest"]), JOB_ID)
    node = copy.deepcopy(case["node"])
    if registration == "not-registered":
        with pytest.raises(ValueError) as raised:
            JobRunner(
                CONFIG, session_factory=no_registrations
            ).resolve_parameters(manifest)
        assert str(raised.value) == not_registered(
            node["id"], entry["manifest"]["workflowId"])
        return
    if registration == "registered-with-other-values":
        node["parameters"].update({
            "base_url": "http://registered.invalid/v1",
            "model": "the-registered-model",
            "api_key_file": "/registered/key/file",
            "prompt_template": "The registered prompt.",
            "system_prompt": "The registered system prompt.",
            "max_tokens": 77,
            "reasoning_effort": (
                "xhigh"
                if entry["promptSet"]["reasoningEffort"] != "xhigh"
                else "off"),
        })
    # The fake session does not filter by workflow, so the fixture's
    # workflow id finds this registration.
    factory = registered(tmp_path, node["parameters"], node_id=node["id"])

    resolved = JobRunner(
        CONFIG, session_factory=factory).resolve_parameters(manifest)

    prompt_set = entry["promptSet"]
    assert resolved["prompt_template"] == prompt_set["prompt"]
    assert resolved["system_prompt"] == prompt_set["systemPrompt"]
    assert resolved["max_tokens"] == prompt_set["maxTokens"]
    assert resolved["reasoning_effort"] == prompt_set["reasoningEffort"]
    assert resolved["anomaly_mode"] is True
    assert nibbler_prompt_fingerprint(resolved) == entry["fingerprint"]
    # The server is the one the device has registered. A setting that
    # the registered node leaves out is the node's default: the case
    # with only the required settings names no key file.
    for name in REGISTERED_ONLY:
        assert resolved[name] == node["parameters"].get(
            name, NODE_DEFAULTS[name])
    # And every setting is one of the node's 13.
    assert set(resolved) == set(NODE_DEFAULTS)


@pytest.mark.parametrize("pair", PARITY_CANDIDATES, ids=parity_id)
def test_property_13_the_portals_manifest_replays_the_candidate(
        stand_ins, tmp_path, pair):
    """Feature: nibbler-workflow-tuning, Property 13: One fingerprint for
    one request.

    The manifest the Portal wrote, run on a device that has the node
    registered with its own address and key file and with another
    Prompt_Set. Each request carries the Candidate's prompt, system
    prompt, token budget and thinking level, goes to the registered
    server with the registered key, and every sample and repeat has its
    outcome.

    Validates: Requirements 3.4, 3.5, 3.6, 3.7, 3.8."""
    case, entry = pair
    manifest = entry["manifest"]
    prompt_set = entry["promptSet"]
    node = copy.deepcopy(case["node"])
    server = stand_ins(node["parameters"]["model"], api_key=DUMMY_KEY)
    node["parameters"].update({
        "base_url": server.base_url,
        "api_key_file": write_key_file(tmp_path),
        "prompt_template": "The registered prompt.",
        "system_prompt": "The registered system prompt.",
        "max_tokens": 77,
        "reasoning_effort": (
            "xhigh" if prompt_set["reasoningEffort"] != "xhigh" else "off"),
    })
    factory = registered_device(tmp_path, manifest["workflowId"], node)
    objects = {}
    for sample in manifest["samples"]:
        objects[sample["inputKey"]] = PICTURE
        if sample.get("referenceKey"):
            objects[sample["referenceKey"]] = REFERENCE
    units = len(manifest["samples"]) * manifest["repeats"]
    for _ in range(units):
        server.script_completion(VERDICT_TRUE)

    s3, shadow = run_job(manifest, objects, session_factory=factory)

    assert len(server.requests) == units == 4
    expected = [sample for sample in manifest["samples"]
                for _repeat in range(manifest["repeats"])]
    for request, sample in zip(server.requests, expected):
        body = request.body
        assert user_content(request)[-1]["text"] == (
            prompt_set["prompt"].replace(
                "{part_id}", sample["metadataSnippet"]["part_id"])
            + INSTRUCTION)
        if prompt_set["systemPrompt"]:
            assert body["messages"][0] == {
                "role": "system", "content": prompt_set["systemPrompt"]}
        else:
            # An empty system prompt is the Candidate's too: no system
            # message, although the registered node has one.
            assert [message["role"] for message in body["messages"]] == [
                "user"]
        assert body["max_tokens"] == prompt_set["maxTokens"]
        assert body["reasoning_effort"] == NIBBLER_REASONING_EFFORT_WIRE[
            prompt_set["reasoningEffort"]]
        assert body["model"] == node["parameters"]["model"]
        assert request.headers["authorization"] == "Bearer " + DUMMY_KEY
        assert len(sent_pictures(request)) == (
            2 if sample.get("referenceKey") else 1)
    outcomes = outcomes_of(
        s3, manifest["sessionId"], manifest["runId"])
    assert [(outcome["sampleId"], outcome["repeat"], outcome["category"])
            for outcome in outcomes] == [
        ("device-1/exec-0001", 1, "false_fail"),
        ("device-1/exec-0001", 2, "false_fail"),
        ("device-1/exec-0002", 1, "correct"),
        ("device-1/exec-0002", 2, "correct")]
    final = shadow.entries()[-1]
    assert (final["status"], final["done"], final["total"]) == (
        STATUS_COMPLETED, 4, 4)
