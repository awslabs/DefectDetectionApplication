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
"""The engine process of a llama.cpp model (llamacpp-engine-support).

``EngineProcess`` against a fake child (``llamacpp_fakes.FakePopen``), which
serves a fake engine on the port of its command line. The health poll and
the ``/props`` read are the real ones, over loopback HTTP. The reader of
the working directory is injected, so the tests need no ``/opt`` and do not
run as root. Time limits are short, or driven by an injected clock.

Every start runs the child as the engine's own user and gives that user
the key file. A test cannot give a file to another user, so the harness
passes a ``fchown`` that records its call in place of ``os.fchown``. It
also makes the state directory and the CUDA cache directory, which a load's
repair makes on a device: a start makes no directory.

* The start: the command, the engine's own directory as the working
  directory, an environment without ``LD_LIBRARY_PATH``, the first free
  port, the wait for ``/health``, and the start limit.
* A child that prints ``invalid device: CUDA0`` and exits with status 1.
* The stop in two steps, and the report of an exit nobody asked for.
* A child that is still running after ``SIGKILL``: the kill that is sent
  again, and the wait for its exit.
* A reader or waiter thread that cannot be started: the child is killed
  and waited for on the calling thread, and the start fails.
* The key file, the engine's own user and the owner of the key file.
* The ``/props`` read, its failures and the line that logs what was kept.
* The working directories that are refused, and those that cannot be read.
* The engine's log file and the last lines kept in memory.

Runs under ``--noconftest`` and needs pytest and Requests.

**Validates: Requirements 3.4, 3.6, 3.7, 3.11, 4.15, 5.1, 5.5, 5.7, 7.6,
17.1, 17.2, 17.5, 17.7, 17.9, 19.1**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_engine_process.py \
        -q -p no:cacheprovider --noconftest
"""
import ast
import inspect
import logging
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest
import requests

from llamacpp_fakes import (
    DEFAULT_PROPS,
    ChildScript,
    Close,
    FakeChild,
    FakePopen,
    Json,
    Raw,
    free_port_range,
)
from llamacpp_runtime import constants, engine_process
from llamacpp_runtime.constants import ENGINE_GID, ENGINE_UID
from llamacpp_runtime.engine_process import (
    ENGINE_START_FAILED,
    ENGINE_START_TIMEOUT,
    EngineProcess,
    EngineStartCancelled,
    EngineStartError,
    TemplateCapabilities,
    build_argv,
    build_env,
    default_health_probe,
    default_props_reader,
    describe_exit,
    describe_log_tail,
    describe_still_running,
)
from llamacpp_runtime.repository import parse_document

LOGGER = "llamacpp_runtime.engine_process"
MODEL = "model-a"
SERVER_BIN = "/opt/dda/llama.cpp/bin/llama-server"
WORKING_DIRECTORY = "/opt/dda/llama.cpp/bin"
GPU_UUID = "GPU-00000000-0000-0000-0000-000000000002"

SPEC = parse_document({
    "schema_version": 1, "engine": "llamacpp", "model_name": MODEL,
    "source": {
        "huggingface_repo": "org/model-a", "revision": "a" * 40,
        "files": [
            {"role": "model", "path": "model-a-00001-of-00002.gguf",
             "size": 1, "sha256": "0" * 64},
            {"role": "model", "path": "model-a-00002-of-00002.gguf",
             "size": 1, "sha256": "1" * 64},
            {"role": "mmproj", "path": "mmproj-model-a.gguf", "size": 1,
             "sha256": "2" * 64}]},
    "engine_configuration": {
        "ctx_size": 32768, "image_min_tokens": 1024, "image_max_tokens": None,
        "cache_ram_mib": 2048, "target_gpu_memory_mib": 32768},
}, MODEL)

ROOT_DIRECTORY = (stat.S_IFDIR | 0o755, 0)


def lstat_of(results=None):
    """A reader of directory entries: ``results`` maps a path to its
    ``(st_mode, st_uid)`` or to the error the read raises. Every other
    path is a directory that only root can write."""
    results = results or {}

    def lstat(path):
        result = results.get(path, ROOT_DIRECTORY)
        if isinstance(result, OSError):
            raise result
        return types.SimpleNamespace(st_mode=result[0], st_uid=result[1])

    return lstat


def wait_for(condition, timeout=5.0):
    """Poll ``condition`` until it holds; True when it did in time."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.005)
    return condition()


class StepClock:
    """A clock that advances ``step`` seconds each time it is read."""

    def __init__(self, step):
        self.step, self.now = step, 1000.0

    def __call__(self):
        self.now += self.step
        return self.now


class Harness:
    """Builds engine processes over temporary directories and a fake
    child, records the exits they report and the owners they set, and
    ends them."""

    def __init__(self, tmp_path):
        self.popen = FakePopen()
        self.state_dir = str(tmp_path / "run")
        self.cuda_cache_dir = str(tmp_path / "cuda_cache")
        self.weights_dir = str(tmp_path / "weights")
        # A start makes no directory. On a device the repair of the load
        # has made these two.
        os.mkdir(self.state_dir, 0o700)
        os.mkdir(self.cuda_cache_dir, 0o700)
        self.port_range = free_port_range(3)
        self.exits = []
        #: ``(inode, uid, gid)`` of every owner a process set: the file
        #: behind the descriptor, and the ids.
        self.chowned = []
        self._processes = []

    def script(self, **script):
        """Give the fake children this behaviour."""
        self.popen = FakePopen(default=ChildScript(**script))

    def fchown(self, descriptor, uid, gid):
        """Stands in for ``os.fchown``, which a test that does not run as
        root cannot call for another user. ``os.fstat`` takes a
        descriptor and no path."""
        assert isinstance(descriptor, int)
        self.chowned.append((os.fstat(descriptor).st_ino, uid, gid))

    def process(self, **options):
        settings = dict(
            popen=self.popen, lstat=lstat_of(), environ={"PATH": "/usr/bin"},
            server_bin=SERVER_BIN, state_dir=self.state_dir,
            cuda_cache_dir=self.cuda_cache_dir, fchown=self.fchown,
            port_range=self.port_range, poll_interval_s=0.01,
            stop_grace_s=2.0)
        settings.update(options)
        process = EngineProcess(
            SPEC, self.weights_dir, GPU_UUID, self.exits.append, **settings)
        self._processes.append((process, settings["popen"]))
        return process

    @property
    def child(self):
        return self.popen.children[-1]

    def close(self):
        for process, popen in self._processes:
            process.signal_stop()
            popen.close()
            process.wait_stopped()


@pytest.fixture
def harness(tmp_path):
    harness = Harness(tmp_path)
    yield harness
    harness.close()


def messages(caplog, level):
    return [record.getMessage() for record in caplog.records
            if record.levelno == level and record.name == LOGGER]


# ---------------------------------------------------------------------------
# The start
# ---------------------------------------------------------------------------


def test_the_engine_starts_in_its_own_directory_with_the_built_command(
        harness):
    environ = {
        "PATH": "/usr/local/bin:/usr/bin", "LANG": "C.UTF-8", "HOME": "/root",
        "LD_LIBRARY_PATH": ":/usr/local/nvidia/lib", "SVCUID": "ipc-token",
        "AWS_GG_NUCLEUS_DOMAIN_SOCKET_FILEPATH_FOR_COMPONENT": "/ipc.socket",
        "AWS_CONTAINER_AUTHORIZATION_TOKEN": "role-token",
        "AWS_CONTAINER_CREDENTIALS_FULL_URI": "http://localhost:1/role",
        "GGML_BACKEND_PATH": "/tmp/libggml-evil.so", "LLAMA_ARG_HOST": "::",
    }
    process = harness.process(environ=environ)

    process.start()

    (argv, options), = harness.popen.calls
    assert argv == build_argv(SPEC, harness.weights_dir, process.port,
                              process.key_file, SERVER_BIN)
    assert argv[0] == SERVER_BIN and isinstance(argv, list)
    assert options["cwd"] == WORKING_DIRECTORY
    assert options["env"] == build_env(
        environ, GPU_UUID, harness.state_dir, harness.cuda_cache_dir)
    assert options["env"] == {
        "PATH": "/usr/local/bin:/usr/bin", "LANG": "C.UTF-8",
        "CUDA_VISIBLE_DEVICES": GPU_UUID,
        "CUDA_CACHE_PATH": harness.cuda_cache_dir,
        "CUDA_CACHE_MAXSIZE": "1073741824", "HOME": harness.state_dir}
    assert "LD_LIBRARY_PATH" not in options["env"]
    assert not options.get("shell")
    assert options["stdin"] == subprocess.DEVNULL
    assert options["stdout"] == subprocess.PIPE
    assert options["stderr"] == subprocess.STDOUT
    assert options["start_new_session"] is True
    assert harness.port_range[0] <= process.port <= harness.port_range[1]
    assert process.base_url == "http://127.0.0.1:{0}".format(process.port)
    assert process.is_running and process.exit_code is None
    assert process.model_name == MODEL
    assert harness.exits == []


def test_the_engine_takes_the_first_free_port_of_its_range(harness):
    first = harness.port_range[0]
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as taken:
        taken.bind(("127.0.0.1", first))
        taken.listen(1)
        # The first port is taken, and the next one is the last.
        process = harness.process(port_range=(first, first + 1))

        process.start()

    assert process.port == first + 1
    assert harness.child.argv[harness.child.argv.index("--port") + 1] == str(
        first + 1)


def test_a_start_without_a_free_port_fails_before_a_child_is_started(harness):
    first = harness.port_range[0]
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as taken:
        taken.bind(("127.0.0.1", first))
        process = harness.process(port_range=(first, first))

        with pytest.raises(EngineStartError) as raised:
            process.start()

    assert raised.value.reason == (
        "engine-start-failed: no port from {0} to {0} is free on "
        "127.0.0.1".format(first))
    assert harness.popen.calls == []


def test_the_start_waits_until_health_answers_200(harness):
    harness.script(health=[503, 503, 503, 200])
    process = harness.process()

    process.start()

    assert len(harness.child.engine.requests_to("/health")) == 4
    assert process.is_running


class _RecordingSession:
    """Stands in for ``requests.Session``: it records its requests and
    answers with the next of ``answers``, a status or an error to raise."""

    answers = []
    calls = []

    def __init__(self):
        self.trust_env = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, **options):
        type(self).calls.append((url, options, self.trust_env))
        answer = type(self).answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return types.SimpleNamespace(
            status_code=answer, json=lambda: DEFAULT_PROPS)


@pytest.fixture
def session(monkeypatch):
    monkeypatch.setattr(_RecordingSession, "answers", [])
    monkeypatch.setattr(_RecordingSession, "calls", [])
    monkeypatch.setattr(engine_process.requests, "Session", _RecordingSession)
    return _RecordingSession


def test_the_health_poll_has_5_s_to_connect_and_10_s_to_read(session):
    session.answers[:] = [200, 503, requests.ConnectionError("refused"),
                          requests.ReadTimeout("slow")]

    assert default_health_probe(8911) is True
    assert default_health_probe(8911) is False
    assert default_health_probe(8911) is False
    assert default_health_probe(8911) is False

    assert session.calls == [
        ("http://127.0.0.1:8911/health", {"timeout": (5.0, 10.0)}, False)] * 4


def test_a_start_that_is_not_healthy_in_time_kills_the_child(harness):
    harness.script(health=503, output=["main: loading model"])
    # The clock gains five minutes at each reading: the limit of 900 s
    # passes after a few polls.
    process = harness.process(clock=StepClock(300.0), start_timeout_s=900.0)

    started = time.monotonic()
    with pytest.raises(EngineStartError) as raised:
        process.start()

    assert time.monotonic() - started < 5
    error = raised.value
    assert error.category == ENGINE_START_TIMEOUT
    assert error.reason == (
        "engine-start-timeout: the engine was not healthy within 900 s and "
        "was killed; last lines of its log: main: loading model")
    child = harness.child
    assert [number for number, _ in child.signals] == [signal.SIGKILL]
    assert child.poll() == -signal.SIGKILL
    assert not process.is_running
    assert len(child.engine.requests_to("/health")) >= 2
    assert harness.exits == []


def test_the_start_limit_defaults_to_the_runtimes_constant(
        harness, monkeypatch):
    monkeypatch.setattr(
        engine_process.constants, "ENGINE_START_TIMEOUT_S", 0.05)
    harness.script(health=503)
    process = harness.process()

    with pytest.raises(EngineStartError) as raised:
        process.start()

    assert raised.value.reason.startswith(
        "engine-start-timeout: the engine was not healthy within 0.05 s")


def test_a_child_that_reports_an_invalid_device_and_exits_fails_the_start(
        harness):
    """The engine names its one GPU as ``CUDA0``. When that GPU cannot be
    used it prints ``invalid device`` and exits with status 1, where it
    would otherwise serve the model from the CPU."""
    harness.script(exit_code=1, output=[
        "error while handling argument \"--device\": invalid device: CUDA0",
        "usage: llama-server [options]"])
    process = harness.process()

    with pytest.raises(EngineStartError) as raised:
        process.start()

    error = raised.value
    assert error.category == ENGINE_START_FAILED
    assert error.exit_code == 1
    assert error.log_tail == [
        "error while handling argument \"--device\": invalid device: CUDA0",
        "usage: llama-server [options]"]
    assert error.reason == (
        "engine-start-failed: the engine exited before it was healthy with "
        "exit code 1; last lines of its log: error while handling argument "
        "\"--device\": invalid device: CUDA0 | usage: llama-server [options]")
    assert process.exit_code == 1 and not process.is_running
    assert harness.exits == []


def test_a_command_that_cannot_be_run_fails_the_start(harness):
    harness.script(raises=FileNotFoundError(
        2, "No such file or directory", SERVER_BIN))
    process = harness.process()

    with pytest.raises(EngineStartError) as raised:
        process.start()

    assert raised.value.reason == (
        "engine-start-failed: the engine could not be started: [Errno 2] No "
        "such file or directory: '" + SERVER_BIN + "'")
    assert not process.is_running


def test_an_engine_process_is_started_once(harness):
    process = harness.process()
    process.start()

    with pytest.raises(RuntimeError):
        process.start()

    assert len(harness.popen.calls) == 1


# ---------------------------------------------------------------------------
# Cancelling a start
# ---------------------------------------------------------------------------


def test_a_cancelled_start_stops_the_child(harness):
    harness.script(health=503)
    process = harness.process()
    cancel = threading.Event()
    threading.Timer(0.05, cancel.set).start()

    with pytest.raises(EngineStartCancelled):
        process.start(cancel)

    child = harness.child
    assert child.received(signal.SIGTERM)
    assert child.poll() is not None and not process.is_running
    assert harness.exits == []


def test_a_stop_during_the_start_cancels_it(harness):
    harness.script(health=503)
    process = harness.process()
    threading.Timer(0.05, process.signal_stop).start()

    with pytest.raises(EngineStartCancelled):
        process.start()

    assert harness.child.received(signal.SIGTERM)
    assert not process.is_running
    assert harness.exits == []


def test_a_start_that_is_cancelled_beforehand_starts_no_child(harness):
    process = harness.process()
    cancel = threading.Event()
    cancel.set()

    with pytest.raises(EngineStartCancelled):
        process.start(cancel)

    assert harness.popen.calls == []
    assert not process.is_running
    assert harness.exits == []


# ---------------------------------------------------------------------------
# The stop, in two steps
# ---------------------------------------------------------------------------


def test_a_stop_is_a_signal_and_then_a_wait(harness):
    harness.script(exit_delay=0.5)
    process = harness.process()
    process.start()
    child = harness.child

    started = time.monotonic()
    process.signal_stop()

    # The signal does not wait for the child, which takes half a second.
    assert child.received(signal.SIGTERM) and child.poll() is None
    assert process.is_running
    assert time.monotonic() - started < 0.4

    assert process.wait_stopped() == -signal.SIGTERM
    assert time.monotonic() - started >= 0.45
    assert not child.received(signal.SIGKILL)
    assert not process.is_running and process.exit_code == -signal.SIGTERM
    # An exit that was asked for is not reported.
    time.sleep(0.05)
    assert harness.exits == []


def test_a_child_that_ignores_the_signal_is_killed_after_the_grace_period(
        harness):
    harness.script(ignore_sigterm=True)
    process = harness.process(stop_grace_s=0.2)
    process.start()
    child = harness.child

    assert process.stop() == -signal.SIGKILL

    (first, first_at), (second, second_at) = child.signals
    assert (first, second) == (signal.SIGTERM, signal.SIGKILL)
    assert 0.19 <= second_at - first_at < 2.0
    assert harness.exits == []


def test_the_grace_period_counts_from_the_signal(harness):
    harness.script(ignore_sigterm=True)
    process = harness.process(stop_grace_s=0.5)
    process.start()
    child = harness.child

    process.signal_stop()
    time.sleep(0.3)
    assert process.wait_stopped() == -signal.SIGKILL

    (_, signalled_at), (_, killed_at) = child.signals
    # Half a second after the signal, not after the start of the wait.
    assert 0.49 <= killed_at - signalled_at < 0.7


def test_several_children_are_signalled_first_and_share_one_deadline(harness):
    harness.script(ignore_sigterm=True, engine=False)
    processes = [
        harness.process(health_probe=lambda port: True,
                        props_reader=lambda port, api_key: DEFAULT_PROPS)
        for _ in range(3)]
    for process in processes:
        process.start()
    children = list(harness.popen.children)

    started = time.monotonic()
    for process in processes:
        process.signal_stop()
    assert all(child.received(signal.SIGTERM) for child in children)
    assert all(child.poll() is None for child in children)
    deadline = started + 0.2
    codes = [process.wait_stopped(deadline) for process in processes]

    # All of them by the one deadline, 0.2 s after the signals: none had
    # the grace period of 2 s that each has on its own.
    assert time.monotonic() - started < 1.5
    assert codes == [-signal.SIGKILL] * 3
    for child in children:
        killed_at = child.signals[-1][1]
        assert child.signals[-1][0] == signal.SIGKILL
        assert killed_at >= deadline - 0.01


def test_stopping_a_process_that_never_started_does_nothing(harness):
    process = harness.process()

    process.signal_stop()

    assert process.wait_stopped() is None
    assert process.stop() is None
    assert harness.popen.calls == []


# ---------------------------------------------------------------------------
# A child that is still running after SIGKILL
# ---------------------------------------------------------------------------

#: A child that no signal ends. It exits when the test lets it.
STUCK = dict(ignore_sigterm=True, survive_sigkill=True)
#: The wait after ``SIGKILL`` in these tests. A device waits 5 s.
KILL_WAIT = 0.2


@pytest.fixture
def short_kill_wait(monkeypatch):
    """No test waits the five seconds of a device for a kill."""
    monkeypatch.setattr(engine_process, "KILL_WAIT_S", KILL_WAIT)


def signals_of(child):
    return [number for number, _ in child.signals]


def test_a_stop_that_does_not_end_the_child_returns_no_exit_code(
        harness, short_kill_wait, caplog):
    harness.script(**STUCK)
    process = harness.process(stop_grace_s=0.05)
    process.start()
    child = harness.child

    started = time.monotonic()
    assert process.stop() is None
    elapsed = time.monotonic() - started

    assert signals_of(child) == [signal.SIGTERM, signal.SIGKILL]
    assert 0.05 + KILL_WAIT <= elapsed < 5.0
    # It still counts as running, and can be named.
    assert process.is_running and process.exit_code is None
    assert process.pid == child.pid
    assert messages(caplog, logging.ERROR) == [
        "llama.cpp model model-a: the engine did not exit within 0.2 s of "
        "SIGKILL"]
    assert harness.exits == []


def test_a_child_that_is_still_running_is_killed_again_and_waited_for(
        harness, short_kill_wait, monkeypatch):
    harness.script(**STUCK)
    process = harness.process(stop_grace_s=0.05)
    process.start()
    child = harness.child
    assert process.stop() is None

    # The kill is SIGKILL, with no SIGTERM, and waits for nothing: not
    # for the time that a stop waits after its kill.
    monkeypatch.setattr(engine_process, "KILL_WAIT_S", 30.0)
    started = time.monotonic()
    process.kill_again()
    assert time.monotonic() - started < 10.0
    assert signals_of(child) == [
        signal.SIGTERM, signal.SIGKILL, signal.SIGKILL]

    # The wait ends at its deadline, a value of the clock, and sends
    # nothing.
    deadline = time.monotonic() + 0.1
    assert process.wait_exited(deadline) is False
    assert time.monotonic() >= deadline
    assert process.wait_exited(deadline - 60.0) is False
    assert len(child.signals) == 3 and process.is_running

    # It ends when the child exits, long before a later deadline.
    threading.Timer(0.05, child.exit, args=(-signal.SIGKILL,)).start()
    started = time.monotonic()
    assert process.wait_exited(time.monotonic() + 30.0) is True
    assert time.monotonic() - started < 10.0
    assert wait_for(lambda: not process.is_running)
    assert process.exit_code == -signal.SIGKILL

    # A child that has exited gets no signal.
    monkeypatch.setattr(child, "kill", lambda: pytest.fail(
        "a child that has exited was sent SIGKILL"))
    process.kill_again()
    assert len(child.signals) == 3
    assert process.wait_exited(time.monotonic() - 1.0) is True
    assert harness.exits == []


def test_a_process_that_never_started_has_no_pid_and_nothing_to_kill(harness):
    process = harness.process()

    assert process.pid is None
    process.kill_again()

    assert process.wait_exited(time.monotonic() + 30.0) is True
    assert harness.popen.calls == []


def test_the_sentence_of_a_child_that_sigkill_did_not_end():
    assert describe_still_running([7]) == (
        "the engine was still running after SIGKILL (process id 7), and "
        "the memory of its GPU may still be in use")
    assert describe_still_running((7, 8)) == (
        "the engine was still running after SIGKILL (process ids 7, 8), "
        "and the memory of its GPU may still be in use")


# ---------------------------------------------------------------------------
# A thread that cannot be started
# ---------------------------------------------------------------------------

#: The two threads of an engine process: the end of each one's name, and
#: what a failure reason calls it.
THREADS = [
    ("-log", "the thread that reads the engine's output"),
    ("-wait", "the thread that waits for the engine's exit"),
]


def failing_thread_start(monkeypatch, suffix):
    """Let ``threading.Thread.start`` raise for the thread whose name
    ends with ``suffix``, as it does when the system has no thread
    left."""
    start = threading.Thread.start

    def failing(thread):
        if thread.name.endswith(suffix):
            raise RuntimeError("can't start new thread")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", failing)


def recorded_waits(monkeypatch):
    """Every ``wait`` on a fake child from here on: the thread that
    called it and its time limit."""
    waits, wait = [], FakeChild.wait

    def recording(child, timeout=None):
        waits.append((threading.current_thread(), timeout))
        return wait(child, timeout)

    monkeypatch.setattr(FakeChild, "wait", recording)
    return waits


@pytest.mark.parametrize("suffix, thread", THREADS, ids=["reader", "waiter"])
def test_a_thread_that_cannot_be_started_fails_the_start_with_no_child_left(
        harness, monkeypatch, short_kill_wait, suffix, thread):
    """Nothing waits on the child of such a start, so the start kills it
    and waits for it itself, and records its exit."""
    failing_thread_start(monkeypatch, suffix)
    waits = recorded_waits(monkeypatch)
    process = harness.process()

    with pytest.raises(EngineStartError) as raised:
        process.start()

    error = raised.value
    assert error.category == ENGINE_START_FAILED
    assert error.reason == (
        "engine-start-failed: {0} could not be started: can't start new "
        "thread".format(thread))
    assert isinstance(error.__cause__, RuntimeError)
    child = harness.child
    assert signals_of(child) == [signal.SIGKILL]
    assert child.poll() == -signal.SIGKILL
    # The one wait was on the calling thread, KILL_WAIT_S at most.
    assert waits == [(threading.current_thread(), KILL_WAIT)]
    assert not process.is_running
    assert process.exit_code == -signal.SIGKILL
    assert process.pid == child.pid
    # The exit can be described, with or without a reader of the output.
    assert process.describe_exit() == (
        "the engine exited with exit code -9 (SIGKILL); its log is empty")
    assert harness.exits == []


@pytest.mark.parametrize("suffix, thread", THREADS, ids=["reader", "waiter"])
def test_a_child_that_survives_the_kill_of_such_a_start_is_named(
        harness, monkeypatch, short_kill_wait, suffix, thread):
    harness.script(**STUCK)
    failing_thread_start(monkeypatch, suffix)
    process = harness.process()

    started = time.monotonic()
    with pytest.raises(EngineStartError) as raised:
        process.start()
    elapsed = time.monotonic() - started

    child = harness.child
    assert raised.value.reason == (
        "engine-start-failed: {0} could not be started: can't start new "
        "thread; the engine was still running after SIGKILL (process id "
        "{1}), and the memory of its GPU may still be in use".format(
            thread, child.pid))
    assert signals_of(child) == [signal.SIGKILL]
    assert KILL_WAIT <= elapsed < 5.0
    assert process.is_running and process.exit_code is None

    # No thread waits on this child. Whoever asks for its exit sees it.
    process.kill_again()
    assert signals_of(child) == [signal.SIGKILL, signal.SIGKILL]
    assert process.wait_exited(time.monotonic() + 0.05) is False
    threading.Timer(0.05, child.exit, args=(-signal.SIGKILL,)).start()
    assert process.wait_exited(time.monotonic() + 30.0) is True
    assert not process.is_running
    assert process.exit_code == -signal.SIGKILL
    assert harness.exits == []


def test_the_exit_of_a_child_that_nothing_waits_on_is_seen_when_asked(
        harness, monkeypatch, short_kill_wait):
    harness.script(**STUCK)
    failing_thread_start(monkeypatch, "-wait")
    process = harness.process()
    with pytest.raises(EngineStartError):
        process.start()
    assert process.is_running

    harness.child.exit(-signal.SIGKILL)

    # At once, with no wait and no thread to report it.
    assert not process.is_running
    assert process.exit_code == -signal.SIGKILL


# ---------------------------------------------------------------------------
# The exit report
# ---------------------------------------------------------------------------


def test_an_exit_after_the_start_is_reported_once_with_code_and_log_tail(
        harness, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    process = harness.process()
    process.start()
    child = harness.child
    assert harness.exits == []

    child.print("CUDA error: out of memory")
    child.print("ggml_cuda_compute_forward: failed")
    child.exit(134)

    assert wait_for(lambda: harness.exits)
    assert harness.exits == [process]
    assert process.exit_code == 134 and not process.is_running
    assert process.log_tail()[-2:] == [
        "CUDA error: out of memory", "ggml_cuda_compute_forward: failed"]
    assert process.describe_exit() == (
        "the engine exited with exit code 134; last lines of its log: CUDA "
        "error: out of memory | ggml_cuda_compute_forward: failed")
    assert ("llama.cpp model model-a: the engine exited with exit code "
            "134") in messages(caplog, logging.WARNING)
    time.sleep(0.05)
    assert len(harness.exits) == 1


def test_an_engine_that_is_killed_is_reported_with_its_signal(harness):
    process = harness.process()
    process.start()

    harness.child.exit(-signal.SIGKILL)

    assert wait_for(lambda: harness.exits)
    assert process.exit_code == -signal.SIGKILL
    assert process.describe_exit() == (
        "the engine exited with exit code -9 (SIGKILL); its log is empty")


def test_a_failing_exit_report_is_contained(harness, caplog):
    def on_exit(process):
        raise RuntimeError("the manager is gone")

    process = EngineProcess(
        SPEC, harness.weights_dir, GPU_UUID, on_exit, popen=harness.popen,
        lstat=lstat_of(), environ={}, server_bin=SERVER_BIN,
        state_dir=harness.state_dir, cuda_cache_dir=harness.cuda_cache_dir,
        fchown=harness.fchown, port_range=harness.port_range,
        poll_interval_s=0.01)
    process.start()

    harness.child.exit(1)

    assert wait_for(lambda: any(
        "reporting the engine's exit failed" in message
        for message in messages(caplog, logging.ERROR)))
    assert process.exit_code == 1


@pytest.mark.parametrize("exit_code, log_tail, expected", [
    (1, [], "the engine exited with exit code 1; its log is empty"),
    (0, ["", "  "], "the engine exited with exit code 0; its log is empty"),
    (-15, ["bye"], "the engine exited with exit code -15 (SIGTERM); last "
                   "lines of its log: bye"),
    (-250, [" a ", "b"], "the engine exited with exit code -250; last lines "
                         "of its log: a | b"),
])
def test_an_exit_is_described_with_its_code_signal_and_log(
        exit_code, log_tail, expected):
    assert describe_exit(exit_code, log_tail) == expected


def test_a_long_log_tail_is_cut_to_its_newest_part():
    lines = ["line {0:02d} ".format(number) + "x" * 190 for number in range(50)]

    text = describe_log_tail(lines)

    assert len(text) == len("last lines of its log: ") + 2000
    assert text.startswith("last lines of its log: ...")
    assert text.endswith(lines[-1])
    assert "line 00" not in text


# ---------------------------------------------------------------------------
# The key file
# ---------------------------------------------------------------------------


def test_the_key_is_in_a_file_only_its_owner_can_read_and_is_never_logged(
        harness, caplog):
    caplog.set_level(logging.DEBUG)
    process = harness.process()

    process.start()

    key = process.api_key
    assert len(key) == 43
    assert set(key) <= set(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    assert process.key_file == os.path.join(harness.state_dir, MODEL + ".key")
    with open(process.key_file, encoding="ascii") as handle:
        assert handle.read() == key + "\n"
    assert stat.S_IMODE(os.stat(process.key_file).st_mode) == 0o600

    argv, options = harness.popen.calls[0]
    assert argv[argv.index("--api-key-file") + 1] == process.key_file
    assert key not in " ".join(argv)
    assert key not in " ".join(options["env"].values())
    # The engine was asked with the key, and no log line holds it.
    props_request, = harness.child.engine.requests_to("/props")
    assert props_request.headers["authorization"] == "Bearer " + key
    assert caplog.records
    assert all(key not in record.getMessage() for record in caplog.records)


def test_each_start_has_a_new_key_in_a_new_file(harness, tmp_path):
    first = harness.process()
    first.start()
    first_key = first.api_key
    first.stop()
    # Something else is at the key's path: a link to a file of the backend.
    victim = tmp_path / "victim"
    victim.write_text("keep me")
    os.unlink(first.key_file)
    os.symlink(str(victim), first.key_file)

    second = harness.process()
    second.start()

    assert second.api_key != first_key
    assert not os.path.islink(second.key_file)
    with open(second.key_file, encoding="ascii") as handle:
        assert handle.read() == second.api_key + "\n"
    assert stat.S_IMODE(os.stat(second.key_file).st_mode) == 0o600
    assert victim.read_text() == "keep me"


def test_a_start_makes_no_directory_and_sets_no_mode_by_a_path(
        harness, monkeypatch):
    """The repair of the load prepares the state directory and the CUDA
    cache directory. A start writes its key file into the first and
    leaves both as it finds them."""
    for directory in (harness.state_dir, harness.cuda_cache_dir):
        os.chmod(directory, 0o755)
    by_path = []
    for name in ("chmod", "chown", "lchown", "mkdir", "makedirs"):
        monkeypatch.setattr(
            os, name,
            lambda *arguments, _name=name, **options: by_path.append(
                (_name, arguments)))
    process = harness.process()

    process.start()
    monkeypatch.undo()

    assert by_path == []
    assert stat.S_IMODE(os.stat(harness.state_dir).st_mode) == 0o755
    assert stat.S_IMODE(os.stat(harness.cuda_cache_dir).st_mode) == 0o755
    assert os.listdir(harness.state_dir) == [MODEL + ".key"]
    assert os.listdir(harness.cuda_cache_dir) == []
    assert stat.S_IMODE(os.stat(process.key_file).st_mode) == 0o600


def test_a_start_without_a_state_directory_fails_and_makes_none(
        harness, tmp_path):
    absent = tmp_path / "absent"
    process = harness.process(
        state_dir=str(absent / "run"),
        cuda_cache_dir=str(absent / "cuda_cache"))

    with pytest.raises(EngineStartError) as raised:
        process.start()

    assert raised.value.reason.startswith(
        "engine-start-failed: the engine's state directory, key file and "
        "CUDA cache directory could not be prepared: ")
    assert str(absent / "run") in raised.value.reason
    assert not absent.exists()
    assert harness.chowned == []
    assert harness.popen.calls == []


def test_files_that_cannot_be_prepared_fail_the_start(harness, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the state directory should be")
    process = harness.process(state_dir=str(blocker / "run"))

    with pytest.raises(EngineStartError) as raised:
        process.start()

    assert raised.value.reason.startswith(
        "engine-start-failed: the engine's state directory, key file and "
        "CUDA cache directory could not be prepared: ")
    assert str(blocker) in raised.value.reason
    assert harness.popen.calls == []


# ---------------------------------------------------------------------------
# The engine's own user
# ---------------------------------------------------------------------------

BACKEND_DIR = str(Path(constants.__file__).resolve().parent.parent)


def test_the_engines_ids_are_one_fixed_number_with_no_override():
    """71000 lies in the range that no tool of a host hands out by
    default, 65536 to 99999. The two ids are literals of the constants:
    no variable of the environment changes who the engine is."""
    assert ENGINE_UID == ENGINE_GID == 71000
    assert 65536 <= ENGINE_UID <= 99999
    tree = ast.parse(Path(constants.__file__).read_text(encoding="utf-8"))
    assigned = {
        target.id: ast.unparse(node.value) for node in tree.body
        if isinstance(node, ast.Assign) for target in node.targets
        if isinstance(target, ast.Name)
        and target.id in ("ENGINE_UID", "ENGINE_GID")}
    assert assigned == {"ENGINE_UID": "71000", "ENGINE_GID": "71000"}

    # In an interpreter that starts with every name an override could
    # have, and with the two variables the engine's user came from once.
    environment = dict(
        os.environ, LLAMACPP_ENGINE_UID="1234", LLAMACPP_ENGINE_GID="1234",
        ENGINE_UID="1234", ENGINE_GID="1234", DDA_SYSTEM_USER_ID="1000",
        DDA_SYSTEM_GROUP_ID="1001")
    result = subprocess.run(
        [sys.executable, "-B", "-c",
         "from llamacpp_runtime import constants\n"
         "print(constants.ENGINE_UID, constants.ENGINE_GID)\n"],
        cwd=BACKEND_DIR, env=environment, capture_output=True, text=True,
        timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["71000", "71000"]


def test_an_engine_process_has_the_engines_user_and_os_fchown_by_default(
        harness):
    """As the manager of a device builds it. This test starts nothing:
    ``os.fchown`` to another user takes root."""
    parameters = inspect.signature(EngineProcess.__init__).parameters
    assert parameters["engine_user"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["engine_user"].default is None
    assert parameters["fchown"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["fchown"].default is os.fchown
    assert "chown" not in parameters

    process = EngineProcess(SPEC, harness.weights_dir, GPU_UUID)

    assert process.engine_user == (ENGINE_UID, ENGINE_GID)
    assert process._fchown is os.fchown


def test_the_engine_runs_as_its_own_user_whatever_the_environment_holds(
        harness, caplog):
    """The backend's environment holds the ids of the DDA system user.
    The engine does not run as it, and the start warns of nothing."""
    caplog.set_level(logging.INFO, logger=LOGGER)
    process = harness.process(environ={
        "PATH": "/usr/bin", "DDA_SYSTEM_USER_ID": "1000",
        "DDA_SYSTEM_GROUP_ID": "1001"})

    process.start()

    assert process.engine_user == (71000, 71000)
    options = harness.popen.calls[0][1]
    assert options["user"] == 71000
    assert options["group"] == 71000
    assert options["extra_groups"] == []
    # Numbers, which are passed on as they are: no account is looked up.
    assert type(options["user"]) is int and type(options["group"]) is int
    assert harness.chowned == [
        (os.stat(process.key_file).st_ino, 71000, 71000)]
    assert messages(caplog, logging.WARNING) == []


def test_every_start_gives_its_key_file_to_the_engines_user_by_descriptor(
        harness, monkeypatch):
    """Once for each start, on the descriptor of the key file that the
    start has just created, after its mode is set. No owner is set by a
    path, under which another file could be by then."""
    by_path = []
    for name in ("chown", "lchown"):
        monkeypatch.setattr(
            os, name,
            lambda *arguments, _name=name, **options: by_path.append(
                (_name, arguments)))
    seen = []

    def fchown(descriptor, uid, gid):
        status = os.fstat(descriptor)
        seen.append((stat.S_ISREG(status.st_mode),
                     stat.S_IMODE(status.st_mode), status.st_nlink))
        harness.fchown(descriptor, uid, gid)

    first = harness.process(fchown=fchown)
    first.start()

    assert harness.chowned == [
        (os.stat(first.key_file).st_ino, ENGINE_UID, ENGINE_GID)]
    first.stop()
    second = harness.process(fchown=fchown)
    # With a file mode mask under which a new file is not writable: the
    # mode is set before the owner is.
    mask = os.umask(0o277)
    try:
        second.start()
    finally:
        os.umask(mask)

    assert len(harness.chowned) == 2
    assert harness.chowned[1] == (
        os.stat(second.key_file).st_ino, ENGINE_UID, ENGINE_GID)
    # Each time a regular file of mode 0600 with one name.
    assert seen == [(True, 0o600, 1)] * 2
    assert by_path == []


def test_with_a_run_as_user_the_engine_runs_as_it_and_owns_its_files(
        harness, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    environ = {"PATH": "/usr/bin",
               "COMPONENT_WORK_PATH": str(tmp_path / "work")}
    # The engine's directory belongs to that user: it passes.
    process = harness.process(
        environ=environ, engine_user=(1000, 1001),
        lstat=lstat_of({WORKING_DIRECTORY: (stat.S_IFDIR | 0o755, 1000)}))

    process.start()

    # One owner is set, the key file's, through its descriptor. The state
    # directory and the CUDA cache directory are the repair's to give,
    # and the log file stays the backend's: one of its threads writes it.
    assert harness.chowned == [
        (os.stat(process.key_file).st_ino, 1000, 1001)]
    options = harness.popen.calls[0][1]
    assert options["user"] == 1000
    assert options["group"] == 1001
    assert options["extra_groups"] == []
    assert messages(caplog, logging.WARNING) == []


def test_an_owner_that_cannot_be_set_fails_the_start(harness):
    def fchown(descriptor, uid, gid):
        raise PermissionError(1, "Operation not permitted")

    process = harness.process(fchown=fchown)

    with pytest.raises(EngineStartError) as raised:
        process.start()

    assert raised.value.category == ENGINE_START_FAILED
    assert raised.value.reason == (
        "engine-start-failed: the engine's state directory, key file and "
        "CUDA cache directory could not be prepared: [Errno 1] Operation "
        "not permitted")
    assert harness.popen.calls == []


def test_a_backend_that_may_not_switch_users_starts_no_engine(harness):
    """A backend that is not root cannot start a child as the engine's
    user. The start fails, and no child is started as another user."""
    harness.script(raises=PermissionError(1, "Operation not permitted"))
    process = harness.process()

    with pytest.raises(EngineStartError) as raised:
        process.start()

    assert raised.value.reason == (
        "engine-start-failed: the engine could not be started: [Errno 1] "
        "Operation not permitted")
    # The one attempt was as the engine's user.
    (_, options), = harness.popen.calls
    assert (options["user"], options["group"], options["extra_groups"]) == (
        ENGINE_UID, ENGINE_GID, [])
    assert harness.popen.children == []
    assert not process.is_running


# ---------------------------------------------------------------------------
# The /props read
# ---------------------------------------------------------------------------


def test_the_capabilities_of_the_chat_template_are_kept_and_logged(
        harness, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    process = harness.process()

    process.start()

    assert process.capabilities == TemplateCapabilities(
        supports_reasoning_effort=True,
        reasoning_effort_levels=("low", "high", "xhigh"))
    assert ("llama.cpp model model-a: chat template reasoning capabilities "
            "supports_reasoning_effort=true levels=low,high,xhigh"
            ) in messages(caplog, logging.INFO)
    # One read, with the key.
    request, = harness.child.engine.requests_to("/props")
    assert request.method == "GET"
    assert request.headers["authorization"] == "Bearer " + process.api_key
    assert messages(caplog, logging.WARNING) == []


def test_a_template_without_reasoning_effort_is_kept_as_such(harness, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    harness.script(props={"chat_template_caps": {
        "supports_reasoning_effort": False, "reasoning_effort_levels": [],
        "supports_tools": True}})
    process = harness.process()

    process.start()

    assert process.capabilities == TemplateCapabilities(False, ())
    assert ("llama.cpp model model-a: chat template reasoning capabilities "
            "supports_reasoning_effort=false levels="
            ) in messages(caplog, logging.INFO)


@pytest.mark.parametrize("props, cause", [
    (Json({"error": {"message": "boom"}}, 500), "status 500"),
    (Raw(b"<html>not JSON</html>", content_type="text/html"), ""),
    (Close(), ""),
    ([1, 2], "no chat_template_caps object"),
    ({}, "no chat_template_caps object"),
    ({"chat_template_caps": None}, "no chat_template_caps object"),
    ({"chat_template_caps": ["supports_reasoning_effort"]},
     "no chat_template_caps object"),
    ({"chat_template_caps": {"reasoning_effort_levels": ["low"]}},
     "supports_reasoning_effort is not a boolean"),
    ({"chat_template_caps": {"supports_reasoning_effort": "true",
                             "reasoning_effort_levels": ["low"]}},
     "supports_reasoning_effort is not a boolean"),
    ({"chat_template_caps": {"supports_reasoning_effort": 1,
                             "reasoning_effort_levels": ["low"]}},
     "supports_reasoning_effort is not a boolean"),
    ({"chat_template_caps": {"supports_reasoning_effort": True}},
     "reasoning_effort_levels is not a list of strings"),
    ({"chat_template_caps": {"supports_reasoning_effort": True,
                             "reasoning_effort_levels": "low,high"}},
     "reasoning_effort_levels is not a list of strings"),
    ({"chat_template_caps": {"supports_reasoning_effort": True,
                             "reasoning_effort_levels": ["low", 3]}},
     "reasoning_effort_levels is not a list of strings"),
])
def test_a_failed_or_malformed_props_answer_leaves_the_capabilities_unknown(
        harness, caplog, props, cause):
    caplog.set_level(logging.INFO, logger=LOGGER)
    harness.script(props=props)
    process = harness.process(
        engine_user=(1000, 1001),
        fchown=lambda descriptor, uid, gid: None)

    process.start()

    # The start goes on, with one warning and the line that says so.
    assert process.is_running
    assert process.capabilities is None
    warning, = messages(caplog, logging.WARNING)
    assert warning.startswith(
        "llama.cpp model model-a: the chat template's reasoning "
        "capabilities could not be read from the engine's /props: ")
    assert cause in warning
    assert process.api_key not in warning
    assert ("llama.cpp model model-a: chat template reasoning capabilities "
            "unknown") in messages(caplog, logging.INFO)
    assert len(harness.child.engine.requests_to("/props")) == 1


def test_the_props_read_has_10_s_and_carries_the_key(session):
    session.answers[:] = [200, 404]

    assert default_props_reader(8912, "the-key") == DEFAULT_PROPS
    with pytest.raises(ValueError) as raised:
        default_props_reader(8912, "the-key")

    assert "status 404" in str(raised.value)
    assert session.calls == [(
        "http://127.0.0.1:8912/props",
        {"headers": {"Authorization": "Bearer the-key"}, "timeout": 10.0},
        False)] * 2


# ---------------------------------------------------------------------------
# The working directory
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("results, named", [
    # the directory is a symbolic link
    ({WORKING_DIRECTORY: (stat.S_IFLNK | 0o777, 0)},
     WORKING_DIRECTORY + " is a symbolic link (owner uid 0, mode 0o777)"),
    # it belongs to another user
    ({WORKING_DIRECTORY: (stat.S_IFDIR | 0o755, 1234)},
     WORKING_DIRECTORY + " is owned by a user other than root and the "
     "engine's user"),
    # its group can write it
    ({WORKING_DIRECTORY: (stat.S_IFDIR | 0o775, 0)},
     WORKING_DIRECTORY + " can be written by its group or by others (owner "
     "uid 0, mode 0o775)"),
    # everyone can write one of its parents
    ({"/opt/dda": (stat.S_IFDIR | 0o777, 0)},
     "/opt/dda can be written by its group or by others (owner uid 0, mode "
     "0o777)"),
    # a parent cannot be read
    ({"/opt/dda": FileNotFoundError(2, "No such file or directory")},
     "could not be examined: /opt/dda: [Errno 2] No such file or directory"),
    ({"/opt": PermissionError(13, "Permission denied")},
     "could not be examined: /opt: [Errno 13] Permission denied"),
    ({"/": OSError()}, "could not be examined: /: OSError"),
])
def test_a_refused_or_unreadable_working_directory_starts_no_child(
        harness, results, named):
    process = harness.process(lstat=lstat_of(results))

    with pytest.raises(EngineStartError) as raised:
        process.start()

    reason = raised.value.reason
    assert reason.startswith(
        "engine-start-failed: the engine's working directory "
        + WORKING_DIRECTORY + " ")
    assert named in reason
    assert harness.popen.calls == []
    assert not os.path.exists(process.key_file)
    assert not process.is_running


def test_the_directories_of_the_engines_user_pass(harness):
    """The directory and its parents must belong to root or to the user
    the engine runs as. Here all of them are that user's."""
    own = (stat.S_IFDIR | 0o755, 1000)
    chain = [WORKING_DIRECTORY, "/opt/dda/llama.cpp", "/opt/dda", "/opt", "/"]
    process = harness.process(
        engine_user=(1000, 1001),
        lstat=lstat_of({path: own for path in chain}))

    process.start()

    assert harness.popen.calls[0][1]["cwd"] == WORKING_DIRECTORY


def test_the_directories_of_another_user_are_refused(harness):
    """With the engine's user of a device, whose ids are the default."""
    other = (stat.S_IFDIR | 0o755, ENGINE_UID + 4321)
    chain = [WORKING_DIRECTORY, "/opt/dda/llama.cpp", "/opt/dda", "/opt", "/"]
    process = harness.process(lstat=lstat_of({path: other for path in chain}))

    with pytest.raises(EngineStartError) as raised:
        process.start()

    assert "engine's user, uid {0} (owner uid {1}, ".format(
        ENGINE_UID, ENGINE_UID + 4321) in raised.value.reason
    assert harness.popen.calls == []
    assert harness.chowned == []


def test_with_a_run_as_user_the_backends_own_directories_are_refused(harness):
    """The directory must belong to root or to the user the engine runs
    as, which is not the backend's."""
    backend = os.geteuid() or 4321
    process = harness.process(
        engine_user=(backend + 1, 1001),
        lstat=lstat_of({"/opt/dda": (stat.S_IFDIR | 0o755, backend)}))

    with pytest.raises(EngineStartError) as raised:
        process.start()

    assert "/opt/dda is owned by a user other than root" in raised.value.reason
    assert harness.popen.calls == []


def test_the_directory_of_another_engine_binary_is_the_one_examined(harness):
    read = []

    def lstat(path):
        read.append(path)
        return types.SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)

    process = harness.process(
        lstat=lstat, server_bin="/usr/local/llama/bin/llama-server")

    process.start()

    assert read == ["/usr/local/llama/bin", "/usr/local/llama", "/usr/local",
                    "/usr", "/"]
    argv, options = harness.popen.calls[0]
    assert options["cwd"] == "/usr/local/llama/bin"
    assert argv[0] == "/usr/local/llama/bin/llama-server"


# ---------------------------------------------------------------------------
# The engine's output
# ---------------------------------------------------------------------------


def _log_lines(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read().splitlines()


def test_the_output_goes_to_the_models_log_file_and_the_last_50_lines_stay(
        harness, tmp_path):
    work = tmp_path / "work"
    process = harness.process(
        environ={"PATH": "/usr/bin", "COMPONENT_WORK_PATH": str(work)})
    process.start()
    child = harness.child

    for number in range(60):
        child.print("line {0}".format(number))
    child.print("caf\u00e9 100% \u2713")
    assert wait_for(lambda: process.log_tail()[-1:] == ["caf\u00e9 100% \u2713"])

    assert process.log_tail() == (
        ["line {0}".format(number) for number in range(11, 60)]
        + ["caf\u00e9 100% \u2713"])
    process.stop()
    log_file = str(work / "logs" / "llamacpp-model-a.log")
    assert wait_for(lambda: len(_log_lines(log_file)) == 61)
    lines = _log_lines(log_file)
    for number in range(60):
        assert lines[number].endswith("Z line {0}".format(number))
    assert lines[60].endswith("Z caf\u00e9 100% \u2713")
    # Each line carries the time it was read, in UTC.
    assert lines[0][:2] == "20" and lines[0][10] == "T"


def test_the_log_is_three_files_of_10_mib_at_most(
        harness, tmp_path, monkeypatch):
    assert engine_process.ENGINE_LOG_MAX_BYTES == 10 * 1024 * 1024
    assert engine_process.ENGINE_LOG_FILES == 3
    assert engine_process.LOG_TAIL_LINES == 50
    # With a small limit, to see the rotation.
    monkeypatch.setattr(engine_process, "ENGINE_LOG_MAX_BYTES", 400)
    work = tmp_path / "work"
    process = harness.process(log_dir=str(work / "logs"))
    process.start()

    for number in range(100):
        harness.child.print("line {0:03d} ".format(number) + "x" * 40)
    assert wait_for(lambda: process.log_tail()[-1:] == ["line 099 " + "x" * 40])
    process.stop()
    newest_file = str(work / "logs" / "llamacpp-model-a.log")
    assert wait_for(lambda: _log_lines(newest_file)[-1:] != []
                    and _log_lines(newest_file)[-1].endswith(
                        "line 099 " + "x" * 40))

    assert sorted(os.listdir(str(work / "logs"))) == [
        "llamacpp-model-a.log", "llamacpp-model-a.log.1",
        "llamacpp-model-a.log.2"]
    for name in os.listdir(str(work / "logs")):
        assert os.path.getsize(str(work / "logs" / name)) <= 400
    newest = _log_lines(str(work / "logs" / "llamacpp-model-a.log"))
    assert newest[-1].endswith("line 099 " + "x" * 40)


def test_outside_a_component_the_output_is_kept_in_memory_only(
        harness, tmp_path):
    process = harness.process(environ={"PATH": "/usr/bin"})
    process.start()

    harness.child.print("hello")

    assert process.log_dir is None
    assert wait_for(lambda: process.log_tail() == ["hello"])
    assert not (tmp_path / "logs").exists()


def test_a_log_directory_that_cannot_be_used_does_not_fail_the_start(
        harness, tmp_path, caplog):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the log directory should be")
    process = harness.process(log_dir=str(blocker / "logs"))

    process.start()
    harness.child.print("hello")

    assert process.is_running
    assert wait_for(lambda: process.log_tail() == ["hello"])
    assert any("could not be opened" in message
               for message in messages(caplog, logging.WARNING))


def test_a_line_without_an_end_is_kept_in_pieces(harness):
    process = harness.process()
    process.start()

    harness.child.print("y" * 20000)

    assert wait_for(lambda: sum(map(len, process.log_tail())) == 20000)
    assert max(map(len, process.log_tail())) == 8192
