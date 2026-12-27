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
"""Exploration: a read of the Jetson GPU's ``load`` file that does not come
back stops neither the backend's start nor the watchdog's thread.

The scenario is a standstill of the GPU's power management, a known defect
of NVIDIA's ``nvgpu`` driver on JetPack 5 and 6. While a power transition of
the GPU does not end, a read of the GPU's ``load`` file waits in the kernel
without a time limit and takes no signal. Here the file is a FIFO whose
writer writes nothing (``watchdog_fakes.SilentFile``), so the read is a real
read that does not return until the test ends it. No Jetson is needed. The
kernel's wait itself is not reproduced.

The watchdog reads the file at three places, and each has its test:

* when it starts, on the thread that starts the backend (``app.py`` calls
  ``start_model_load_watchdog``);
* in every tick in which a model has been ``LOADING`` for 60 s, on the
  watchdog's thread;
* in the re-check before a self-heal restart, on the watchdog's thread.

On the unfixed code all three FAIL: the read is made on the calling thread,
so the call under test is still waiting for the file after
``HANG_AFTER_S``. Each test runs that call on a thread of its own, and the
file answers again when the test ends, so a failing run reports the hang
instead of hanging with it.
"""
import pytest

from dda_triton import load_watchdog as lw
from utils import run_activity as ra
from triton_cleanup_wedge.fakes import FakeTime
from triton_cleanup_wedge.watchdog_fakes import (
    MODEL,
    BoundedCall,
    Scenario,
    SilentFile,
    TickGate,
    write_gpu_node,
)

#: A call that has not come back after this long counts as hanging. The
#: fixed code gives a read up after 2 s.
HANG_AFTER_S = 10.0
CLOCK_START = 5000.0


class _Device:
    """A wedged ``model-a`` on a fake Jetson, and what a test started on it."""

    def __init__(self, tmp_path):
        self._tmp_path = tmp_path
        self._scenarios = []
        self._silent = []
        self._calls = []

    def scenario(self, own_thread=False, **kwargs) -> Scenario:
        """A scenario whose watchdog the test ticks itself, or, with
        ``own_thread``, one whose watchdog runs on its thread behind
        ``scenario.gate``."""
        gate = None
        if own_thread:
            clock = FakeTime(start=CLOCK_START)
            gate = TickGate(clock, lw.WATCHDOG_INTERVAL_S)
            kwargs.update(clock=clock, sleep=gate.sleep)
        s = Scenario(self._tmp_path, lw, ra, **kwargs)
        s.gate = gate
        self._scenarios.append(s)
        return s

    def silence(self, path) -> SilentFile:
        self._silent.append(SilentFile(path))
        return self._silent[-1]

    def call(self, fn, *args, **kwargs) -> BoundedCall:
        self._calls.append(BoundedCall(fn, *args, **kwargs))
        return self._calls[-1]

    def close(self) -> None:
        """Stop the watchdog threads, let the silent files answer and give
        every thread the test started the time to finish."""
        for s in self._scenarios:
            s.watchdog.stop()
            if s.gate is not None:
                s.gate.open()
        for silent in self._silent:
            silent.answer()
        for call in self._calls:
            call.thread.join(HANG_AFTER_S)
        for s in self._scenarios:
            if s.watchdog._thread is not None:
                s.watchdog._thread.join(HANG_AFTER_S)


@pytest.fixture
def device(tmp_path):
    device = _Device(tmp_path)
    yield device
    device.close()


def test_the_backend_start_does_not_wait_for_the_gpu_load_file(device, monkeypatch):
    s = device.scenario(own_thread=True, kill_file=True)
    device.silence(write_gpu_node(s.sys))
    monkeypatch.setenv("is_triton", "true")
    monkeypatch.setattr(lw, "_WATCHDOG", None)
    monkeypatch.setattr(lw, "LoadWatchdog", lambda: s.watchdog)

    start = device.call(lw.start_model_load_watchdog)

    assert start.returned(HANG_AFTER_S), (
        "start_model_load_watchdog(), which app.py calls on the backend's start path, has not "
        "returned after {0:.0f}s: it waits for the GPU's load file".format(HANG_AFTER_S))
    assert start.error is None and start.result is s.watchdog
    assert lw.current() is s.watchdog
    assert s.gate.finished(1, HANG_AFTER_S), "the watchdog's thread runs its first tick"


def test_the_watchdog_thread_keeps_ticking_when_the_gpu_load_file_stops_answering(device):
    s = device.scenario(own_thread=True, kill_file=True)
    load = write_gpu_node(s.sys, value="0")
    s.watchdog.start()  # the file answers, so the watchdog finds the GPU node
    assert s.watchdog.gpu_node == load
    assert s.gate.finished(1, HANG_AFTER_S)

    device.silence(load)
    # The third tick is the first one that reads the GPU: model-a has then
    # been LOADING for 60 s.
    s.gate.allow(4)

    assert s.gate.finished(5, HANG_AFTER_S), (
        "the watchdog's thread has not finished its fifth tick after {0:.0f}s: it waits for the "
        "GPU's load file in the first tick that samples the GPU".format(HANG_AFTER_S))
    assert s.watchdog._thread.is_alive()
    view = s.watchdog.view
    assert view.tick_mono >= CLOCK_START + 4 * lw.WATCHDOG_INTERVAL_S, "the fifth tick's view"
    assert view.health[MODEL].state == "loading"


def test_the_recheck_before_a_self_heal_does_not_wait_for_the_gpu_load_file(device, monkeypatch):
    s = device.scenario(kill_file=False)
    load = write_gpu_node(s.sys, value="0")

    def drain():
        # The last step before the re-check: from here on the file is silent.
        device.silence(load)
        return []

    monkeypatch.setattr(s.watchdog, "_drain", drain)

    to_stall = device.call(s.ticks, 31)

    assert to_stall.returned(HANG_AFTER_S), (
        "the tick that re-checks before a self-heal has not returned after {0:.0f}s: it waits "
        "for the GPU's load file".format(HANG_AFTER_S))
    assert to_stall.error is None
    # The GPU showed no load while it answered, so the watchdog went as far as
    # the re-check. There the file gives no answer, which holds the restart
    # back (D7 rule 7a, test_self_heal_gpu_unanswered.py).
    assert not s.watchdog.signalled
    assert s.killer.calls == []
    assert s.watchdog.view.decision.deferred_by == "gpu_unanswered"
