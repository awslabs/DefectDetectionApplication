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
"""Self-heal while the Jetson GPU's ``load`` file gives no answer (design D7
rule 7a): the watchdog does not restart the backend for a stalled load.

* **What "gives no answer" is.** The watchdog's latest read of the file was
  given up (``GpuLoadReader.unanswered_for_s``): the read did not come back
  within the time limit, or the GPU's power status named a transition. A
  read that failed is not that.
* **The rule.** ``decide_self_heal`` defers with ``gpu_unanswered``. It
  comes after rules 1 to 7 and takes the place of rules 8 and 9 alone, so
  no other rule decides differently: a grid of every other input shows it.
* **During the hold.** A load that stalls is reported as stalled, with the
  reason why self-heal waits, and no attempt begins.
* **After the hold.** Once a read of the file comes back, self-heal decides
  by its other rules. A stall that began during the hold needs no new 15
  minutes: its restart can follow at the first tick that gets an answer.
* **The re-check before the commit** holds a restart back too, when the
  file stops answering after the tick's reads.
* **Unchanged.** A device whose file answers, a device without the file and
  a read that fails decide as before.

``test_exploration_self_heal_gpu_unanswered.py`` shows the restart that the
rule ends. A file that gives no answer is ``watchdog_fakes.SilentFile``,
and the restart signal is a recorder: nothing restarts.
"""
import itertools
import json
import logging
import os
import signal
import threading
import time
from dataclasses import replace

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

HOLD_TEXT = ("Self-heal will restart the LocalServer backend once the GPU load file answers again. "
             "A file that gives no answer can mean a power transition of the GPU that does not "
             "end, which a backend restart does not end: reboot the device if the file stays "
             "without an answer.")
HOLD_LINE = ("SELF-HEAL deferred: the Triton model load is wedged (models LOADING: {loading}); "
             "waiting because the GPU load file {path} has given no answer for {time}, which can "
             "mean a power transition of the GPU that does not end. A backend restart does not end "
             "one: reboot the device if the file stays without an answer. Re-checking every 30s")
HELD_AT_COMMIT = ("SELF-HEAL deferred at commit: the GPU load file {path} gives no answer; the "
                  "quiesce ends and continuous workflows resume. Not quiescing again for 5m")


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


def messages(caplog, level, start=""):
    return [r.getMessage() for r in caplog.records
            if r.levelno == level and r.name == lw.logger.name and r.getMessage().startswith(start)]


def attempts_of(s):
    """The attempts of the self-heal record, or None when there is no record:
    no attempt began, because an attempt probes the record first."""
    path = os.path.join(s.records, "self_heal.json")
    if not os.path.exists(path):
        return None
    with open(path) as handle:
        return json.load(handle)["attempts"]


def decided(s):
    decision = s.watchdog.view.decision
    return decision.kind, decision.deferred_by


class Standstill:
    """A GPU whose ``load`` file gives no answer, in one of the two ways the
    reader knows: ``"read"``, a read of the file does not come back, and
    ``"power"``, the GPU's power status names a transition, so that the file
    is not read at all. ``end`` makes the file answer ``value``."""

    def __init__(self, load, how):
        self.load = load
        self.how = how
        self.silent = SilentFile(load)
        if how == "power":
            write_gpu_power_status(load, "suspending")

    def end(self, value="0"):
        if self.how == "power":
            write_gpu_power_status(self.load, "active")
        self.silent.answer(value)
        assert settles(lambda: not waiting_reads()), "the read that waited has come back"


@pytest.fixture(autouse=True)
def no_read_outlives_its_test():
    assert settles(lambda: not waiting_reads()), "a read of an earlier test still waits"
    yield
    assert settles(lambda: not waiting_reads()), "a read outlived its test"


@pytest.fixture
def standstill():
    """Begins a standstill. When the test ends, the files answer, which ends
    the reads that waited for them."""
    begun = []

    def begin(load, how="read"):
        begun.append(Standstill(load, how))
        return begun[-1]

    yield begin
    for gpu in begun:
        gpu.silent.answer()


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    """A wedged ``model-a`` with self-heal on, whose GPU reads are given up
    after ``limit_s``."""
    def make(root=None, limit_s=LIMIT_S, **kwargs):
        clock = FakeTime(start=5000.0)
        kwargs.setdefault("gpu_reader", lw.GpuLoadReader(
            timeout_s=limit_s, clock=clock.monotonic, sleep=clock.sleep))
        s = Scenario(tmp_path / root if root else tmp_path, lw, ra, clock=clock, **kwargs)
        monkeypatch.setattr(lw, "_WATCHDOG", s.watchdog)
        return s
    return make


# ----------------------------------------------- what "gives no answer" is

@pytest.mark.parametrize("how", ["read", "power"])
def test_the_reader_knows_for_how_long_the_file_has_given_no_answer(tmp_path, standstill, how):
    load = write_gpu_node(str(tmp_path), value="7")
    clock = FakeTime()
    reader = lw.GpuLoadReader(timeout_s=LIMIT_S, clock=clock.monotonic, sleep=clock.sleep)
    assert reader.unanswered_for_s() is None, "before any read"
    assert reader.read(load) == b"7\n"
    assert reader.unanswered_for_s() is None, "the file answers"

    gpu = standstill(load, how)
    with pytest.raises(lw.GpuLoadUnanswered):
        reader.read(load)
    assert reader.unanswered_for_s() == 0.0
    clock.sleep(90)
    with pytest.raises(lw.GpuLoadUnanswered):
        reader.read(load)
    clock.sleep(30)
    assert reader.unanswered_for_s() == 120.0, "from the first read that got no answer"

    gpu.end("5")
    assert reader.unanswered_for_s() == 120.0, "until a read comes back"
    assert reader.read(load) == b"5\n"
    assert reader.unanswered_for_s() is None


def test_a_read_that_fails_is_not_a_file_that_gives_no_answer(tmp_path, standstill):
    load = write_gpu_node(str(tmp_path))
    clock = FakeTime()
    reader = lw.GpuLoadReader(timeout_s=LIMIT_S, clock=clock.monotonic, sleep=clock.sleep)
    os.remove(load)
    with pytest.raises(FileNotFoundError):
        reader.read(load)
    assert reader.unanswered_for_s() is None

    # A read that comes back with an error ends the time without an answer too.
    load = write_gpu_node(str(tmp_path))
    standstill(load, "power")
    with pytest.raises(lw.GpuLoadUnanswered):
        reader.read(load)
    assert reader.unanswered_for_s() == 0.0
    os.remove(load)
    with pytest.raises(FileNotFoundError):
        reader.read(load)
    assert reader.unanswered_for_s() is None


# ------------------------------------------------------------ the rule (pure)

def _verdict(stalled=(MODEL,)):
    models = {m: lw.ModelVerdict(m, True, True, False, True, ("[stall] x",), 1000.0)
              for m in stalled}
    return lw.WedgeVerdict(models=models, stalled=tuple(stalled),
                           culprit=stalled[0] if stalled else None, veto=False, window_cpu_s=0.0,
                           window_covered=True, no_progress_s=1000.0)


ENABLED = lw.SwitchState(True, None, None, True)
OPTED_OUT = lw.SwitchState(False, "config", "false", True)
NOW = 1_790_000_000.0
NOW_MONO = 50_000.0


def _attempt(age_s, boottime=100_000.0):
    return {"attempt": 1, "requestedAt": lw.iso(NOW - age_s), "bootId": "boot-1",
            "bootSeconds": boottime - age_s, "action": "backend_restart"}


def _activity(tickets=(), continuous=None):
    return ra.ActivitySnapshot(tickets=tuple(tickets), continuous_starts=dict(continuous or {}),
                               now=1000.0, state="IDLE", continuous_labels={})


def _ticket(in_gate=False):
    """A run of ``model-a``'s workflow: in its gate the wedge blocks it."""
    return ra.TicketInfo("execution", "exec-1", (MODEL,), "wf-1 v2", 0.0, in_gate, False,
                         None if in_gate else 0.0, 0.0 if in_gate else 10.0, True, False)


def decide(history=(), switch=ENABLED, activity=None, gpu=lw.GpuWindow(False), vllm=None,
           local=lw.LocalHoldoffs(), verdict=None, error=None):
    return lw.decide_self_heal(verdict or _verdict(), switch,
                               lw.History(tuple(history), error, "boot-1", 100_000.0),
                               activity, gpu, vllm or lw.VllmView(), local, NOW, NOW_MONO)


def test_rule_7a_defers_while_the_file_gives_no_answer():
    # Without a reading the guard alone defers nothing: the restart follows.
    assert decide(gpu=lw.GpuWindow(False, None)).kind == "act"

    held = decide(gpu=lw.GpuWindow(False, None, unanswered_for_s=754.0))
    assert held == lw.SelfHealDecision(kind="deferred", deferred_by="gpu_unanswered",
                                       gpu_unanswered_for_s=754.0)
    assert held.state == "deferred"
    assert lw.recovery_action(held, MODEL, ENABLED) == HOLD_TEXT
    first = decide(gpu=lw.GpuWindow(False, None, unanswered_for_s=0.0))
    assert first.deferred_by == "gpu_unanswered", "from the first read that got no answer"

    # A file that answers and shows no load defers nothing, as before.
    assert decide(gpu=lw.GpuWindow(True, 0)).kind == "act"


def test_rule_7a_comes_after_rules_1_to_7_and_before_rules_8_and_9():
    silent = lw.GpuWindow(False, None, unanswered_for_s=30.0)
    # Rules 1 to 7 decide as before, whatever the file does.
    assert decide(gpu=silent, verdict=_verdict(())).kind == "idle"
    assert decide(gpu=silent, switch=OPTED_OUT).kind == "disabled"
    assert decide(gpu=silent, error="is unreadable (x)").kind == "blocked_record"
    three = [_attempt(4000), _attempt(8000), _attempt(12000)]
    assert decide(gpu=silent, history=three).kind == "exhausted"
    assert decide(gpu=silent, history=[_attempt(600)]).kind == "cooldown"
    assert decide(gpu=silent, local=lw.LocalHoldoffs(aborted_at=NOW_MONO - 60)).kind == "cooldown"
    staged = lw.VllmView({"llm": ("STAGED", "LOADING")})
    assert decide(gpu=silent, vllm=staged).deferred_by == "vllm"
    assert decide(gpu=silent, vllm=lw.VllmView(error="manager offline")).deferred_by == "vllm"
    # A reading with load that is still in the window counts until it has left it.
    assert decide(gpu=lw.GpuWindow(True, 900, unanswered_for_s=30.0)).deferred_by == "gpu"
    assert decide(gpu=lw.GpuWindow(True, 0, unanswered_for_s=30.0)).deferred_by == "gpu_unanswered"

    # Where rule 8 or rule 9 would decide, the file's silence does.
    assert decide(activity=_activity([_ticket()])).deferred_by == "runs"
    run = decide(gpu=silent, activity=_activity([_ticket()]))
    assert (run.deferred_by, run.runs) == ("gpu_unanswered", ())
    running = decide(gpu=silent, activity=_activity(continuous={"wf-c:1": 990.0}))
    assert (running.deferred_by, running.continuous) == ("gpu_unanswered", ())
    after_quiescing = lw.LocalHoldoffs(deferred_at=NOW_MONO - 60, deferred_by="runs",
                                       deferred_recovery="R")
    assert decide(local=after_quiescing).recovery == "R"
    held = decide(gpu=silent, local=after_quiescing)
    assert (held.deferred_by, held.recovery) == ("gpu_unanswered", None)
    blocked = _activity([_ticket(in_gate=True)])
    assert decide(activity=blocked).kind == "act"
    assert decide(gpu=silent, activity=blocked).deferred_by == "gpu_unanswered"
    assert decide(gpu=silent, history=[_attempt(4000)]).attempts_in_24h == 1


def test_the_hold_changes_no_decision_but_those_of_rules_8_and_9():
    """For a stalled model and every combination of the other inputs, the
    decision with the file's silence is the decision without it, except
    where rule 8 or rule 9 decided."""
    grid = itertools.product(
        (ENABLED, OPTED_OUT),
        (None, "is unreadable (x)"),
        ((), (600,), (4000,), (4000, 8000, 12000)),  # no attempt, cooldown, one, exhausted
        (None, 60, 4000),  # an aborted attempt: none, within 30 min, past them
        (lw.VllmView(), lw.VllmView({"llm": ("STAGED", "LOADING")}),
         lw.VllmView(error="manager offline")),
        (None, 0, 1),  # the window: no reading, no load, load
        (None, _activity([_ticket()]), _activity([_ticket(in_gate=True)]),
         _activity(continuous={"wf-c:1": 990.0})),
        (None, (60, "runs"), (60, "gpu_unanswered"), (601, "runs")),  # a hold-off: none, on, over
        (0.0, 754.0))
    combinations = held_back = 0
    for switch, error, ages, aborted, vllm, reading, activity, holdoff, unanswered in grid:
        local = lw.LocalHoldoffs(
            aborted_at=None if aborted is None else NOW_MONO - aborted,
            deferred_at=None if holdoff is None else NOW_MONO - holdoff[0],
            deferred_by=None if holdoff is None else holdoff[1],
            deferred_recovery=None if holdoff is None else "R")
        inputs = dict(history=[_attempt(age) for age in ages], switch=switch, activity=activity,
                      vllm=vllm, local=local, error=error)
        window = lw.GpuWindow(reading is not None, reading)

        # What the other rules decide: the rule's input is not set.
        before = decide(gpu=window, **inputs)
        held = decide(gpu=replace(window, unanswered_for_s=unanswered), **inputs)

        by_rule_6_or_7 = before.kind == "deferred" and (
            before.vllm_model is not None or before.vllm_error is not None
            or before.gpu_max_permille is not None)
        if before.kind == "act" or (before.kind == "deferred" and not by_rule_6_or_7):
            assert held == lw.SelfHealDecision(
                kind="deferred", deferred_by="gpu_unanswered", gpu_unanswered_for_s=unanswered,
                attempts_in_24h=before.attempts_in_24h)
            held_back += 1
        else:
            assert held == before
        combinations += 1
    # Held back: the switch on, the record readable, no cooldown and no limit, no vLLM
    # model loading and no GPU load, which is 2 * 2 * 2 * 4 * 4 * 2 of the combinations.
    assert (combinations, held_back) == (13824, 256)


# ------------------------------------------------------------ during the hold

@pytest.mark.parametrize("how", ["read", "power"])
def test_a_load_that_stalls_during_the_hold_is_reported_and_not_restarted(
        scenario, standstill, caplog, how):
    caplog.set_level(logging.INFO)
    s = scenario()
    load = write_gpu_node(s.sys)
    standstill(load, how)

    s.ticks(2)  # LOADING for less than 60 s: the start read the file, no tick has
    assert s.watchdog._gpu_reader.unanswered_for_s() is not None
    assert s.watchdog._last_obs.gpu.unanswered_for_s is None, "only a sampled tick says so"

    s.ticks(29)  # 15 minutes of LOADING: the 31st tick finds the model stalled

    view = s.watchdog.view
    assert view.stalled == (MODEL,), "the stall verdict does not use the GPU"
    assert decided(s) == ("deferred", "gpu_unanswered")
    # What the device reports: /feature-configurations, the shadow, the run gate.
    health = lw.model_annotations(MODEL, "LOADING", records_dir=s.records)["loadHealth"]
    assert health["state"] == "stalled"
    assert health["recoveryAction"] == HOLD_TEXT
    assert health["selfHeal"] == {"state": "deferred", "until": None}
    assert health["activity"]["gpuMaxPercentLastWindow"] is None
    self_heal = lw.self_heal_document(lw._fresh_view(), s.records)
    assert (self_heal["enabled"], self_heal["disabledBy"]) == (True, None)
    assert (self_heal["state"], self_heal["deferredBy"]) == ("deferred", "gpu_unanswered")
    assert (self_heal["attemptsIn24h"], self_heal["last"]) == (0, None)
    assert lw.stall_for(MODEL).recovery_action == HOLD_TEXT
    # The log: the stall with its recovery text, and why self-heal waits.
    stalled = messages(caplog, logging.WARNING, "Triton model {0} is stalled".format(MODEL))
    assert len(stalled) == 1 and stalled[0].endswith(". Recovery: " + HOLD_TEXT)
    obs = s.watchdog._last_obs
    loading = "{0} for {1} (suspected culprit)".format(
        MODEL, lw.fmt_dur(obs.now_mono - obs.loading[MODEL].since_mono))
    assert view.decision.gpu_unanswered_for_s >= 13 * 60, "since the first sampled tick"
    assert messages(caplog, logging.WARNING, "SELF-HEAL") == [HOLD_LINE.format(
        loading=loading, path=load, time=lw.fmt_dur(view.decision.gpu_unanswered_for_s))]

    s.ticks(240)  # two more hours without an answer

    assert s.watchdog.view.stalled == (MODEL,)
    assert decided(s) == ("deferred", "gpu_unanswered")
    assert s.killer.calls == [] and s.exiter.calls == []
    assert attempts_of(s) is None, "no attempt began: the record was not even probed"
    assert s.activity.state() == ra.STATE_IDLE
    assert messages(caplog, logging.INFO, "SELF-HEAL quiescing") == []
    # At most one line every 10 minutes: every 20th tick of 30.4 s.
    assert len(messages(caplog, logging.WARNING, "SELF-HEAL deferred: ")) == 13
    assert len(messages(caplog, logging.WARNING, "The GPU load file")) == 1
    assert len(messages(caplog, logging.WARNING, "Triton model")) == 1


def test_the_hold_is_reported_and_not_the_runs_in_flight(scenario, standstill):
    s = scenario()
    load = write_gpu_node(s.sys, value="0")
    s.ticks(30)
    ticket = s.activity.start_run("execution", "exec-1", models=("model-b",), workflow="wf-1",
                                  bind=False)
    s.ticks(1)
    assert s.watchdog.view.stalled == (MODEL,)
    assert decided(s) == ("deferred", "runs"), "the file answers: rule 8"

    gpu = standstill(load)
    s.ticks(1)
    assert decided(s) == ("deferred", "gpu_unanswered"), "rule 7a comes before rule 8"
    assert s.watchdog.view.recovery_action == HOLD_TEXT
    s.activity.finish_run(ticket)
    s.ticks(1)
    assert decided(s) == ("deferred", "gpu_unanswered")
    assert s.killer.calls == []

    gpu.end()
    s.ticks(1)
    assert s.killer.calls == [(os.getpid(), signal.SIGTERM)]


# ------------------------------------------------------------- after the hold

@pytest.mark.parametrize("how", ["read", "power"])
def test_self_heal_acts_again_once_the_file_answers(scenario, standstill, caplog, how):
    caplog.set_level(logging.INFO)
    s = scenario()
    load = write_gpu_node(s.sys)
    gpu = standstill(load, how)
    s.ticks(61)  # 30 minutes: the stall began during the hold
    assert decided(s) == ("deferred", "gpu_unanswered")
    assert s.killer.calls == []

    gpu.end()
    s.ticks(1)

    # The stall needs no new 15 minutes: the restart follows at the first tick
    # whose reads come back, as attempt 1 of the 3 in 24 h.
    assert s.killer.calls == [(os.getpid(), signal.SIGTERM)]
    assert s.watchdog.signalled
    again = "The GPU load file {0} answers again after ".format(load)
    assert len(messages(caplog, logging.INFO, again)) == 1
    attempts = attempts_of(s)
    assert [a["attempt"] for a in attempts] == [1]
    assert attempts[0]["action"] == "backend_restart"
    (model,) = attempts[0]["models"]
    assert model["name"] == MODEL and model["loadingForSeconds"] >= 30 * 60, (
        "the time during the hold counts")
    assert messages(caplog, logging.ERROR, "SELF-HEAL: restarting the LocalServer backend")


def test_one_read_without_an_answer_holds_self_heal_back_until_the_next_one_with_one(
        scenario, standstill):
    s = scenario()
    load = write_gpu_node(s.sys, value="0")
    s.ticks(30)
    # For example a power transition that takes longer than the time limit.
    gpu = standstill(load, "power")
    s.ticks(1)
    assert s.watchdog.view.stalled == (MODEL,)
    assert decided(s) == ("deferred", "gpu_unanswered")
    assert s.killer.calls == []

    gpu.end()
    s.ticks(1)
    assert s.killer.calls == [(os.getpid(), signal.SIGTERM)], "one tick later"


@pytest.mark.parametrize("then,expected", [
    ("gpu_load", ("deferred", "gpu")),
    ("kill_file", ("disabled", None)),
    ("vllm", ("deferred", "vllm")),
    ("run", ("deferred", "runs")),
    ("recent_attempt", ("cooldown", None)),
])
def test_once_the_file_answers_the_other_rules_decide(scenario, standstill, then, expected):
    state = {"vllm": {}}
    s = scenario(vllm=lambda: state["vllm"])
    load = write_gpu_node(s.sys)
    gpu = standstill(load)
    s.ticks(40)
    assert decided(s) == ("deferred", "gpu_unanswered")

    gpu.end("250" if then == "gpu_load" else "0")
    if then == "kill_file":
        open(os.path.join(s.records, "self-heal.disabled"), "w").close()
    elif then == "vllm":
        state["vllm"] = {"llm": ("LOADING", "LOADING")}
    elif then == "run":
        s.activity.start_run("execution", "exec-1", models=("model-b",), workflow="wf-1",
                             bind=False)
    elif then == "recent_attempt":
        lw.write_record(s.records, {"schema": 1, "attempts": [{
            "attempt": 1, "requestedAt": lw.iso(s.clock.wall() - 60),
            "action": "backend_restart"}]})
    s.ticks(1)

    assert s.watchdog.view.stalled == (MODEL,)
    assert decided(s) == expected
    assert s.killer.calls == []


# -------------------------------------------- the re-check before the commit

@pytest.mark.parametrize("how", ["read", "power"])
def test_the_recheck_before_the_commit_holds_the_restart_back(
        scenario, standstill, caplog, monkeypatch, how):
    caplog.set_level(logging.INFO)
    s = scenario()
    load = write_gpu_node(s.sys, value="0")
    begun = []

    def drain():
        # The last step before the re-check: from here on the file gives no answer.
        if not begun:
            begun.append(standstill(load, how))
        return []

    monkeypatch.setattr(s.watchdog, "_drain", drain)

    s.ticks(31)

    assert messages(caplog, logging.WARNING, "SELF-HEAL") == [HELD_AT_COMMIT.format(path=load)]
    assert len(messages(caplog, logging.INFO, "SELF-HEAL quiescing")) == 1
    assert s.killer.calls == [] and not s.watchdog.signalled
    assert attempts_of(s) == [], "the record was probed, and no attempt was written"
    assert s.activity.state() == ra.STATE_IDLE, "the quiesce has ended"
    decision = s.watchdog.view.decision
    assert (decision.kind, decision.deferred_by, decision.recovery) == (
        "deferred", "gpu_unanswered", HOLD_TEXT)

    # The file answers again at once. No new quiesce for 5 minutes all the same,
    # as after every deferral at the commit, with the reason that was recorded.
    begun[0].end()
    s.ticks(9)
    assert len(messages(caplog, logging.INFO, "SELF-HEAL quiescing")) == 1
    assert decided(s) == ("deferred", "gpu_unanswered")
    assert s.watchdog.view.recovery_action == HOLD_TEXT
    assert s.killer.calls == []

    s.ticks(2)
    assert len(messages(caplog, logging.INFO, "SELF-HEAL quiescing")) == 2
    assert s.killer.calls == [(os.getpid(), signal.SIGTERM)]


# ------------------------------------------------------------------- unchanged

@pytest.mark.parametrize("status", [None, "active", "suspended"])
def test_a_file_that_answers_never_holds_self_heal_back(scenario, status):
    with_file = scenario(root="with-file", limit_s=lw.GPU_READ_TIMEOUT_S)
    load = write_gpu_node(with_file.sys, value="0")
    if status is not None:
        write_gpu_power_status(load, status)
    without_file = scenario(root="without-file", limit_s=lw.GPU_READ_TIMEOUT_S)

    def tick(s):
        s.ticks(1)
        assert s.watchdog._last_obs.gpu.unanswered_for_s is None
        view = s.watchdog.view
        return view.stalled, view.decision.kind, view.decision.deferred_by, list(s.killer.calls)

    for number in range(1, 32):
        assert tick(with_file) == tick(without_file), "tick {0}".format(number)

    assert with_file.watchdog.gpu_node == load
    assert without_file.watchdog.gpu_node is None
    for s in (with_file, without_file):
        assert s.killer.calls == [(os.getpid(), signal.SIGTERM)], "healed at the 31st tick"
    assert with_file.watchdog._gpu_reader.unanswered_for_s() is None
    assert waiting_reads() == []


@pytest.mark.parametrize("failure", ["malformed", "gone"])
def test_a_read_that_fails_does_not_hold_self_heal_back(scenario, failure):
    s = scenario(limit_s=lw.GPU_READ_TIMEOUT_S)
    load = write_gpu_node(s.sys, value="0")
    s.ticks(2)  # the node is found while the file reads
    assert s.watchdog.gpu_node == load
    if failure == "malformed":
        with open(load, "w") as handle:
            handle.write("busy\n")
    else:
        os.remove(load)

    s.ticks(29)

    # As before: a failed read is skipped, and no reading defers nothing.
    assert s.watchdog._last_obs.gpu == lw.GpuWindow(False, None, None)
    assert s.killer.calls == [(os.getpid(), signal.SIGTERM)]
    assert s.watchdog._gpu_reader.unanswered_for_s() is None
