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
"""The guard on the reads of the Jetson GPU's ``load`` file
(``load_watchdog.GpuLoadReader``), and what the watchdog does without a
reading.

* **The reader.** A file that gives no answer is given up after the time
  limit. That is a read that does not come back, and a power transition of
  the GPU that does not end, during which the file is not read at all. One
  read at most is left waiting, and the reads go on once the file answers.
* **Without a reading** the watchdog goes on as after a read that failed.
  The read is skipped. Once the 5-minute window holds no reading the GPU
  signal is unavailable, as on a device without the file: the stall verdict
  is the same and self-heal is not deferred for GPU load. A reading that is
  still in the window counts as before. While the file gives no answer,
  self-heal does not restart the backend: that rule has its tests in
  ``test_self_heal_gpu_unanswered.py``.
* **Unchanged.** A file that answers is read as before, and a device
  without the file reads nothing.

``test_exploration_gpu_load_read_hang.py`` shows the hang that the guard
ends. A file that gives no answer is ``watchdog_fakes.SilentFile``.
"""
import logging
import os
import signal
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

#: The time limit of this file's readers: far above what a read that answers
#: takes, and short enough to wait for once in a test.
LIMIT_S = 0.5
#: A call that waits for nothing returns well within this.
AT_ONCE_S = 0.25

NO_ANSWER = ("The GPU load file {path} gave no answer within {limit}s ({why}); the watchdog goes "
             "on without a GPU reading and tries the file again at every sample. The stall verdict "
             "does not use the GPU, and self-heal does not restart the backend while the file gives "
             "no answer")


def waiting_reads():
    return [t for t in threading.enumerate() if t.name == lw.GPU_READ_THREAD_NAME]


def settles(condition, within_s=5.0):
    """Whether ``condition()`` becomes true within ``within_s``."""
    deadline = time.monotonic() + within_s
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


def messages(caplog, level):
    return [r.getMessage() for r in caplog.records
            if r.levelno == level and r.name == lw.logger.name]


@pytest.fixture(autouse=True)
def no_read_outlives_its_test():
    """Every test starts and ends with no read left waiting, so that a test
    can count the reads that wait."""
    assert settles(lambda: not waiting_reads()), "a read of an earlier test still waits"
    yield
    assert settles(lambda: not waiting_reads()), "a read outlived its test"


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


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    """A wedged ``model-a`` with self-heal on, whose GPU reads are given up
    after ``LIMIT_S``."""
    def make(root=None, **kwargs):
        clock = FakeTime(start=5000.0)
        kwargs.setdefault("gpu_reader", lw.GpuLoadReader(
            timeout_s=LIMIT_S, clock=clock.monotonic, sleep=clock.sleep))
        s = Scenario(tmp_path / root if root else tmp_path, lw, ra, clock=clock, **kwargs)
        monkeypatch.setattr(lw, "_WATCHDOG", s.watchdog)
        return s
    return make


# ------------------------------------------------------------------ the reader

def test_a_read_that_does_not_come_back_is_given_up_after_the_limit(tmp_path, silence, caplog):
    caplog.set_level(logging.INFO)
    load = write_gpu_node(str(tmp_path), value="7")
    reader = lw.GpuLoadReader(timeout_s=LIMIT_S)
    assert reader.read(load) == b"7\n"
    silence(load)

    started = time.monotonic()
    with pytest.raises(lw.GpuLoadUnanswered):
        reader.read(load)
    waited = time.monotonic() - started

    assert 0.9 * LIMIT_S <= waited < LIMIT_S + 5.0
    assert len(waiting_reads()) == 1, "the read itself still waits for the file"
    assert waiting_reads()[0].daemon, "the interpreter exits without a read that waits"
    assert messages(caplog, logging.WARNING) == [
        NO_ANSWER.format(path=load, limit="0.5", why="the read has not returned")]


def test_one_read_at_most_is_left_waiting(tmp_path, silence, caplog):
    caplog.set_level(logging.INFO)
    load = write_gpu_node(str(tmp_path))
    silence(load)
    reader = lw.GpuLoadReader(timeout_s=LIMIT_S)
    with pytest.raises(lw.GpuLoadUnanswered):
        reader.read(load)

    started = time.monotonic()
    for _ in range(50):
        with pytest.raises(lw.GpuLoadUnanswered):
            reader.read(load)

    assert time.monotonic() - started < AT_ONCE_S, "a later call does not wait"
    assert len(waiting_reads()) == 1
    assert len(messages(caplog, logging.WARNING)) == 1, "one WARNING for the whole time"


def test_the_reads_go_on_once_the_file_answers(tmp_path, silence, caplog):
    caplog.set_level(logging.INFO)
    load = write_gpu_node(str(tmp_path))
    silent = silence(load)
    clock = FakeTime()
    reader = lw.GpuLoadReader(timeout_s=LIMIT_S, clock=clock.monotonic, sleep=clock.sleep)
    with pytest.raises(lw.GpuLoadUnanswered):
        reader.read(load)

    clock.sleep(2 * 3600 + 15 * 60)
    silent.answer("5")
    assert settles(lambda: not waiting_reads()), "the read that waited has come back"

    # What the old read brought back (nothing) is dropped; this is a new read.
    assert reader.read(load) == b"5\n"
    assert messages(caplog, logging.INFO) == [
        "The GPU load file {0} answers again after 2h15m00s".format(load)]
    assert reader.read(load) == b"5\n"
    assert len(messages(caplog, logging.INFO)) == 1


def test_a_power_transition_that_does_not_end_is_given_up_without_a_read(tmp_path, silence, caplog):
    caplog.set_level(logging.INFO)
    load = write_gpu_node(str(tmp_path))
    write_gpu_power_status(load, "suspending")
    silence(load)  # a read of the file would not come back
    clock = FakeTime()
    reader = lw.GpuLoadReader(timeout_s=2.0, clock=clock.monotonic, sleep=clock.sleep)

    with pytest.raises(lw.GpuLoadUnanswered):
        reader.read(load)

    # It waited for the transition to end for as long as a read may take.
    assert sum(clock.sleeps) == pytest.approx(2.0, abs=2 * lw.GPU_POWER_POLL_S)
    assert settles(lambda: not waiting_reads()), "the file was not read: nothing waits for it"
    assert messages(caplog, logging.WARNING) == [
        NO_ANSWER.format(path=load, limit="2", why="the GPU's power status is suspending")]

    # While the file gives no answer, a later call looks once and does not wait.
    polls = len(clock.sleeps)
    with pytest.raises(lw.GpuLoadUnanswered):
        reader.read(load)
    assert len(clock.sleeps) == polls
    assert len(messages(caplog, logging.WARNING)) == 1


def test_a_power_transition_that_ends_is_waited_for(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    load = write_gpu_node(str(tmp_path), value="412")
    write_gpu_power_status(load, "resuming")
    clock = FakeTime()

    def sleep(seconds):
        clock.sleep(seconds)
        if len(clock.sleeps) == 3:
            write_gpu_power_status(load, "active")

    reader = lw.GpuLoadReader(clock=clock.monotonic, sleep=sleep)

    # As a plain read does: the kernel answers it once the transition ended.
    assert reader.read(load) == b"412\n"
    assert clock.sleeps == [lw.GPU_POWER_POLL_S] * 3
    assert messages(caplog, logging.WARNING) == []


@pytest.mark.parametrize("status", [None, "active", "suspended", "unsupported", "error", ""])
def test_any_other_power_status_reads_the_file(tmp_path, status):
    load = write_gpu_node(str(tmp_path), value="33")
    if status is not None:
        write_gpu_power_status(load, status)
    clock = FakeTime()
    reader = lw.GpuLoadReader(clock=clock.monotonic, sleep=clock.sleep)
    assert reader.read(load) == b"33\n"
    assert clock.sleeps == []


def test_a_read_that_fails_raises_its_error_as_before(tmp_path, monkeypatch):
    load = write_gpu_node(str(tmp_path))
    write_gpu_power_status(load, "suspending")
    os.remove(load)
    with pytest.raises(FileNotFoundError):
        lw.GpuLoadReader().read(load)

    # Any other error of the read reaches the caller too, and at once.
    load = write_gpu_node(str(tmp_path))

    def broken(path):
        raise RuntimeError("status fault")

    monkeypatch.setattr(lw, "_gpu_power_transition", broken)
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="status fault"):
        lw.GpuLoadReader().read(load)
    assert time.monotonic() - started < AT_ONCE_S


# ------------------------------------------------------------------ the samplers

@pytest.mark.parametrize("how", ["read", "power"])
def test_a_gpu_node_that_gives_no_answer_is_still_the_node(tmp_path, silence, how):
    load = write_gpu_node(str(tmp_path))
    silence(load)
    if how == "power":
        write_gpu_power_status(load, "suspending")
    clock = FakeTime()
    reader = lw.GpuLoadReader(timeout_s=LIMIT_S, clock=clock.monotonic, sleep=clock.sleep)

    assert lw.find_gpu_load_node(str(tmp_path), reader=reader) == load
    assert lw.read_gpu_burst(load, sleep=clock.sleep, reader=reader) is None


def test_a_gpu_node_whose_file_cannot_be_read_is_passed_over_as_before(tmp_path):
    unreadable = write_gpu_node(str(tmp_path), entry="17000000.gv11b")
    os.remove(unreadable)
    assert lw.find_gpu_load_node(str(tmp_path)) is None
    readable = write_gpu_node(str(tmp_path), of_name="gpu", value="3", entry="57000000.gpu")
    assert lw.find_gpu_load_node(str(tmp_path)) == readable


def test_a_burst_keeps_the_readings_it_got(tmp_path, silence):
    load = write_gpu_node(str(tmp_path), value="17")

    def reads_250():
        with open(load, "w") as handle:
            handle.write("250")

    steps = iter([reads_250, lambda: silence(load), lambda: None, lambda: None])
    reader = lw.GpuLoadReader(timeout_s=LIMIT_S)
    assert lw.read_gpu_burst(load, sleep=lambda _s: next(steps)(), reader=reader) == 250


def test_the_samplers_give_a_file_up_without_a_reader_of_the_caller(tmp_path, silence):
    load = write_gpu_node(str(tmp_path))
    silence(load)

    started = time.monotonic()
    assert lw.find_gpu_load_node(str(tmp_path)) == load
    assert lw.read_gpu_burst(load, sleep=lambda _s: None) is None
    waited = time.monotonic() - started

    # Each call has a reader of its own, with the time limit of the watchdog's.
    assert 0.9 * 2 * lw.GPU_READ_TIMEOUT_S <= waited < 2 * lw.GPU_READ_TIMEOUT_S + 5.0


# ---------------------------------------------- the watchdog without a reading

def test_without_a_reading_the_watchdog_finds_the_stall_as_a_device_without_the_file_does(
        scenario, silence):
    without_file = scenario(root="without-file")
    silent_file = scenario(root="silent-file")
    load = write_gpu_node(silent_file.sys)
    silence(load)

    def tick(s):
        s.ticks(1)
        view = s.watchdog.view
        return view.stalled, view.decision.kind, view.decision.deferred_by

    for number in range(1, 31):
        assert tick(silent_file) == tick(without_file) == ((), "idle", None), (
            "tick {0}".format(number))
    for s in (silent_file, without_file):
        s.ticks(1)

    assert silent_file.watchdog.gpu_node == load
    assert without_file.watchdog.gpu_node is None
    for s in (silent_file, without_file):
        # Stalled after 15 minutes: the verdict does not use the GPU.
        assert s.watchdog.view.stalled == (MODEL,)
        assert s.watchdog.view.health[MODEL].gpu_max_permille is None
    # Without the file no GPU reading defers the restart. While the file gives
    # no answer, self-heal does not restart the backend (D7 rule 7a).
    assert without_file.killer.calls == [(os.getpid(), signal.SIGTERM)]
    assert silent_file.killer.calls == []
    assert silent_file.watchdog.view.decision.deferred_by == "gpu_unanswered"
    assert len(waiting_reads()) == 1


def test_a_reading_in_the_window_counts_until_it_leaves_the_window(scenario, silence):
    s = scenario()
    load = write_gpu_node(s.sys, value="900")
    s.ticks(31)
    assert s.watchdog.view.stalled == (MODEL,)
    assert s.watchdog.view.decision.deferred_by == "gpu"

    silence(load)
    # The readings of the last 5 minutes still show the load.
    s.ticks(9)
    assert s.watchdog.view.decision.deferred_by == "gpu"
    assert s.watchdog.view.health[MODEL].gpu_max_permille == 900
    assert s.killer.calls == []

    # Then no reading is left: the GPU signal is unavailable and defers nothing
    # for GPU load. What holds the restart back now is that the file gives no
    # answer (D7 rule 7a).
    s.ticks(3)
    assert s.watchdog.view.health[MODEL].gpu_max_permille is None
    assert s.watchdog.view.decision.deferred_by == "gpu_unanswered"
    assert s.killer.calls == []


def test_the_watchdog_reads_the_gpu_again_once_the_file_answers(scenario, silence, caplog):
    caplog.set_level(logging.INFO)
    s = scenario(kill_file=True)
    load = write_gpu_node(s.sys)
    silent = silence(load)

    s.watchdog.startup()
    assert s.watchdog.gpu_node == load
    assert messages(caplog, logging.WARNING) == [
        NO_ANSWER.format(path=load, limit="0.5", why="the read has not returned")]
    start_line = (
        "Triton model-load watchdog started (self-heal off (file {0}); GPU load signal {1}; stall "
        "after 15m, at most 3 restarts per 24h and 30m apart)".format(
            os.path.join(s.records, "self-heal.disabled"), load))
    assert start_line in messages(caplog, logging.INFO)

    s.ticks(5)
    assert s.watchdog.view.health[MODEL].gpu_max_permille is None

    silent.answer("250")
    assert settles(lambda: not waiting_reads())
    s.ticks(1)
    assert s.watchdog.view.health[MODEL].gpu_max_permille == 250
    again = [m for m in messages(caplog, logging.INFO) if "answers again" in m]
    assert len(again) == 1
    assert again[0].startswith("The GPU load file {0} answers again after 2m".format(load))
    assert len(messages(caplog, logging.WARNING)) == 1


# ------------------------------------------------------------------- unchanged

class CountingReader(lw.GpuLoadReader):
    """The watchdog's reader, counting the reads it is asked for."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.paths = []

    def read(self, path):
        self.paths.append(path)
        return super().read(path)


@pytest.mark.parametrize("status", [None, "active", "suspended"])
def test_a_file_that_answers_is_read_as_before(scenario, status):
    reader = CountingReader()
    s = scenario(kill_file=True, gpu_reader=reader)
    load = write_gpu_node(s.sys, value="137")
    if status is not None:
        write_gpu_power_status(load, status)

    s.ticks(2)  # LOADING for less than 60 s: the node is found, nothing is sampled
    assert s.watchdog.gpu_node == load
    assert reader.paths == [load]

    s.ticks(1)
    assert reader.paths == [load] * (1 + lw.GPU_SAMPLE_READS), "five reads in a sampled tick"
    assert s.watchdog.view.health[MODEL].gpu_max_permille == 137
    assert settles(lambda: not waiting_reads())


@pytest.mark.parametrize("other_devfreq_device", [False, True])
def test_a_device_without_the_file_reads_nothing(scenario, other_devfreq_device):
    reader = CountingReader()
    s = scenario(gpu_reader=reader)
    if other_devfreq_device:
        write_gpu_node(s.sys, of_name="some-other-device")

    s.ticks(31)

    assert s.watchdog.gpu_node is None
    assert s.killer.calls == [(os.getpid(), signal.SIGTERM)], "the wedge is healed as before"
    assert lw.find_gpu_load_node(s.sys, reader=reader) is None
    assert lw.read_gpu_burst(None, reader=reader) is None
    assert reader.paths == []
    assert waiting_reads() == []
