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

"""Device_Score_Job runner (Requirements 6.4, 6.9, 6.11, 6.15, 9.6).

An ``llm_inference`` node's model is device-local (the Text_Generation_API
on ``localhost``), so the Portal cannot replay a Candidate against it. It
instead delivers a **Device_Score_Job** through the device's
``dda-workflow-tuning`` named shadow — the mechanism Camera_Bindings
already use (``camera_binding_store``) — and this module executes it. A
``nibbler_inference`` node is scored the same way, because only a device
reaches its Nibbler server (see "A job for a ``nibbler_inference`` node"
below). The job of an ``llm_inference`` node:

    desired.jobs[jobId] = {manifestKey, cancel}
        -> read s3://{bucket}/{manifestKey}
        -> per (sample, repeat), concurrency 1, on a dedicated worker:
             GET the sample's image bytes
             render_prompt(prompt_template, the manifest's metadataSnippet)
             build_llm_invocation(...)          (the shared builder)
             the executor's own transport       (URL, timeout, loading wait)
             parse_verdict -> categorize_outcome
        -> append outcome batches of <= 20 objects to
           {root}sessions/{sessionId}/runs/{runId}/outcomes-{n}.json
    reported.jobs[jobId] = {status, done, total, error?, updatedAt}

A job is taken from the device's LOCAL copy of the shadow, which
aws.greengrass.ShadowManager writes from the cloud on its own schedule,
while the notification of the job (the shadow's ``update/delta`` message)
comes from AWS IoT Core on a path of its own. Nothing orders the two, so
the read at a notification can come before the job is in the local copy,
and before that copy exists at all for a device's first job. The
notification names every job of the cloud copy's ``desired``. A job it
names that the local copy does not hold yet is therefore read for again,
for :data:`LATE_JOB_WAIT_SECONDS` (:meth:`JobRunner.on_delta`).

Design constraints implemented literally:

- **Faithful replay** (Requirements 6.2, 6.4, Property 6). The request is
  built by the shared ``workflow_core.anomaly_invocation`` builder and
  sent through the executor's ``_default_llm_invoker`` — the same URL,
  timeout, body construction and 409/``state=loading`` wait policy a
  production run uses — with the executor's invoker arity rules, so a
  Candidate's score predicts the deployed node.
- **Never in a run's way** (Requirements 6.15, 11.1, 11.2). Job work runs
  on its own single worker thread (concurrency 1), never touches the
  workflow executor, the run database (except one read-only lookup of the
  node's registered parameters), run artifacts or Run_Metadata, and every
  step is contained: a defect can only fail the job it occurred in.
- **Inert unless tuning is configured** (Requirements 2.6, 11.3). Without
  an :class:`ExportConfig` (the same ``workflowTuning`` component
  configuration Sample_Export reads) :func:`start_job_runner` installs
  nothing: no shadow subscription, no S3 client, no thread.
- **Carries only identifiers, prompts and keys** (Requirement 9.6). The
  device reads sample bytes from the Sample_Store and writes outcome
  batches only under the job's own session/run prefix; nothing else in
  the bucket is written.

A job for a ``nibbler_inference`` node (the manifest's ``nodeType``)
takes the same steps with the node's own parts, and every other manifest
takes the steps above unchanged:

- **The replay** (:meth:`JobRunner._replay_nibbler`) builds the request
  with ``build_nibbler_invocation`` and sends it through
  ``nibbler_inference.invoke_nibbler``, the request path of a run of the
  node: the key file is read on this device at each invocation, the
  timeout is the node's, and a failure has the node's own reason with
  the key replaced by ``***``. The raw answer is recorded through the
  same mask, and the verdict is parsed from the answer as it came. A
  confidence that holds the key is left out of the outcome.
- **The settings** (:meth:`JobRunner._resolve_nibbler_parameters`) are
  the defaults of the node's catalog descriptor, as the compiler lays
  them under the binding of a run, then the manifest's without the
  server address, the model and the key file, then the node's in the
  registration of the workflow that this device runs, then the
  Candidate's four fields: the prompt, the system prompt,
  ``max_tokens`` and ``reasoning_effort``, under the node's setting
  name or under the name the Tuning_API keeps. The server address, the
  model and the key file are the registered node's alone: the manifest
  holds the Portal's latest definition, which need not be the one
  deployed to this device. A device that runs no registration with the
  node fails the job before it sends a request.
- **The early stop.** A failure of the server is the sample's outcome
  and the job goes on. After
  :data:`NIBBLER_MAX_CONSECUTIVE_CONNECT_FAILURES` invocations in a row
  that could not connect to the server, the job writes the outcomes it
  has and is reported ``failed`` with the last reason: a stopped server
  would otherwise hold the session's run for every remaining sample.
- **Progress by time.** The pending batch is written when it is full,
  and also when :data:`NIBBLER_JOB_REPORT_INTERVAL_SEC` seconds have
  passed since the job started or since the last batch: one invocation
  may wait up to ten minutes for its answer, and the Portal ends a job
  that writes no batch for fifteen.

Stdlib only at import time; ``boto3`` is imported lazily by the default
client factory, which is injectable so tests never need it.
"""

import json
import logging
import os
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import (
    Any,
    Callable,
    Deque,
    Dict,
    List,
    Mapping,
    Optional,
    Tuple,
)

from workflow_engine.llm_inference import (
    UnresolvedPlaceholderError,
    render_prompt,
)
from workflow_engine.nibbler_inference import (
    NibblerInvocationFailed,
    invoke_nibbler,
    no_verdict_reason,
)
from workflow_engine.nibbler_inference import (
    _downscale_frame_or_original as _downscale_nibbler_frame_or_original,
)
from workflow_engine.output_bindings import (
    _accepts_keyword,
    _default_llm_invoker,
    _downscale_frame_or_original,
)
from workflow_engine.s3_bucket_owner import owner_args
from workflow_engine.tuning.backfill import tunable_nodes
from workflow_engine.tuning.sample_export import (
    THING_NAME_ENV,
    ExportConfig,
    _key_check_text,
    sample_exporter,
)
from workflow_engine.vendor.workflow_core.anomaly_invocation import (
    LABEL_NOK,
    LABEL_OK,
    NODE_TYPE_LLM_INFERENCE,
    build_llm_invocation,
    categorize_outcome,
    parse_verdict,
)
from workflow_engine.vendor.workflow_core.catalog import get_node_type
from workflow_engine.vendor.workflow_core.nibbler_invocation import (
    NODE_TYPE_NIBBLER_INFERENCE,
    NibblerRequestError,
    build_nibbler_invocation,
)

logger = logging.getLogger(__name__)

#: The named shadow carrying Device_Score_Jobs (design: "Device_Score_Job
#: (shadow + manifest)"), delivered exactly like Camera_Bindings.
TUNING_SHADOW_NAME = "dda-workflow-tuning"

#: Shadow key holding the job map in both ``desired`` and ``reported``.
JOBS_KEY = "jobs"

#: Sample_Outcomes per S3 object (Requirement 6.9).
OUTCOME_BATCH_SIZE = 20

#: A job for a ``nibbler_inference`` node also writes its pending batch
#: when this many seconds have passed since the job started or since the
#: last batch. One invocation lasts at most the 5 s the server has to
#: accept the connection plus a ``timeout_s`` of up to 600 s, so two
#: batches are about 725 s apart at most, under the 900 s after which the
#: Portal ends a job that wrote no batch.
NIBBLER_JOB_REPORT_INTERVAL_SEC = 120

#: A job for a ``nibbler_inference`` node stops after this many
#: invocations in a row that could not connect to the Nibbler server.
NIBBLER_MAX_CONSECUTIVE_CONNECT_FAILURES = 5

#: The four fields of a ``nibbler_inference`` Candidate in a manifest's
#: ``promptSet``: the node's setting name, which is read first, and the
#: name the Portal's Tuning_API keeps the field under.
_NIBBLER_PROMPT_SET_FIELDS = (
    ("prompt_template", "prompt"),
    ("system_prompt", "systemPrompt"),
    ("max_tokens", "maxTokens"),
    ("reasoning_effort", "reasoningEffort"),
)

#: The settings of a ``nibbler_inference`` node that name its Nibbler
#: server and the key that server asks for. A job takes them from this
#: device's registration of the node and never from the manifest.
_NIBBLER_REGISTERED_ONLY_SETTINGS = ("base_url", "model", "api_key_file")

#: How many registrations the reason of a job on a device that runs none
#: of the workflow's versions names, the newest first. The others are
#: counted, so that the reason stays short on a device with a long
#: history of the workflow.
_NAMED_VERSIONS = 3

#: Repeats per sample are bounded to 1..3 (Requirement 6.7). The Portal
#: enforces the bound; the device clamps defensively so a malformed
#: manifest can never issue an unbounded number of invocations.
MIN_REPEATS = 1
MAX_REPEATS = 3

#: Concurrency of job replay (Requirement 6.9): strictly one invocation
#: at a time, on a worker separate from the executor (Requirement 6.15).
JOB_CONCURRENCY = 1

#: Attempts (with doubling backoff) per outcome-batch upload before the
#: job is reported failed — a batch the Portal never sees would make
#: ``done == total`` unreachable.
MAX_BATCH_ATTEMPTS = 3
BATCH_BACKOFF_BASE_SECONDS = 1.0

#: Reported job statuses (design: ``reported.jobs[jobId].status``).
STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
#: A job reported in one of these is finished; no progress report follows.
_FINAL_STATUSES = (STATUS_FAILED, STATUS_CANCELLED, STATUS_COMPLETED)

#: How long the runner goes on reading the local copy of the shadow for a
#: late job: one that a shadow notification named while the local copy
#: did not hold it. It is the time ``camera_binding_store`` gives
#: ShadowManager to apply a cloud write (``DELTA_SETTLE_SECONDS``).
LATE_JOB_WAIT_SECONDS = 120.0

#: The wait before the first of those reads. Each later read comes after
#: twice the wait before it, and the last one when the time above is
#: over: eight reads, 0.5, 1.5, 3.5, 7.5, 15.5, 31.5, 63.5 and 120 s after
#: the notification. A read of a local copy that does not exist is an
#: ERROR line of ``IoTShadowAccessor``, so the reads are few. Both values
#: are read at each notification.
LATE_JOB_FIRST_READ_SECONDS = 0.5

#: The daemon thread that makes those reads. It exists only while a late
#: job is waited for.
LATE_JOB_THREAD_NAME = "workflow-tuning-late-job"

#: How many ids of forgotten jobs a runner keeps, the newest ones. A job is
#: forgotten at the read that finds it removed from ``desired`` and deletes
#: its ``reported`` entry. Its id is kept so that no read takes the job
#: again and no notification waits for it: not a read that was answered
#: before the removal and is applied after that read, and not a
#: notification that was sent before the removal and is handled after it.
#: The Portal gives every job an id of its own, so a kept id never stands
#: for a new job. 1,024 ids are about 170 KB. Read at each forget.
FORGOTTEN_JOBS_KEPT = 1024

#: Outcome-batch document schema version.
OUTCOME_SCHEMA_VERSION = 1

#: Sample_Store prefix segment the tuning root is derived from, and the
#: job/session segments beneath that root. The component configuration
#: delivers ``workflow-tuning/samples/``; manifests live under
#: ``workflow-tuning/jobs/`` and outcome batches under
#: ``workflow-tuning/sessions/`` (design: the S3 layout).
SAMPLES_SEGMENT = "samples/"
JOBS_SEGMENT = "jobs/"
SESSIONS_SEGMENT = "sessions/"

#: Manifest object name under ``{root}jobs/{jobId}/``.
MANIFEST_OBJECT = "manifest.json"

#: Outcome batch object name pattern under the run's prefix. ``n`` counts
#: from 1 and is NOT zero-padded (the design's ``outcomes-{n}.json``), so
#: the Portal must ingest batches by set difference rather than by
#: lexicographic order.
OUTCOME_OBJECT_TEMPLATE = "outcomes-{0}.json"

#: Content type of the outcome batch objects.
JSON_CONTENT_TYPE = "application/json"


# ---------------------------------------------------------------------------
# S3 layout
# ---------------------------------------------------------------------------

def tuning_root(prefix: Any) -> str:
    """The ``workflow-tuning/`` root derived from the Sample_Store prefix.

    The component configuration delivers the SAMPLES prefix
    (``workflow-tuning/samples/``); jobs and sessions are siblings of
    ``samples/`` under the same root, so the trailing segment is removed.
    A prefix that is not the samples prefix is used as the root as-is (a
    missing trailing ``/`` is added), so a Use_Case that configures a
    different layout keeps everything under its own prefix.
    """
    text = str(prefix or "")
    if text.endswith(SAMPLES_SEGMENT):
        return text[:-len(SAMPLES_SEGMENT)]
    if text and not text.endswith("/"):
        return text + "/"
    return text


def manifest_key(prefix: Any, job_id: str) -> str:
    """``{root}jobs/{jobId}/manifest.json`` — the fallback location when
    the shadow entry carries no ``manifestKey``."""
    return "{0}{1}{2}/{3}".format(
        tuning_root(prefix), JOBS_SEGMENT, job_id, MANIFEST_OBJECT)


def outcomes_prefix(prefix: Any, session_id: str, run_id: str) -> str:
    """``{root}sessions/{sessionId}/runs/{runId}/`` — the only place this
    job writes (Requirement 9.6)."""
    return "{0}{1}{2}/runs/{3}/".format(
        tuning_root(prefix), SESSIONS_SEGMENT, session_id, run_id)


def outcomes_key(prefix: Any, session_id: str, run_id: str, index: int) -> str:
    """The ``outcomes-{n}.json`` key of one batch (``index`` from 1)."""
    return outcomes_prefix(prefix, session_id, run_id) + (
        OUTCOME_OBJECT_TEMPLATE.format(int(index)))


# ---------------------------------------------------------------------------
# The job manifest (Requirement 9.6: identifiers, prompts and keys only)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ManifestSample:
    """One Tuning_Sample to replay: its Sample_Store keys, its Label and
    the Run_Metadata snippet its Prompt_Template renders against."""

    sample_id: str
    input_key: str
    label: str
    reference_key: Optional[str] = None
    metadata_snippet: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class JobManifest:
    """A Device_Score_Job's manifest, as the Portal writes it.

    ``node_parameters`` are the Node_Parameters of the Tunable_Node in the
    latest Workflow_Definition version and ``prompt_set`` the Candidate's
    Prompt_Set; both are merged with the device's own registered
    parameters by :meth:`JobRunner.resolve_parameters`. ``node_type`` is
    the manifest's ``nodeType``, which decides how the job is replayed.
    """

    job_id: str
    session_id: str
    run_id: str
    workflow_id: str
    node_id: str
    samples: Tuple[ManifestSample, ...]
    repeats: int = MIN_REPEATS
    node_parameters: Mapping[str, Any] = field(default_factory=dict)
    prompt_set: Mapping[str, Any] = field(default_factory=dict)
    outcomes_prefix_override: Optional[str] = None
    #: Samples the manifest listed that cannot be replayed (no id, no
    #: input key, or a Label outside {OK, NOK} — only labelled,
    #: non-excluded samples are scored, Requirement 4.3). They are
    #: excluded from ``total`` so ``done == total`` stays reachable.
    unusable: int = 0
    #: The type of the node the job scores. A manifest that names none
    #: is a job for an ``llm_inference`` node, the one type a device
    #: scored before the manifest's ``nodeType`` was read.
    node_type: str = NODE_TYPE_LLM_INFERENCE

    @property
    def total(self) -> int:
        """The planned invocations: replayable samples × repeats."""
        return len(self.samples) * self.repeats

    @classmethod
    def from_document(
        cls, document: Any, job_id: str
    ) -> Optional["JobManifest"]:
        """Parse a manifest document, or ``None`` when it is unusable.

        ``None`` (the job is reported failed naming the reason) for a
        non-mapping document or one missing the session/run identifiers
        the outcome objects are keyed by.
        """
        if not isinstance(document, Mapping):
            return None
        session_id = _text(document.get("sessionId"))
        run_id = _text(document.get("runId"))
        if not session_id or not run_id:
            return None
        samples: List[ManifestSample] = []
        unusable = 0
        raw_samples = document.get("samples")
        for entry in raw_samples if isinstance(raw_samples, list) else []:
            sample = _parse_sample(entry)
            if sample is None:
                unusable += 1
                continue
            samples.append(sample)
        repeats = _clamp_repeats(document.get("repeats"))
        parameters = document.get("nodeParameters")
        prompt_set = document.get("promptSet")
        override = document.get("outcomesPrefix")
        return cls(
            job_id=_text(document.get("jobId")) or job_id,
            session_id=session_id,
            run_id=run_id,
            workflow_id=_text(document.get("workflowId")),
            node_id=_text(document.get("nodeId")),
            samples=tuple(samples),
            repeats=repeats,
            node_parameters=(
                dict(parameters) if isinstance(parameters, Mapping) else {}
            ),
            prompt_set=(
                dict(prompt_set) if isinstance(prompt_set, Mapping) else {}
            ),
            outcomes_prefix_override=(
                override if isinstance(override, str) and override else None
            ),
            unusable=unusable,
            node_type=(
                _text(document.get("nodeType")) or NODE_TYPE_LLM_INFERENCE
            ),
        )


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _clamp_repeats(raw: Any) -> int:
    """Repeats within 1..3, defaulting to 1 (Requirement 6.7)."""
    try:
        repeats = int(raw)
    except (TypeError, ValueError):
        return MIN_REPEATS
    return max(MIN_REPEATS, min(MAX_REPEATS, repeats))


def _parse_sample(entry: Any) -> Optional[ManifestSample]:
    """One manifest sample, or ``None`` when it cannot be replayed."""
    if not isinstance(entry, Mapping):
        return None
    sample_id = _text(entry.get("sampleId"))
    input_key = _text(entry.get("inputKey"))
    label = _text(entry.get("label")).upper()
    if not sample_id or not input_key or label not in (LABEL_OK, LABEL_NOK):
        return None
    reference_key = _text(entry.get("referenceKey")) or None
    snippet = entry.get("metadataSnippet")
    return ManifestSample(
        sample_id=sample_id,
        input_key=input_key,
        label=label,
        reference_key=reference_key,
        metadata_snippet=dict(snippet) if isinstance(snippet, Mapping) else {},
    )


# ---------------------------------------------------------------------------
# The runner
# ---------------------------------------------------------------------------

def _default_s3_factory():
    """The device's S3 client, constructed on first use.

    ``boto3`` is imported here (never at module import) so this module
    stays importable everywhere and an unconfigured device builds no
    client at all (Requirement 2.6).
    """
    import boto3

    return boto3.client("s3")


class JobRunner:
    """Executes Device_Score_Jobs delivered on the tuning named shadow.

    ``config`` of ``None`` builds an INERT runner: :meth:`sync` reads no
    shadow, no client is constructed and no worker is started — the shape
    a device without tuning sample export runs with (Requirement 2.6).

    Thread-safe. :meth:`on_delta` runs on the thread of the shadow
    subscription, and a runner's first read on the thread that starts it
    (``workflow-tuning-job-sync`` after a live configuration change).
    While a job is late, the daemon thread :data:`LATE_JOB_THREAD_NAME`
    reads as well, so two reads can cross and the older one can be
    applied after the newer one. The ids of the jobs that a read found
    removed are kept (:data:`FORGOTTEN_JOBS_KEPT`), so that no read takes
    such a job again. The single job worker ``tuning-job-runner`` replays
    the jobs, and :meth:`close` sends its reports on
    ``workflow-tuning-job-close``.
    """

    def __init__(
        self,
        config: Optional[ExportConfig],
        shadow_accessor: Any = None,
        s3_factory: Optional[Callable[[], Any]] = None,
        thing_name: Optional[str] = None,
        shadow_name: str = TUNING_SHADOW_NAME,
        invoker: Optional[Callable] = None,
        session_factory: Optional[Callable] = None,
        batch_size: int = OUTCOME_BATCH_SIZE,
        max_batch_attempts: int = MAX_BATCH_ATTEMPTS,
        backoff_base_seconds: float = BATCH_BACKOFF_BASE_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        handled_jobs: Optional[Mapping[str, str]] = None,
        nibbler_invoker: Optional[Callable] = None,
    ) -> None:
        self._config = config
        self._shadow = shadow_accessor
        self._s3_factory = s3_factory
        self._thing_name = (
            thing_name
            if thing_name is not None
            else os.environ.get(THING_NAME_ENV, "")
        )
        self.shadow_name = shadow_name
        self._invoker = invoker or _default_llm_invoker
        #: The transport of a ``nibbler_inference`` replay, handed to
        #: ``invoke_nibbler``; ``None`` is the node's own HTTP transport.
        self._nibbler_invoker = nibbler_invoker
        self._session_factory = session_factory
        self._batch_size = max(1, int(batch_size))
        self._max_batch_attempts = max(1, int(max_batch_attempts))
        self._backoff_base_seconds = float(backoff_base_seconds)
        self._sleep = sleep
        self._clock = clock
        self._monotonic = monotonic
        self._client: Any = None
        self._worker: Optional[threading.Thread] = None
        self._stopping = False
        #: Set by :meth:`close`: no job is accepted any more, and the job
        #: that stops reports ``failed`` with ``_close_reason``.
        self._closed = False
        self._close_reason: Optional[str] = None
        self._running_job: Optional[str] = None
        self._condition = threading.Condition()
        #: Serializes the status updates and shadow writes of
        #: :meth:`_report`; never taken while ``_condition`` is held.
        self._report_lock = threading.Lock()
        #: Job ids accepted but not yet executed, in arrival order. Only
        #: allocated for a configured runner.
        self._pending: Optional[Deque[Tuple[str, Dict[str, Any]]]] = (
            deque() if config is not None else None
        )
        #: Job ids this process already accepted (a job stays in
        #: ``desired`` until the Portal finalizes it, so it must not be
        #: re-executed on every delta). ``handled_jobs`` carries the ids a
        #: closed runner of this process already accepted.
        self._handled: Dict[str, str] = dict(handled_jobs or {})
        #: Job ids whose ``desired`` entry requests cancellation.
        self._cancelled: set = set()
        #: The ids of the jobs this runner forgot, oldest first, at most
        #: :data:`FORGOTTEN_JOBS_KEPT`: a read found the job removed from
        #: ``desired`` and deleted its ``reported`` entry. None of them is
        #: taken or waited for again. :meth:`close` hands them to no
        #: other runner.
        self._forgotten: "OrderedDict[str, None]" = OrderedDict()
        #: Late jobs: the ids a shadow notification named while the local
        #: copy of the shadow did not hold them, each with the monotonic
        #: time of the first notification that named it.
        self._late_jobs: Dict[str, float] = {}
        #: The waits still ahead of the reads for late jobs. A notification
        #: that names a job this runner has neither accepted nor forgotten
        #: puts a new list here, which starts the reads over.
        self._late_delays: List[float] = []
        #: The thread that reads for late jobs, ``None`` while there is
        #: none to wait for.
        self._late_reader: Optional[threading.Thread] = None

    # -- state -----------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return self._pending is not None

    @property
    def config(self) -> Optional[ExportConfig]:
        return self._config

    @property
    def thing_name(self) -> str:
        return self._thing_name

    @property
    def pending_jobs(self) -> int:
        with self._condition:
            return len(self._pending) if self._pending is not None else 0

    @property
    def running_job(self) -> Optional[str]:
        with self._condition:
            return self._running_job

    def handled_jobs(self) -> Dict[str, str]:
        """A copy of the job ids this runner accepted, with their last
        recorded status."""
        with self._condition:
            return dict(self._handled)

    # -- shadow ----------------------------------------------------------
    def on_delta(self, message: Optional[Mapping[str, Any]] = None) -> None:
        """Shadow delta notification: re-read ``desired`` and act on it.

        The read is of the local copy of the shadow, and it can come
        before ShadowManager has written the job there. ``message`` names
        every job of the cloud copy's ``desired``, so a job it names that
        this runner has neither accepted nor forgotten after the read is
        a late job, and the local copy is read again for it
        (:meth:`_follow_late_jobs`). A notification that names no such
        job, and a call without a message (startup, a live configuration
        change), is one read.

        Never raises — a delta handler failure must not close the
        subscription stream (the ``camera_binding_store`` contract).
        """
        try:
            named = (
                _jobs_of(message.get("state"))
                if isinstance(message, Mapping) else {}
            )
            self.sync()
            if named:
                # A named job that this runner has accepted is not late, also
                # after a read has found it removed and forgotten it: its id
                # is kept (FORGOTTEN_JOBS_KEPT), so this notification and a
                # later one that still names it are one read each.
                self._follow_late_jobs(list(named))
        except Exception:  # noqa: BLE001 - handler isolation (11.2)
            logger.exception(
                "Could not process a workflow-tuning shadow delta; the next "
                "delta or restart retries")

    def sync(self) -> None:
        """Reconcile against ``desired.jobs``: accept new jobs, record
        cancellations and prune stale ``reported`` entries.

        A job whose stale entry is deleted is forgotten, and its id is
        kept (:data:`FORGOTTEN_JOBS_KEPT`): no later read accepts it
        again, also one that was answered before the Portal removed the
        job.

        Cheap and non-blocking — the accepted jobs execute on the worker
        thread, so the delta handler never waits for a replay.
        """
        if self._pending is None or self._closed:
            return
        state = self._read_shadow()
        if state is None:
            return
        desired = _jobs_of(state.get("desired"))
        reported = _jobs_of(state.get("reported"))
        accepted: List[Tuple[str, Dict[str, Any]]] = []
        with self._condition:
            if self._closed:
                # Closed while the shadow was read: the next runner's
                # first reconciliation accepts these jobs, once.
                return
            for job_id, entry in desired.items():
                if job_id in self._forgotten:
                    # Finished and removed: this read was answered before
                    # the removal and is applied after a newer read forgot
                    # the job.
                    continue
                if _truthy(entry.get("cancel")):
                    self._cancelled.add(job_id)
                else:
                    self._cancelled.discard(job_id)
                if job_id in self._handled:
                    continue
                self._handled[job_id] = STATUS_QUEUED
                accepted.append((job_id, dict(entry)))
            for job_id, queued in accepted:
                self._pending.append((job_id, queued))
            if accepted:
                # Every waiter: the thread that reads for late jobs waits
                # here as well, and the worker has to wake now.
                self._condition.notify_all()
        # The Portal removes a finalized job from ``desired``; its
        # ``reported`` entry is then stale and is deleted (a shadow value
        # of null removes the key).
        stale = [job_id for job_id in reported if job_id not in desired]
        prunable: List[str] = []
        with self._condition:
            for job_id in stale:
                if job_id == self._running_job:
                    # Never forget a job that is executing: its final
                    # report still has to land.
                    continue
                self._handled.pop(job_id, None)
                self._cancelled.discard(job_id)
                self._forgotten[job_id] = None
                while len(self._forgotten) > FORGOTTEN_JOBS_KEPT:
                    self._forgotten.popitem(last=False)
                prunable.append(job_id)
        if prunable:
            self._prune_reported(prunable)
        for job_id, _ in accepted:
            self._report(job_id, STATUS_QUEUED, 0, None)
        if accepted:
            self.start()

    def _read_shadow(self) -> Optional[Dict[str, Any]]:
        """The tuning shadow's state, or ``None`` when it is unreadable
        or does not exist (nothing was ever delivered)."""
        if self._shadow is None:
            return None
        try:
            state = self._shadow.get_thing_shadow_state_request(
                self._thing_name, self.shadow_name)
        except Exception:  # noqa: BLE001 - transport errors => retry later
            logger.exception("Could not read the workflow-tuning shadow")
            return None
        if state is False or state is None:
            return None
        return dict(state) if isinstance(state, Mapping) else None

    def _update_shadow(self, jobs: Mapping[str, Any]) -> None:
        """Merge ``reported.jobs`` into the shadow; contained."""
        if self._shadow is None:
            return
        try:
            self._shadow.update_thing_shadow_state_request(
                self._thing_name, self.shadow_name,
                {"reported": {JOBS_KEY: dict(jobs)}})
        except Exception:  # noqa: BLE001 - reporting is best-effort
            logger.warning(
                "Could not report workflow-tuning job progress; the Portal "
                "finalizes the run on its silence timeout", exc_info=True)

    def _prune_reported(self, job_ids: List[str]) -> None:
        """Delete ``reported.jobs`` entries with no ``desired`` entry."""
        logger.debug(
            "Pruning %d stale workflow-tuning reported job entrie(s)",
            len(job_ids))
        self._update_shadow({job_id: None for job_id in job_ids})

    def _report(
        self,
        job_id: str,
        status: str,
        done: int,
        total: Optional[int],
        error: Optional[str] = None,
    ) -> None:
        """Publish ``reported.jobs[jobId] = {status, done, total,
        error?, updatedAt}`` (Requirement 6.9)."""
        entry: Dict[str, Any] = {
            "status": status,
            "done": int(done),
            "total": int(total) if total is not None else None,
            "updatedAt": int(self._clock()),
        }
        if error is not None:
            entry["error"] = str(error)[:512]
        with self._report_lock:
            with self._condition:
                if (self._handled.get(job_id) in _FINAL_STATUSES
                        and status in (STATUS_QUEUED, STATUS_RUNNING)):
                    # A late progress report (a sync that accepted the
                    # job just before close) never replaces a final one.
                    return
                if job_id in self._handled:
                    self._handled[job_id] = status
            self._update_shadow({job_id: entry})

    # -- late jobs -------------------------------------------------------
    def _follow_late_jobs(self, named: Optional[List[str]] = None) -> None:
        """After a read: stop waiting for the late jobs that arrived,
        which this runner has accepted (and may have forgotten since), and
        wait for the jobs of ``named`` that it has neither accepted nor
        forgotten.

        Waiting means reading the local copy again on the daemon thread
        :data:`LATE_JOB_THREAD_NAME`, after the waits of
        :func:`_late_read_delays`. Each call with such a job starts those
        waits over, for every late job. A job is only ever accepted by
        :meth:`sync`, from the local copy, at the read that finds it there,
        so a late job is accepted once and by the rules of every other.
        """
        if self._pending is None or self._shadow is None:
            return
        added: List[str] = []
        reader: Optional[threading.Thread] = None
        with self._condition:
            waiting = [
                job_id for job_id in named or ()
                if job_id not in self._handled
                and job_id not in self._forgotten
            ]
            if self._closed or self._stopping:
                waiting = []
            delays = _late_read_delays() if waiting else []
            window = sum(delays)
            if not delays:
                waiting = []
            if not waiting and not self._late_jobs:
                return
            now = self._monotonic()
            arrived = [
                (job_id, now - self._late_jobs.pop(job_id))
                for job_id in list(self._late_jobs)
                if job_id in self._handled or job_id in self._forgotten
            ]
            if waiting:
                added = [job_id for job_id in waiting
                         if job_id not in self._late_jobs]
                for job_id in added:
                    self._late_jobs[job_id] = now
                self._late_delays = delays
                if self._late_reader is None:
                    reader = threading.Thread(
                        target=self._read_late_jobs,
                        name=LATE_JOB_THREAD_NAME, daemon=True)
                    self._late_reader = reader
            if reader is None and (
                waiting or (arrived and not self._late_jobs)
            ):
                # The reader starts its waits over, or ends.
                self._condition.notify_all()
        for job_id, waited in arrived:
            logger.info(
                "Workflow-tuning job %s found in the local copy of shadow "
                "'%s' %.1f s after the notification that named it",
                job_id, self.shadow_name, waited)
        if added:
            logger.info(
                "Workflow-tuning job(s) %s: named by a shadow notification "
                "and not in the local copy of shadow '%s' yet; reading the "
                "local copy again for up to %.0f s",
                ", ".join(added), self.shadow_name, window)
        if reader is not None:
            try:
                reader.start()
            except Exception:  # noqa: BLE001 - raised again below
                with self._condition:
                    self._late_jobs.clear()
                    self._late_reader = None
                raise

    def _read_late_jobs(self) -> None:
        """Body of the :data:`LATE_JOB_THREAD_NAME` thread: read the local
        copy again, as a notification does, until no late job is left.
        Never raises."""
        while self._wait_for_late_read():
            try:
                self.sync()
                self._follow_late_jobs()
            except Exception:  # noqa: BLE001 - the next read retries
                logger.exception(
                    "Could not read the workflow-tuning shadow again for a "
                    "late job; the next read retries")

    def _wait_for_late_read(self) -> bool:
        """Wait until the next read for late jobs is due.

        ``False`` ends the thread: no late job is left, the runner stops
        or is closed, or the last wait is over. The jobs that are still
        late then are named in one WARNING and waited for no more.
        """
        missed: Dict[str, float] = {}
        with self._condition:
            while self._late_jobs and not (self._closed or self._stopping):
                delays = self._late_delays
                if not delays:
                    now = self._monotonic()
                    missed = {job_id: now - since
                              for job_id, since in self._late_jobs.items()}
                    break
                due = self._monotonic() + delays.pop(0)
                # Until the read is due, unless a notification puts a new
                # list of waits in place or nothing is left to wait for.
                while (self._late_jobs and self._late_delays is delays
                       and not (self._closed or self._stopping)):
                    remaining = due - self._monotonic()
                    if remaining <= 0:
                        return True
                    self._condition.wait(remaining)
            self._late_jobs.clear()
            self._late_reader = None
        if missed:
            logger.warning(
                "Workflow-tuning job(s) %s: named by a shadow notification "
                "%.0f s ago and still not in the local copy of shadow '%s'; "
                "no longer reading for them. A job that arrives later is "
                "accepted at the next notification for the shadow or at the "
                "next LocalServer start. None arrives when the Portal has "
                "removed the job, or when ShadowManager does not synchronize "
                "this shadow on this device",
                ", ".join(sorted(missed)), max(missed.values()),
                self.shadow_name)
        return False

    # -- worker lifecycle ------------------------------------------------
    def start(self) -> None:
        """Start the job worker (idempotent, no-op when disabled).

        One worker, one job at a time, one invocation at a time
        (Requirements 6.9, 6.15): the workflow executor's threads are
        never touched.
        """
        if self._pending is None:
            return
        with self._condition:
            if self._stopping:
                return
            if self._worker is not None and self._worker.is_alive():
                return
            worker = threading.Thread(
                target=self._run, name="tuning-job-runner", daemon=True)
            self._worker = worker
        worker.start()

    def stop(self, timeout: Optional[float] = 5.0) -> None:
        """Ask the worker to stop after the job in flight; never raises."""
        worker = self._worker
        with self._condition:
            self._stopping = True
            self._condition.notify_all()
        if worker is not None and worker.is_alive():
            try:
                worker.join(timeout)
            except Exception:  # noqa: BLE001 - shutdown is best-effort
                logger.debug(
                    "Tuning job worker join failed", exc_info=True)

    def close(self, reason: str) -> Dict[str, str]:
        """Retire this runner (live tuning configuration): accept no more
        jobs, report every pending job ``failed`` with ``reason``, and stop
        the running job at its next invocation with the same report.

        Returns at once, with a copy of the handled job ids, so the next
        runner never re-runs one; the reports go out on the daemon thread
        ``workflow-tuning-job-close``, never on the calling thread.
        """
        with self._condition:
            self._closed = True
            self._stopping = True
            self._close_reason = reason
            taken: List[str] = []
            while self._pending:
                job_id, _ = self._pending.popleft()
                taken.append(job_id)
                self._handled[job_id] = STATUS_FAILED
            self._condition.notify_all()
            handled = dict(self._handled)
        if taken:
            def _report_closed() -> None:
                for job_id in taken:
                    self._report(job_id, STATUS_FAILED, 0, None, reason)

            threading.Thread(
                target=_report_closed, name="workflow-tuning-job-close",
                daemon=True,
            ).start()
        return handled

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """Block until no job is pending or running (test/shutdown
        helper; ``False`` on timeout). Never used on a run path."""
        if self._pending is None:
            return True
        deadline = self._monotonic() + max(0.0, float(timeout))
        with self._condition:
            while self._pending or self._running_job is not None:
                remaining = deadline - self._monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return True

    def _run(self) -> None:
        while True:
            with self._condition:
                while not self._pending and not self._stopping:
                    self._condition.wait(1.0)
                if not self._pending:
                    if self._stopping:
                        return
                    continue
                job_id, entry = self._pending.popleft()
                self._running_job = job_id
            try:
                self.run_job(job_id, entry)
            except Exception:  # noqa: BLE001 - a defect must not kill the
                # worker: the next job still runs.
                logger.exception(
                    "Workflow-tuning job %s failed unexpectedly; the runner "
                    "continues", job_id)
            finally:
                with self._condition:
                    self._running_job = None
                    self._condition.notify_all()

    # -- job execution ---------------------------------------------------
    def is_cancelled(self, job_id: str) -> bool:
        """True when ``desired.jobs[jobId].cancel`` requested cancellation
        (Requirement 6.11)."""
        with self._condition:
            return job_id in self._cancelled

    def run_job(
        self, job_id: str, entry: Optional[Mapping[str, Any]] = None
    ) -> None:
        """Execute one Device_Score_Job end to end.

        Never raises: a failure is reported as ``failed`` with its reason
        so the Portal finalizes the Score_Run instead of waiting out its
        silence timeout.
        """
        entry = entry if isinstance(entry, Mapping) else {}
        config = self._config
        if config is None:
            return
        key = _text(entry.get("manifestKey")) or manifest_key(
            config.prefix, job_id)
        try:
            document = self._read_json(key)
        except Exception as error:  # noqa: BLE001 - reported, not raised
            logger.error(
                "Workflow-tuning job %s failed: could not read the manifest "
                "%s (%s)", job_id, key, error)
            self._report(
                job_id, STATUS_FAILED, 0, None,
                "could not read the job manifest {0}: {1}".format(key, error))
            return
        manifest = JobManifest.from_document(document, job_id)
        if manifest is None:
            logger.error(
                "Workflow-tuning job %s failed: the manifest %s is malformed",
                job_id, key)
            self._report(
                job_id, STATUS_FAILED, 0, None,
                "the job manifest {0} is malformed (sessionId/runId "
                "missing)".format(key))
            return
        if manifest.unusable:
            logger.warning(
                "Workflow-tuning job %s: %d manifest sample(s) are not "
                "replayable (missing id/key or an unscoreable label) and are "
                "excluded", job_id, manifest.unusable)
        try:
            parameters = self.resolve_parameters(manifest)
        except Exception as error:  # noqa: BLE001 - reported, not raised
            logger.error(
                "Workflow-tuning job %s failed: %s", job_id, error)
            self._report(job_id, STATUS_FAILED, 0, manifest.total, str(error))
            return
        logger.info(
            "Workflow-tuning job %s starting: %d sample(s) × %d repeat(s) "
            "for node '%s' of workflow %s", job_id, len(manifest.samples),
            manifest.repeats, manifest.node_id, manifest.workflow_id)
        self._report(job_id, STATUS_RUNNING, 0, manifest.total)
        self._execute(job_id, manifest, parameters)

    def _execute(
        self,
        job_id: str,
        manifest: JobManifest,
        parameters: Dict[str, Any],
    ) -> None:
        """Replay every ``(sample, repeat)`` once, batching outcomes.

        A job for a ``nibbler_inference`` node is replayed through the
        node's own transport, also writes its pending batch by time and
        stops after :data:`NIBBLER_MAX_CONSECUTIVE_CONNECT_FAILURES`
        failures to connect in a row (see the module docstring). Every
        other job takes the statements it took before, and this method
        reads the clock for a ``nibbler_inference`` job only.
        """
        total = manifest.total
        done = 0
        batch_index = 0
        batch: List[Dict[str, Any]] = []
        nibbler = manifest.node_type == NODE_TYPE_NIBBLER_INFERENCE
        # Invocations in a row that could not connect to the server.
        connect_failures = 0
        # When the job started or last wrote a batch, on the monotonic
        # clock.
        last_flush = self._monotonic() if nibbler else 0.0

        def flush() -> bool:
            """Persist the pending batch; ``True`` when it landed."""
            nonlocal batch, batch_index, done
            if not batch:
                return True
            batch_index += 1
            try:
                self._write_batch(manifest, batch_index, batch)
            except Exception as error:  # noqa: BLE001 - reported per 6.12
                logger.error(
                    "Workflow-tuning job %s failed: could not persist "
                    "outcome batch %d (%s)", job_id, batch_index, error)
                self._report(
                    job_id, STATUS_FAILED, done, total,
                    "could not persist outcome batch {0}: {1}".format(
                        batch_index, error))
                return False
            done += len(batch)
            batch = []
            self._report(job_id, STATUS_RUNNING, done, total)
            return True

        for sample in manifest.samples:
            for repeat in range(1, manifest.repeats + 1):
                if self.is_cancelled(job_id) or self._stopping:
                    # Cancellation stops the device after the batch in
                    # flight: the outcomes already produced are kept
                    # (Requirement 6.11).
                    if not flush():
                        return
                    reason = self._close_reason
                    if reason is not None:
                        logger.info(
                            "Workflow-tuning job %s failed after %d/%d "
                            "invocation(s): %s", job_id, done, total, reason)
                        self._report(
                            job_id, STATUS_FAILED, done, total, reason)
                        return
                    logger.info(
                        "Workflow-tuning job %s cancelled after %d/%d "
                        "invocation(s)", job_id, done, total)
                    self._report(job_id, STATUS_CANCELLED, done, total)
                    return
                if nibbler:
                    outcome, connect_failed = self._replay_nibbler(
                        sample, repeat, parameters, manifest.node_id)
                    batch.append(outcome)
                    connect_failures = (
                        connect_failures + 1 if connect_failed else 0)
                    if connect_failures >= (
                            NIBBLER_MAX_CONSECUTIVE_CONNECT_FAILURES):
                        # The server cannot be reached. The outcomes
                        # produced so far, these failures included, are
                        # written first; then the job ends, so that the
                        # remaining samples do not each wait for a
                        # connection.
                        if not flush():
                            return
                        reason = (
                            "stopped after {0} consecutive failures to "
                            "connect to the Nibbler server; the last one: "
                            "{1}".format(
                                NIBBLER_MAX_CONSECUTIVE_CONNECT_FAILURES,
                                outcome.get("error")))
                        logger.error(
                            "Workflow-tuning job %s failed after %d/%d "
                            "invocation(s): %s", job_id, done, total, reason)
                        self._report(
                            job_id, STATUS_FAILED, done, total, reason)
                        return
                    now = self._monotonic()
                    if len(batch) >= self._batch_size or (
                            now - last_flush
                            >= NIBBLER_JOB_REPORT_INTERVAL_SEC):
                        if not flush():
                            return
                        last_flush = now
                    continue
                batch.append(
                    self._replay(sample, repeat, parameters, manifest.node_id))
                if len(batch) >= self._batch_size and not flush():
                    return
        if not flush():
            return
        logger.info(
            "Workflow-tuning job %s completed: %d/%d invocation(s) in %d "
            "batch(es)", job_id, done, total, batch_index)
        self._report(job_id, STATUS_COMPLETED, done, total)

    def _replay(
        self,
        sample: ManifestSample,
        repeat: int,
        parameters: Dict[str, Any],
        node_id: str = "",
    ) -> Dict[str, Any]:
        """Replay one Candidate on one sample once: the Sample_Outcome.

        The whole path is the executor's: the shared builder constructs
        the request, the executor's transport sends it (URL, timeout and
        the 409/``loading`` wait policy included) and the shared parser
        and categorizer produce the outcome (Requirements 6.4, 6.5).
        """
        outcome: Dict[str, Any] = {
            "sampleId": sample.sample_id,
            "repeat": int(repeat),
            "label": sample.label,
        }
        try:
            input_bytes = self._read_bytes(sample.input_key)
        except Exception as error:  # noqa: BLE001 - per-sample outcome
            return _invocation_error(
                outcome, sample.label,
                "could not read the sample image {0}: {1}".format(
                    sample.input_key, error))
        reference_bytes: Optional[bytes] = None
        if sample.reference_key:
            try:
                reference_bytes = self._read_bytes(sample.reference_key)
            except Exception as error:  # noqa: BLE001 - per-sample outcome
                return _invocation_error(
                    outcome, sample.label,
                    "could not read the sample reference image {0}: "
                    "{1}".format(sample.reference_key, error))
        try:
            rendered = render_prompt(
                str(parameters.get("prompt_template") or ""),
                dict(sample.metadata_snippet or {}),
            )
        except UnresolvedPlaceholderError as error:
            # Replay never invents metadata (design: Error Handling).
            return _invocation_error(
                outcome, sample.label,
                "unresolved placeholder {0}".format(error.name))
        invocation = build_llm_invocation(
            parameters,
            rendered,
            input_bytes,
            reference_bytes,
            downscaler=(
                lambda data, max_dim, port: _downscale_frame_or_original(
                    data, max_dim, node_id, port)
            ),
        )
        # The invoker's third positional argument carries the generation
        # parameters, with the resolved Output_Token_Budget — exactly as
        # the executor hands them to the same transport.
        invoker_parameters = dict(parameters)
        invoker_parameters.update(invocation.generation)
        metrics: List[Dict[str, Any]] = []

        def capture_metrics(payload: Any) -> None:
            if isinstance(payload, dict):
                metrics.append(payload)

        if invocation.image_b64 is not None and (
            invocation.reference_b64 is not None
        ):
            invoker_args: Tuple[Any, ...] = (
                invocation.model_name, invocation.prompt, invoker_parameters,
                invocation.image_b64, invocation.reference_b64,
            )
        elif invocation.image_b64 is not None:
            invoker_args = (
                invocation.model_name, invocation.prompt, invoker_parameters,
                invocation.image_b64,
            )
        else:
            invoker_args = (
                invocation.model_name, invocation.prompt, invoker_parameters)
        invoker_kwargs: Dict[str, Any] = {}
        if invocation.system_prompt is not None:
            invoker_kwargs["system_prompt"] = invocation.system_prompt
        if _accepts_keyword(self._invoker, "metrics_sink"):
            invoker_kwargs["metrics_sink"] = capture_metrics
        started = self._monotonic()
        try:
            text = self._invoker(*invoker_args, **invoker_kwargs)
        except Exception as error:  # noqa: BLE001 - per-sample outcome (6.5)
            outcome["latencyMs"] = _elapsed_ms(started, self._monotonic())
            return _invocation_error(outcome, sample.label, str(error))
        outcome["latencyMs"] = _elapsed_ms(started, self._monotonic())
        outcome["rawAnswer"] = text
        outcome["outputTokens"] = _output_tokens(metrics)
        try:
            verdict = parse_verdict(text)
        except ValueError as error:
            outcome["category"] = categorize_outcome(sample.label, None, None)
            outcome["isAnomalous"] = None
            outcome["confidence"] = None
            outcome["error"] = None
            # The parser's rejection reason, shown per parse failure
            # (Requirement 7.4) beside the verbatim raw answer.
            outcome["parseError"] = str(error)
            return outcome
        outcome["category"] = categorize_outcome(sample.label, verdict, None)
        outcome["isAnomalous"] = bool(verdict.get("is_anomalous"))
        outcome["confidence"] = verdict.get("confidence")
        outcome["error"] = None
        outcome["parseError"] = None
        return outcome

    def _replay_nibbler(
        self,
        sample: ManifestSample,
        repeat: int,
        parameters: Dict[str, Any],
        node_id: str = "",
    ) -> Tuple[Dict[str, Any], bool]:
        """Replay one Candidate of a ``nibbler_inference`` node on one
        sample once: ``(outcome, connect_failed)``.

        The path is the node's own. The shared builder makes the
        request, and ``invoke_nibbler`` sends it as a run of the node
        does: it reads the key file, resolves the node's timeout, makes
        one attempt and gives each failure the node's reason, with the
        key replaced by ``***``. Every failure is this sample's
        ``invocation_error``; nothing is raised.

        ``connect_failed`` is true only when the transport could not
        connect to the server, which :meth:`_execute` counts for the
        early stop. The raw answer is recorded with the key replaced
        where the answer repeats it; the verdict is parsed from the
        answer as it came, and its confidence is left out, ``None``,
        when the text the batch writes for it holds the key. An answer
        without a verdict is a ``parse_failure`` with the node's own
        reason, built from the raw answer as it is recorded.
        """
        outcome: Dict[str, Any] = {
            "sampleId": sample.sample_id,
            "repeat": int(repeat),
            "label": sample.label,
        }
        try:
            input_bytes = self._read_bytes(sample.input_key)
        except Exception as error:  # noqa: BLE001 - per-sample outcome
            return _invocation_error(
                outcome, sample.label,
                "could not read the sample image {0}: {1}".format(
                    sample.input_key, error)), False
        reference_bytes: Optional[bytes] = None
        if sample.reference_key:
            try:
                reference_bytes = self._read_bytes(sample.reference_key)
            except Exception as error:  # noqa: BLE001 - per-sample outcome
                return _invocation_error(
                    outcome, sample.label,
                    "could not read the sample reference image {0}: "
                    "{1}".format(sample.reference_key, error)), False
        try:
            rendered = render_prompt(
                str(parameters.get("prompt_template") or ""),
                dict(sample.metadata_snippet or {}),
            )
        except UnresolvedPlaceholderError as error:
            # Replay never invents metadata.
            return _invocation_error(
                outcome, sample.label,
                "unresolved placeholder {0}".format(error.name)), False
        try:
            invocation = build_nibbler_invocation(
                parameters,
                rendered,
                input_bytes,
                reference_bytes,
                downscaler=(
                    lambda data, max_dim, port: (
                        _downscale_nibbler_frame_or_original(
                            data, max_dim, node_id, port))
                ),
            )
        except NibblerRequestError as error:
            # An address that cannot be used: no request for this sample.
            return _invocation_error(outcome, sample.label, str(error)), False
        started = self._monotonic()
        try:
            answer, mask = invoke_nibbler(
                invocation, parameters, self._nibbler_invoker)
        except NibblerInvocationFailed as error:
            outcome["latencyMs"] = _elapsed_ms(started, self._monotonic())
            return (
                _invocation_error(outcome, sample.label, str(error)),
                error.connect_failed,
            )
        outcome["latencyMs"] = _elapsed_ms(started, self._monotonic())
        raw_answer = mask(answer.text)
        outcome["rawAnswer"] = raw_answer
        outcome["outputTokens"] = _output_tokens(
            [answer.generation_metrics]
            if isinstance(answer.generation_metrics, dict) else [])
        try:
            verdict = parse_verdict(answer.text)
        except ValueError:
            outcome["category"] = categorize_outcome(sample.label, None, None)
            outcome["isAnomalous"] = None
            outcome["confidence"] = None
            outcome["error"] = None
            # The node's reason for an answer without a verdict, shown
            # beside the raw answer. Its excerpt is cut from the answer
            # as it is recorded, so no piece of a key is left in it.
            outcome["parseError"] = mask(no_verdict_reason(raw_answer))
            return outcome, False
        outcome["category"] = categorize_outcome(sample.label, verdict, None)
        outcome["isAnomalous"] = bool(verdict.get("is_anomalous"))
        confidence = verdict.get("confidence")
        written = _key_check_text(confidence)
        if written is not None and mask(written) != written:
            # The confidence, as the batch writes it, holds the key. The
            # outcome has none, as an outcome without a verdict; neither
            # the category nor the Score_Summary reads it.
            confidence = None
        outcome["confidence"] = confidence
        outcome["error"] = None
        outcome["parseError"] = None
        return outcome, False

    # -- parameters ------------------------------------------------------
    def resolve_parameters(self, manifest: JobManifest) -> Dict[str, Any]:
        """The parameters the replay builds its invocation from.

        A manifest for a ``nibbler_inference`` node is resolved by
        :meth:`_resolve_nibbler_parameters`. For every other manifest
        the parameters are layered, most specific last:

        1. the manifest's ``nodeParameters`` (the Node_Parameters of the
           latest Workflow_Definition version) — the fallback for a
           workflow this device does not have registered;
        2. the node's parameters as REGISTERED ON THIS DEVICE (design:
           "resolves the current registration's Node_Parameters"), so the
           replay targets the model the device actually serves;
        3. the Candidate's ``promptSet`` — what is being scored: the
           prompt (``prompt_template`` or ``prompt``), the system prompt
           (``system_prompt`` or ``systemPrompt``) and the token budget
           (``max_tokens`` or ``maxTokens``). The first name of each pair
           is the node's parameter name; the second is the name the
           Portal's Tuning_API keeps a Candidate's field under. A manifest
           that holds both names of a pair is read by the first;
        4. ``anomaly_mode`` forced true: a Device_Score_Job only ever
           scores a Tunable_Node, and the Verdict_Instruction must be
           appended even when the manifest omits the flag.

        Raises ``ValueError`` naming the reason when no ``modelName`` can
        be resolved — the job then fails as a whole instead of producing
        one ``invocation_error`` per sample.
        """
        if manifest.node_type == NODE_TYPE_NIBBLER_INFERENCE:
            return self._resolve_nibbler_parameters(manifest)
        parameters: Dict[str, Any] = dict(manifest.node_parameters)
        registered = self.registered_parameters(
            manifest.workflow_id, manifest.node_id)
        if registered:
            parameters.update(registered)
        prompt_set = dict(manifest.prompt_set)
        template = prompt_set.get("prompt_template")
        if template is None:
            template = prompt_set.get("prompt")
        if template is not None:
            parameters["prompt_template"] = template
        for key in ("system_prompt", "max_tokens"):
            if key in prompt_set:
                parameters[key] = prompt_set[key]
        # A Portal from before it wrote the node's names carries the
        # Candidate's system prompt and token budget only as
        # ``systemPrompt`` and ``maxTokens``. Left unread, the registered
        # node's values, laid over the manifest's above, stood in for the
        # Candidate's. They are read by the Portal's own rule
        # (``invocation_parameters``): the system prompt always applies,
        # an empty one sending none, and the token budget applies when
        # the Candidate has one.
        if "system_prompt" not in prompt_set and "systemPrompt" in prompt_set:
            parameters["system_prompt"] = prompt_set["systemPrompt"] or ""
        if "max_tokens" not in prompt_set and (
            prompt_set.get("maxTokens") is not None
        ):
            parameters["max_tokens"] = prompt_set["maxTokens"]
        parameters["anomaly_mode"] = True
        if not _text(parameters.get("modelName")):
            raise ValueError(
                "no modelName for node '{0}' of workflow {1}: the node is "
                "not registered on this device and the manifest carries "
                "none".format(manifest.node_id, manifest.workflow_id))
        return parameters

    def _resolve_nibbler_parameters(
        self, manifest: JobManifest
    ) -> Dict[str, Any]:
        """The settings the replay of a ``nibbler_inference`` node builds
        its request from.

        Layered, later entries replacing earlier ones:

        1. the default of every setting of the node, by the catalog this
           device carries (:func:`_nibbler_catalog_defaults`). The
           compiler lays the same values under a node's own when it
           makes the binding of a run, so a definition that leaves a
           setting out is replayed as it runs;
        2. the manifest's ``nodeParameters`` without ``base_url``,
           ``model`` and ``api_key_file``
           (:data:`_NIBBLER_REGISTERED_ONLY_SETTINGS`);
        3. the node's settings in the registration of the workflow that
           this device runs (:meth:`_registered_nibbler_settings`);
        4. the Candidate's four fields from ``promptSet``: the prompt
           (``prompt_template`` or ``prompt``), the system prompt
           (``system_prompt`` or ``systemPrompt``), the token budget
           (``max_tokens`` or ``maxTokens``) and the thinking level
           (``reasoning_effort`` or ``reasoningEffort``). The first name
           of each pair is the node's setting name and is read first;
           the second is the name the Portal's Tuning_API keeps the
           field under. A field is applied when its value is not
           ``None``: an empty system prompt replaces a registered one,
           and a field the Candidate does not hold leaves the layered
           value as it is;
        5. ``anomaly_mode`` true, as for every Device_Score_Job.

        The server address, the model and the key file are never read
        from the manifest. The manifest holds the Portal's latest
        definition, which need not be the one deployed to this device,
        and a replay posts the sample pictures to that address with the
        content of that file as its Bearer token. The three are the
        registered node's. Where the registered node names none, the
        node's default applies, as in a run of that node.

        Raises ``ValueError`` with the reason when this device runs no
        registration that holds the node, or its registrations cannot be
        read (:meth:`_registered_nibbler_settings`). The job then fails
        as a whole, before a request is sent.

        No ``modelName`` is required: a ``nibbler_inference`` node has
        none, and its address and its model have a default.
        """
        registered = self._registered_nibbler_settings(manifest)
        parameters: Dict[str, Any] = _nibbler_catalog_defaults()
        parameters.update(
            (name, value)
            for name, value in manifest.node_parameters.items()
            if name not in _NIBBLER_REGISTERED_ONLY_SETTINGS
        )
        parameters.update(registered)
        prompt_set = manifest.prompt_set
        for setting, portal_name in _NIBBLER_PROMPT_SET_FIELDS:
            value = prompt_set.get(setting)
            if value is None:
                value = prompt_set.get(portal_name)
            if value is not None:
                parameters[setting] = value
        parameters["anomaly_mode"] = True
        return parameters

    def _registered_nibbler_settings(
        self, manifest: JobManifest
    ) -> Dict[str, Any]:
        """The settings of the manifest's node in the registration of
        the workflow that this device runs.

        The query of :meth:`registered_parameters`: this device's
        registrations of the workflow, the newest first. Of these only a
        registration with the status ``registered`` is read, because the
        device runs no other: an ``invalid`` registration is never run,
        and a ``superseded`` or ``removed`` one is a version that the
        device has retired. Of the registrations that it runs, the first
        whose ``workflow.json`` holds the node under the manifest's id
        as a ``nibbler_inference`` node in anomaly mode gives the
        settings. Unlike :meth:`registered_parameters` this method is not
        contained: a job for a ``nibbler_inference`` node has no other
        source for its server address, its model and its key file. It
        raises ``ValueError`` with the reason the job is reported with:

        - the device holds registrations of the workflow, runs none of
          them, and not all of them are ``removed``. The reason begins
          with what to do, so that a report, which keeps the first 512
          characters, keeps it, and names the newest versions with their
          status (:func:`_versions_and_statuses`);
        - no registration that the device runs holds the node: the
          workflow is not registered on this device, every registration
          of it is ``removed`` (the device holds the folder of none of
          its versions), or the version that the device runs holds the
          node under another id, as another type, in freeform mode or
          not at all;
        - the registrations could not be read. The reason names the
          class of what was raised and not its message, which could
          hold a path of this device. The traceback is logged at DEBUG.
        """
        not_run: List[Tuple[str, str]] = []
        runs_one = False
        holds_one = False
        try:
            factory = self._session_factory or _default_session_factory()
            from workflow_engine.discovery import (
                STATUS_REGISTERED,
                STATUS_REMOVED,
            )
            from workflow_engine.models import WorkflowRegistration

            with factory() as session:
                registrations = (
                    session.query(WorkflowRegistration)
                    .filter(
                        WorkflowRegistration.workflow_id
                        == manifest.workflow_id)
                    .order_by(
                        WorkflowRegistration.registered_at.desc(),
                        WorkflowRegistration.id.desc(),
                    )
                    .all()
                )
                for registration in registrations:
                    if registration.status != STATUS_REGISTERED:
                        not_run.append(
                            (str(registration.version),
                             str(registration.status)))
                        if registration.status != STATUS_REMOVED:
                            holds_one = True
                        continue
                    runs_one = True
                    for node in tunable_nodes(_graph_document(registration)):
                        if node.node_id == manifest.node_id and (
                            node.node_type == NODE_TYPE_NIBBLER_INFERENCE
                        ):
                            return dict(node.parameters)
        except Exception as error:  # noqa: BLE001 - the job fails with it
            logger.debug(
                "Could not read the registrations of workflow %s for the "
                "job of node '%s'", manifest.workflow_id, manifest.node_id,
                exc_info=True)
            raise ValueError(
                "could not read this device's registrations of workflow "
                "'{0}' ({1}), so the job for node '{2}' has no server "
                "address, model or key file and sent no request".format(
                    manifest.workflow_id, type(error).__name__,
                    manifest.node_id)) from error
        if holds_one and not runs_one:
            raise ValueError(
                "Deploy a version of workflow '{1}' that holds node '{0}' "
                "and that this device can run, and start the score run "
                "again. The node is in no registration that this device "
                "runs: the device holds the workflow as {2}. A score job "
                "takes the server address, the model and the key file from "
                "the registration of the node that the device runs, so the "
                "job sent no request.".format(
                    manifest.node_id, manifest.workflow_id,
                    _versions_and_statuses(not_run)))
        raise ValueError(
            "node '{0}' of workflow '{1}' is not registered on this device "
            "as a Nibbler Inference node in anomaly mode. A score job takes "
            "the server address, the model and the key file from the "
            "device's registration of the node, so the job sent no request. "
            "Deploy the workflow version that holds the node to this device "
            "and start the score run again.".format(
                manifest.node_id, manifest.workflow_id))

    def registered_parameters(
        self, workflow_id: str, node_id: str
    ) -> Dict[str, Any]:
        """The node's parameters from this device's newest registration of
        the workflow, or ``{}``.

        Read-only and contained: without a registration (or without the
        on-device DAO layer) the manifest's Node_Parameters are used
        alone.
        """
        if not workflow_id or not node_id:
            return {}
        try:
            factory = self._session_factory or _default_session_factory()
            from workflow_engine.models import WorkflowRegistration

            with factory() as session:
                registrations = (
                    session.query(WorkflowRegistration)
                    .filter(WorkflowRegistration.workflow_id == workflow_id)
                    .order_by(
                        WorkflowRegistration.registered_at.desc(),
                        WorkflowRegistration.id.desc(),
                    )
                    .all()
                )
                for registration in registrations:
                    for node in tunable_nodes(_graph_document(registration)):
                        if node.node_id == node_id and (
                            node.node_type == NODE_TYPE_LLM_INFERENCE
                        ):
                            return dict(node.parameters)
        except Exception:  # noqa: BLE001 - the manifest's parameters stand
            logger.debug(
                "Could not resolve the registered parameters of node '%s' "
                "(workflow %s); using the manifest's Node_Parameters",
                node_id, workflow_id, exc_info=True)
        return {}

    # -- S3 --------------------------------------------------------------
    def _s3(self) -> Any:
        if self._client is None:
            factory = self._s3_factory or _default_s3_factory
            self._client = factory()
        return self._client

    def _read_bytes(self, key: str) -> bytes:
        """GET one object's body from the Use_Case bucket. A derived
        dda-inference-results-<account> bucket must belong to the account in
        its name (s3_bucket_owner), so a manifest or sample is never read from
        another account's bucket of that name."""
        response = self._s3().get_object(
            Bucket=self._config.bucket, Key=key,
            **owner_args(self._config.bucket))
        body = response["Body"]
        return body.read()

    def _read_json(self, key: str) -> Any:
        return json.loads(self._read_bytes(key).decode("utf-8"))

    def _write_batch(
        self,
        manifest: JobManifest,
        index: int,
        outcomes: List[Dict[str, Any]],
    ) -> None:
        """Persist one outcome batch under the run's prefix, at most
        :data:`MAX_BATCH_ATTEMPTS` times with doubling backoff."""
        prefix = manifest.outcomes_prefix_override or outcomes_prefix(
            self._config.prefix, manifest.session_id, manifest.run_id)
        key = prefix + OUTCOME_OBJECT_TEMPLATE.format(int(index))
        document = {
            "schemaVersion": OUTCOME_SCHEMA_VERSION,
            "jobId": manifest.job_id,
            "sessionId": manifest.session_id,
            "runId": manifest.run_id,
            "batch": int(index),
            "thingName": self._thing_name,
            "writtenAt": int(self._clock()),
            "outcomes": list(outcomes),
        }
        body = json.dumps(document, sort_keys=True, default=str).encode(
            "utf-8")
        last_error: Optional[Exception] = None
        for attempt in range(1, self._max_batch_attempts + 1):
            try:
                self._s3().put_object(
                    Bucket=self._config.bucket,
                    Key=key,
                    Body=body,
                    ContentType=JSON_CONTENT_TYPE,
                    **owner_args(self._config.bucket),
                )
                logger.debug(
                    "Workflow-tuning job %s wrote outcome batch %s (%d "
                    "outcome(s))", manifest.job_id, key, len(outcomes))
                return
            except Exception as error:  # noqa: BLE001 - retried, then raised
                last_error = error
                if attempt >= self._max_batch_attempts:
                    break
                delay = self._backoff_base_seconds * (2 ** (attempt - 1))
                logger.debug(
                    "Workflow-tuning outcome batch %s attempt %d/%d failed "
                    "(%s); retrying in %.1fs", key, attempt,
                    self._max_batch_attempts, error, delay)
                try:
                    self._sleep(delay)
                except Exception:  # noqa: BLE001 - contained
                    logger.debug(
                        "Workflow-tuning batch backoff sleep failed",
                        exc_info=True)
        raise RuntimeError(
            "could not write {0}: {1}".format(key, last_error))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _jobs_of(section: Any) -> Dict[str, Dict[str, Any]]:
    """The ``jobs`` map of a shadow section, tolerating every malformed
    shape (an unusable entry is simply not a job)."""
    if not isinstance(section, Mapping):
        return {}
    jobs = section.get(JOBS_KEY)
    if not isinstance(jobs, Mapping):
        return {}
    parsed: Dict[str, Dict[str, Any]] = {}
    for job_id, entry in jobs.items():
        key = _text(job_id)
        if not key:
            continue
        parsed[key] = dict(entry) if isinstance(entry, Mapping) else {}
    return parsed


def _truthy(value: Any) -> bool:
    """A shadow flag's truth: ``True`` or the string ``"true"`` only
    (shadow documents carry both forms)."""
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return False


def _late_read_delays() -> List[float]:
    """The waits before the reads for a late job, in order: the first is
    :data:`LATE_JOB_FIRST_READ_SECONDS`, each later one is twice the one
    before it, and the last one is cut so that they add up to
    :data:`LATE_JOB_WAIT_SECONDS`."""
    delays: List[float] = []
    left = float(LATE_JOB_WAIT_SECONDS)
    delay = float(LATE_JOB_FIRST_READ_SECONDS)
    while left > 0:
        step = min(delay, left) if delay > 0 else left
        delays.append(step)
        left -= step
        delay *= 2
    return delays


def _invocation_error(
    outcome: Dict[str, Any], label: str, reason: str
) -> Dict[str, Any]:
    """Complete an outcome as ``invocation_error`` (Requirement 6.5)."""
    outcome["category"] = categorize_outcome(label, None, reason)
    outcome["isAnomalous"] = None
    outcome["confidence"] = None
    outcome.setdefault("rawAnswer", None)
    outcome.setdefault("outputTokens", None)
    outcome["error"] = reason
    outcome["parseError"] = None
    return outcome


def _elapsed_ms(started: float, finished: float) -> int:
    return int(max(0.0, (finished - started)) * 1000.0)


def _output_tokens(metrics: List[Dict[str, Any]]) -> Optional[Any]:
    """The reported output token count, when the API reported one."""
    if not metrics:
        return None
    value = metrics[-1].get("output_tokens")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _nibbler_catalog_defaults() -> Dict[str, Any]:
    """The default of every setting of the ``nibbler_inference`` node, by
    the catalog this device carries.

    The compiler lays these under a node's own values when it makes the
    binding of a run (``_effective_parameters`` of the vendored
    compiler: ``parameter.name: parameter.default`` over the parameters
    of the node's descriptor). A replay starts from the same values, so
    a definition that leaves a setting out is replayed as it runs.
    ``{}`` when this catalog has no descriptor of the node.
    """
    descriptor = get_node_type(NODE_TYPE_NIBBLER_INFERENCE)
    if descriptor is None:
        return {}
    return {
        parameter.name: parameter.default
        for parameter in descriptor.parameters
    }


def _default_session_factory():
    """The device's SQLAlchemy session factory (imported lazily: the DAO
    layer needs the on-device environment)."""
    from dao.sqlite_db.sqlite_db_operations import SessionLocal

    return SessionLocal


def _versions_and_statuses(registrations: List[Tuple[str, str]]) -> str:
    """The first :data:`_NAMED_VERSIONS` ``(version, status)`` of
    ``registrations``, in their order, which is the newest first, and
    the number of the others, as a job's reason names them: ``version 4
    (invalid) and version 3 (superseded)``, or ``version 7 (invalid),
    version 6 (superseded), version 5 (removed) and 1 more version``."""
    named = [
        "version {0} ({1})".format(version, status)
        for version, status in registrations[:_NAMED_VERSIONS]
    ]
    others = len(registrations) - len(named)
    if others:
        named.append("{0} more version{1}".format(
            others, "" if others == 1 else "s"))
    if len(named) == 1:
        return named[0]
    return "{0} and {1}".format(", ".join(named[:-1]), named[-1])


def _graph_document(registration: Any) -> Optional[dict]:
    """The registration's ``workflow.json`` graph document, or ``None``
    (contained, mirroring the backfill's own reader)."""
    from workflow_engine import run_artifacts
    from workflow_engine.discovery import WORKFLOW_FILE

    try:
        artifact_path = getattr(registration, "artifact_path", None)
        if not artifact_path:
            return None
        return run_artifacts.read_workflow_graph(
            os.path.join(artifact_path, WORKFLOW_FILE))
    except Exception:  # noqa: BLE001 - best-effort
        logger.debug(
            "Could not read the workflow graph for registration %s",
            getattr(registration, "id", None), exc_info=True)
        return None


# ---------------------------------------------------------------------------
# Delta subscription (the CameraBindingStore pattern)
# ---------------------------------------------------------------------------

def tuning_delta_topic_prefix(
    thing_name: str, shadow_name: str = TUNING_SHADOW_NAME
) -> str:
    """The shadow update topic prefix for the MQTT ``SubscriptionHandler``
    (its ``#`` wildcard covers the ``delta`` subtopic)."""
    return "$aws/things/{}/shadow/name/{}/update/".format(
        thing_name, shadow_name)


def make_tuning_shadow_handler(runner: "JobRunner"):
    """A ``SubscribeToIoTCoreStreamHandler`` for the tuning shadow,
    following ``camera_binding_store.make_bindings_shadow_handler``: a
    ``delta`` notification re-reads ``desired.jobs`` and accepts new
    Device_Score_Jobs.

    The awsiot import is deferred so this module stays importable without
    the Greengrass IPC runtime (tests use fakes).
    """
    import awsiot.greengrasscoreipc.client as client

    from dao.iotshadow.ShadowUtils import decode_shadow_payload, remove_prefix

    prefix = tuning_delta_topic_prefix(runner.thing_name, runner.shadow_name)

    class _WorkflowTuningShadowHandler(client.SubscribeToIoTCoreStreamHandler):
        def on_stream_event(self, event) -> None:
            try:
                subtopic = remove_prefix(event.message.topic_name, prefix)
                if subtopic == "delta":
                    message = decode_shadow_payload(event.message.payload)
                    runner.on_delta(message)
                # accepted/documents notifications need no edge-side action
            except Exception:  # noqa: BLE001 - handler isolation (11.2)
                logger.exception(
                    "Error handling a workflow-tuning shadow message")

        def on_stream_error(self, error: Exception) -> bool:
            logger.error("Workflow-tuning shadow stream error: %s", error)
            return True  # close the stream; the wiring layer resubscribes

        def on_stream_closed(self) -> None:
            logger.info("Workflow-tuning shadow stream closed")

    return _WorkflowTuningShadowHandler()


# ---------------------------------------------------------------------------
# Process-wide runner (installed at startup when tuning is configured)
# ---------------------------------------------------------------------------

_runner_lock = threading.Lock()
_runner: Optional[JobRunner] = None


def job_runner() -> Optional[JobRunner]:
    """The process-wide runner, or ``None`` when tuning is unconfigured."""
    return _runner


def set_job_runner(runner: Optional[JobRunner]) -> None:
    """Install (or clear) the process-wide runner."""
    global _runner  # noqa: WPS420 - process-wide singleton, see module doc
    with _runner_lock:
        _runner = runner


def start_job_runner(
    exporter: Any = None,
    shadow_accessor: Any = None,
    s3_factory: Optional[Callable[[], Any]] = None,
    thing_name: Optional[str] = None,
    sync: bool = True,
    **kwargs: Any
) -> Optional[JobRunner]:
    """Install the Device_Score_Job runner for a configured device.

    Returns ``None`` — installing nothing, reading no shadow and creating
    no client — when tuning sample export is not configured, so a device
    that has not enabled tuning behaves exactly as before the feature
    (Requirements 2.6, 11.3). ``sync`` performs the initial reconciliation
    so jobs delivered while the device was down are picked up without
    waiting for a delta. ``kwargs`` go to :class:`JobRunner`, including
    ``handled_jobs`` (the ids a closed runner already accepted).
    """
    exporter = exporter if exporter is not None else sample_exporter()
    config = getattr(exporter, "config", None)
    if config is None:
        logger.debug(
            "Workflow-tuning job runner not started: tuning is not "
            "configured")
        set_job_runner(None)
        return None
    runner = JobRunner(
        config,
        shadow_accessor=shadow_accessor,
        s3_factory=s3_factory,
        thing_name=(
            thing_name if thing_name is not None
            else getattr(exporter, "thing_name", None)
        ),
        **kwargs
    )
    set_job_runner(runner)
    logger.info(
        "Workflow-tuning job runner ready for device '%s' (shadow '%s')",
        runner.thing_name, runner.shadow_name)
    if sync:
        runner.on_delta(None)
    return runner


def shutdown_job_runner(timeout: Optional[float] = 5.0) -> None:
    """Stop and clear the process-wide runner (test/shutdown helper)."""
    runner = _runner
    set_job_runner(None)
    if runner is not None:
        runner.stop(timeout)


__all__: List[str] = [
    "BATCH_BACKOFF_BASE_SECONDS",
    "FORGOTTEN_JOBS_KEPT",
    "JOBS_KEY",
    "JOB_CONCURRENCY",
    "JobManifest",
    "JobRunner",
    "LATE_JOB_FIRST_READ_SECONDS",
    "LATE_JOB_THREAD_NAME",
    "LATE_JOB_WAIT_SECONDS",
    "MANIFEST_OBJECT",
    "MAX_BATCH_ATTEMPTS",
    "MAX_REPEATS",
    "MIN_REPEATS",
    "ManifestSample",
    "NIBBLER_JOB_REPORT_INTERVAL_SEC",
    "NIBBLER_MAX_CONSECUTIVE_CONNECT_FAILURES",
    "OUTCOME_BATCH_SIZE",
    "OUTCOME_OBJECT_TEMPLATE",
    "OUTCOME_SCHEMA_VERSION",
    "STATUS_CANCELLED",
    "STATUS_COMPLETED",
    "STATUS_FAILED",
    "STATUS_QUEUED",
    "STATUS_RUNNING",
    "TUNING_SHADOW_NAME",
    "job_runner",
    "make_tuning_shadow_handler",
    "manifest_key",
    "outcomes_key",
    "outcomes_prefix",
    "set_job_runner",
    "shutdown_job_runner",
    "start_job_runner",
    "tuning_delta_topic_prefix",
    "tuning_root",
]
