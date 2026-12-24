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
"""Property test for the reload of the staged models after a backend start.

**Feature: llamacpp-engine-support, Property 4: State machine and failure isolation**

**Validates: Requirements 8.1, 8.2, 8.5, 8.6**

The reload half of the property: for any outcomes of the loads after a
backend start, and any load and unload requests that arrive during the
reload's start delay, the reload requests nothing before the delay has
passed; then requests once, one at a time and in name order, each model
that is still ``STAGED``; requests no model that is ``LOADING``, ``READY``
or ``UNLOADED`` or is no longer staged; repeats exactly the loads that
ended ``preflight-refused:``, a load that ended so during the delay
included; and no model gets more than four attempts, a refusal during the
delay counted as the first.

The test runs the real manager with its real load worker and its real
reload thread on ``llamacpp_fakes.RuntimeHarness``. The reload's waits are
injected: a wait returns at once and moves the clock on, so no test waits
30 seconds, and what a model component or an operator does during a wait
is done inside it. Each engine is a fake child with an injected health
probe, so no engine runs and nothing listens, and the outcome of every
load is scripted: the engine is healthy, the preflight refuses, the
weights cannot be had, or the engine exits. ``Reference`` below is what
the design says the reload does. The manager must make the same requests
at the same times, write the same lines, and leave every model in the
same state.

The fixed cases hold the constants of the reload, the override of its
start delay, the reload's line, which the checks on a device read, what
the reload does with a model whose state changes between its snapshot and
the model's turn, and the reload's thread with its end at a shutdown.

Runs under ``--noconftest`` and needs pytest, Hypothesis, Requests and
httpx.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_property_reload.py \
        -q -p no:cacheprovider --noconftest
"""
import ast
import inspect
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from llamacpp_fakes import (
    DEFAULT_PROPS,
    GPU_UUID,
    ChildScript,
    RuntimeHarness,
    bound_ensure_files,
    repository_document,
    root_logger_kept,
    wait_until,
    weights_source,
)
from llamacpp_runtime import constants, weights
from llamacpp_runtime.engine_process import ENGINE_START_FAILED, EngineProcess
from llamacpp_runtime.gpu import Gpu, GpuListingError
from llamacpp_runtime.manager import (
    PREFLIGHT_REFUSED,
    PROGRESS_ENGINE,
    PROGRESS_QUEUED,
    REPOSITORY_INVALID,
    WEIGHTS_UNAVAILABLE,
)
from vllm_runtime import memory_budget as host_memory
from vllm_runtime.manager import ModelState

# The helper of the model components' scripts configures logging when it
# is imported, as it does on the host.
with root_logger_kept():
    from dda_triton import model_autostart_utils

LOGGER = "llamacpp_runtime.manager"
RELOAD_THREAD = "llamacpp-reload"
BACKEND_DIR = str(Path(constants.__file__).resolve().parent.parent)

#: The start delay and the waits between the passes on a device.
DELAY = constants.RELOAD_START_DELAY_S
BACKOFF = constants.RELOAD_RETRY_BACKOFF_SECONDS
#: The most attempts a model gets.
ATTEMPTS = len(BACKOFF) + 1

OVERRIDE = "LLAMACPP_RELOAD_START_DELAY_S"

#: The lines of the reload, as the checks on a device read them.
LINE = "llama.cpp reload: to load: {0}; to repeat: {1}; not requested: {2}"
NOT_REQUESTED = "llama.cpp reload: {0} is {1}; not requested"
NOT_STAGED = "llama.cpp reload: {0} is no longer staged; not requested"
REFUSED_AGAIN = (
    "llama.cpp reload: refused by the preflight: {0}; attempt {1} of 4 "
    "follows in {2} s")
EXHAUSTED = (
    "llama.cpp reload: {0} is still refused by the preflight after 4 "
    "attempts; the automatic retries are used up")
FAILED_LINE = (
    "llama.cpp reload: the reload failed and has ended; it requests no "
    "further load")

GPU = Gpu(index=0, uuid=GPU_UUID, name="Tesla PG500-216",
          memory_total_mib=32768, memory_used_mib=10, memory_free_mib=32484)
#: The same card with less free memory than a model with sizing values
#: needs: the runtime's overhead alone is 1,536 MiB.
BUSY_GPU = Gpu(index=0, uuid=GPU_UUID, name="Tesla PG500-216",
               memory_total_mib=32768, memory_used_mib=31470,
               memory_free_mib=1024)
GIB = 1024 ** 3

#: How a load ends, as a test scripts it: the engine is healthy; the
#: preflight refuses, because the GPUs cannot be listed or because the GPU
#: has too little free memory for a model with sizing values; the weights
#: cannot be had; the engine exits before it is healthy. ``hold`` is an
#: engine that is healthy once the test releases it.
READY, REFUSED, SHORT, WEIGHTS, ENGINE, HOLD = (
    "ready", "refused", "short", "weights", "engine", "hold")
#: What an engine prints that exits before it is healthy. The line is
#: part of the load's reason, whose category is what the reason starts
#: with: a reason that holds a category token elsewhere is not of that
#: category.
ENGINE_OUTPUT = (
    "main: error: unable to load model; preflight-refused: is not the "
    "category of this failure")

#: The state and the category token a load ends with.
ENDS = {
    READY: ("READY", None),
    HOLD: ("READY", None),
    REFUSED: ("FAILED", PREFLIGHT_REFUSED),
    SHORT: ("FAILED", PREFLIGHT_REFUSED),
    WEIGHTS: ("FAILED", WEIGHTS_UNAVAILABLE),
    ENGINE: ("FAILED", ENGINE_START_FAILED),
}


def listed(names):
    return ", ".join(names) or "nothing"


# ---------------------------------------------------------------------------
# The manager under test
# ---------------------------------------------------------------------------


class Waits:
    """The injected wait of a reload, and the clock it moves.

    A wait returns at once. ``now`` is the time the reload has waited so
    far, in seconds, and ``waited`` holds every wait. ``at[i]`` is called
    inside wait ``i``, before its time has passed: what a model component
    or an operator does during that wait. Wait ``ended_at`` answers that
    the shutdown ended it. ``clock`` is the manager's clock: the real one,
    moved on by the waits.
    """

    def __init__(self):
        self.now = 0.0
        self.waited = []
        self.at = {}
        self.ended_at = None
        self.inside = False
        self.thread = None
        self.reached = threading.Event()
        self.error = None

    def clock(self):
        return time.monotonic() + self.now

    def __call__(self, seconds):
        self.thread = threading.current_thread()
        self.reached.set()
        action = self.at.get(len(self.waited))
        if action is not None:
            self.inside = True
            try:
                action()
            except BaseException as error:  # noqa: BLE001 - for the test
                self.error = error
                raise
            finally:
                self.inside = False
        self.waited.append(seconds)
        self.now += seconds
        return len(self.waited) - 1 == self.ended_at


class _Lines(logging.Handler):
    """Collects the manager's log lines for a device, and releases the
    held engines when the reload has written its line, which it does
    right after its snapshot."""

    def __init__(self, device):
        super().__init__()
        self.device = device

    def emit(self, record):
        message = record.getMessage()
        self.device.log.append((record.levelname, message))
        if (message.startswith("llama.cpp reload: to load: ")
                and self.device.release_after_the_snapshot):
            self.device.release()


class Device:
    """The real manager on the fakes, with the outcome of every load
    scripted and the reload's waits injected.

    ``outcomes[name]`` holds how the next loads of a model end, in order;
    a load beyond the list ends ``READY``. ``attempts`` holds every load
    the load worker ran, as ``(name, outcome)``. ``requests`` holds every
    load the reload thread requested, as ``(seconds waited, name)``, and
    ``loading`` the models that were ``LOADING`` at each of them, the held
    ones left out. ``log`` holds the manager's lines as ``(level,
    message)``.

    A held engine (:meth:`hold`) is healthy once the reload has taken its
    snapshot: when it writes its line, requests its first load or ends.
    With ``release_after_the_snapshot`` false a test releases it itself.
    """

    def __init__(self, root, release_after_the_snapshot=True):
        self.waits = Waits()
        self.outcomes = {}
        self.attempts = []
        self.requests = []
        self.loading = []
        self.log = []
        self.holds = {}
        self.release_after_the_snapshot = release_after_the_snapshot
        self._released = False
        self._outcome = READY
        #: No load of a test needs a file from a source.
        self.source = weights_source()
        self._weights_step = bound_ensure_files(self.source)
        self.runtime = RuntimeHarness(
            root, ensure_files=self._ensure_files, clock=self.waits.clock)
        self.runtime.popen.default = ChildScript(engine=False)
        self.runtime.engine_options.update(
            clock=self.waits.clock, poll_interval_s=0.001,
            props_reader=lambda port, key: DEFAULT_PROPS)
        self.runtime.engine_class = self._engine
        self.runtime.gpus = self._list_gpus
        self.manager = self.runtime.manager
        self._request_load = self.manager.request_load
        self.manager.request_load = self._recording_request_load
        self._logger = logging.getLogger(LOGGER)
        self._handler, self._level = _Lines(self), self._logger.level
        self._logger.addHandler(self._handler)
        self._logger.setLevel(logging.INFO)

    # ------------------------------------------- the manager's injections

    def _ensure_files(self, spec, weights_dir, progress, cancel):
        """The weights step of a load, which is where a load begins: take
        the load's outcome from the model's script."""
        script = self.outcomes.get(spec.model_name)
        outcome = script.pop(0) if script else READY
        self.attempts.append((spec.model_name, outcome))
        self._outcome = outcome
        if outcome == WEIGHTS:
            raise weights.WeightsUnavailable(
                "the file {0}.gguf could not be downloaded: HTTP 404".format(
                    spec.model_name))
        return self._weights_step(spec, weights_dir, progress, cancel)

    def _list_gpus(self):
        if self._outcome == REFUSED:
            raise GpuListingError(
                "nvidia-smi could not be run: [Errno 2] No such file or "
                "directory: 'nvidia-smi'")
        return [BUSY_GPU if self._outcome == SHORT else GPU]

    def _engine(self, spec, weights_dir, gpu_uuid, on_exit, **options):
        name, outcome = spec.model_name, self._outcome
        scripts = options["popen"].by_model
        if outcome == ENGINE:
            scripts[name] = ChildScript(
                engine=False, exit_code=3, output=[ENGINE_OUTPUT])
        else:
            scripts.pop(name, None)
        hold = None
        if outcome == HOLD:
            hold = self.holds.setdefault(name, threading.Event())
            if self._released:
                hold.set()

        def healthy(port):
            return hold is None or hold.is_set()

        return EngineProcess(spec, weights_dir, gpu_uuid, on_exit,
                             health_probe=healthy, **options)

    def _recording_request_load(self, name):
        if (threading.current_thread().name == RELOAD_THREAD
                and not self.waits.inside):
            self.requests.append((self.waits.now, name))
            self.loading.append(sorted(
                other for other, status in self.manager.list_models().items()
                if status.state is ModelState.LOADING
                and other not in self.holds))
            if self.release_after_the_snapshot:
                self.release()
        return self._request_load(name)

    # ------------------------------------- what a component or a test does

    def stage(self, name, kind="staged"):
        """Stage a model as a model component does, in place of what the
        name was staged as: ``staged``, ``unloaded`` (with the marker of
        an explicit unload), ``invalid`` (a ``model.json`` that the parser
        rejects), ``sized`` (with sizing values) or ``absent``."""
        shutil.rmtree(os.path.join(self.runtime.model_dir, name),
                      ignore_errors=True)
        if kind == "absent":
            return
        document = None
        if kind == "invalid":
            document = "{not json"
        elif kind == "sized":
            # About 1,536 MiB on the GPU and 4 GiB on the host.
            document = repository_document(name, projector=False)
            document["sizing"] = {
                "gpu_weights_bytes": 11, "kv_bytes_per_token": 1,
                "host_resident_small_bytes": 0}
        self.runtime.stage(name, document=document)
        if kind == "unloaded":
            self.manager.unload(name)

    def load(self, name, settle=True):
        """A load request of a model component, and the wait until the
        load has ended."""
        status = self.manager.request_load(name)
        if settle:
            assert wait_until(lambda: self.state(name) != "LOADING")
        return status

    def unload(self, name):
        return self.manager.unload(name)

    def cleanup(self, name):
        """What a model component's cleanup does: the unload, and the
        staged directory removed."""
        self.manager.unload(name)
        self.stage(name, "absent")

    def remove(self, name):
        """Remove the model's staged directory by hand, with no unload."""
        self.stage(name, "absent")

    def hold(self, name):
        """A load request whose engine is not healthy until
        :meth:`release`: the model is ``LOADING`` meanwhile."""
        self.holds[name] = threading.Event()
        self.outcomes.setdefault(name, []).insert(0, HOLD)
        self.manager.request_load(name)
        assert wait_until(
            lambda: self.manager.state(name).reason == PROGRESS_ENGINE)

    def release(self, name=None):
        """Let the held engine of a model become healthy, or without a
        name every held engine, those of later loads included."""
        if name is None:
            self._released = True
        for held in ([name] if name is not None else list(self.holds)):
            self.holds.setdefault(held, threading.Event()).set()

    # -------------------------------------------------------- the reload

    def reload(self, timeout=10.0, **options):
        """Start the reload with the injected waits and return when its
        thread has ended."""
        self.manager.start_reload(wait=self.waits, **options)
        # The thread runs when the call returns, or has ended already.
        deadline = time.monotonic() + timeout
        for thread in reload_threads():
            thread.join(max(0.0, deadline - time.monotonic()))
        assert reload_threads() == [], "the reload did not end"
        assert self.waits.error is None, self.waits.error
        if self.release_after_the_snapshot:
            self.release()
        assert wait_until(lambda: not self.states_of("LOADING"))

    # ------------------------------------------------------ observations

    def state(self, name):
        return self.runtime.state(name)

    def states(self, names):
        """Each model's state, with the category token of a ``FAILED``
        reason."""
        found = {}
        for name in names:
            status = self.manager.state(name)
            detail = None
            if status.state is ModelState.FAILED:
                detail = status.reason.split(" ", 1)[0]
            found[name] = (status.state.value, detail)
        return found

    def states_of(self, state):
        return sorted(name for name, status
                      in self.manager.list_models().items()
                      if status.state.value == state)

    def reload_lines(self, level=None):
        """The lines of the reload, as ``(level, message)``, or the
        messages of one level."""
        found = [(name, message) for name, message in self.log
                 if message.startswith("llama.cpp reload: ")]
        if level is None:
            return found
        return [message for name, message in found if name == level]

    def close(self):
        try:
            self.release()
            self.runtime.close()
        finally:
            self._logger.removeHandler(self._handler)
            self._logger.setLevel(self._level)
        assert self.source.requests == []


@pytest.fixture
def device(tmp_path):
    device = Device(tmp_path)
    yield device
    device.close()


def reload_threads():
    return [thread for thread in threading.enumerate()
            if thread.name == RELOAD_THREAD]


# ---------------------------------------------------------------------------
# What the design says the reload does
# ---------------------------------------------------------------------------

NAMES = ("m0", "m1", "m2", "m3")


class Reference:
    """The states of the models, and what the reload does with them.

    A model's status is ``(state, detail)``: the tracked one, with the
    category token of a ``FAILED`` model, or the one its staged directory
    gives. Every load ends before the next event, but the held one.
    """

    def __init__(self, initial, outcomes):
        self.staged = {}        # name -> "valid", "invalid" or None
        self.marker = {}
        for name, kind in initial.items():
            self.staged[name] = {"absent": None, "invalid": "invalid"}.get(
                kind, "valid")
            self.marker[name] = kind == "unloaded"
        self.outcomes = {name: list(script)
                         for name, script in outcomes.items()}
        self.tracked = {}
        self.held = None
        self.attempts = []
        self.requests = []
        self.waits = []
        self.lines = []
        self.snapshot = {}
        self.to_load = []
        self.to_repeat = []

    def status(self, name):
        if name in self.tracked:
            return self.tracked[name]
        if self.staged[name] is None:
            return ("UNKNOWN", None)
        return ("UNLOADED", None) if self.marker[name] else ("STAGED", None)

    def queues(self, name):
        """Whether a load request for the model queues a load."""
        return (self.status(name)[0] not in ("LOADING", "READY")
                and self.staged[name] == "valid")

    def load(self, name, outcome=None):
        """A load request, and its load to the end."""
        if self.status(name)[0] in ("LOADING", "READY"):
            return
        if self.staged[name] is None:
            self.tracked.pop(name, None)
            return
        if self.staged[name] == "invalid":
            self.tracked[name] = ("FAILED", REPOSITORY_INVALID)
            return
        self.marker[name] = False
        if outcome is None:
            script = self.outcomes[name]
            outcome = script.pop(0) if script else READY
        self.attempts.append((name, outcome))
        self.tracked[name] = ENDS[outcome]

    def hold(self, name):
        """A load request whose engine is held: ``LOADING`` until the
        reload has written its line."""
        self.marker[name] = False
        self.attempts.append((name, HOLD))
        self.tracked[name] = ("LOADING", None)
        self.held = name

    def unload(self, name):
        self.tracked.pop(name, None)
        if self.staged[name] is not None:
            self.marker[name] = True

    def cleanup(self, name):
        self.tracked.pop(name, None)
        self.staged[name], self.marker[name] = None, False

    def stage(self, name):
        self.staged[name], self.marker[name] = "valid", False

    def _refused(self, name):
        return self.status(name) == ("FAILED", PREFLIGHT_REFUSED)

    def reload(self):
        """What the reload does once its start delay has passed."""
        self.snapshot = {name: self.status(name)[0] for name in NAMES}
        self.to_load = sorted(name for name in NAMES
                              if self.snapshot[name] == "STAGED")
        self.to_repeat = sorted(name for name in NAMES if self._refused(name))
        others = ["{0}={1}".format(name, self.snapshot[name])
                  for name in sorted(NAMES)
                  if self.snapshot[name] != "UNKNOWN"
                  and name not in self.to_load + self.to_repeat]
        self.lines.append(("INFO", LINE.format(
            listed(self.to_load), listed(self.to_repeat), listed(others))))
        if self.held is not None:
            self.tracked[self.held] = ("READY", None)
        seconds = DELAY
        self.waits.append(DELAY)

        # The first pass. A refusal that the snapshot found was that
        # model's first attempt.
        refused = list(self.to_repeat)
        for name in self.to_load:
            self.requests.append((seconds, name))
            self.load(name)
            if self._refused(name):
                refused.append(name)

        # The later passes, as long as a load is refused.
        for attempt, delay in enumerate(BACKOFF, start=2):
            refused = sorted(refused)
            if not refused:
                break
            self.lines.append(("WARNING", REFUSED_AGAIN.format(
                ", ".join(refused), attempt, delay)))
            self.waits.append(delay)
            seconds += delay
            again = []
            for name in refused:
                self.requests.append((seconds, name))
                self.load(name)
                if self._refused(name):
                    again.append(name)
            refused = again
        self.lines.extend(
            ("ERROR", EXHAUSTED.format(name)) for name in sorted(refused))

    def states(self):
        return {name: self.status(name) for name in NAMES}


# ---------------------------------------------------------------------------
# The property
# ---------------------------------------------------------------------------

initially = st.fixed_dictionaries({
    name: st.sampled_from(
        ("staged", "staged", "staged", "unloaded", "invalid", "absent"))
    for name in NAMES})
#: How the loads of each model end, in order: any outcomes, or a run of
#: one to eight refusals, after which the model loads. Refusals come more
#: often than chance brings them: they are what the reload repeats, and a
#: run of four or more uses its passes up.
scripts = st.fixed_dictionaries({
    name: st.one_of(
        st.lists(st.sampled_from(
            (READY, REFUSED, REFUSED, WEIGHTS, ENGINE)), max_size=7),
        st.integers(1, 8).map(lambda refusals: [REFUSED] * refusals))
    for name in NAMES})
#: What model components and operators do during the start delay.
events_during_the_delay = st.lists(
    st.tuples(st.sampled_from(("load", "load", "unload", "cleanup", "stage")),
              st.sampled_from(NAMES)),
    max_size=6)
#: A model whose load is requested last in the delay and is still under
#: way when the delay has passed.
loading_at_the_end = st.one_of(st.none(), st.sampled_from(NAMES))


@settings(deadline=None)
@given(initial=initially, outcomes=scripts, events=events_during_the_delay,
       held=loading_at_the_end)
def test_the_reload_loads_what_is_staged_and_repeats_what_was_refused(
        initial, outcomes, events, held):
    """**Feature: llamacpp-engine-support, Property 4: State machine and failure isolation**

    **Validates: Requirements 8.1, 8.2, 8.5, 8.6**

    For any outcomes of the loads after a backend start, and any load and
    unload requests during the reload's start delay: the reload requests
    nothing before the delay has passed; it then requests once, one at a
    time and in name order, each model that is still ``STAGED``; it
    requests no model that is ``LOADING``, ``READY`` or ``UNLOADED`` or
    is no longer staged; it repeats exactly the loads that ended
    ``preflight-refused:``, after 30, 120 and 480 seconds, a load that
    ended so during the delay included; and no model gets more than four
    attempts, a refusal during the delay counted as the first. A load
    that fails for another reason is not repeated, and the other models
    load all the same.
    """
    reference = Reference(initial, outcomes)
    with tempfile.TemporaryDirectory() as root:
        device = Device(root)
        try:
            for name in NAMES:
                device.stage(name, initial[name])
                device.outcomes[name] = list(outcomes[name])
            assert device.states(NAMES) == reference.states()

            def during_the_delay():
                # Nothing was requested when the delay began.
                assert device.attempts == [] and device.requests == []
                for action, name in events:
                    getattr(device, action)(name)
                    getattr(reference, action)(name)
                    assert device.states(NAMES) == reference.states(), (
                        action, name)
                if held is not None:
                    if reference.queues(held):
                        device.hold(held)
                        reference.hold(held)
                    else:
                        device.load(held)
                        reference.load(held)

            device.waits.at[0] = during_the_delay
            device.reload()
            reference.reload()

            # Nothing is requested before the delay has passed.
            assert device.waits.waited[0] == DELAY
            assert all(seconds >= DELAY for seconds, _ in device.requests)
            # Each model that was still STAGED is requested once in the
            # first pass, in name order, and one at a time.
            assert [name for seconds, name in device.requests
                    if seconds == DELAY] == reference.to_load
            assert all(others == [] for others in device.loading)
            # No model that was LOADING, READY or UNLOADED, or that was
            # not staged, is requested.
            requested = {name for _, name in device.requests}
            for name in NAMES:
                if reference.snapshot[name] in (
                        "LOADING", "READY", "UNLOADED", "UNKNOWN"):
                    assert name not in requested
            # Exactly the loads that the preflight refused are repeated,
            # each after the wait of its pass.
            assert device.requests == reference.requests
            assert device.waits.waited == reference.waits
            # No model gets more than four attempts, a refusal during the
            # delay counted as the first.
            for name in NAMES:
                attempts = len([1 for _, requested_name in device.requests
                                if requested_name == name])
                assert attempts + (name in reference.to_repeat) <= ATTEMPTS
            # Every request was one load, the lines are the design's, and
            # every model is in the state its last load left it in.
            assert device.attempts == reference.attempts
            assert device.reload_lines() == reference.lines
            assert device.states(NAMES) == reference.states()
        finally:
            device.close()


# ---------------------------------------------------------------------------
# The constants of the reload
# ---------------------------------------------------------------------------


def constant_expression(name):
    """The expression a constant is given in the source of the runtime's
    constants."""
    tree = ast.parse(Path(constants.__file__).read_text(encoding="utf-8"))
    [assignment] = [node for node in tree.body
                    if isinstance(node, ast.Assign)
                    and [ast.unparse(target) for target in node.targets]
                    == [name]]
    return ast.unparse(assignment.value)


def constant_in_the_source(name):
    """The value a constant is given in the source of the runtime's
    constants, when that is a literal."""
    return ast.literal_eval(constant_expression(name))


def test_the_waits_between_the_passes_are_30_120_and_480_seconds():
    """A literal of the package. It is not the constant of the vLLM
    runtime's reload, so a change of that one changes nothing here."""
    assert constants.RELOAD_RETRY_BACKOFF_SECONDS == (30, 120, 480)
    assert constant_in_the_source("RELOAD_RETRY_BACKOFF_SECONDS") == (
        30, 120, 480)
    tree = ast.parse(Path(constants.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module)
    assert not [module for module in imported
                if module.split(".")[0] == "vllm_runtime"]


def test_the_start_delay_outlasts_the_longest_pause_of_wait_for_server(
        monkeypatch):
    """A model component's cleanup reaches for the Control_Server with
    ``wait_for_server`` and its defaults. The reload has to begin after
    the longest pause between two of its probes, so that the cleanup of a
    component that restarts with the LocalServer comes first. A change of
    the helper's schedule fails this test."""
    parameters = inspect.signature(
        model_autostart_utils.wait_for_server).parameters
    retries = parameters["retries"].default
    delay = parameters["delay"].default
    longest = delay * 2 ** (retries - 2)

    assert (retries, delay, longest) == (5, 3, 24)
    assert constants.RELOAD_MIN_START_DELAY_S == longest
    # A literal with no override.
    assert constant_in_the_source("RELOAD_MIN_START_DELAY_S") == 24
    monkeypatch.delenv(OVERRIDE, raising=False)
    assert constants._reload_start_delay() == 30.0 > longest

    # The pauses the helper makes against a port that stays closed.
    pauses = []
    monkeypatch.setattr(
        model_autostart_utils, "is_port_open", lambda *args, **kwargs: False)
    monkeypatch.setattr(model_autostart_utils, "time", type(
        "Time", (), {"sleep": staticmethod(pauses.append)}))
    assert model_autostart_utils.wait_for_server(
        "127.0.0.1", 8902, "test") is False
    assert pauses == [3, 6, 12, 24]
    assert max(pauses) == constants.RELOAD_MIN_START_DELAY_S


def start_delay_warnings(caplog):
    return [record.getMessage() for record in caplog.records
            if record.name == "llamacpp_runtime.constants"
            and record.levelno == logging.WARNING]


@pytest.mark.parametrize("value", [
    "5", "24", "24.0", "0", "-1", "abc", "nan", "inf", "-inf", ""])
def test_an_override_that_is_not_above_the_bound_gives_30_and_one_warning(
        monkeypatch, caplog, value):
    """No setting makes the wait shorter than the pause it has to
    outlast."""
    monkeypatch.setenv(OVERRIDE, value)

    assert constants._reload_start_delay() == 30.0

    [warning] = start_delay_warnings(caplog)
    assert warning == (
        "Ignoring the environment override LLAMACPP_RELOAD_START_DELAY_S="
        "{0!r}: not a number greater than 24; using the default "
        "30.0".format(value))


@pytest.mark.parametrize("value, seconds", [
    ("24.5", 24.5), ("45", 45.0), (" 60 ", 60.0), ("24.000001", 24.000001)])
def test_an_override_above_the_bound_is_taken(
        monkeypatch, caplog, value, seconds):
    monkeypatch.setenv(OVERRIDE, value)

    assert constants._reload_start_delay() == seconds

    assert start_delay_warnings(caplog) == []


def test_without_the_override_the_start_delay_is_30_seconds(
        monkeypatch, caplog):
    monkeypatch.delenv(OVERRIDE, raising=False)

    assert constants._reload_start_delay() == 30.0

    assert start_delay_warnings(caplog) == []


@pytest.mark.parametrize("override, seconds, warnings", [
    (None, 30.0, 0), ("45", 45.0, 0), ("5", 30.0, 1), ("24", 30.0, 1)])
def test_the_constant_is_read_with_its_override_when_the_package_is_imported(
        override, seconds, warnings):
    """``RELOAD_START_DELAY_S`` in an interpreter that starts with the
    override, or without it."""
    environment = {name: value for name, value in os.environ.items()
                   if name != OVERRIDE}
    if override is not None:
        environment[OVERRIDE] = override
    program = (
        "import logging\n"
        "logging.basicConfig()\n"
        "from llamacpp_runtime import constants\n"
        "print(repr(constants.RELOAD_START_DELAY_S))\n")

    result = subprocess.run(
        [sys.executable, "-B", "-c", program], cwd=BACKEND_DIR,
        env=environment, capture_output=True, text=True, timeout=60)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == repr(seconds)
    assert result.stderr.count(
        "Ignoring the environment override " + OVERRIDE) == warnings
    assert result.stderr.count("not a number greater than 24") == warnings
    assert constant_expression("RELOAD_START_DELAY_S") == (
        "_reload_start_delay()")


def test_no_other_time_limit_has_a_lower_bound(monkeypatch, caplog):
    """The bound is the start delay's alone: any other time limit takes
    every positive number, and says so when it refuses one."""
    monkeypatch.setenv("LLAMACPP_A_TIME_LIMIT_S", "0.5")
    assert constants._seconds("LLAMACPP_A_TIME_LIMIT_S", 5.0) == 0.5
    assert start_delay_warnings(caplog) == []

    monkeypatch.setenv("LLAMACPP_A_TIME_LIMIT_S", "0")
    assert constants._seconds("LLAMACPP_A_TIME_LIMIT_S", 5.0) == 5.0
    assert start_delay_warnings(caplog) == [
        "Ignoring the environment override LLAMACPP_A_TIME_LIMIT_S='0': not "
        "a positive number; using the default 5.0"]

    # In the source, the start delay is the one constant with a bound.
    tree = ast.parse(Path(constants.__file__).read_text(encoding="utf-8"))
    bounded = [ast.unparse(node) for node in ast.walk(tree)
               if isinstance(node, ast.Call)
               and any(keyword.arg == "above" for keyword in node.keywords)]
    assert sorted(bounded) == [
        "_positive(name, default, float, above=above)",
        "_seconds('LLAMACPP_RELOAD_START_DELAY_S', 30.0, "
        "above=RELOAD_MIN_START_DELAY_S)"]


# ---------------------------------------------------------------------------
# The reload's line
# ---------------------------------------------------------------------------


def test_with_nothing_staged_all_three_lists_read_nothing(device):
    device.reload()

    assert device.reload_lines() == [
        ("INFO", "llama.cpp reload: to load: nothing; to repeat: nothing; "
                 "not requested: nothing")]
    assert device.waits.waited == [DELAY]
    assert device.requests == [] and device.attempts == []


def test_each_model_is_in_the_list_of_what_the_reload_does_with_it(device):
    """One model is still ``STAGED``, one was refused by the preflight
    during the delay, and one is ``READY``."""
    for name in ("model-a", "model-b", "model-c"):
        device.stage(name)
    device.outcomes["model-b"] = [REFUSED]

    def during_the_delay():
        device.load("model-b")
        device.load("model-c")

    device.waits.at[0] = during_the_delay
    device.reload()

    assert device.reload_lines("INFO") == [
        "llama.cpp reload: to load: model-a; to repeat: model-b; not "
        "requested: model-c=READY"]
    assert device.requests == [(DELAY, "model-a"), (DELAY + 30, "model-b")]
    assert device.states_of("READY") == ["model-a", "model-b", "model-c"]


def test_the_names_of_a_list_are_in_name_order_with_commas(device):
    for name in ("b-3", "a-2", "c-1", "B-0", "d-4", "e-5", "f-6", "g-7"):
        device.stage(name)
    device.outcomes.update({"d-4": [REFUSED], "c-1": [REFUSED],
                            "f-6": [WEIGHTS]})

    def during_the_delay():
        for name in ("d-4", "c-1", "f-6", "e-5"):
            device.load(name)
        device.unload("g-7")

    device.waits.at[0] = during_the_delay
    device.reload()

    assert device.reload_lines("INFO") == [
        "llama.cpp reload: to load: B-0, a-2, b-3; to repeat: c-1, d-4; not "
        "requested: e-5=READY, f-6=FAILED, g-7=UNLOADED"]


def test_a_model_that_a_component_loaded_is_listed_as_not_requested(device):
    """What a device shows after a LocalServer restart: the component's
    Startup staged the repository again and requested the load before the
    delay had passed."""
    name = "qwen4-35b-a3b-q4-k-m"
    device.stage(name)
    device.waits.at[0] = lambda: device.load(name)

    device.reload()

    assert device.reload_lines() == [
        ("INFO", "llama.cpp reload: to load: nothing; to repeat: nothing; "
                 "not requested: qwen4-35b-a3b-q4-k-m=READY")]
    # One load, the component's.
    assert device.attempts == [(name, READY)]
    assert device.requests == []


def test_a_model_that_was_cleaned_up_during_the_delay_is_in_no_list(device):
    """A component's cleanup unloaded the model and removed its staged
    directory: the runtime no longer knows the name."""
    device.stage("model-a")
    device.stage("model-b")
    device.waits.at[0] = lambda: device.cleanup("model-a")

    device.reload()

    assert device.reload_lines("INFO") == [
        "llama.cpp reload: to load: model-b; to repeat: nothing; not "
        "requested: nothing"]
    assert device.requests == [(DELAY, "model-b")]
    assert device.state("model-a") == "UNKNOWN"


def test_a_model_that_is_loading_is_listed_and_not_requested(device):
    device.stage("model-a")
    device.stage("model-b")
    device.waits.at[0] = lambda: device.hold("model-a")

    device.reload()

    assert device.reload_lines("INFO") == [
        "llama.cpp reload: to load: model-b; to repeat: nothing; not "
        "requested: model-a=LOADING"]
    assert device.requests == [(DELAY, "model-b")]
    assert device.attempts == [("model-a", HOLD), ("model-b", READY)]
    assert device.states_of("READY") == ["model-a", "model-b"]


# ---------------------------------------------------------------------------
# What is requested, and what is repeated
# ---------------------------------------------------------------------------


def test_a_model_with_the_unload_marker_is_not_requested(device):
    device.stage("model-a", "unloaded")
    device.stage("model-b")

    device.reload()

    assert device.requests == [(DELAY, "model-b")]
    assert device.attempts == [("model-b", READY)]
    assert device.state("model-a") == "UNLOADED"
    assert device.reload_lines() == [
        ("INFO", "llama.cpp reload: to load: model-b; to repeat: nothing; "
                 "not requested: model-a=UNLOADED")]


def test_nothing_is_requested_before_the_delay_has_passed(device):
    device.stage("model-a")
    seen = []

    def during_the_delay():
        seen.append((list(device.requests), list(device.attempts),
                     device.state("model-a"),
                     list(device.runtime.popen.children)))

    device.waits.at[0] = during_the_delay
    device.reload()

    assert seen == [([], [], "STAGED", [])]
    assert device.waits.waited == [DELAY]
    assert device.requests == [(DELAY, "model-a")]


def test_the_models_load_one_at_a_time_and_in_name_order(tmp_path):
    device = Device(tmp_path, release_after_the_snapshot=False)
    try:
        for name in ("model-c", "model-a", "model-b"):
            device.stage(name)
        device.outcomes.update({"model-a": [HOLD], "model-b": [HOLD]})
        device.manager.start_reload(wait=device.waits)

        # The first load is under way: its engine is starting. No other
        # load is requested meanwhile.
        children = device.runtime.popen.children
        assert wait_until(lambda: len(children) == 1)
        assert device.manager.state("model-a").reason == PROGRESS_ENGINE
        assert device.requests == [(DELAY, "model-a")]
        assert device.states_of("STAGED") == ["model-b", "model-c"]

        device.release("model-a")
        assert wait_until(lambda: len(children) == 2)
        assert device.requests == [(DELAY, "model-a"), (DELAY, "model-b")]
        assert device.state("model-a") == "READY"
        assert device.state("model-c") == "STAGED"

        device.release("model-b")
        device.waits.thread.join(10)
        assert not device.waits.thread.is_alive()
        assert device.requests == [
            (DELAY, "model-a"), (DELAY, "model-b"), (DELAY, "model-c")]
        assert device.loading == [[], [], []]
        assert device.states_of("READY") == ["model-a", "model-b", "model-c"]
        assert device.waits.waited == [DELAY]
    finally:
        device.close()


def test_a_load_that_fails_with_another_category_is_not_repeated(device):
    """The other models still load, and the failed ones stay ``FAILED``
    with their reasons."""
    for name in ("model-a", "model-b", "model-c", "model-e"):
        device.stage(name)
    device.stage("model-d", "invalid")
    device.outcomes.update({"model-a": [WEIGHTS], "model-c": [ENGINE]})

    device.reload()

    assert device.requests == [
        (DELAY, name) for name in
        ("model-a", "model-b", "model-c", "model-d", "model-e")]
    # No later pass, and so no wait after the delay.
    assert device.waits.waited == [DELAY]
    assert device.states(
        ["model-a", "model-b", "model-c", "model-d", "model-e"]) == {
        "model-a": ("FAILED", WEIGHTS_UNAVAILABLE),
        "model-b": ("READY", None),
        "model-c": ("FAILED", ENGINE_START_FAILED),
        "model-d": ("FAILED", REPOSITORY_INVALID),
        "model-e": ("READY", None)}
    assert device.reload_lines("WARNING") == []
    assert device.reload_lines("ERROR") == []
    # A repository that the parser rejects costs no load.
    assert device.attempts == [
        ("model-a", WEIGHTS), ("model-b", READY), ("model-c", ENGINE),
        ("model-e", READY)]
    # The category is what a reason starts with.
    reason = device.manager.state("model-c").reason
    assert reason.startswith("engine-start-failed: ")
    assert "preflight-refused: " in reason


def test_a_refused_load_is_repeated_until_the_preflight_accepts_it(device):
    device.stage("model-a")
    device.stage("model-b")
    device.outcomes.update({"model-a": [REFUSED, REFUSED],
                            "model-b": [REFUSED]})

    device.reload()

    assert device.requests == [
        (DELAY, "model-a"), (DELAY, "model-b"),
        (DELAY + 30, "model-a"), (DELAY + 30, "model-b"),
        (DELAY + 150, "model-a")]
    # The passes end as soon as no load is refused.
    assert device.waits.waited == [DELAY, 30, 120]
    assert device.states_of("READY") == ["model-a", "model-b"]
    assert device.reload_lines("WARNING") == [
        REFUSED_AGAIN.format("model-a, model-b", 2, 30),
        REFUSED_AGAIN.format("model-a", 3, 120)]
    assert device.reload_lines("ERROR") == []


def test_a_model_that_stays_refused_gets_four_attempts(device):
    device.stage("model-a")
    device.stage("model-b")
    device.outcomes["model-a"] = [REFUSED] * 9

    device.reload()

    assert device.requests == [
        (DELAY, "model-a"), (DELAY, "model-b"), (DELAY + 30, "model-a"),
        (DELAY + 150, "model-a"), (DELAY + 630, "model-a")]
    assert device.waits.waited == [DELAY, 30, 120, 480]
    assert device.attempts.count(("model-a", REFUSED)) == 4
    # It stays FAILED with the reason of its last attempt.
    status = device.manager.state("model-a")
    assert status.state is ModelState.FAILED
    assert status.reason == (
        "preflight-refused: the GPUs could not be listed: nvidia-smi could "
        "not be run: [Errno 2] No such file or directory: 'nvidia-smi'")
    assert device.state("model-b") == "READY"
    assert device.reload_lines("WARNING") == [
        REFUSED_AGAIN.format("model-a", 2, 30),
        REFUSED_AGAIN.format("model-a", 3, 120),
        REFUSED_AGAIN.format("model-a", 4, 480)]
    assert device.reload_lines("ERROR") == [
        "llama.cpp reload: model-a is still refused by the preflight after "
        "4 attempts; the automatic retries are used up"]


def test_a_model_that_changed_during_the_last_pass_is_not_reported(tmp_path):
    """The model was refused four times, and was unloaded while the reload
    was loading the next model of its last pass: it is no longer refused,
    and no line says that its retries are used up."""
    device = reload_held_at(
        tmp_path, {"model-a": [REFUSED] * 4,
                   "model-b": [REFUSED] * 3 + [HOLD]},
        "model-b", lambda device: device.unload("model-a"),
        names=("model-a", "model-b"))
    try:
        assert device.attempts.count(("model-a", REFUSED)) == 4
        assert device.waits.waited == [DELAY, 30, 120, 480]
        assert device.reload_lines()[1:] == [
            ("WARNING", REFUSED_AGAIN.format("model-a, model-b", 2, 30)),
            ("WARNING", REFUSED_AGAIN.format("model-a, model-b", 3, 120)),
            ("WARNING", REFUSED_AGAIN.format("model-a, model-b", 4, 480))]
        assert device.state("model-a") == "UNLOADED"
        assert device.state("model-b") == "READY"
    finally:
        device.close()


def test_a_schedule_without_a_wait_leaves_the_first_pass_alone(device):
    """``backoff`` holds the waits before the later passes, so a model
    gets one attempt more than it has waits. Without a wait the first
    pass is the only one, and the models that it leaves refused are
    reported in name order: the one that the reload requested, and the
    one that was refused during the delay."""
    device.stage("model-a")
    device.stage("model-b")
    device.outcomes.update({"model-a": [REFUSED] * 2,
                            "model-b": [REFUSED] * 2})
    device.waits.at[0] = lambda: device.load("model-b")

    device.reload(backoff=())

    assert device.requests == [(DELAY, "model-a")]
    assert device.waits.waited == [DELAY]
    assert device.reload_lines() == [
        ("INFO", LINE.format("model-a", "model-b", "nothing")),
        ("ERROR", "llama.cpp reload: model-a is still refused by the "
                  "preflight after 1 attempts; the automatic retries are "
                  "used up"),
        ("ERROR", "llama.cpp reload: model-b is still refused by the "
                  "preflight after 1 attempts; the automatic retries are "
                  "used up")]


def test_a_refusal_during_the_delay_is_the_models_first_attempt(device):
    """A model component's load that the preflight refused before the
    reload began is repeated three times."""
    device.stage("model-a")
    device.outcomes["model-a"] = [REFUSED] * 9
    device.waits.at[0] = lambda: device.load("model-a")

    device.reload()

    assert device.reload_lines("INFO") == [
        "llama.cpp reload: to load: nothing; to repeat: model-a; not "
        "requested: nothing"]
    assert device.requests == [
        (DELAY + 30, "model-a"), (DELAY + 150, "model-a"),
        (DELAY + 630, "model-a")]
    assert device.waits.waited == [DELAY, 30, 120, 480]
    assert device.attempts == [("model-a", REFUSED)] * 4
    assert device.reload_lines("ERROR") == [EXHAUSTED.format("model-a")]


def test_a_load_that_is_refused_for_memory_loads_once_the_memory_is_free(
        device, monkeypatch):
    """What the reload repeats a refusal for: memory that another process
    was still releasing when the backend started."""
    meminfo = "MemTotal:       134217728 kB\nMemAvailable:   {0} kB\n".format(
        64 * GIB // 1024)
    monkeypatch.setattr(
        host_memory, "_default_proc_meminfo_reader", lambda: meminfo)
    device.stage("model-a", "sized")
    device.outcomes["model-a"] = [SHORT]

    device.reload()

    assert device.requests == [(DELAY, "model-a"), (DELAY + 30, "model-a")]
    assert device.attempts == [("model-a", SHORT), ("model-a", READY)]
    assert device.state("model-a") == "READY"
    [refusal] = [message for level, message in device.log
                 if level == "ERROR"]
    assert "LOADING -> FAILED: preflight-refused: " in refusal
    assert "the GPU requirement of " in refusal


# ---------------------------------------------------------------------------
# A model whose state changes after the snapshot
# ---------------------------------------------------------------------------


def reload_held_at(tmp_path, outcomes, held, meanwhile,
                   names=("model-a", "model-b", "model-c")):
    """A device with the models of ``names`` staged and the outcomes of
    their loads scripted, whose reload stands at a load of ``held`` that
    it requested and whose engine is not healthy yet: the load with the
    outcome ``HOLD``. ``meanwhile`` is called then, and the reload goes on
    to its end."""
    device = Device(tmp_path, release_after_the_snapshot=False)
    try:
        for name in names:
            device.stage(name)
        device.outcomes.update(outcomes)
        device.manager.start_reload(wait=device.waits)
        assert wait_until(
            lambda: held in device.holds and device.manager.state(
                held).reason == PROGRESS_ENGINE)
        requested = len(device.requests)

        meanwhile(device)

        device.release(held)
        # The reload has gone on to another model, or has ended.
        assert wait_until(
            lambda: len(device.requests) > requested
            or not device.waits.thread.is_alive())
        device.release()
        device.waits.thread.join(10)
        assert not device.waits.thread.is_alive()
        assert wait_until(lambda: not device.states_of("LOADING"))
    except BaseException:
        device.close()
        raise
    return device


def first_pass(tmp_path, meanwhile):
    """A device with ``model-a``, ``model-b`` and ``model-c`` staged,
    whose reload stands at the load of ``model-a``, the first of its
    first pass. ``meanwhile`` is called then, and the reload goes on to
    its end."""
    def at_the_first_load(device):
        assert device.requests == [(DELAY, "model-a")]
        assert device.reload_lines() == [("INFO", LINE.format(
            "model-a, model-b, model-c", "nothing", "nothing"))]
        meanwhile(device)

    return reload_held_at(
        tmp_path, {"model-a": [HOLD]}, "model-a", at_the_first_load)


def test_a_model_that_was_unloaded_meanwhile_is_skipped(tmp_path):
    device = first_pass(tmp_path, lambda device: device.unload("model-b"))
    try:
        assert device.requests == [(DELAY, "model-a"), (DELAY, "model-c")]
        assert device.state("model-b") == "UNLOADED"
        assert device.reload_lines()[1:] == [
            ("INFO", NOT_REQUESTED.format("model-b", "UNLOADED"))]
    finally:
        device.close()


def test_a_model_that_is_no_longer_staged_is_skipped(tmp_path):
    device = first_pass(tmp_path, lambda device: device.cleanup("model-b"))
    try:
        assert device.requests == [(DELAY, "model-a"), (DELAY, "model-c")]
        assert device.state("model-b") == "UNKNOWN"
        assert device.reload_lines()[1:] == [
            ("INFO", NOT_STAGED.format("model-b"))]
    finally:
        device.close()


def test_a_model_that_is_loading_meanwhile_is_skipped(tmp_path):
    """A model component requested the load first. The reload neither
    requests it again nor waits for it."""
    def meanwhile(device):
        device.outcomes["model-b"] = [HOLD]
        assert device.load(
            "model-b", settle=False).reason == PROGRESS_QUEUED

    device = first_pass(tmp_path, meanwhile)
    try:
        assert device.requests == [(DELAY, "model-a"), (DELAY, "model-c")]
        assert device.attempts == [
            ("model-a", HOLD), ("model-b", HOLD), ("model-c", READY)]
        assert device.reload_lines()[1:] == [
            ("INFO", NOT_REQUESTED.format("model-b", "LOADING"))]
        assert device.states_of("READY") == ["model-a", "model-b", "model-c"]
    finally:
        device.close()


def test_a_model_that_is_ready_meanwhile_is_skipped(tmp_path):
    device = first_pass(
        tmp_path, lambda device: device.load("model-c", settle=False))
    try:
        # The component's load of model-c ran before the reload's load of
        # model-b, which was requested after it.
        assert device.requests == [(DELAY, "model-a"), (DELAY, "model-b")]
        assert device.attempts == [
            ("model-a", HOLD), ("model-c", READY), ("model-b", READY)]
        assert device.reload_lines()[1:] == [
            ("INFO", NOT_REQUESTED.format("model-c", "READY"))]
    finally:
        device.close()


def test_a_model_that_failed_meanwhile_for_another_reason_is_skipped(
        tmp_path):
    def meanwhile(device):
        device.outcomes["model-c"] = [WEIGHTS]
        device.load("model-c", settle=False)

    device = first_pass(tmp_path, meanwhile)
    try:
        assert device.requests == [(DELAY, "model-a"), (DELAY, "model-b")]
        assert device.waits.waited == [DELAY]
        assert device.states(["model-c"]) == {
            "model-c": ("FAILED", WEIGHTS_UNAVAILABLE)}
        assert device.reload_lines()[1:] == [
            ("INFO", NOT_REQUESTED.format("model-c", "FAILED"))]
    finally:
        device.close()


def test_a_model_that_the_preflight_refused_meanwhile_is_repeated(tmp_path):
    """The component's load was the first attempt: the first pass does
    not request the model, and the later passes repeat its load."""
    def meanwhile(device):
        device.outcomes["model-c"] = [REFUSED] * 9
        device.load("model-c", settle=False)

    device = first_pass(tmp_path, meanwhile)
    try:
        assert device.requests == [
            (DELAY, "model-a"), (DELAY, "model-b"), (DELAY + 30, "model-c"),
            (DELAY + 150, "model-c"), (DELAY + 630, "model-c")]
        assert device.attempts.count(("model-c", REFUSED)) == 4
        assert device.reload_lines()[1:] == [
            ("WARNING", REFUSED_AGAIN.format("model-c", 2, 30)),
            ("WARNING", REFUSED_AGAIN.format("model-c", 3, 120)),
            ("WARNING", REFUSED_AGAIN.format("model-c", 4, 480)),
            ("ERROR", EXHAUSTED.format("model-c"))]
    finally:
        device.close()


def test_a_refused_model_that_changes_during_its_pass_ends_the_passes(
        tmp_path):
    """The model was unloaded while the reload was loading the next
    model of the same pass: no later pass follows, and so no wait."""
    device = reload_held_at(
        tmp_path, {"model-a": [REFUSED], "model-b": [HOLD]}, "model-b",
        lambda device: device.unload("model-a"))
    try:
        assert device.requests == [
            (DELAY, "model-a"), (DELAY, "model-b"), (DELAY, "model-c")]
        assert device.waits.waited == [DELAY]
        assert device.reload_lines()[1:] == [
            ("INFO", NOT_REQUESTED.format("model-a", "UNLOADED"))]
        assert device.states_of("READY") == ["model-b", "model-c"]
    finally:
        device.close()


@pytest.mark.parametrize("action, outcomes, state, line", [
    # An operator unloaded the model.
    ("unload", [REFUSED], "UNLOADED",
     NOT_REQUESTED.format("model-a", "UNLOADED")),
    # A model component loaded it.
    ("load", [REFUSED], "READY", NOT_REQUESTED.format("model-a", "READY")),
    # A model component's load of it failed for another reason.
    ("load", [REFUSED, WEIGHTS], "FAILED",
     NOT_REQUESTED.format("model-a", "FAILED")),
    # A model component's cleanup unloaded it and removed its directory.
    ("cleanup", [REFUSED], "UNKNOWN", NOT_STAGED.format("model-a")),
    # Its directory was removed by hand, with no unload.
    ("remove", [REFUSED], "FAILED", NOT_STAGED.format("model-a")),
])
def test_a_refused_model_that_changes_during_a_wait_is_not_repeated(
        device, action, outcomes, state, line):
    """What happened to the model while the reload waited for its next
    pass: the reload leaves it as it is, and goes on with the others."""
    device.stage("model-a")
    device.stage("model-b")
    device.outcomes.update({"model-a": outcomes, "model-b": [REFUSED] * 2})
    device.waits.at[1] = lambda: getattr(device, action)("model-a")

    device.reload()

    assert device.requests == [
        (DELAY, "model-a"), (DELAY, "model-b"), (DELAY + 30, "model-b"),
        (DELAY + 150, "model-b")]
    assert device.state("model-a") == state
    assert device.state("model-b") == "READY"
    assert device.reload_lines()[1:] == [
        ("WARNING", REFUSED_AGAIN.format("model-a, model-b", 2, 30)),
        ("INFO", line),
        ("WARNING", REFUSED_AGAIN.format("model-b", 3, 120))]


def test_a_refused_model_that_was_unloaded_ends_the_passes(device):
    device.stage("model-a")
    device.outcomes["model-a"] = [REFUSED] * 9
    device.waits.at[2] = lambda: device.unload("model-a")

    device.reload()

    assert device.requests == [(DELAY, "model-a"), (DELAY + 30, "model-a")]
    # The wait of the third pass was under way. No fourth follows.
    assert device.waits.waited == [DELAY, 30, 120]
    assert device.reload_lines("ERROR") == []
    assert device.reload_lines("INFO")[1:] == [
        NOT_REQUESTED.format("model-a", "UNLOADED")]


# ---------------------------------------------------------------------------
# The thread
# ---------------------------------------------------------------------------


def test_a_shutdown_during_the_delay_ends_the_thread_with_no_request(
        tmp_path):
    device = Device(tmp_path)
    try:
        device.stage("model-a")
        # The wait of a device: on the event that the shutdown sets.
        device.manager.start_reload(start_delay_s=3600.0)
        [thread] = reload_threads()
        time.sleep(0.05)
        assert thread.is_alive() and device.state("model-a") == "STAGED"

        started = time.monotonic()
        device.manager.shutdown()

        assert not thread.is_alive()
        assert time.monotonic() - started < 5
        assert device.attempts == [] and device.requests == []
        assert device.runtime.popen.children == []
        assert device.state("model-a") == "STAGED"
        assert device.reload_lines() == []
    finally:
        device.close()


def test_a_shutdown_during_the_first_pass_ends_the_reload(tmp_path):
    """The backend shuts down while the reload is loading the first
    model: the load ends, and the reload requests no other."""
    device = reload_held_at(
        tmp_path, {"model-a": [HOLD]}, "model-a",
        lambda device: device.manager.shutdown())
    try:
        assert device.requests == [(DELAY, "model-a")]
        assert device.attempts == [("model-a", HOLD)]
        assert device.reload_lines() == [("INFO", LINE.format(
            "model-a, model-b, model-c", "nothing", "nothing"))]
        assert [message for _, message in device.log
                if "is ignored" in message] == []
    finally:
        device.close()


def test_a_shutdown_during_a_later_pass_ends_the_reload(tmp_path):
    """The backend shuts down while the reload is repeating a load: the
    load ends, and the reload neither requests nor reports the model
    whose turn would have come next."""
    device = reload_held_at(
        tmp_path, {"model-a": [REFUSED, HOLD], "model-b": [REFUSED] * 9},
        "model-a", lambda device: device.manager.shutdown(),
        names=("model-a", "model-b"))
    try:
        assert device.requests == [
            (DELAY, "model-a"), (DELAY, "model-b"), (DELAY + 30, "model-a")]
        assert device.reload_lines() == [
            ("INFO", LINE.format("model-a, model-b", "nothing", "nothing")),
            ("WARNING", REFUSED_AGAIN.format("model-a, model-b", 2, 30))]
    finally:
        device.close()


def test_a_shutdown_during_a_later_wait_ends_the_thread(tmp_path):
    device = Device(tmp_path)
    try:
        device.stage("model-a")
        device.outcomes["model-a"] = [REFUSED] * 9
        device.manager.start_reload(start_delay_s=0.01, backoff=(3600.0,))
        [thread] = reload_threads()
        assert wait_until(lambda: device.reload_lines("WARNING") != [])
        assert thread.is_alive()

        device.manager.shutdown()

        assert not thread.is_alive()
        assert device.attempts == [("model-a", REFUSED)]
        assert device.reload_lines() == [
            ("INFO", LINE.format("model-a", "nothing", "nothing")),
            ("WARNING", "llama.cpp reload: refused by the preflight: "
                        "model-a; attempt 2 of 2 follows in 3600 s")]
    finally:
        device.close()


@pytest.mark.parametrize("ended_at, requests, lines", [
    (0, [], []),
    (1, [(DELAY, "model-a")],
     [("INFO", LINE.format("model-a", "nothing", "nothing")),
      ("WARNING", REFUSED_AGAIN.format("model-a", 2, 30))]),
    (3, [(DELAY, "model-a"), (DELAY + 30, "model-a"),
         (DELAY + 150, "model-a")],
     [("INFO", LINE.format("model-a", "nothing", "nothing")),
      ("WARNING", REFUSED_AGAIN.format("model-a", 2, 30)),
      ("WARNING", REFUSED_AGAIN.format("model-a", 3, 120)),
      ("WARNING", REFUSED_AGAIN.format("model-a", 4, 480))]),
])
def test_a_wait_that_the_shutdown_ended_ends_the_reload(
        device, ended_at, requests, lines):
    """``wait(seconds)`` answers whether the shutdown ended the wait.
    After such an answer the reload requests nothing and writes
    nothing."""
    device.stage("model-a")
    device.outcomes["model-a"] = [REFUSED] * 9
    device.waits.ended_at = ended_at

    device.reload()

    assert len(device.waits.waited) == ended_at + 1
    assert device.requests == requests
    assert device.reload_lines() == lines


def test_the_shutdown_returns_when_the_thread_has_ended(tmp_path):
    device = Device(tmp_path)
    try:
        waiting, shut_down = threading.Event(), threading.Event()

        def wait(seconds):
            """A wait that the shutdown ends, in a thread that takes a
            moment to end."""
            waiting.set()
            assert shut_down.wait(10)
            time.sleep(0.3)
            return True

        device.manager.start_reload(wait=wait)
        assert waiting.wait(10)
        [thread] = reload_threads()
        shut_down.set()

        device.manager.shutdown()

        assert not thread.is_alive()
    finally:
        device.close()


def test_a_second_call_starts_no_second_thread(device):
    device.stage("model-a")
    device.reload()
    assert device.requests == [(DELAY, "model-a")]

    # The thread has ended. Another call starts none: a reload belongs to
    # a backend start.
    device.manager.start_reload(wait=device.waits)
    device.manager.start_reload()

    assert reload_threads() == []
    assert device.waits.waited == [DELAY]
    assert device.requests == [(DELAY, "model-a")]


def test_a_call_after_the_shutdown_starts_no_thread(device):
    device.stage("model-a")
    device.manager.shutdown()

    device.manager.start_reload(wait=device.waits)

    for thread in reload_threads():
        thread.join(5)
    # Not even the start delay was waited.
    assert device.waits.waited == []
    assert device.requests == [] and device.reload_lines() == []


def test_an_error_in_the_thread_is_logged_and_reaches_nothing_else(
        device, monkeypatch):
    device.stage("model-a")
    uncaught = []
    monkeypatch.setattr(threading, "excepthook", uncaught.append)

    def failing():
        raise RuntimeError("the model directory cannot be listed")

    monkeypatch.setattr(device.manager, "list_models", failing)
    device.manager.start_reload(wait=device.waits)
    assert device.waits.reached.wait(10)
    device.waits.thread.join(10)

    assert not device.waits.thread.is_alive()
    assert uncaught == []
    assert device.reload_lines() == [("ERROR", FAILED_LINE)]
    assert device.requests == []
    # The manager and its load worker serve as before.
    monkeypatch.undo()
    assert device.load("model-a").state is ModelState.LOADING
    assert device.state("model-a") == "READY"
