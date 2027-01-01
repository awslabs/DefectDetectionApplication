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
"""Device tests: a Device_Score_Job that reaches the local copy of the
tuning shadow after the read at its notification.

The Portal writes a job into the CLOUD copy of ``dda-workflow-tuning``.
AWS IoT Core publishes two messages for that one write. The
``update/delta`` message is the job's notification: it goes to the
LocalServer, whose job runner answers it with a read of the device's
LOCAL copy. The ``update/accepted`` message goes to
aws.greengrass.ShadowManager, which writes the job into the local copy.
Nothing orders the two. The runner used to read once, so a job that was
not in the local copy at that read was not taken until another
notification for the shadow or a LocalServer start, and the Portal ended
its run as failed after 15 minutes. Before a device's first job the local
copy does not exist at all.

A notification names every job of the cloud copy's ``desired``. The
runner now reads the local copy again for a job that the notification
names and that it has not accepted: after 0.5 s, then after twice the wait
before, eight reads in two minutes. These tests hold that, and what stays
as it was:

- a job that is written into the local copy after the read at its
  notification is taken and run, also when the copy does not exist at that
  read and when that read fails;
- every job is run once: a job that is in the local copy at its
  notification is taken at that one read, as before, and no later read or
  notification starts a job a second time; also a read of the thread for
  late jobs that is applied after a newer read of a notification starts no
  finished job again, and a notification for a job that the runner has
  taken, finished and forgotten is one read, as one for a job it has taken;
- a job that a read takes while that thread waits starts at once;
- a job that never reaches the local copy, because the Portal removed it
  first, is not run, and a job that arrives with its cancel flag set
  replays nothing;
- a shutdown and a closed runner end the reads, and the runner that
  follows takes the job at its first read;
- what the log holds while the runner waits, and that a further
  notification starts the waits over.

``LocalCopy`` stands in for the local copy behind the accessor's contract
(``IoTShadowAccessor.get_thing_shadow_state_request``: the state, ``False``
for a shadow that does not exist, ``None`` for a read that failed). The
tests make ShadowManager's writes themselves and can place one right after
a given read has been answered, which is the order this file is about. The
waits are scaled down to a quarter of a second in all. No Greengrass, no
AWS call, no device: that ShadowManager writes a job into the local copy,
and how long after the notification, is not shown here.
"""

import copy
import json
import logging
import threading
import time
import types

import pytest

import workflow_engine_test_utils  # noqa: F401 - sets COMPONENT_WORK_PATH
from test_tuning_job_runner_unit import (  # noqa: F401 - stub_awsiot: fixture
    CONFIG,
    JOB_ID,
    PREFIX,
    THING_NAME,
    VERDICT_TRUE,
    FakeS3,
    RecordingInvoker,
    batches,
    build_runner,
    manifest_document,
    no_registrations,
    stub_awsiot,
)
from workflow_engine.tuning import job_runner as job_runner_module
from workflow_engine.tuning.job_runner import (
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_QUEUED,
    TUNING_SHADOW_NAME,
    JobRunner,
    make_tuning_shadow_handler,
    manifest_key,
    tuning_delta_topic_prefix,
)

RUNNER_LOGGER = "workflow_engine.tuning.job_runner"

#: The thread that reads for late jobs, by its name.
LATE_JOB_THREAD = "workflow-tuning-late-job"

#: The module's own two values, read before the fixture below scales them.
SHIPPED_FIRST_READ_SECONDS = getattr(
    job_runner_module, "LATE_JOB_FIRST_READ_SECONDS", None)
SHIPPED_WAIT_SECONDS = getattr(
    job_runner_module, "LATE_JOB_WAIT_SECONDS", None)

#: The waits of these tests: 1/64 s before the first read, twice the wait
#: before for each later one, 15/64 s in all. That is four reads. Binary
#: fractions, so the sums are exact.
FIRST_READ_SECONDS = 1.0 / 64
WAIT_SECONDS = 15.0 / 64
LATE_READS = 4

OTHER_JOB_ID = "job-7e6f"

#: A third job, for the case that needs three.
THIRD_JOB_ID = "job-3a1b"


# ---------------------------------------------------------------------------
# Stand-ins
# ---------------------------------------------------------------------------

def _empty_state():
    return {"desired": {"jobs": {}}, "reported": {"jobs": {}}}


class LocalCopy:
    """The device's local copy of the tuning shadow, as the accessor
    answers for it.

    ``write`` is what ShadowManager does when it applies a write of the
    cloud copy: it merges ``desired.jobs`` into the local copy, a null
    value removing a job, and creates the copy when there is none.
    ``write_after_read`` makes such a write land right after a given read
    has been answered.
    """

    def __init__(self, exists=True):
        self._lock = threading.Lock()
        self.state = _empty_state() if exists else None
        self.reads = 0
        #: Reads that found no local copy. On a device each of them is one
        #: ERROR line of ``IoTShadowAccessor``.
        self.reads_of_no_copy = 0
        self.reports = []
        self._after_read = {}
        self._failing_reads = {}

    # -- ShadowManager ---------------------------------------------------
    def write(self, jobs):
        with self._lock:
            self._write(jobs)

    def write_after_read(self, number, jobs):
        self._after_read.setdefault(number, []).append(jobs)

    def fail_read(self, number, error=None):
        """Read ``number`` fails: it answers ``None``, as the accessor
        does after an IPC error, or raises ``error``."""
        self._failing_reads[number] = error

    def _write(self, jobs):
        if self.state is None:
            self.state = _empty_state()
        for job_id, entry in jobs.items():
            if entry is None:
                self.state["desired"]["jobs"].pop(job_id, None)
            else:
                self.state["desired"]["jobs"][job_id] = copy.deepcopy(entry)

    # -- the accessor ----------------------------------------------------
    def get_thing_shadow_state_request(self, thing_name, shadow_name):
        assert (thing_name, shadow_name) == (THING_NAME, TUNING_SHADOW_NAME)
        with self._lock:
            self.reads += 1
            failing = self.reads in self._failing_reads
            error = self._failing_reads.get(self.reads)
            if failing:
                answer = None
            elif self.state is None:
                self.reads_of_no_copy += 1
                answer = False
            else:
                answer = copy.deepcopy(self.state)
            for jobs in self._after_read.pop(self.reads, ()):
                self._write(jobs)
        if error is not None:
            raise error
        return answer

    def update_thing_shadow_state_request(self, thing_name, shadow_name,
                                         payload):
        assert (thing_name, shadow_name) == (THING_NAME, TUNING_SHADOW_NAME)
        jobs = (payload or {}).get("reported", {}).get("jobs", {})
        with self._lock:
            if self.state is None:
                self.state = _empty_state()
            for job_id, entry in jobs.items():
                self.reports.append((job_id, copy.deepcopy(entry)))
                if entry is None:
                    self.state["reported"]["jobs"].pop(job_id, None)
                else:
                    self.state["reported"]["jobs"][job_id] = copy.deepcopy(
                        entry)
        return b"{}"

    def entries(self, job_id=JOB_ID):
        return [entry for identifier, entry in self.reports
                if identifier == job_id and entry is not None]

    def statuses(self, job_id=JOB_ID):
        return [entry["status"] for entry in self.entries(job_id)]


class _RecordingRunner(JobRunner):
    """A runner whose worker records the jobs it is handed instead of
    replaying them, so that the taking of a job is seen on its own."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.executed = []

    def run_job(self, job_id, entry=None):
        self.executed.append(job_id)


def recording_runner(local, **kwargs):
    return _RecordingRunner(
        CONFIG, shadow_accessor=local, s3_factory=lambda: FakeS3(),
        thing_name=THING_NAME, session_factory=no_registrations, **kwargs)


class HeldLocalCopy(LocalCopy):
    """A local copy that holds back the answer to the first read of the
    thread that reads for late jobs. The read is answered at once, with the
    copy as it is then, and the answer reaches the runner only when
    ``release`` is set. So two reads cross: a later read is made and applied
    before the held one is applied. ``read_times`` has the monotonic time of
    each read."""

    def __init__(self, exists=True):
        super().__init__(exists=exists)
        self.held = threading.Event()
        self.release = threading.Event()
        self.read_times = []

    def get_thing_shadow_state_request(self, thing_name, shadow_name):
        self.read_times.append(time.monotonic())
        answer = super().get_thing_shadow_state_request(
            thing_name, shadow_name)
        if (threading.current_thread().name == LATE_JOB_THREAD
                and not self.held.is_set()):
            self.held.set()
            self.release.wait(10.0)
        return answer


class _TimedRunner(_RecordingRunner):
    """A recording runner that also notes when its worker starts a job."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.started = {}

    def run_job(self, job_id, entry=None):
        self.started[job_id] = time.monotonic()
        super().run_job(job_id, entry)


class _HeldReportRunner(_RecordingRunner):
    """A recording runner whose thread for late jobs stops right after it
    has reported a job ``queued``, until ``release`` is set: after the read
    that took the job and before the thread looks at its late jobs again."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.reported = threading.Event()
        self.release = threading.Event()

    def _report(self, job_id, status, done, total, error=None):
        super()._report(job_id, status, done, total, error)
        if (status == STATUS_QUEUED
                and threading.current_thread().name == LATE_JOB_THREAD):
            self.reported.set()
            self.release.wait(10.0)


def runner_of(cls, local, **kwargs):
    """A runner of ``cls`` against ``local``, as ``recording_runner``."""
    return cls(
        CONFIG, shadow_accessor=local, s3_factory=lambda: FakeS3(),
        thing_name=THING_NAME, session_factory=no_registrations, **kwargs)


def entry(job_id, cancel=False):
    """A job's ``desired`` entry, as the Portal writes it."""
    return {"manifestKey": manifest_key(PREFIX, job_id), "cancel": cancel}


def notification(*job_ids, **flags):
    """The ``update/delta`` message after a write to the cloud copy whose
    ``desired`` holds ``job_ids``. It names each of them: a job's
    ``desired`` entry (``manifestKey``, ``cancel``) shares no key with its
    ``reported`` one, so every job is part of the difference."""
    cancelled = flags.get("cancelled", ())
    return {
        "version": 7,
        "timestamp": 1798675200,
        "state": {"jobs": {
            job_id: entry(job_id, cancel=job_id in cancelled)
            for job_id in job_ids
        }},
    }


def late_reader():
    for thread in threading.enumerate():
        if thread.name == LATE_JOB_THREAD:
            return thread
    return None


def reader_gone(timeout=10.0):
    """Wait for the thread that reads for late jobs to end; ``True`` when
    there is none (any more)."""
    deadline = time.monotonic() + timeout
    while True:
        thread = late_reader()
        if thread is None:
            return True
        if time.monotonic() >= deadline:
            return False
        thread.join(0.05)


def runner_records(caplog, level):
    return [record for record in caplog.records
            if record.name == RUNNER_LOGGER and record.levelno == level]


@pytest.fixture(autouse=True)
def short_waits(monkeypatch):
    """Scale the waits down, and leave no reading thread behind."""
    monkeypatch.setattr(job_runner_module, "LATE_JOB_FIRST_READ_SECONDS",
                        FIRST_READ_SECONDS, raising=False)
    monkeypatch.setattr(job_runner_module, "LATE_JOB_WAIT_SECONDS",
                        WAIT_SECONDS, raising=False)
    yield
    assert reader_gone(), "a thread that reads for late jobs was left behind"


# ===========================================================================
# A job that is written into the local copy after the read at its
# notification is taken and run
# ===========================================================================

@pytest.mark.parametrize("at_the_read", [
    "the copy holds no job",
    "the copy does not exist",
    "the read fails",
    "the read raises",
])
def test_a_job_written_after_the_read_at_its_notification_is_run(at_the_read):
    """The miss, and its fix. ShadowManager writes the job right after the
    runner's read at the notification. The next read finds it, and the job
    is taken, replayed and completed, once. ``the copy does not exist`` is
    a device's first job."""
    _document, objects = manifest_document(sample_count=2)
    s3 = FakeS3(objects)
    local = LocalCopy(exists=at_the_read != "the copy does not exist")
    if at_the_read == "the read fails":
        local.fail_read(1)
    if at_the_read == "the read raises":
        local.fail_read(1, RuntimeError("IPC unavailable"))
    local.write_after_read(1, {JOB_ID: entry(JOB_ID)})
    invoker = RecordingInvoker([VERDICT_TRUE])
    runner = build_runner(s3, local, invoker)
    try:
        runner.on_delta(notification(JOB_ID))
        assert reader_gone()
        assert runner.wait_idle(30.0), "the job worker did not finish"
    finally:
        runner.stop(2.0)
    statuses = local.statuses()
    assert statuses[:1] == [STATUS_QUEUED], (
        "the job was not taken: " + repr(statuses))
    assert statuses.count(STATUS_QUEUED) == 1
    final = local.entries()[-1]
    assert (final["status"], final["done"], final["total"]) == (
        STATUS_COMPLETED, 2, 2)
    assert len(invoker.calls) == 2
    assert len(batches(s3)) == 1
    # The read at the notification and the one that found the job.
    assert local.reads == 2
    assert local.reads_of_no_copy == (
        1 if at_the_read == "the copy does not exist" else 0)


class _Event:
    def __init__(self, topic_name, payload):
        self.message = types.SimpleNamespace(
            topic_name=topic_name, payload=payload)


def test_a_late_job_is_taken_through_the_shadow_handler(stub_awsiot):
    """The same through the handler of the shadow subscription, with the
    message as AWS IoT Core sends it: the handler passes the decoded
    message on, and the runner reads the job's name from it."""
    local = LocalCopy(exists=False)
    local.write_after_read(1, {JOB_ID: entry(JOB_ID)})
    runner = recording_runner(local)
    handler = make_tuning_shadow_handler(runner)
    message = notification(JOB_ID)
    message["metadata"] = {"jobs": {JOB_ID: {
        "manifestKey": {"timestamp": 1798675200},
        "cancel": {"timestamp": 1798675200}}}}
    try:
        handler.on_stream_event(_Event(
            tuning_delta_topic_prefix(THING_NAME) + "delta",
            json.dumps(message).encode("utf-8")))
        assert reader_gone()
        assert runner.wait_idle(10.0)
    finally:
        runner.stop(2.0)
    assert runner.executed == [JOB_ID]
    assert local.statuses() == [STATUS_QUEUED]


def test_a_job_that_arrives_at_a_later_read_is_taken_then():
    """ShadowManager's write can take longer than the first wait: the job
    is taken at the read that finds it."""
    local = LocalCopy()
    local.write_after_read(3, {JOB_ID: entry(JOB_ID)})
    runner = recording_runner(local)
    try:
        runner.on_delta(notification(JOB_ID))
        assert reader_gone()
        assert runner.wait_idle(10.0)
    finally:
        runner.stop(2.0)
    assert runner.executed == [JOB_ID]
    assert local.reads == 4


# ===========================================================================
# Every job is run once
# ===========================================================================

def test_a_job_in_the_local_copy_at_its_notification_is_taken_as_before():
    """Unchanged: the job is taken at the one read of its notification.
    No thread is started for it and nothing reads again."""
    local = LocalCopy()
    local.write({JOB_ID: entry(JOB_ID)})
    runner = recording_runner(local)
    try:
        runner.on_delta(notification(JOB_ID))
        assert late_reader() is None
        assert runner.wait_idle(10.0)
        time.sleep(2 * WAIT_SECONDS)
    finally:
        runner.stop(2.0)
    assert runner.executed == [JOB_ID]
    assert local.statuses() == [STATUS_QUEUED]
    assert local.reads == 1


def test_a_late_job_is_run_once_whatever_follows():
    """The notifications that follow name the job again, as each of the
    device's own reports makes AWS IoT Core send one. The job is taken
    once, by whichever read finds it first."""
    local = LocalCopy()
    local.write_after_read(1, {JOB_ID: entry(JOB_ID)})
    runner = recording_runner(local)
    try:
        runner.on_delta(notification(JOB_ID))
        # This notification's own read finds the job.
        runner.on_delta(notification(JOB_ID))
        runner.on_delta(notification(JOB_ID))
        assert reader_gone()
        runner.sync()
        runner.on_delta(notification(JOB_ID))
        assert late_reader() is None
        assert runner.wait_idle(10.0)
    finally:
        runner.stop(2.0)
    assert runner.executed == [JOB_ID]
    assert local.statuses() == [STATUS_QUEUED]


def test_two_late_jobs_are_each_run_once():
    """Two jobs at a time: the second notification names both, and each is
    taken at the read that finds it."""
    local = LocalCopy()
    local.write_after_read(2, {JOB_ID: entry(JOB_ID)})
    local.write_after_read(3, {OTHER_JOB_ID: entry(OTHER_JOB_ID)})
    runner = recording_runner(local)
    try:
        runner.on_delta(notification(JOB_ID))
        runner.on_delta(notification(JOB_ID, OTHER_JOB_ID))
        assert reader_gone()
        assert runner.wait_idle(10.0)
    finally:
        runner.stop(2.0)
    assert runner.executed == [JOB_ID, OTHER_JOB_ID]
    assert local.statuses(JOB_ID) == [STATUS_QUEUED]
    assert local.statuses(OTHER_JOB_ID) == [STATUS_QUEUED]


def test_one_job_at_its_notification_and_one_late():
    """Two jobs at a time, one of them in the local copy at the read: that
    one is taken there, as before, and the other when it arrives."""
    local = LocalCopy()
    local.write({JOB_ID: entry(JOB_ID)})
    local.write_after_read(1, {OTHER_JOB_ID: entry(OTHER_JOB_ID)})
    runner = recording_runner(local)
    try:
        runner.on_delta(notification(JOB_ID, OTHER_JOB_ID))
        assert reader_gone()
        assert runner.wait_idle(10.0)
    finally:
        runner.stop(2.0)
    assert runner.executed == [JOB_ID, OTHER_JOB_ID]
    assert local.reads == 2


def test_a_notification_for_a_job_taken_or_finished_is_one_read():
    """A job this runner has taken is never waited for: not while it is in
    ``desired``, and not at the read that finds it removed."""
    local = LocalCopy()
    local.write({JOB_ID: entry(JOB_ID)})
    runner = recording_runner(local)
    try:
        runner.on_delta(notification(JOB_ID))
        assert runner.wait_idle(10.0)
        runner.on_delta(notification(JOB_ID))
        assert late_reader() is None
        # The Portal ends the run and removes the job. A notification that
        # was sent before that is handled after it.
        local.write({JOB_ID: None})
        runner.on_delta(notification(JOB_ID))
        assert late_reader() is None
        time.sleep(2 * WAIT_SECONDS)
    finally:
        runner.stop(2.0)
    assert runner.executed == [JOB_ID]
    assert local.reads == 3
    # The read that found the job removed deleted its report.
    assert local.reports[-1] == (JOB_ID, None)


def test_an_older_read_applied_after_a_newer_one_starts_no_finished_job():
    """Two reads that cross. Job A (``JOB_ID``) has been taken and has run,
    and job B (``OTHER_JOB_ID``) is late, so the thread reads for it. The
    thread's read is answered while A is still in ``desired``, and it is
    applied only after the Portal has removed A and a notification's newer
    read has found A removed and forgotten it. A is handed to the worker
    once and reported ``queued`` once."""
    local = HeldLocalCopy()
    local.write({JOB_ID: entry(JOB_ID)})
    runner = recording_runner(local)
    try:
        runner.on_delta(notification(JOB_ID))
        assert runner.wait_idle(10.0)
        runner.on_delta(notification(JOB_ID, OTHER_JOB_ID))
        assert local.held.wait(5.0), "the thread for late jobs did not read"
        # The Portal ends A's run and removes it, and the notification of
        # that write is handled while the thread's read is held.
        local.write({JOB_ID: None})
        runner.on_delta(notification(OTHER_JOB_ID))
        assert runner.handled_jobs() == {}
        local.release.set()
        assert reader_gone()
        assert runner.wait_idle(10.0)
    finally:
        local.release.set()
        runner.stop(2.0)
    assert runner.executed == [JOB_ID]
    assert local.statuses(JOB_ID) == [STATUS_QUEUED]


def test_a_notification_for_a_job_finished_and_forgotten_is_one_read(caplog):
    """The job has been taken and has run, the Portal has removed it, and a
    notification sent before that has found it removed: the runner has
    forgotten it. A further notification that still names it costs what one
    for a job the runner has taken costs: one read, no thread and no line in
    the log."""
    caplog.set_level(logging.DEBUG, logger=RUNNER_LOGGER)
    local = LocalCopy()
    local.write({JOB_ID: entry(JOB_ID)})
    runner = recording_runner(local)
    try:
        runner.on_delta(notification(JOB_ID))
        assert runner.wait_idle(10.0)
        local.write({JOB_ID: None})
        runner.on_delta(notification(JOB_ID))
        assert runner.handled_jobs() == {}
        runner.on_delta(notification(JOB_ID))
        assert late_reader() is None
        time.sleep(2 * WAIT_SECONDS)
    finally:
        runner.stop(2.0)
    assert runner.executed == [JOB_ID]
    assert local.statuses() == [STATUS_QUEUED]
    assert local.reads == 3
    assert runner_records(caplog, logging.WARNING) == []
    assert [record.getMessage()
            for record in runner_records(caplog, logging.INFO)
            if "local copy" in record.getMessage()] == []


def test_a_late_job_taken_and_forgotten_is_not_read_for_any_more(caplog):
    """The thread's read takes the late job B (``OTHER_JOB_ID``). Before the
    thread looks at its late jobs again, the worker runs B, the Portal
    removes it, and a notification's read forgets it. The thread counts B
    as arrived and ends: it reads no more for a job that has finished, and
    writes no WARNING."""
    caplog.set_level(logging.DEBUG, logger=RUNNER_LOGGER)
    local = LocalCopy()
    local.write({JOB_ID: entry(JOB_ID)})
    runner = runner_of(_HeldReportRunner, local)
    try:
        # Job A runs first, so that the worker is alive when B is taken.
        runner.on_delta(notification(JOB_ID))
        assert runner.wait_idle(10.0)
        local.write_after_read(2, {OTHER_JOB_ID: entry(OTHER_JOB_ID)})
        runner.on_delta(notification(JOB_ID, OTHER_JOB_ID))
        assert runner.reported.wait(5.0), "the thread took no job"
        assert runner.wait_idle(10.0)
        local.write({OTHER_JOB_ID: None})
        runner.on_delta(notification(JOB_ID))
        assert OTHER_JOB_ID not in runner.handled_jobs()
        runner.release.set()
        assert reader_gone()
    finally:
        runner.release.set()
        runner.stop(2.0)
    assert runner.executed == [JOB_ID, OTHER_JOB_ID]
    assert local.statuses(OTHER_JOB_ID) == [STATUS_QUEUED]
    assert runner_records(caplog, logging.WARNING) == []


def test_the_newest_forgotten_jobs_are_kept(monkeypatch):
    """A runner keeps the ids of the jobs it has forgotten, the newest
    FORGOTTEN_JOBS_KEPT of them, scaled down to one here. A notification for
    the job whose id is kept is one read. One for the job whose id has been
    dropped is read for like a late job, and runs nothing either: the local
    copy does not hold it."""
    monkeypatch.setattr(job_runner_module, "FORGOTTEN_JOBS_KEPT", 1,
                        raising=False)
    local = LocalCopy()
    local.write({JOB_ID: entry(JOB_ID)})
    runner = recording_runner(local)
    try:
        runner.on_delta(notification(JOB_ID))
        assert runner.wait_idle(10.0)
        local.write({JOB_ID: None, OTHER_JOB_ID: entry(OTHER_JOB_ID)})
        runner.on_delta(notification(OTHER_JOB_ID))
        assert runner.wait_idle(10.0)
        local.write({OTHER_JOB_ID: None})
        runner.on_delta(notification())
        reads = local.reads
        # OTHER_JOB_ID is the newest forgotten job: its id is kept.
        runner.on_delta(notification(OTHER_JOB_ID))
        assert late_reader() is None
        assert local.reads == reads + 1
        # JOB_ID's id has been dropped: its notification is followed by the
        # reads for a late job, counted below.
        runner.on_delta(notification(JOB_ID))
        assert reader_gone()
    finally:
        runner.stop(2.0)
    assert runner.executed == [JOB_ID, OTHER_JOB_ID]
    assert local.reads == reads + 2 + LATE_READS


# ===========================================================================
# A job that a read takes while the thread waits
# ===========================================================================

@pytest.mark.parametrize("a_thread_waits", [False, True],
                         ids=["no thread waits", "the thread waits"])
def test_a_job_taken_while_the_thread_waits_starts_at_once(
        a_thread_waits, long_waits):
    """The idle worker waits on the runner's condition one second at a
    time, and the thread that reads for late jobs waits on it as well. Job A
    (``JOB_ID``) has run, so the worker is idle; with a thread, job B
    (``OTHER_JOB_ID``) is late and the thread waits for it. 1.3 s after A
    the worker's wait has timed out once and begun again, after the
    thread's. A notification's read then takes job C (``THIRD_JOB_ID``),
    and C starts at once, as it does when no thread waits."""
    local = LocalCopy()
    local.write({JOB_ID: entry(JOB_ID)})
    runner = runner_of(_TimedRunner, local)
    try:
        runner.on_delta(notification(JOB_ID))
        assert runner.wait_idle(10.0)
        idle_since = time.monotonic()
        if a_thread_waits:
            runner.on_delta(notification(JOB_ID, OTHER_JOB_ID))
            assert late_reader() is not None
        time.sleep(max(0.0, idle_since + 1.3 - time.monotonic()))
        local.write({THIRD_JOB_ID: entry(THIRD_JOB_ID)})
        taken = time.monotonic()
        runner.on_delta(notification(JOB_ID, THIRD_JOB_ID))
        deadline = taken + 5.0
        while (THIRD_JOB_ID not in runner.started
               and time.monotonic() < deadline):
            time.sleep(0.005)
    finally:
        runner.stop(2.0)
    assert THIRD_JOB_ID in runner.started, "job C did not start"
    delay = runner.started[THIRD_JOB_ID] - taken
    assert delay < 0.3, "job C started %.3f s after it was taken" % delay


# ===========================================================================
# A job that is cancelled or removed before the device takes it
# ===========================================================================

@pytest.mark.parametrize("exists", [True, False])
def test_a_job_that_never_reaches_the_local_copy_is_not_run(exists, caplog):
    """The Portal removed the job before ShadowManager wrote it: a cancel,
    or the end of its run after 15 minutes. The reads end after the last
    wait, with one WARNING, and nothing is taken, reported or replayed."""
    caplog.set_level(logging.DEBUG, logger=RUNNER_LOGGER)
    local = LocalCopy(exists=exists)
    runner = recording_runner(local)
    try:
        runner.on_delta(notification(JOB_ID))
        assert reader_gone()
        time.sleep(2 * FIRST_READ_SECONDS)
    finally:
        runner.stop(2.0)
    assert runner.executed == []
    assert local.reports == []
    assert runner.handled_jobs() == {}
    # The read at the notification, then the reads of the waits.
    assert local.reads == 1 + LATE_READS
    assert local.reads_of_no_copy == (0 if exists else 1 + LATE_READS)
    warnings = runner_records(caplog, logging.WARNING)
    assert len(warnings) == 1
    assert JOB_ID in warnings[0].getMessage()
    assert "no longer reading" in warnings[0].getMessage()
    assert runner_records(caplog, logging.ERROR) == []


def test_a_job_cancelled_and_removed_before_it_arrives_is_not_run():
    """The user cancels before the device has the job: the Portal sets the
    cancel flag, which is a second notification, and removes the job. The
    local copy never holds it."""
    local = LocalCopy()
    runner = recording_runner(local)
    try:
        runner.on_delta(notification(JOB_ID))
        runner.on_delta(notification(JOB_ID, cancelled=(JOB_ID,)))
        assert reader_gone()
    finally:
        runner.stop(2.0)
    assert runner.executed == []
    assert local.reports == []
    assert runner.handled_jobs() == {}
    assert runner.is_cancelled(JOB_ID) is False


def test_a_job_that_arrives_with_its_cancel_flag_set_replays_nothing():
    """The cancel flag reaches the local copy with the job. The job is
    taken as one that is cancelled at its notification always was: it is
    reported cancelled at 0, and no sample is replayed."""
    _document, objects = manifest_document(sample_count=3)
    s3 = FakeS3(objects)
    local = LocalCopy()
    local.write_after_read(2, {JOB_ID: entry(JOB_ID, cancel=True)})
    invoker = RecordingInvoker([VERDICT_TRUE])
    runner = build_runner(s3, local, invoker)
    try:
        runner.on_delta(notification(JOB_ID))
        runner.on_delta(notification(JOB_ID, cancelled=(JOB_ID,)))
        assert reader_gone()
        assert runner.wait_idle(30.0)
    finally:
        runner.stop(2.0)
    statuses = local.statuses()
    assert statuses[:1] == [STATUS_QUEUED], (
        "the job was not taken: " + repr(statuses))
    final = local.entries()[-1]
    assert (final["status"], final["done"], final["total"]) == (
        STATUS_CANCELLED, 0, 3)
    assert invoker.calls == []
    assert batches(s3) == []


def test_a_job_that_arrives_after_the_last_read_waits_for_a_notification():
    """Past the two minutes nothing reads by itself, as before: the job is
    taken at the next notification for the shadow."""
    local = LocalCopy()
    runner = recording_runner(local)
    try:
        runner.on_delta(notification(JOB_ID))
        assert reader_gone()
        local.write({JOB_ID: entry(JOB_ID)})
        time.sleep(2 * WAIT_SECONDS)
        assert local.reads == 1 + LATE_READS
        assert runner.executed == []
        runner.on_delta(notification(JOB_ID))
        assert late_reader() is None
        assert runner.wait_idle(10.0)
    finally:
        runner.stop(2.0)
    assert runner.executed == [JOB_ID]
    assert local.reads == 2 + LATE_READS


# ===========================================================================
# A shutdown, a LocalServer restart, sample export switched off or moved
# ===========================================================================

@pytest.fixture
def long_waits(monkeypatch):
    """Waits that do not end within a test: what ends the reads here is
    the runner's stop or close."""
    monkeypatch.setattr(job_runner_module, "LATE_JOB_FIRST_READ_SECONDS",
                        60.0, raising=False)
    monkeypatch.setattr(job_runner_module, "LATE_JOB_WAIT_SECONDS",
                        120.0, raising=False)


def test_a_stop_ends_the_reads_and_a_restart_takes_the_job(long_waits):
    """A shutdown ends the reads at once. The LocalServer that starts
    afterwards takes the job at its first read, as before."""
    local = LocalCopy(exists=False)
    first = recording_runner(local)
    second = recording_runner(local)
    try:
        first.on_delta(notification(JOB_ID))
        assert late_reader() is not None
        first.stop(2.0)
        assert reader_gone(5.0)
        assert local.reads == 1
        local.write({JOB_ID: entry(JOB_ID)})
        second.on_delta(None)
        assert late_reader() is None
        assert second.wait_idle(10.0)
    finally:
        first.stop(2.0)
        second.stop(2.0)
    assert first.executed == []
    assert second.executed == [JOB_ID]
    assert local.statuses() == [STATUS_QUEUED]
    assert local.reads == 2


def test_a_closed_runner_reads_no_more_and_the_next_one_takes_the_job(
        long_waits):
    """Sample export is switched off or moved: the closed runner ends its
    reads and takes nothing. When export was moved, the runner that
    follows takes the job at its first read."""
    local = LocalCopy()
    first = recording_runner(local)
    second = None
    try:
        first.on_delta(notification(JOB_ID))
        assert late_reader() is not None
        handled = first.close("tuning export was reconfigured on the device")
        assert handled == {}
        assert reader_gone(5.0)
        local.write({JOB_ID: entry(JOB_ID)})
        # A notification for the closed runner changes nothing.
        first.on_delta(notification(JOB_ID))
        assert late_reader() is None
        assert local.reads == 1
        assert first.executed == []
        second = recording_runner(local, handled_jobs=handled)
        second.on_delta(None)
        assert second.wait_idle(10.0)
    finally:
        first.stop(2.0)
        if second is not None:
            second.stop(2.0)
    assert second.executed == [JOB_ID]
    assert local.statuses() == [STATUS_QUEUED]
    assert local.reads == 2


def test_a_runner_without_tuning_configuration_waits_for_nothing():
    """A device without tuning sample export reads no shadow and starts no
    thread, whatever a notification names."""
    class _Shadow:
        def get_thing_shadow_state_request(self, *args):
            raise AssertionError("an unconfigured device reads no shadow")

        def update_thing_shadow_state_request(self, *args):
            raise AssertionError("an unconfigured device reports nothing")

    runner = JobRunner(None, shadow_accessor=_Shadow(),
                       thing_name=THING_NAME)
    runner.on_delta(notification(JOB_ID))
    assert late_reader() is None
    assert runner.pending_jobs == 0


# ===========================================================================
# The log, and the waits as they ship
# ===========================================================================

def test_the_log_of_a_late_job_that_arrives(caplog):
    """While the runner waits, its log has one INFO line for the job that
    is late and one when a read has found it, and nothing at WARNING or
    above."""
    caplog.set_level(logging.DEBUG, logger=RUNNER_LOGGER)
    local = LocalCopy()
    local.write_after_read(1, {JOB_ID: entry(JOB_ID)})
    runner = recording_runner(local)
    try:
        runner.on_delta(notification(JOB_ID))
        assert reader_gone()
        assert runner.wait_idle(10.0)
    finally:
        runner.stop(2.0)
    messages = [record.getMessage()
                for record in runner_records(caplog, logging.INFO)]
    late = [message for message in messages
            if "not in the local copy" in message]
    found = [message for message in messages
             if "found in the local copy" in message]
    assert len(late) == 1 and JOB_ID in late[0]
    assert len(found) == 1 and JOB_ID in found[0]
    assert messages.index(late[0]) < messages.index(found[0])
    assert runner_records(caplog, logging.WARNING) == []
    assert runner_records(caplog, logging.ERROR) == []


def test_the_waits_as_they_ship_are_eight_reads_in_two_minutes(
        monkeypatch, caplog):
    """The module's own values: 0.5 s before the first read and 120 s in
    all, which is eight reads. The clock of this runner is far ahead at
    every look, so that no wait takes time."""
    assert SHIPPED_FIRST_READ_SECONDS == 0.5
    assert SHIPPED_WAIT_SECONDS == 120.0
    assert job_runner_module.LATE_JOB_THREAD_NAME == LATE_JOB_THREAD
    monkeypatch.setattr(job_runner_module, "LATE_JOB_FIRST_READ_SECONDS",
                        SHIPPED_FIRST_READ_SECONDS)
    monkeypatch.setattr(job_runner_module, "LATE_JOB_WAIT_SECONDS",
                        SHIPPED_WAIT_SECONDS)
    caplog.set_level(logging.INFO, logger=RUNNER_LOGGER)
    ticks = iter(range(0, 10 ** 9, 1000))
    lock = threading.Lock()

    def clock():
        with lock:
            return float(next(ticks))

    local = LocalCopy(exists=False)
    runner = recording_runner(local, monotonic=clock)
    try:
        runner.on_delta(notification(JOB_ID))
        assert reader_gone()
    finally:
        runner.stop(2.0)
    assert local.reads == 1 + 8
    assert local.reads_of_no_copy == 1 + 8
    assert runner.executed == []
    late = [record.getMessage()
            for record in runner_records(caplog, logging.INFO)
            if "not in the local copy" in record.getMessage()]
    assert len(late) == 1
    assert "for up to 120 s" in late[0]


def test_a_further_notification_starts_the_reads_over():
    """A notification that names the late job again, while the thread reads
    for it, starts the waits over: after it come as many reads as after the
    first notification, and the last of them comes no sooner than the whole
    wait after it. So the two minutes count from the last notification that
    names the job."""
    local = HeldLocalCopy()
    runner = recording_runner(local)
    try:
        runner.on_delta(notification(JOB_ID))
        assert local.held.wait(5.0), "the thread for late jobs did not read"
        again = time.monotonic()
        runner.on_delta(notification(JOB_ID))
        local.release.set()
        assert reader_gone()
    finally:
        local.release.set()
        runner.stop(2.0)
    assert runner.executed == []
    # The first notification's read, the thread's held read, the second
    # notification's read, then the reads of the waits begun again.
    assert local.reads == 1 + 1 + 1 + LATE_READS
    assert local.read_times[-1] - again >= WAIT_SECONDS
