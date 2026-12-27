#  Copyright 2026 Amazon Web Services, Inc.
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
"""``dda_triton.stub_reload``: the LocalServer loads a model again by itself
after Triton's Python backend ended its stub process
(triton-python-stub-clock-step-crash, design "Loading a model again").

Nothing here starts Triton. The client is a fake with the three calls the
reloader makes (``index_states``, ``stop_triton_model``,
``start_triton_model``), the clock and the run activity are fakes, and the
reload thread never runs: ``ensure_thread`` is replaced and ``tick()`` is
called. The model locks are real ``flock`` files in a temporary directory;
the exclusive holder is another process. ``TRITON_NATIVE_LOCK`` is the
backend's own, and a second thread asks whether it is held.

The texts of the reports are the lines that the reproduction
(``test/backend-test/triton_clock_step``) printed with both patched Python
backends, and the line of a device's log for an ensemble.

_Requirements: 2.4, 2.5, 3.4, 3.5_
"""
import logging
import os
import re
import sys
import threading
import types

import pytest

from dda_triton import load_tracker, model_locks, stub_reload
from dda_triton.native_calls import TRITON_NATIVE_LOCK
from dda_triton.stub_reload import (
    StubReloader,
    StubReport,
    component_for,
    stub_model,
    stub_report,
)
from triton_cleanup_wedge.fakes import LockHolder
from utils import run_activity

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
PATCHES = os.path.join(REPO, "src", "edgemlsdk", "patches")
SDK_REQUEST = os.path.join(REPO, "src", "edgemlsdk", "src", "src", "mlops", "triton",
                           "triton_cpu_request.cpp")

M = "model-a"
STEPS = (M, "base_" + M, "marshal_" + M)
FILE = "triton_cpu_request.cpp"
PREFIX = "Error in triton server: (TRITONSERVER_ERROR_NOT_FOUND) "
ENDED = " It was ended when it stopped answering; the model has to be loaded again."
#: python_backend r25.11 (Triton 2.63.0), a model that is no ensemble.
R2511_REPORT = PREFIX + "Stub process 'slow_0_0' is not healthy."
R2511_REFUSAL = R2511_REPORT + ENDED
#: python_backend r24.04 (Triton 2.45.0) wraps every such error.
R2404_REPORT = (PREFIX + "Failed to process the request(s) for model instance 'slow_0_0', "
                "message: Stub process 'slow_0_0' is not healthy.")
R2404_REFUSAL = R2404_REPORT + ENDED
#: An ensemble, as a device's log has it: the stub is the one of a step.
ENSEMBLE_REPORT = (PREFIX + "in ensemble 'model-a', Stub process 'base_model-a_0_0' is not "
                   "healthy.")
ENSEMBLE_REFUSAL = ENSEMBLE_REPORT + ENDED
REPORT = StubReport("model-a", "base_model-a_0_0", ENSEMBLE_REPORT)


def native_lock_is_held():
    """Whether a thread holds ``TRITON_NATIVE_LOCK``, asked from another
    thread: the lock is re-entrant, so its holder could always take it."""
    answer = []

    def ask():
        free = TRITON_NATIVE_LOCK.acquire(blocking=False)
        if free:
            TRITON_NATIVE_LOCK.release()
        answer.append(not free)

    thread = threading.Thread(target=ask)
    thread.start()
    thread.join()
    return answer[0]


class Client:
    """What the reloader calls of ``TritonEdgeClient``."""

    def __init__(self, tmp_path, index=None):
        self.model_dir = str(tmp_path / "triton_model_repo")
        self.index = dict(index if index is not None else {name: "READY" for name in STEPS})
        self.stops, self.starts, self.reads = [], [], 0
        self.stop_raises = self.start_raises = self.index_raises = None
        #: Whether TRITON_NATIVE_LOCK was held at each stop and each start.
        self.stops_locked, self.starts_locked = [], []

    def index_states(self):
        self.reads += 1
        if self.index_raises is not None:
            raise self.index_raises
        return {name: (value if isinstance(value, tuple) else (value, None))
                for name, value in self.index.items()}

    def stop_triton_model(self, model_id):
        self.stops.append(model_id)
        self.stops_locked.append(native_lock_is_held())
        if self.stop_raises is not None:
            raise self.stop_raises

    def start_triton_model(self, model_id):
        self.starts.append(model_id)
        self.starts_locked.append(native_lock_is_held())
        if self.start_raises is not None:
            raise self.start_raises

    def set(self, state, names=STEPS):
        for name in names:
            self.index[name] = state


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Activity:
    def __init__(self):
        self.state = run_activity.STATE_IDLE
        self.raises = None

    def __call__(self):
        if self.raises is not None:
            raise self.raises
        return self.state


@pytest.fixture(autouse=True)
def no_thread(monkeypatch):
    stub_reload._reset_for_tests()
    started = []
    monkeypatch.setattr(stub_reload, "ensure_thread", lambda: started.append(1))
    yield started
    stub_reload._reset_for_tests()


@pytest.fixture
def client(tmp_path):
    return Client(tmp_path)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def activity():
    return Activity()


@pytest.fixture
def reloader(client, clock, activity):
    reloader = StubReloader(client=lambda: client, clock=clock, activity=activity)
    yield reloader
    reloader._reset()


@pytest.fixture
def lines(caplog):
    """The reloader's log lines at INFO and above, as (level, text)."""
    caplog.set_level(logging.DEBUG, logger="dda_triton.stub_reload")

    def read():
        return [(record.levelname, record.getMessage()) for record in caplog.records
                if record.name == "dda_triton.stub_reload" and record.levelno >= logging.INFO]
    return read


def lock_is_free(client, name=M):
    """Whether no one holds the model's lock, probed with a descriptor of
    its own (``flock`` is per open file, also inside one process)."""
    try:
        model_locks.acquire(name, exclusive=True, timeout_s=0,
                            lock_dir=model_locks.lock_dir_for(client.model_dir)).release()
        return True
    except model_locks.LockTimeout:
        return False


def reload_once(reloader, client, clock, report=REPORT):
    """One whole reload: the report, the unload, the load, READY."""
    client.set("READY")
    reloader.request(report)
    reloader.tick()
    client.set(("UNAVAILABLE", None))
    clock.advance(1)
    reloader.tick()
    client.set("READY")
    clock.advance(1)
    assert reloader.tick() is False


# ------------------------------------------------------------------ the signal

@pytest.mark.parametrize("text, ensemble, instance", [
    (R2511_REPORT, None, "slow_0_0"),
    (R2511_REFUSAL, None, "slow_0_0"),
    (R2404_REPORT, None, "slow_0_0"),
    (R2404_REFUSAL, None, "slow_0_0"),
    (ENSEMBLE_REPORT, "model-a", "base_model-a_0_0"),
    (ENSEMBLE_REFUSAL, "model-a", "base_model-a_0_0"),
    (PREFIX + "in ensemble 'model-a', Failed to process the request(s) for model instance "
     "'base_model-a_0_0', message: Stub process 'base_model-a_0_0' is not healthy.",
     "model-a", "base_model-a_0_0"),
    (PREFIX + "Failed to process the request(s) for model instance 'slow_0_0', message: "
     "Failed to obtain the health mutex.", None, "slow_0_0"),
    # What SendMessageToStub says, in both backends, without the name.
    (PREFIX + "Failed to process the request(s) for model instance 'slow_0_0', message: "
     "Stub process is not healthy.", None, "slow_0_0"),
    # r25.11 names no instance with this text; the refusal of the next
    # request does.
    (PREFIX + "Failed to obtain the health mutex.", None, None),
    (PREFIX + "in ensemble 'model-a', Failed to obtain the health mutex.", "model-a", None),
])
def test_stub_report_takes_the_report_and_the_refusal_of_both_backends(text, ensemble, instance):
    report = stub_report(FILE, text)
    assert report == StubReport(ensemble, instance, text)
    # The native side may hand over a path.
    assert stub_report("/build/src/mlops/triton/" + FILE, "  " + text + "\n") == report


@pytest.mark.parametrize("message_file, text", [
    # A load that fails with the same words is traced from another file.
    ("triton_server.cpp", R2511_REPORT),
    ("triton_server.cpp", "Model slow failed to load, marked UNAVAILABLE: Stub process "
                          "'slow_0_0' is not healthy."),
    (FILE, PREFIX + "Failed to retrieve the response error."),
    (FILE, PREFIX + "in ensemble 'model-a', [request id: 1] input size does not match"),
    # The error of a model's own code is traced from the same line. Its words
    # are the model's: an exception, as the stub of each backend wraps it,
    # and the text of an error that a model sets on its response.
    (FILE, PREFIX + "in ensemble 'model-a', Failed to process the request(s) for model "
                    "'base_model-a_0_0', message: RuntimeError: the upstream service is not "
                    "healthy\n\nAt:\n  /aws_dda/dda_triton/triton_model_repo/base_model-a/1/"
                    "model.py(41): execute\n"),
    (FILE, PREFIX + "Failed to process the request(s) for model 'slow_0_0', message: "
                    "ValueError: camera 'cam-1' is not healthy"),
    (FILE, PREFIX + "in ensemble 'model-a', the upstream service is not healthy"),
    (FILE, PREFIX + "in ensemble 'model-a', the camera's stub process is not healthy."),
    (FILE, PREFIX + "is not healthy"),
    (FILE, ""),
    (FILE, None),
    (None, R2511_REPORT),
    (None, None),
])
def test_stub_report_takes_no_other_trace(message_file, text):
    assert stub_report(message_file, text) is None


INDEX = ("slow", "model-a", "base_model-a", "marshal_model-a", "model-a-v2", "base_model-a-v2",
         "marshal_model-a-v2")


@pytest.mark.parametrize("report, component", [
    # The ensemble is the model that the workflow asked for.
    (StubReport("model-a", "base_model-a-v2_0_0", ""), "model-a"),
    (StubReport(None, "slow_0_0", ""), "slow"),
    (StubReport(None, "slow_0", ""), "slow"),
    (StubReport(None, "base_model-a_0", ""), "model-a"),
    (StubReport(None, "marshal_model-a_0_0", ""), "model-a"),
    # The longest model name that the instance name begins with.
    (StubReport(None, "base_model-a-v2_0_0", ""), "model-a-v2"),
    # An ensemble that the index does not know: the instance decides.
    (StubReport("gone", "slow_0_0", ""), "slow"),
    (StubReport(None, "other_0_0", ""), None),
    (StubReport(None, "slow", ""), None),
    (StubReport(None, "slow_0_0_0", ""), None),
    (StubReport(None, "slow_x", ""), None),
    (StubReport("gone", None, ""), None),
    (StubReport(None, None, ""), None),
])
def test_component_for_names_the_model_to_load_again(report, component):
    assert component_for(report, INDEX) == component


def test_component_for_gives_none_for_a_step_whose_model_is_not_in_the_index():
    assert component_for(StubReport(None, "base_model-b_0_0", ""), ("base_model-b",)) is None


@pytest.mark.parametrize("instance, model", [
    ("slow_0_0", "slow"),
    ("base_model-a_0_0", "base_model-a"),
    ("base_model-a-v2_0", "base_model-a-v2"),
    ("other_0_0", None),
    (None, None),
])
def test_stub_model_names_the_model_of_the_stub(instance, model):
    assert stub_model(StubReport("model-a", instance, ""), INDEX) == model


# ------------------------------------------------------------------ the reload

def test_a_report_for_a_ready_model_unloads_it_and_loads_it_again(
        reloader, client, clock, lines, no_thread):
    assert reloader.tick() is False and client.reads == 0  # no work, no index read

    reloader.request(REPORT)
    assert no_thread == [1]
    assert (client.stops, client.starts) == ([], [])  # the hand-over calls nothing
    assert reloader.tick() is True
    assert (client.stops, client.starts) == ([M], [])
    assert lines() == [("WARNING", (
        "Triton model model-a: the stub process of instance base_model-a_0_0 was ended (" +
        ENSEMBLE_REPORT + "). Loading the model again: automatic reload 1 of at most 3 in an "
        "hour"))]
    # The model's lock is held shared from the unload on.
    assert not lock_is_free(client)

    # Reports in between, of the runs that fail meanwhile, change nothing:
    # neither while the index still shows the model READY ...
    reloader.request(StubReport("model-a", "base_model-a_0_0", ENSEMBLE_REFUSAL))
    assert reloader.tick() is True
    assert client.stops == [M]
    # ... nor once it shows the unload.
    client.set("UNLOADING")
    clock.advance(1)
    reloader.request(StubReport("model-a", "base_model-a_0_0", ENSEMBLE_REFUSAL))
    assert reloader.tick() is True
    # The ensemble is unloaded and a step with a stub of its own is not yet:
    # no load.
    client.set(("UNAVAILABLE", None), names=(M, "base_" + M))
    clock.advance(1)
    assert reloader.tick() is True
    assert (client.stops, client.starts) == ([M], [])
    assert not lock_is_free(client)

    client.set(("UNAVAILABLE", None))
    clock.advance(1)
    assert reloader.tick() is True
    assert (client.stops, client.starts) == ([M], [M])
    assert lines()[1:] == [("INFO", "Triton model model-a is unloaded after its stub was ended; "
                                    "its load is requested")]
    # From the load request on the lock is the load's (load_tracker).
    assert lock_is_free(client)

    # The index shows the state of before until the SDK starts the load.
    clock.advance(1)
    assert reloader.tick() is True
    client.set("LOADING")
    clock.advance(1)
    assert reloader.tick() is True
    client.set("READY")
    clock.advance(2)
    assert reloader.tick() is False
    assert lines()[2:] == [("INFO", "Triton model model-a is READY again 7.0s after its stub "
                                    "was ended")]
    assert (client.stops, client.starts) == ([M], [M])
    assert reloader.tick() is False


def test_a_model_that_is_no_ensemble_is_loaded_again_by_its_instance_name(
        tmp_path, clock, activity, lines):
    client = Client(tmp_path, {"slow": "READY"})
    reloader = StubReloader(client=lambda: client, clock=clock, activity=activity)
    reloader.request(stub_report(FILE, R2404_REFUSAL))
    reloader.tick()
    assert client.stops == ["slow"]
    client.set(("UNAVAILABLE", None), names=("slow",))
    reloader.tick()
    assert client.starts == ["slow"]
    client.set("READY", names=("slow",))
    assert reloader.tick() is False
    assert [level for level, _text in lines()] == ["WARNING", "INFO", "INFO"]


def test_no_reload_for_a_model_that_is_not_ready(reloader, client, lines):
    for state in ("LOADING", "UNLOADING", ("UNAVAILABLE", "load failed"), "UNKNOWN"):
        client.set(state)
        reloader.request(REPORT)
        assert reloader.tick() is False
    assert (client.stops, client.starts, lines()) == ([], [], [])
    assert lock_is_free(client)


def test_no_reload_for_a_report_that_names_no_model_of_the_index(reloader, client, lines):
    reloader.request(StubReport(None, "other_0_0", R2511_REPORT))
    reloader.request(stub_report(FILE, PREFIX + "Failed to obtain the health mutex."))
    assert reloader.tick() is False
    assert (client.stops, lines()) == ([], [])


def test_a_report_waits_while_self_heal_quiesces(reloader, client, activity, lines):
    activity.state = run_activity.STATE_QUIESCING
    reloader.request(REPORT)
    assert reloader.tick() is True
    assert reloader.tick() is True
    assert (client.stops, lines()) == ([], [])
    activity.state = run_activity.STATE_IDLE
    assert reloader.tick() is True
    assert client.stops == [M]


def test_a_report_is_dropped_when_self_heal_restarts_the_backend(
        reloader, client, activity, lines):
    activity.state = run_activity.STATE_RESTARTING
    for _ in range(3):
        reloader.request(REPORT)
        assert reloader.tick() is False
    assert client.stops == []
    assert lines() == [("INFO", (
        "Triton model model-a is not loaded again after its stub was ended: the LocalServer "
        "backend is restarting, and every model is loaded anew after that"))]


def test_the_fourth_report_within_the_hour_starts_no_reload(reloader, client, clock, lines):
    for _ in range(3):
        reload_once(reloader, client, clock)
        clock.advance(600)
    assert client.stops == [M, M, M]
    warnings = [text for level, text in lines() if level == "WARNING"]
    assert [re.search(r"automatic reload (\d) of at most 3 in an hour", text).group(1)
            for text in warnings] == ["1", "2", "3"]

    before = len(lines())
    for _ in range(3):
        reloader.request(StubReport("model-a", "base_model-a_0_0", ENSEMBLE_REFUSAL))
        assert reloader.tick() is False
    assert client.stops == [M, M, M]
    assert lines()[before:] == [("ERROR", (
        "The stub process of Triton model model-a was ended again (" + ENSEMBLE_REFUSAL + "). "
        "The model was loaded again 3 times in the last hour and is not loaded again by itself "
        "until one of those reloads is an hour old. Stop and start the model in the "
        "LocalServer, or restart the LocalServer backend."))]

    # The first reload is an hour old: one place is free.
    clock.advance(3600 - 3 * 602)
    reloader.request(REPORT)
    assert reloader.tick() is True
    assert client.stops == [M, M, M, M]
    assert "automatic reload 3 of at most 3 in an hour" in lines()[-1][1]


def test_no_reload_while_another_process_holds_the_lock_exclusive(
        reloader, client, lines, monkeypatch):
    # The conftest of test/backend-test sets PYTHONHOME for the test
    # process; a Python child does not start with it.
    monkeypatch.delenv("PYTHONHOME", raising=False)
    path = model_locks.lock_path(M, model_locks.lock_dir_for(client.model_dir))
    os.makedirs(os.path.dirname(path))
    with LockHolder(path, exclusive=True):
        for _ in range(2):
            reloader.request(REPORT)
            assert reloader.tick() is False
        assert client.stops == []
    assert lines() == [("INFO", (
        "Triton model model-a is not loaded again after its stub was ended: its repository "
        "entries are being removed or replaced, and its component loads it when it starts"))]
    # The holder is gone: the next report starts the reload.
    reloader.request(REPORT)
    assert reloader.tick() is True
    assert client.stops == [M]


def test_the_unload_is_requested_inside_the_native_lock(reloader, client, clock):
    # Both pipeline starts hold TRITON_NATIVE_LOCK while the SDK's element
    # reads the model's state and creates its request, and the SDK ends the
    # process when a request is created for a model that is unloading. So the
    # unload waits for a start that is under way. The load is not held in it.
    assert not native_lock_is_held()
    reload_once(reloader, client, clock)
    assert (client.stops, client.stops_locked) == ([M], [True])
    assert (client.starts, client.starts_locked) == ([M], [False])
    assert not native_lock_is_held()
    # An unload that raises leaves the lock free as well.
    clock.advance(1)
    client.stop_raises = RuntimeError("native unload failed")
    reloader.request(REPORT)
    assert reloader.tick() is False
    assert client.stops_locked == [True, True]
    assert not native_lock_is_held()


def test_the_reload_goes_on_without_a_lock_that_cannot_be_opened(reloader, client, tmp_path):
    (tmp_path / "locks").write_text("a file where the lock directory would be")
    reloader.request(REPORT)
    assert reloader.tick() is True
    assert client.stops == [M]


# ------------------------------------------------------------ when it does not help

def test_an_unload_that_raises_ends_the_reload(reloader, client, lines):
    client.stop_raises = RuntimeError("native unload failed")
    reloader.request(REPORT)
    assert reloader.tick() is False
    assert lines()[-1] == ("ERROR", (
        "Triton model model-a could not be unloaded to load it again after its stub was ended "
        "(native unload failed). Stop and start the model in the LocalServer, or restart the "
        "LocalServer backend."))
    assert lock_is_free(client)
    client.stop_raises = None
    reloader.request(REPORT)
    assert reloader.tick() is True
    assert client.stops == [M, M]


def test_a_refused_load_request_ends_the_reload(reloader, client, clock, lines):
    client.start_raises = load_tracker.ModelReleaseInProgress(M)
    reloader.request(REPORT)
    reloader.tick()
    client.set(("UNAVAILABLE", None))
    assert reloader.tick() is False
    assert client.starts == [M]
    assert lines()[-1] == ("ERROR", (
        "Triton model model-a was unloaded after its stub was ended, and its load could not be "
        "requested (the repository entries of model-a are being removed or replaced). Start "
        "the model in the LocalServer, or restart the LocalServer backend."))
    assert lock_is_free(client)
    client.start_raises = None
    reload_once(reloader, client, clock)
    assert (client.stops, client.starts) == ([M, M], [M, M])


def test_an_unload_that_does_not_end_ends_the_reload(reloader, client, clock, lines):
    reloader.request(REPORT)
    reloader.tick()
    client.set("UNLOADING", names=("marshal_" + M,))
    client.set(("UNAVAILABLE", None), names=(M, "base_" + M))
    clock.advance(119)
    assert reloader.tick() is True
    clock.advance(1)
    assert reloader.tick() is False
    assert client.starts == []
    assert lines()[-1] == ("ERROR", (
        "Triton model model-a did not unload within 120s after its stub was ended (still READY "
        "or UNLOADING: marshal_model-a), so it is not loaded again. Restart the LocalServer "
        "backend."))
    assert lock_is_free(client)
    reload_once(reloader, client, clock)
    assert client.stops == [M, M]


def test_the_model_whose_stub_was_ended_is_not_waited_for_longer_than_its_grace(
        reloader, client, clock, lines):
    # Triton 2.63.0 does not finish the unload of the model whose stub was
    # ended, shows it UNLOADING from then on, and loads it again all the same.
    reloader.request(REPORT)
    reloader.tick()
    client.set(("UNAVAILABLE", None), names=(M, "marshal_" + M))
    client.set("UNLOADING", names=("base_" + M,))
    for _ in range(4):
        clock.advance(1)
        assert reloader.tick() is True
    assert client.starts == []
    clock.advance(1)
    assert reloader.tick() is True
    assert client.starts == [M]
    assert lines()[-1] == ("INFO", (
        "Triton model model-a is unloaded after its stub was ended (base_model-a still shows "
        "UNLOADING, and its stub process is gone); its load is requested"))
    client.set("READY")
    clock.advance(1)
    assert reloader.tick() is False
    assert lines()[-1] == ("INFO", "Triton model model-a is READY again 6.0s after its stub "
                                   "was ended")


def test_a_model_that_is_no_ensemble_and_stays_unloading_is_loaded_after_the_grace(
        tmp_path, clock, activity):
    client = Client(tmp_path, {"slow": "READY"})
    reloader = StubReloader(client=lambda: client, clock=clock, activity=activity)
    reloader.request(stub_report(FILE, R2511_REFUSAL))
    reloader.tick()
    client.set("UNLOADING", names=("slow",))
    clock.advance(4.9)
    assert reloader.tick() is True
    assert client.starts == []
    clock.advance(0.1)
    assert reloader.tick() is True
    assert client.starts == ["slow"]


def test_a_report_that_names_no_instance_starts_no_reload_and_the_refusal_does(
        reloader, client, clock, lines):
    # r25.11 names no instance with "Failed to obtain the health mutex". For
    # an ensemble the reloader would then not know which step Triton 2.63.0
    # keeps UNLOADING, and would wait for it until it gives up.
    text = PREFIX + "in ensemble 'model-a', Failed to obtain the health mutex."
    for _ in range(2):
        reloader.request(stub_report(FILE, text))
        assert reloader.tick() is False
    assert (client.stops, lines()) == ([], [])
    assert lock_is_free(client)
    # The stub is ended all the same and Triton keeps the model READY, so the
    # next request is refused with the instance named.
    reloader.request(stub_report(FILE, ENSEMBLE_REFUSAL))
    assert reloader.tick() is True
    assert client.stops == [M]
    assert "the stub process of instance base_model-a_0_0 was ended" in lines()[0][1]
    client.set(("UNAVAILABLE", None), names=(M, "marshal_" + M))
    client.set("UNLOADING", names=("base_" + M,))
    clock.advance(5)
    assert reloader.tick() is True
    assert client.starts == [M]


def test_a_load_that_fails_ends_the_reload(reloader, client, clock, lines):
    reloader.request(REPORT)
    reloader.tick()
    client.set(("UNAVAILABLE", None))
    reloader.tick()
    client.set(("UNAVAILABLE", "stub process failed to start"), names=(M,))
    assert reloader.tick() is False
    assert lines()[-1] == ("ERROR", (
        "Triton model model-a did not load again after its stub was ended: stub process failed "
        "to start. Start the model in the LocalServer, or restart the LocalServer backend."))
    reload_once(reloader, client, clock)
    assert (client.stops, client.starts) == ([M, M], [M, M])


def test_a_load_that_does_not_end_is_left_to_the_watchdog(reloader, client, clock, lines):
    reloader.request(REPORT)
    reloader.tick()
    client.set(("UNAVAILABLE", None))
    reloader.tick()
    client.set("LOADING")
    clock.advance(599)
    assert reloader.tick() is True
    clock.advance(1)
    assert reloader.tick() is False
    assert lines()[-1] == ("WARNING", (
        "Triton model model-a is not READY 600s after its load was requested, which followed "
        "the end of its stub; the reloader no longer waits for it. The load watchdog reports a "
        "load that stalls."))
    reload_once(reloader, client, clock)
    assert (client.stops, client.starts) == ([M, M], [M, M])


def test_a_load_that_another_request_made_meanwhile_is_not_made_again(
        reloader, client, clock, lines):
    # The continuous workflow's model gate asks for a load of a model that it
    # sees UNAVAILABLE. When it asks before the steps have unloaded, the
    # reloader requests no second load and reports no unload that did not end.
    reloader.request(REPORT)
    reloader.tick()
    client.set("UNLOADING")
    reloader.tick()
    client.set("LOADING", names=(M,))
    assert reloader.tick() is True
    assert lines()[-1] == ("INFO", "Triton model model-a was unloaded after its stub was ended, "
                                   "and another request loads it")
    assert lock_is_free(client)
    client.set("READY")
    clock.advance(130)
    assert reloader.tick() is False
    assert client.starts == []
    assert lines()[-1][1].startswith("Triton model model-a is READY again ")


def test_an_index_that_cannot_be_read_keeps_the_report_and_the_time_limits(
        reloader, client, clock, lines):
    client.index_raises = RuntimeError("Triton returned an empty model index")
    reloader.request(REPORT)
    assert reloader.tick() is True
    assert client.stops == []
    client.index_raises = None
    assert reloader.tick() is True
    assert client.stops == [M]
    client.index_raises = RuntimeError("Triton returned an empty model index")
    clock.advance(120)
    assert reloader.tick() is False
    assert lines()[-1] == ("ERROR", (
        "Triton model model-a did not unload within 120s after its stub was ended, so it is "
        "not loaded again. Restart the LocalServer backend."))
    assert lock_is_free(client)


def test_an_unexpected_error_gives_the_reloads_up_and_keeps_the_thread(
        reloader, client, activity, lines):
    reloader.request(REPORT)
    reloader.tick()
    assert not lock_is_free(client)
    activity.raises = RuntimeError("unexpected")
    reloader.request(StubReport("slow", "slow_0_0", R2511_REPORT))
    client.index["slow"] = "READY"
    assert reloader.contained_tick() is False
    assert [level for level, _text in lines()] == ["WARNING", "ERROR"]
    assert lock_is_free(client)
    activity.raises = None
    assert reloader.tick() is False


# ------------------------------------------------------------- the hand-over

def test_note_trace_queues_and_calls_nothing_of_the_client(monkeypatch, clock, no_thread):
    def no_client():
        raise AssertionError("the hand-over called the client")

    reloader = StubReloader(client=no_client, clock=clock)
    monkeypatch.setattr(stub_reload, "_reloader", reloader)
    stub_reload.note_trace(FILE, ENSEMBLE_REPORT)
    stub_reload.note_trace(FILE, ENSEMBLE_REPORT)
    stub_reload.note_trace(FILE, ENSEMBLE_REFUSAL)
    stub_reload.note_trace("triton_server.cpp", ENSEMBLE_REPORT)
    assert list(reloader._pending) == [("model-a", "base_model-a_0_0")]
    assert reloader._pending[("model-a", "base_model-a_0_0")][0].text == ENSEMBLE_REPORT
    assert no_thread == [1, 1, 1]


@pytest.mark.parametrize("message_file, message", [
    (None, None), (b"triton_cpu_request.cpp", b"\xff is not healthy"), (0, 0),
    (FILE, object()), (FILE, "is not healthy" * 100000), (object(), FILE),
])
def test_note_trace_does_not_raise(message_file, message):
    stub_reload.note_trace(message_file, message)


def test_note_trace_does_not_raise_when_the_queue_does(monkeypatch):
    def broken(_report):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(stub_reload._reloader, "request", broken)
    stub_reload.note_trace(FILE, ENSEMBLE_REPORT)


def test_the_queue_of_reports_is_bounded(reloader):
    for number in range(stub_reload.PENDING_MAX + 10):
        reloader.request(StubReport(None, "model-%d_0_0" % number, R2511_REPORT))
    assert len(reloader._pending) == stub_reload.PENDING_MAX


@pytest.fixture
def listener(monkeypatch):
    """``utils.edgemlsdk_trace_listener`` imported with a stand-in for the
    on-device ``panorama.trace`` module."""
    trace = types.ModuleType("panorama.trace")

    class TraceLevel:
        class _Value:
            def __init__(self, value):
                self.value = value

        Error, Warning, Info, Verbose = _Value(0), _Value(1), _Value(2), _Value(3)

    class TraceListener:
        def __init__(self):
            pass

    trace.TraceLevel = TraceLevel
    trace.TraceListener = TraceListener
    panorama = types.ModuleType("panorama")
    panorama.trace = trace
    monkeypatch.setitem(sys.modules, "panorama", panorama)
    monkeypatch.setitem(sys.modules, "panorama.trace", trace)
    monkeypatch.delitem(sys.modules, "utils.edgemlsdk_trace_listener", raising=False)
    import utils.edgemlsdk_trace_listener as module
    yield module.EdgeMLSdkLoggingTraceListener(), TraceLevel
    sys.modules.pop("utils.edgemlsdk_trace_listener", None)


def test_the_listener_hands_an_error_trace_over_and_no_other(listener, monkeypatch):
    instance, levels = listener
    noted = []
    monkeypatch.setattr(stub_reload, "note_trace", lambda *args: noted.append(args))
    for level in (levels.Warning, levels.Info, levels.Verbose):
        instance.WriteMessage(level.value, 0, 400, FILE, ENSEMBLE_REPORT)
    assert noted == []
    instance.WriteMessage(levels.Error.value, 0, 400, FILE, ENSEMBLE_REPORT)
    assert noted == [(FILE, ENSEMBLE_REPORT)]


# ------------------------------------------------------------ the text contract

def _added_lines(patch_name):
    with open(os.path.join(PATCHES, patch_name), encoding="utf-8") as handle:
        return [line[1:] for line in handle.read().splitlines()
                if line.startswith("+") and not line.startswith("+++")]


@pytest.mark.parametrize("patch_name", [
    "edgeml-triton-python-backend-r24.04-clock-step.diff",
    "edgeml-triton-python-backend-r25.11.diff",
])
def test_both_patched_backends_refuse_with_the_text_that_is_taken(patch_name):
    added = _added_lines(patch_name)
    refusal = [line for line in added if "It was ended when it stopped answering" in line]
    assert len(refusal) == 1
    # The refusal goes on from the text of the report, behind the instance's
    # name, so that one rule takes both.
    assert "\"' is not healthy. It was ended when it stopped answering" in refusal[0]
    assert any('std::string("Stub process \'") + Name() +' in line for line in added)
    text = ("Stub process 'slow_0_0'" + refusal[0].strip().strip('"')[1:]).strip()
    assert stub_report(FILE, PREFIX + text) == StubReport(None, "slow_0_0", PREFIX + text)


def test_the_sdk_traces_the_error_of_an_inference_response_from_the_file_that_is_taken():
    assert os.path.basename(SDK_REQUEST) == stub_reload.TRACE_FILE
    with open(SDK_REQUEST, encoding="utf-8") as handle:
        source = handle.read()
    assert "CHECK_TRITON_RES(TRITONSERVER_InferenceResponseError(response));" in source
    # The macro traces Triton's text at level Error, from the file that
    # uses it.
    with open(os.path.join(os.path.dirname(SDK_REQUEST), "triton.h"), encoding="utf-8") as handle:
        header = handle.read()
    macro = header[header.index("#define CHECK_TRITON_RES(X)"):].split("\n\n")[0]
    assert 'TraceError("Error in triton server: (%s) %s"' in macro
    assert "TRITONSERVER_ErrorMessage(err)" in macro
