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
"""Exploration: while the Jetson GPU's ``load`` file gives no answer, a model
load that stalls does not end in a self-heal restart of the backend.

The scenario is a standstill of the GPU's power management, the one of
``test_exploration_gpu_load_read_hang.py``: a power transition of the GPU
does not end, and whatever uses the GPU waits. A model that is ``LOADING``
then makes no progress and uses no CPU, so after 15 minutes it counts as
stalled. ``GpuLoadReader`` gives every read of the file up, so the watchdog
goes on, without a GPU reading.

With that guard alone nothing defers the restart. No reading means an
unavailable GPU signal, as on a device without the file, so the watchdog
restarts the backend at the tick at which the model becomes stalled. A
restart cannot end the standstill, and a process with a task that waits for
the GPU cannot end while it lasts. So on the code that has the guard and not
the rule (D7 rule 7a), both cases FAIL: the restart signal has been sent.

"Gives no answer" is what the guard knows, and each has its case: a read
that was given up because it did not come back, and a file that was not
read because the GPU's power status named a transition. The file is
``watchdog_fakes.SilentFile``. The restart signal is a recorder: nothing
restarts. ``test_self_heal_gpu_unanswered.py`` has the rule in detail.
"""
import os
import threading
import time

import pytest

from dda_triton import load_watchdog as lw
from utils import run_activity as ra
from triton_cleanup_wedge.fakes import FakeTime
from triton_cleanup_wedge.watchdog_fakes import (
    MODEL,
    Scenario,
    SilentFile,
    write_gpu_node,
    write_gpu_power_status,
)

#: The time limit of the scenario's reader: far above what a read that
#: answers takes, and short enough to wait for once in a test.
LIMIT_S = 0.5


def _no_read_waits(within_s=5.0):
    deadline = time.monotonic() + within_s
    while any(t.name == lw.GPU_READ_THREAD_NAME for t in threading.enumerate()):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


@pytest.fixture
def silence():
    """Makes a file silent. When the test ends, the files answer, which
    ends the reads that waited for them."""
    files = []

    def make(path):
        files.append(SilentFile(path))
        return files[-1]

    yield make
    for silent in files:
        silent.answer()
    assert _no_read_waits(), "a read outlived its test"


@pytest.mark.parametrize("how", ["read", "power"])
def test_a_stalled_load_is_not_restarted_while_the_gpu_load_file_gives_no_answer(
        tmp_path, monkeypatch, silence, how):
    clock = FakeTime(start=5000.0)
    reader = lw.GpuLoadReader(timeout_s=LIMIT_S, clock=clock.monotonic, sleep=clock.sleep)
    s = Scenario(tmp_path, lw, ra, clock=clock, gpu_reader=reader)
    monkeypatch.setattr(lw, "_WATCHDOG", s.watchdog)
    load = write_gpu_node(s.sys)
    silence(load)  # a read of the file does not come back
    if how == "power":
        write_gpu_power_status(load, "suspending")  # and the file is not read at all

    s.ticks(31)  # 15 minutes of LOADING: the 31st tick finds the model stalled

    assert s.watchdog.gpu_node == load
    assert s.watchdog.view.stalled == (MODEL,), "the stall is detected without the GPU"
    assert s.killer.calls == [], (
        "the watchdog sent the restart signal at the tick at which {0} became stalled, while the "
        "GPU's load file gave no answer".format(MODEL))
    assert not s.watchdog.signalled

    s.ticks(240)  # two more hours without an answer

    assert s.watchdog.view.stalled == (MODEL,)
    assert s.killer.calls == [] and s.exiter.calls == []
    assert not os.path.exists(os.path.join(s.records, "self_heal.json")), (
        "no attempt was recorded, and the record was not probed: no attempt began")
