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
"""Stops that fail in the llama.cpp runtime manager
(llamacpp-engine-support).

An engine process can still be running after ``SIGKILL`` and the wait
that follows it. The real manager and its load worker run here on
``llamacpp_fakes.RuntimeHarness`` with fake children that no signal ends
(``ChildScript(ignore_sigterm=True, survive_sigkill=True)``), and that
exit when the test lets them.

* The unload: it removes the model, records itself and raises
  ``EngineStopFailed`` with the process; the name reports ``UNLOADED``
  with the process in its reason, staged or not; every later unload
  raises again while the process runs, and answers as for an untracked
  name once it has exited.
* A load of the name is accepted meanwhile. An unload of that new load
  removes it and stops its engine first, and only then raises with the
  old process.
* Several old processes are sent ``SIGKILL`` again first and then waited
  for once, against one deadline.
* The other ways the manager lets go of an engine: a start that timed
  out, a thread of the engine process that cannot be started, a load
  that was cancelled, an engine that became healthy for an unloaded
  model, and the shutdown.

No test waits the five seconds that a device waits after ``SIGKILL``:
each sets ``llamacpp_runtime.engine_process.KILL_WAIT_S`` to a short
value. A short wait is for a child that never exits. Where a child does
exit at a signal, the wait is long, because a thread of the engine
process reports the exit a moment after it. The load worker logs a
failure after it has set the model's state, so a test that reads the log
of a load waits for the lines. No engine runs and no GPU is touched.

Runs under ``--noconftest`` and needs pytest, Requests and httpx.

**Validates: Requirements 3.4, 3.6, 3.10, 3.11**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_manager_stop_failed.py \
        -q -p no:cacheprovider --noconftest
"""
import logging
import os
import shutil
import signal
import threading
import time

import pytest

from llamacpp_fakes import (
    ChildScript,
    FakePopen,
    RuntimeHarness,
    wait_until,
)
from llamacpp_runtime import engine_process
from llamacpp_runtime.engine_process import describe_still_running
from llamacpp_runtime.manager import (
    PROGRESS_ENGINE,
    UNKNOWN_STATUS,
    EngineStopFailed,
)
from vllm_runtime.manager import ModelState, ModelStatus

LOGGER = "llamacpp_runtime.manager"
MODEL = "model-a"
OTHER = "model-b"
MARKER = ".dda_explicit_unload"

#: The wait after ``SIGKILL`` in these tests. A device waits 5 s.
KILL_WAIT = 0.1
#: The stop grace period after ``SIGTERM`` in these tests, of an engine
#: and of the shutdown. A device waits 20 s.
GRACE = 0.05
#: A child that no signal ends.
STUCK = dict(ignore_sigterm=True, survive_sigkill=True)

READY = ModelStatus(ModelState.READY)
UNLOADED = ModelStatus(ModelState.UNLOADED)


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    """The manager on the fakes. Its one ``FakePopen`` gives every child
    a process id of its own. Its children are ended by no signal, until a
    test changes ``runtime.popen.default``."""
    monkeypatch.setattr(engine_process, "KILL_WAIT_S", KILL_WAIT)
    runtime = RuntimeHarness(
        tmp_path, stop_grace_s=GRACE,
        popen=FakePopen(default=ChildScript(**STUCK)))
    runtime.engine_options["stop_grace_s"] = GRACE
    yield runtime
    # Every child exits now, so that the shutdown waits for none.
    runtime.popen.close()
    runtime.close()


def sentence(*children):
    """What is said of engine processes that ``SIGKILL`` did not end."""
    return (
        "the engine was still running after SIGKILL (process id{0} {1}), "
        "and the memory of its GPU may still be in use".format(
            "" if len(children) == 1 else "s",
            ", ".join(str(child.pid) for child in children)))


def left_running(*children):
    """The status of a name without an entry while these run."""
    return ModelStatus(ModelState.UNLOADED, sentence(*children))


def kept(child, model_name=MODEL):
    """The ERROR line of a process that goes into the manager's table."""
    return ("llama.cpp model {0}: {1}; the manager keeps the process as "
            "one that it could not stop".format(model_name, sentence(child)))


def refused(*children):
    """The ERROR line of an unload that raises."""
    return ("llama.cpp model model-a: the unload is answered with an "
            "error: " + sentence(*children))


def errors(caplog):
    return [record.getMessage() for record in caplog.records
            if record.name == LOGGER and record.levelno == logging.ERROR]


def signals_of(child):
    return [number for number, _ in child.signals]


def marker_of(runtime, model_name=MODEL):
    return os.path.join(runtime.model_dir, model_name, MARKER)


def process_of(runtime, child):
    """The engine process of the manager that started this child."""
    return next(process for process in runtime.processes
                if process.pid == child.pid)


def let_exit(runtime, child):
    """The child exits at last. Returns once its engine process has seen
    the exit, which a thread of that process reports."""
    child.exit(-signal.SIGKILL)
    process = process_of(runtime, child)
    assert wait_until(lambda: not process.is_running)


def obedient(runtime, **script):
    """Let the children of the loads that follow exit at ``SIGTERM``.
    Their engines get a long grace period: the wait ends when the exit
    is seen, however late a thread reports it."""
    runtime.popen.default = ChildScript(**script)
    runtime.engine_options["stop_grace_s"] = 30.0


def logged(caplog, lines):
    """Wait until the manager's ERROR lines are these. The load worker
    writes its lines after it has set the state that a test waits for."""
    wait_until(lambda: errors(caplog) == lines)
    return errors(caplog) == lines


def unload_fails(runtime, model_name=MODEL):
    """Unload the model, which must raise. Returns the exception."""
    with pytest.raises(EngineStopFailed) as raised:
        runtime.manager.unload(model_name)
    return raised.value


def left_behind(runtime):
    """Load the model and unload it. Its child, which is returned, is
    still running then, and the manager keeps its process."""
    runtime.stage(MODEL)
    assert runtime.load(MODEL) == READY
    child = runtime.child(MODEL)
    unload_fails(runtime)
    return child


# ---------------------------------------------------------------------------
# The unload of an engine that does not exit
# ---------------------------------------------------------------------------


def test_the_sentence_names_each_process():
    assert describe_still_running([4711]) == (
        "the engine was still running after SIGKILL (process id 4711), and "
        "the memory of its GPU may still be in use")
    assert describe_still_running((4711, 4712, 9)) == (
        "the engine was still running after SIGKILL (process ids 4711, "
        "4712, 9), and the memory of its GPU may still be in use")


def test_the_unload_raises_after_it_has_removed_and_recorded_the_model(
        runtime, caplog):
    runtime.popen.by_model[OTHER] = ChildScript()
    runtime.stage(MODEL)
    runtime.stage(OTHER)
    assert runtime.load(MODEL) == READY
    assert runtime.load(OTHER) == READY
    child = runtime.child(MODEL)

    started = time.monotonic()
    failure = unload_fails(runtime)
    elapsed = time.monotonic() - started

    assert isinstance(failure, Exception)
    assert failure.model_name == MODEL
    assert failure.pids == (child.pid,)
    assert failure.reason == sentence(child)
    assert str(failure) == "llama.cpp model model-a: " + sentence(child)
    # The engine had its grace period, the kill and the wait after it.
    assert signals_of(child) == [signal.SIGTERM, signal.SIGKILL]
    assert child.returncode is None
    assert GRACE + KILL_WAIT <= elapsed < 5.0
    # Everything else the unload does stands.
    assert os.path.exists(marker_of(runtime))
    assert runtime.manager.state(MODEL) == left_running(child)
    assert runtime.manager.list_models() == {
        MODEL: left_running(child), OTHER: READY}
    assert runtime.manager.engine_args(MODEL) == {}
    assert errors(caplog) == [refused(child)]
    # No other model is touched.
    assert runtime.child(OTHER).signals == []


def test_the_name_reports_the_process_after_its_directory_is_removed(
        runtime):
    """A model component's cleanup removes the staged directory right
    after the unload. The process is reported all the same."""
    child = left_behind(runtime)

    shutil.rmtree(os.path.join(runtime.model_dir, MODEL))

    assert os.listdir(runtime.model_dir) == []
    assert runtime.manager.state(MODEL) == left_running(child)
    assert runtime.manager.list_models() == {MODEL: left_running(child)}


def test_a_second_unload_kills_again_and_raises_again(runtime, caplog):
    child = left_behind(runtime)

    started = time.monotonic()
    failure = unload_fails(runtime)
    elapsed = time.monotonic() - started

    assert failure.pids == (child.pid,)
    assert failure.reason == sentence(child)
    # SIGKILL again, and no second SIGTERM.
    assert signals_of(child) == [
        signal.SIGTERM, signal.SIGKILL, signal.SIGKILL]
    assert KILL_WAIT <= elapsed < 5.0
    assert runtime.manager.state(MODEL) == left_running(child)
    assert errors(caplog) == [refused(child), refused(child)]


def test_after_the_child_has_exited_an_unload_answers_as_for_any_name(
        runtime, caplog):
    child = left_behind(runtime)

    let_exit(runtime, child)

    # The name reports what the disk gives it: the unload was recorded.
    assert runtime.manager.state(MODEL) == UNLOADED
    assert runtime.manager.list_models() == {MODEL: UNLOADED}
    assert runtime.manager.unload(MODEL) is False
    assert signals_of(child) == [signal.SIGTERM, signal.SIGKILL]
    assert runtime.manager.state(MODEL) == UNLOADED
    shutil.rmtree(os.path.join(runtime.model_dir, MODEL))
    assert runtime.manager.state(MODEL) == UNKNOWN_STATUS
    assert runtime.manager.list_models() == {}
    assert runtime.manager.unload(MODEL) is False
    assert errors(caplog) == [refused(child)]


def test_a_child_that_exits_at_the_second_kill_ends_the_errors(
        runtime, monkeypatch):
    """The unload that sends ``SIGKILL`` again waits for the exit, and
    answers as for any name when the process has exited by then."""
    child = left_behind(runtime)
    child.script.survive_sigkill = False
    # The wait ends at the exit, long before this limit.
    monkeypatch.setattr(engine_process, "KILL_WAIT_S", 30.0)

    started = time.monotonic()
    assert runtime.manager.unload(MODEL) is False
    assert time.monotonic() - started < 20.0

    assert signals_of(child) == [
        signal.SIGTERM, signal.SIGKILL, signal.SIGKILL]
    assert child.returncode == -signal.SIGKILL
    assert runtime.manager.state(MODEL) == UNLOADED


# ---------------------------------------------------------------------------
# A load while an old process is still running
# ---------------------------------------------------------------------------


def test_a_load_is_accepted_and_the_name_reports_the_loads_state(runtime):
    old = left_behind(runtime)
    obedient(runtime, health=503)

    answer = runtime.manager.request_load(MODEL)

    assert answer.state is ModelState.LOADING
    assert not os.path.exists(marker_of(runtime))
    assert wait_until(lambda: runtime.manager.state(MODEL) == ModelStatus(
        ModelState.LOADING, PROGRESS_ENGINE))
    assert wait_until(lambda: len(runtime.popen.children) == 2)
    runtime.engine(MODEL).health = 200
    assert runtime.wait_for_state(MODEL, "READY")
    assert runtime.manager.state(MODEL) == READY
    assert runtime.manager.list_models() == {MODEL: READY}
    # The old process is still there, and was not signalled again.
    assert old.returncode is None
    assert signals_of(old) == [signal.SIGTERM, signal.SIGKILL]


def test_the_unload_of_the_new_load_stops_its_engine_before_it_raises(
        runtime, caplog):
    """The name has an entry and an old process at once. An unload that
    raised first would leave the new model serving."""
    old = left_behind(runtime)
    obedient(runtime)
    assert runtime.load(MODEL) == READY
    new = runtime.child(MODEL)
    assert new is not old and new.pid != old.pid

    failure = unload_fails(runtime)

    # The entry is gone and its engine has exited.
    assert signals_of(new) == [signal.SIGTERM]
    assert new.returncode == -signal.SIGTERM
    assert not process_of(runtime, new).is_running
    assert runtime.manager.engine_args(MODEL) == {}
    assert os.path.exists(marker_of(runtime))
    # Only then came the old process's turn, and the error names it alone.
    assert signals_of(old) == [
        signal.SIGTERM, signal.SIGKILL, signal.SIGKILL]
    assert new.signals[0][1] <= old.signals[2][1]
    assert failure.pids == (old.pid,)
    assert failure.reason == sentence(old)
    assert runtime.manager.state(MODEL) == left_running(old)
    assert runtime.manager.list_models() == {MODEL: left_running(old)}
    assert errors(caplog) == [refused(old), refused(old)]


def test_an_engine_and_an_old_process_that_both_stay_are_both_named(
        runtime):
    old = left_behind(runtime)
    assert runtime.load(MODEL) == READY
    new = runtime.child(MODEL)

    failure = unload_fails(runtime)

    assert failure.pids == (old.pid, new.pid)
    assert failure.reason == sentence(old, new)
    assert signals_of(new) == [signal.SIGTERM, signal.SIGKILL]
    assert signals_of(old) == [
        signal.SIGTERM, signal.SIGKILL, signal.SIGKILL]
    assert runtime.manager.state(MODEL) == left_running(old, new)
    # One of the two exits: the other is still reported.
    let_exit(runtime, old)
    assert runtime.manager.state(MODEL) == left_running(new)
    assert unload_fails(runtime).pids == (new.pid,)


def test_two_old_processes_are_killed_first_and_waited_for_once(
        runtime, monkeypatch):
    """Both get ``SIGKILL`` again before the wait, and the wait of
    ``KILL_WAIT_S`` is one for both, against one deadline."""
    first = left_behind(runtime)
    assert runtime.load(MODEL) == READY
    second = runtime.child(MODEL)
    unload_fails(runtime)
    kill_wait = 0.4
    monkeypatch.setattr(engine_process, "KILL_WAIT_S", kill_wait)
    calls, waited = [], []

    def recording(process, name):
        method = getattr(process, name)

        def call(*arguments):
            calls.append((name, process.pid) + arguments)
            started = time.monotonic()
            try:
                return method(*arguments)
            finally:
                if name == "wait_exited":
                    waited.append(time.monotonic() - started)

        monkeypatch.setattr(process, name, call)

    for process in runtime.processes:
        recording(process, "kill_again")
        recording(process, "wait_exited")

    before = time.monotonic()
    failure = unload_fails(runtime)
    after = time.monotonic()

    assert failure.pids == (first.pid, second.pid)
    assert failure.reason == sentence(first, second)
    assert [call[:2] for call in calls] == [
        ("kill_again", first.pid), ("kill_again", second.pid),
        ("wait_exited", first.pid), ("wait_exited", second.pid)]
    # One deadline for both, KILL_WAIT_S after the signals.
    deadlines = [call[2] for call in calls[2:]]
    assert deadlines[0] == deadlines[1]
    assert before + kill_wait <= deadlines[0] <= after
    # The first wait took all of it, and the second none.
    assert waited[0] >= kill_wait - 0.05
    assert waited[1] < kill_wait / 2
    assert signals_of(first)[-1] == signals_of(second)[-1] == signal.SIGKILL
    assert len(first.signals) == 4 and len(second.signals) == 3


def test_the_transitions_in_the_log_are_those_of_what_the_name_reports(
        runtime, caplog):
    """A name with a process that could not be stopped reports
    ``UNLOADED``, staged or not and with or without the marker. The
    transitions that are logged begin and end there as well."""
    caplog.set_level(logging.INFO, logger=LOGGER)
    staged = os.path.join(runtime.model_dir, MODEL)

    def transitions():
        return [record.getMessage().split(": ", 2)[1]
                for record in caplog.records
                if record.name == LOGGER and " -> " in record.getMessage()]

    old = left_behind(runtime)
    obedient(runtime)
    assert runtime.load(MODEL) == READY
    # The repository is removed while the model serves: nothing is staged
    # after the unload, and the name reports the old process.
    shutil.rmtree(staged)
    unload_fails(runtime)
    assert runtime.manager.state(MODEL) == left_running(old)
    # Staged again, with no marker: the load begins where the name was.
    runtime.stage(MODEL)
    assert runtime.manager.state(MODEL) == left_running(old)
    assert runtime.load(MODEL) == READY
    unload_fails(runtime)
    expected = [
        "STAGED -> LOADING", "LOADING -> READY", "READY -> UNLOADED",
        "UNLOADED -> LOADING", "LOADING -> READY", "READY -> UNLOADED",
        "UNLOADED -> LOADING", "LOADING -> READY", "READY -> UNLOADED"]
    assert wait_until(lambda: transitions() == expected)
    # Staged once more, with no marker, and unloaded with no entry: the
    # name reported UNLOADED before, so there is no transition.
    shutil.rmtree(staged)
    runtime.stage(MODEL)
    unload_fails(runtime)

    assert os.path.exists(marker_of(runtime))
    assert transitions() == expected


# ---------------------------------------------------------------------------
# Starts that leave their engine running
# ---------------------------------------------------------------------------


def test_a_start_that_times_out_leaves_failed_with_the_process(
        runtime, monkeypatch, caplog):
    """The kill of a start that timed out does not end the child. The
    model is ``FAILED`` as for any such start, its reason ends with the
    process, and a later unload raises."""
    # The reader of a child that is alive does not end.
    monkeypatch.setattr(engine_process, "_LOG_READER_JOIN_S", 0.05)
    runtime.popen.default = ChildScript(health=503, **STUCK)
    runtime.engine_options["start_timeout_s"] = 0.05
    runtime.stage(MODEL)

    status = runtime.load(MODEL)

    child = runtime.child(MODEL)
    timed_out = (
        "engine-start-timeout: the engine was not healthy within 0.05 s "
        "and was killed; its log is empty; " + sentence(child))
    assert status == ModelStatus(ModelState.FAILED, timed_out)
    assert status.reason.endswith(
        "(process id {0}), and the memory of its GPU may still be in "
        "use".format(child.pid))
    # The start only kills: a child that is not healthy gets no SIGTERM.
    killed = len(child.signals)
    assert signals_of(child) == [signal.SIGKILL] * killed and killed >= 1
    assert child.returncode is None
    assert logged(caplog, [
        kept(child),
        "llama.cpp model model-a: LOADING -> FAILED: " + timed_out])
    # The entry reports itself, not the process.
    assert runtime.manager.list_models() == {MODEL: status}

    failure = unload_fails(runtime)

    assert failure.pids == (child.pid,)
    assert signals_of(child) == [signal.SIGKILL] * (killed + 1)
    assert runtime.manager.state(MODEL) == left_running(child)
    assert os.path.exists(marker_of(runtime))
    assert errors(caplog)[2:] == [refused(child)]


def failing_thread_start(monkeypatch, suffix):
    """Let ``threading.Thread.start`` raise for the thread of an engine
    process whose name ends with ``suffix``."""
    start = threading.Thread.start

    def failing(thread):
        if thread.name.endswith(suffix):
            raise RuntimeError("can't start new thread")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", failing)


THREADS = [
    ("-log", "the thread that reads the engine's output"),
    ("-wait", "the thread that waits for the engine's exit"),
]


@pytest.mark.parametrize("suffix, thread", THREADS, ids=["reader", "waiter"])
def test_a_thread_that_cannot_be_started_fails_the_load_with_no_engine_left(
        runtime, monkeypatch, caplog, suffix, thread):
    obedient(runtime)
    failing_thread_start(monkeypatch, suffix)
    runtime.stage(MODEL)

    status = runtime.load(MODEL)

    child = runtime.child(MODEL)
    assert status == ModelStatus(
        ModelState.FAILED,
        "engine-start-failed: {0} could not be started: can't start new "
        "thread".format(thread))
    # The child was killed and waited for on the worker's thread.
    assert signals_of(child) == [signal.SIGKILL]
    assert child.returncode == -signal.SIGKILL
    assert not runtime.processes[0].is_running
    assert runtime.processes[0].exit_code == -signal.SIGKILL
    # The failure is logged, and no process is kept.
    assert logged(caplog, [
        "llama.cpp model model-a: LOADING -> FAILED: " + status.reason])
    # Nothing is left to stop.
    assert runtime.manager.unload(MODEL) is True
    assert runtime.manager.state(MODEL) == UNLOADED


@pytest.mark.parametrize("suffix, thread", THREADS, ids=["reader", "waiter"])
def test_a_child_that_survives_that_kill_is_named_once_and_kept(
        runtime, monkeypatch, caplog, suffix, thread):
    """No thread waits on this child. Its exit is seen all the same."""
    failing_thread_start(monkeypatch, suffix)
    runtime.stage(MODEL)

    status = runtime.load(MODEL)

    child = runtime.child(MODEL)
    reason = (
        "engine-start-failed: {0} could not be started: can't start new "
        "thread; {1}".format(thread, sentence(child)))
    assert status == ModelStatus(ModelState.FAILED, reason)
    assert status.reason.count("process id") == 1
    assert child.returncode is None
    assert logged(caplog, [
        kept(child), "llama.cpp model model-a: LOADING -> FAILED: " + reason])

    failure = unload_fails(runtime)

    assert failure.pids == (child.pid,)
    assert signals_of(child) == [signal.SIGKILL, signal.SIGKILL]
    assert runtime.manager.state(MODEL) == left_running(child)
    child.exit(-signal.SIGKILL)
    assert runtime.manager.state(MODEL) == UNLOADED
    assert runtime.manager.unload(MODEL) is False
    assert runtime.processes[0].exit_code == -signal.SIGKILL


def test_a_cancelled_load_whose_engine_does_not_exit_is_reported(
        runtime, caplog):
    """An unload ends a load that is starting its engine. The load is not
    a failure, and the unload raises with the engine."""
    runtime.popen.default = ChildScript(health=503, **STUCK)
    runtime.stage(MODEL)
    runtime.stage(OTHER)
    runtime.manager.request_load(MODEL)
    assert wait_until(lambda: runtime.manager.state(MODEL) == ModelStatus(
        ModelState.LOADING, PROGRESS_ENGINE)
        and len(runtime.popen.children) == 1)
    child = runtime.child(MODEL)

    failure = unload_fails(runtime)

    assert failure.pids == (child.pid,)
    assert child.returncode is None
    assert signal.SIGKILL in signals_of(child)
    assert runtime.manager.state(MODEL) == left_running(child)
    assert os.path.exists(marker_of(runtime))
    # The worker kept the process when it let go of it, and is free again.
    assert wait_until(lambda: kept(child) in errors(caplog))
    assert sorted(errors(caplog)) == sorted([kept(child), refused(child)])
    obedient(runtime)
    assert runtime.load(OTHER) == READY
    assert runtime.manager.list_models() == {
        MODEL: left_running(child), OTHER: READY}


class StuckEngine:
    """Stands in for an engine process that is healthy at once and that
    nothing stops. ``calls`` are the manager's calls, in order."""

    capabilities = base_url = api_key = None
    pid = 4711

    def __init__(self, spec, started, proceed):
        self.model_name = spec.model_name
        self.started, self.proceed = started, proceed
        self.calls = []
        self.is_running = False

    def start(self, cancel=None):
        self.calls.append("start")
        self.is_running = True
        self.started.set()
        assert self.proceed.wait(5.0)

    def signal_stop(self):
        self.calls.append("signal_stop")

    def wait_stopped(self, deadline=None):
        self.calls.append("wait_stopped")

    def stop(self):
        self.calls.append("stop")

    def kill_again(self):
        self.calls.append("kill_again")

    def wait_exited(self, deadline):
        self.calls.append("wait_exited")
        return False


def test_an_engine_that_became_healthy_for_an_unloaded_model_is_kept(
        runtime, monkeypatch, caplog):
    """The start returns as healthy although the model was unloaded
    meanwhile. The worker stops that engine, which does not exit."""
    # The unload waits this long, and a second more, for the load that
    # is ending. The stand-in below waits for nothing.
    monkeypatch.setattr(engine_process, "KILL_WAIT_S", 30.0)
    started, proceed = threading.Event(), threading.Event()
    engines = []

    def create(spec, weights_dir, gpu_uuid, on_exit, **options):
        engines.append(StuckEngine(spec, started, proceed))
        return engines[-1]

    runtime.engine_class = create
    runtime.stage(MODEL)
    runtime.manager.request_load(MODEL)
    assert started.wait(5.0)
    raised = []

    def unload():
        try:
            runtime.manager.unload(MODEL)
        except EngineStopFailed as failure:
            raised.append(failure)

    unloading = threading.Thread(target=unload)
    unloading.start()
    assert runtime.wait_for_state(MODEL, "UNLOADED")
    proceed.set()
    unloading.join(5.0)

    assert not unloading.is_alive()
    engine = engines[0]
    assert engine.calls == ["start", "signal_stop", "stop", "wait_stopped"]
    assert [failure.pids for failure in raised] == [(4711,)]
    # The model did not become READY behind the unload.
    assert runtime.manager.state(MODEL) == ModelStatus(
        ModelState.UNLOADED, describe_still_running([4711]))
    # The worker and the unload both found it running: it is kept once.
    assert errors(caplog) == [
        "llama.cpp model model-a: " + describe_still_running([4711])
        + "; the manager keeps the process as one that it could not stop",
        "llama.cpp model model-a: the unload is answered with an error: "
        + describe_still_running([4711])]
    assert unload_fails(runtime).pids == (4711,)
    assert engine.calls[4:] == ["kill_again", "wait_exited"]
    # It has exited: the name reports from disk again.
    engine.is_running = False
    assert runtime.manager.state(MODEL) == UNLOADED
    assert runtime.manager.unload(MODEL) is False
    assert engine.calls[6:] == []


# ---------------------------------------------------------------------------
# The shutdown
# ---------------------------------------------------------------------------


def test_the_shutdown_logs_an_engine_it_cannot_stop_and_returns(
        runtime, caplog):
    """The engine of a served model survives the signal, the kill and the
    wait. The shutdown has no caller to answer: one ERROR line, and it
    returns when its one deadline and the wait after the kill are over."""
    runtime.stage(MODEL)
    assert runtime.load(MODEL) == READY
    child = runtime.child(MODEL)

    started = time.monotonic()
    runtime.manager.shutdown()
    elapsed = time.monotonic() - started

    assert signals_of(child) == [signal.SIGTERM, signal.SIGKILL]
    assert child.returncode is None
    assert errors(caplog) == [kept(child)]
    assert GRACE + KILL_WAIT <= elapsed < GRACE + KILL_WAIT + 2.0
    # A shutdown is no unload.
    assert not os.path.exists(marker_of(runtime))


def test_the_shutdown_kills_an_old_process_again_and_waits_its_deadline(
        tmp_path, monkeypatch, caplog):
    """A process that an earlier unload left running is sent ``SIGKILL``
    again with the signals of the shutdown, and waited for against its
    one deadline, with the engines of the models that are served."""
    grace = 0.6
    monkeypatch.setattr(engine_process, "KILL_WAIT_S", KILL_WAIT)
    runtime = RuntimeHarness(
        tmp_path, stop_grace_s=grace,
        popen=FakePopen(default=ChildScript(**STUCK)))
    runtime.engine_options["stop_grace_s"] = GRACE
    try:
        old = left_behind(runtime)
        obedient(runtime, exit_delay=0.2)
        runtime.stage(OTHER)
        assert runtime.load(OTHER) == READY
        served = runtime.child(OTHER)
        caplog.clear()

        started = time.monotonic()
        runtime.manager.shutdown()
        elapsed = time.monotonic() - started

        assert signals_of(old) == [
            signal.SIGTERM, signal.SIGKILL, signal.SIGKILL]
        assert signals_of(served) == [signal.SIGTERM]
        # Both were signalled before the first wait, which is for a
        # child that takes 0.2 s to exit.
        assert old.signals[2][1] - served.signals[0][1] < 0.15
        assert served.returncode == -signal.SIGTERM
        assert old.returncode is None
        assert errors(caplog) == [
            "llama.cpp model model-a: " + sentence(old) + "; the process, "
            "which an earlier stop left running, is still there at the "
            "shutdown"]
        # The one deadline, and no wait of its own after it.
        assert grace <= elapsed < grace + 2.0
    finally:
        runtime.popen.close()
        runtime.close()


def test_the_shutdown_logs_nothing_for_an_old_process_that_exits(
        tmp_path, monkeypatch, caplog):
    grace = 5.0
    monkeypatch.setattr(engine_process, "KILL_WAIT_S", KILL_WAIT)
    runtime = RuntimeHarness(
        tmp_path, stop_grace_s=grace,
        popen=FakePopen(default=ChildScript(**STUCK)))
    runtime.engine_options["stop_grace_s"] = GRACE
    try:
        old = left_behind(runtime)
        old.script.survive_sigkill = False
        caplog.clear()

        started = time.monotonic()
        runtime.manager.shutdown()
        elapsed = time.monotonic() - started

        assert old.returncode == -signal.SIGKILL
        assert errors(caplog) == []
        # It did not wait out the deadline for a process that had exited.
        assert elapsed < grace - 1.0
    finally:
        runtime.popen.close()
        runtime.close()
