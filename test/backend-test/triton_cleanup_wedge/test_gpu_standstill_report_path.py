# Copyright 2027 Amazon Web Services, Inc.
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
"""A Standstill on the report path of the Load_Watchdog
(rainier-vl-engine-support, design DD19).

A Standstill is a power transition of the GPU that does not end. The
GPU_Power_Watch reports it, and ``app.py`` installs the watch with
``load_watchdog.set_gpu_power_watch``. While one lasts, every document of
the shadow ``dda-model-status`` reports each model that needs the GPU as
``UNAVAILABLE`` and carries the key ``gpuStandstill``. The shadow has three
writers, and all of them build their document with
``load_watchdog.build_model_status_snapshot``: the hand-off of the list
route ``GET /feature-configurations``, the route
``GET /feature-configurations/gpu-status``, whose answer is the document,
and the watchdog's tick, through ``_maybe_report``.

The cases:

* with a watch in a Standstill, the three writers hand the reporter the
  same overlaid statuses and the same ``gpuStandstill``;
* a model that Triton's index does not name, which the documents name for
  its load outcome record, reads the same in the three documents, in a
  Standstill and outside one;
* with a watch and no Standstill the key is ``None``, which takes it out of
  the shadow's reported state, and the statuses are Triton's own;
* a Standstill that starts while Triton's statuses stay ``READY`` makes the
  watchdog's report due, and so does its end, also on a station whose
  repository holds no model, where the key is all that changes;
* the watchdog's observation, its verdict and its self-heal take Triton's
  own statuses while the report shows the overlaid ones;
* with no watch each document and each report are what they were.

Honesty guard: the watch of most cases is a stand-in whose Standstill the
test sets (``gpu_standstill_fakes.FakeWatch``). Which model needs the GPU,
and the overlay of the statuses, are the real watch's own functions, so the
rule is not written a second time there. One case runs the real watch over
a sysfs of the test's own, through the five reads. Triton is a fake index,
the reporter is a recorder, and the clocks are fakes that only ``sleep``
advances (``watchdog_fakes``). Nothing talks to Greengrass, and no test
reads this host's ``/sys``.

Runs under ``--noconftest`` with ``test/backend-test`` on the path, as the
other suites of this directory do:

    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/triton_cleanup_wedge/test_gpu_standstill_report_path.py \
        -q -p no:cacheprovider --noconftest
"""
import json
import os
import sys
import tempfile
import types
from unittest.mock import MagicMock

import pytest

from dda_triton import load_watchdog as lw
from dda_triton import model_status_records as msr
from dda_triton import provider_visibility as pv
from utils import model_status_shadow as mss
from utils import run_activity as ra

from gpu_standstill_fakes import FakeWatch, RealWatch
from triton_cleanup_wedge.fakes import FakeTime, import_with_awsiot_stubs, write_entry
from triton_cleanup_wedge.watchdog_fakes import MODEL, Scenario

# dao.sqlite_db, which the routes' module imports, reads this at import.
os.environ.setdefault("COMPONENT_WORK_PATH", tempfile.mkdtemp(prefix="dda-standstill-report-"))

#: The start of the tests' wall clock, in seconds since the epoch.
WALL = 1_790_000_000.0
#: What a watch reports during the Standstill of these tests.
STANDSTILL = {"since": msr.utc_iso(WALL - 60.0), "runtimeStatus": "suspending"}

#: The station's three vision models, each READY in Triton's index, and the
#: Active_Provider_Record of each. One runs on the GPU. One runs on the CPU
#: by design, and its record says so. One has no record, and so it counts
#: as needing the GPU: the rule fails closed.
ON_GPU, ON_CPU, NO_RECORD = "model-gpu", "model-cpu", "model-bare"
RECORDS = {
    ON_GPU: {"runtime": "onnx", "gpuRequested": True, "gpuActive": True},
    ON_CPU: {"runtime": "onnx", "gpuRequested": False, "gpuActive": False},
    NO_RECORD: None,
}
TRITON = {ON_GPU: "READY", ON_CPU: "READY", NO_RECORD: "READY"}
OVERLAID = {ON_GPU: "UNAVAILABLE", ON_CPU: "READY", NO_RECORD: "UNAVAILABLE"}


@pytest.fixture
def install(monkeypatch):
    """Installs a watch on the report path, as ``app.py`` does, and puts
    back what the module held when the test ends."""
    monkeypatch.setattr(lw, "_gpu_power_watch", lw._gpu_power_watch)
    return lw.set_gpu_power_watch


@pytest.fixture(scope="module")
def feature_config():
    """``endpoints.feature_config``, the module of the two routes. Two
    modules that it imports need what only a backend image holds, and are
    stand-ins where they cannot be imported, as in the other suites of the
    surfaces."""
    installed = []

    def register(name, module):
        if name in sys.modules:
            return
        try:
            __import__(name)
        except ImportError:
            sys.modules[name] = module
            installed.append(name)

    server_setup = types.ModuleType("utils.server_setup")
    for attr in ("input_cfg_accessor", "output_cfg_accessor", "lfv_edge_agent",
                 "iot_shadow_accessor"):
        setattr(server_setup, attr, MagicMock())
    register("utils.server_setup", server_setup)
    triton_edge_client = types.ModuleType("dda_triton.triton_edge_client")
    triton_edge_client.TritonEdgeClient = MagicMock()
    register("dda_triton.triton_edge_client", triton_edge_client)
    try:
        return import_with_awsiot_stubs("endpoints.feature_config")
    finally:
        for name in installed:
            sys.modules.pop(name, None)


def write_provider_record(repo, model, record):
    """The Active_Provider_Record of ``model``, where the stub writes it:
    in the version directory of the model's ``base_`` entry."""
    if record is None:
        return
    path = os.path.join(repo, "base_" + model, "1", pv.ACTIVE_PROVIDER_RECORD)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(dict(record, modelId="base_{0}_1".format(model)), handle)


class Station:
    """A device with the three models, a watchdog over it whose reporter
    records each document, and the two routes on the same Triton index.
    The routes' reporter is the same recorder."""

    def __init__(self, tmp_path, monkeypatch, feature_config=None, models=TRITON, **how):
        clock = FakeTime(start=5000.0, wall_start=WALL)
        self.scenario = s = Scenario(tmp_path, lw, ra, clock=clock, kill_file=True, **how)
        self.clock = clock
        self.index = s.index
        self.reports = s.reporter
        s.index.states = {}
        for model, state in models.items():
            write_entry(s.repo, model)
            write_provider_record(s.repo, model, RECORDS[model])
            for name in (model, "base_" + model, "marshal_" + model):
                s.index.set(name, state)
        monkeypatch.setattr(pv, "TRITON_MODEL_DIR", s.repo)
        monkeypatch.setattr(pv, "_last_gpu_degraded", None)
        monkeypatch.setattr(lw, "_WATCHDOG", s.watchdog)
        monkeypatch.setattr(mss, "report", s.reporter)
        if feature_config is not None:
            fcu = feature_config.feature_configs_utils
            monkeypatch.setattr(feature_config, "get_is_triton", lambda: True)
            monkeypatch.setattr(feature_config, "TritonEdgeClient",
                                types.SimpleNamespace(get_instance=lambda: s.index))
            monkeypatch.setattr(fcu, "triton_repo_has_models", lambda: bool(s.index.states))
            monkeypatch.setattr(fcu, "get_default_configs_lfv", lambda m: {"modelAlias": m})
        self.api = feature_config

    def tick(self):
        """One tick of the watchdog, at the clock's time."""
        self.scenario.watchdog.tick()

    def ticks(self, count):
        """``count`` ticks, each one interval of the watchdog after the
        one before."""
        self.scenario.ticks(count)

    def documents(self):
        """Every document that a writer handed the reporter, in order."""
        return [call[0] for call in self.reports.calls]


@pytest.fixture
def station(tmp_path, monkeypatch, feature_config):
    return Station(tmp_path, monkeypatch, feature_config)


def states(document):
    """model -> state, of the document's ``modelReadiness``."""
    return {entry["model"]: entry["state"] for entry in document["modelReadiness"]["models"]}


def gpu_statuses(document):
    """model -> status, of the document's per-model map of the GPU
    fallback, which holds the models that have a record."""
    return {name: entry["status"] for name, entry in document["models"].items()}


def without_times(document):
    """The document without the two times of its making."""
    copy = json.loads(json.dumps(document))
    copy.pop("updatedAt")
    copy["modelReadiness"].pop("updatedAt")
    return copy


# ------------------------------------------------------------- the three writers

def test_the_three_writers_hand_the_reporter_the_same_overlaid_document(station, install):
    install(FakeWatch(STANDSTILL))

    station.tick()
    entries = station.api.list_feature_configs()
    answer = station.api.get_gpu_status()

    tick, list_route, status_route = station.documents()
    for document in (tick, list_route, status_route):
        assert document["gpuStandstill"] == STANDSTILL
        # Every key of the document is built from the overlaid statuses.
        assert states(document) == OVERLAID
        assert gpu_statuses(document) == {ON_GPU: "UNAVAILABLE", ON_CPU: "READY"}
        readiness = document["modelReadiness"]
        assert readiness["readyModels"] == 1
        assert [(entry["model"], entry["status"]) for entry in readiness["notReady"]] == [
            (NO_RECORD, "UNAVAILABLE"), (ON_GPU, "UNAVAILABLE")]
    assert without_times(tick) == without_times(list_route) == without_times(status_route)
    # The answer of the GPU-status route is the document that it reports.
    assert answer is status_route
    # The hand-off of the list route does not depend on what the list shows.
    assert sorted(entry.modelName for entry in entries) == sorted(TRITON)
    # Triton's own statuses did not change.
    assert {name: state for name, (state, _reason) in station.index.index_states().items()
            if lw.is_component(name)} == TRITON


def test_with_a_watch_and_no_standstill_the_key_is_null(station, install):
    install(FakeWatch())

    station.tick()
    station.api.list_feature_configs()
    station.api.get_gpu_status()

    documents = station.documents()
    assert len(documents) == 3
    for document in documents:
        # None is what takes a key out of the shadow's reported state.
        assert "gpuStandstill" in document and document["gpuStandstill"] is None
        assert states(document) == TRITON
        assert gpu_statuses(document) == {ON_GPU: "READY", ON_CPU: "READY"}
        assert document["modelReadiness"]["notReady"] == []


#: A model that Triton's index does not name: it was published after the
#: backend started and was never loaded since. Its entry stands in the
#: repository, and its Startup recorded a load outcome, for which the
#: feature-config list and ``readiness_parts`` name it.
UNLISTED = "model-late"


def add_unlisted_model(station, record=None):
    """Puts such a model on the station, with ``record`` as its
    Active_Provider_Record where one is given."""
    write_entry(station.scenario.repo, UNLISTED)
    write_provider_record(station.scenario.repo, UNLISTED, record)
    assert msr.write_load_outcome(UNLISTED, state=None, reason="the backend did not answer",
                                  records_dir=station.scenario.records)


def not_ready(document):
    """model -> status, of the document's entries that are not ready."""
    return {entry["model"]: entry["status"] for entry in document["modelReadiness"]["notReady"]}


def three_documents(station):
    """The documents of the tick, of the list route's hand-off and of the
    GPU-status route, each made once."""
    station.tick()
    station.api.list_feature_configs()
    station.api.get_gpu_status()
    tick, list_route, status_route = station.documents()
    return tick, list_route, status_route


def test_a_model_that_triton_does_not_list_reads_the_same_in_the_three_documents(
        station, install):
    """The hand-off of the list route names such a model in its statuses,
    so the builder overlays it there. The tick and the GPU-status route
    have Triton's index, which does not name it: ``readiness_parts`` adds
    it, and takes the same overlay for it."""
    add_unlisted_model(station)
    watch = FakeWatch(STANDSTILL)
    install(watch)
    tick, list_route, status_route = three_documents(station)
    for document in (tick, list_route, status_route):
        assert document["gpuStandstill"] == STANDSTILL
        # It has no record, so it needs the GPU: the rule fails closed.
        assert states(document) == dict(OVERLAID, **{UNLISTED: "UNAVAILABLE"})
        assert not_ready(document)[UNLISTED] == "UNAVAILABLE"
    assert without_times(tick) == without_times(list_route) == without_times(status_route)
    # Triton's index does not name it, as before.
    assert UNLISTED not in station.index.index_states()

    # The Standstill ends: the model reads what it read before.
    watch.current = None
    station.clock.sleep(30.0)
    station.tick()
    ended = station.documents()[-1]
    assert ended["gpuStandstill"] is None
    assert states(ended) == dict(TRITON, **{UNLISTED: "UNKNOWN"})
    assert not_ready(ended) == {UNLISTED: "UNKNOWN"}


@pytest.mark.parametrize("watch", [None, FakeWatch()], ids=["no-watch", "no-standstill"])
def test_a_model_that_triton_does_not_list_reads_unknown_outside_a_standstill(
        station, install, watch):
    add_unlisted_model(station)
    install(watch)
    tick, list_route, status_route = three_documents(station)
    for document in (tick, list_route, status_route):
        assert states(document) == dict(TRITON, **{UNLISTED: "UNKNOWN"})
        assert not_ready(document) == {UNLISTED: "UNKNOWN"}
    assert without_times(tick) == without_times(list_route) == without_times(status_route)


def test_a_model_that_triton_does_not_list_and_that_runs_on_the_cpu_keeps_its_state(
        station, install):
    """Its record says that it does not run on the GPU, so a Standstill
    leaves it as it is, in each document. The three are not held equal
    here: the hand-off of the list route names the model in its statuses,
    so its document alone has the model in the per-model map of the GPU
    fallback, with a watch and without one."""
    add_unlisted_model(station, RECORDS[ON_CPU])
    install(FakeWatch(STANDSTILL))
    for document in three_documents(station):
        assert document["gpuStandstill"] == STANDSTILL
        assert states(document) == dict(OVERLAID, **{UNLISTED: "UNKNOWN"})
        assert not_ready(document)[UNLISTED] == "UNKNOWN"


@pytest.mark.parametrize("standstill", [None, STANDSTILL], ids=["none", "standstill"])
def test_the_gpu_status_route_has_the_key_on_an_empty_repository(
        station, install, standstill):
    """A station with no Triton model, whose route builds the document
    without a Triton server. It reports a Standstill all the same."""
    station.index.states = {}
    install(FakeWatch(standstill))

    answer = station.api.get_gpu_status()

    assert answer["gpuStandstill"] == standstill
    assert answer["models"] == {} and answer["modelReadiness"]["models"] == []
    assert station.documents() == [answer]


# ------------------------------------------------------------------- no watch

DOCUMENT_KEYS = {"gpuDegraded", "gpuChainModels", "gpuActiveModels", "models", "updatedAt",
                 "modelReadiness", "selfHeal"}


def test_with_no_watch_every_document_is_what_it_was(station, install):
    install(None)

    station.tick()
    station.api.list_feature_configs()
    station.api.get_gpu_status()

    documents = station.documents()
    assert len(documents) == 3
    for document in documents:
        assert set(document) == DOCUMENT_KEYS
        assert states(document) == TRITON
    # The watchdog compares what it compared before: the two keys.
    assert set(json.loads(station.scenario.watchdog._last_report_signature)) == {
        "modelReadiness", "selfHeal"}


def test_a_watch_that_is_taken_out_leaves_no_key(station, install):
    install(FakeWatch(STANDSTILL))
    assert lw.build_model_status_snapshot(TRITON)["gpuStandstill"] == STANDSTILL

    install(None)

    document = lw.build_model_status_snapshot(TRITON)
    assert set(document) == DOCUMENT_KEYS and states(document) == TRITON


# -------------------------------------------------- when a report becomes due

def test_the_start_and_the_end_of_a_standstill_each_make_a_report_due(station, install):
    watch = FakeWatch()
    install(watch)
    station.ticks(1)
    assert [document["gpuStandstill"] for document in station.documents()] == [None]
    station.ticks(5)
    assert len(station.documents()) == 1, "nothing changes: no report is due"

    # A Standstill starts. Triton's index reads READY for every model, as
    # before: nothing that the watchdog reads from Triton has changed.
    watch.current = dict(STANDSTILL)
    station.ticks(1)

    assert len(station.documents()) == 2
    started = station.documents()[-1]
    assert started["gpuStandstill"] == STANDSTILL and states(started) == OVERLAID
    station.ticks(5)
    assert len(station.documents()) == 2, "while it lasts nothing new is reported"

    # It ends.
    watch.current = None
    station.ticks(1)

    assert len(station.documents()) == 3
    ended = station.documents()[-1]
    assert ended["gpuStandstill"] is None and states(ended) == TRITON
    station.ticks(5)
    assert len(station.documents()) == 3


def test_the_heartbeat_runs_while_a_standstill_lasts(station, install):
    """The models that a Standstill makes unusable are entries that are not
    ready, whose report is repeated every 15 minutes."""
    install(FakeWatch(STANDSTILL))
    station.ticks(1)
    assert len(station.documents()) == 1
    station.ticks(29)
    assert len(station.documents()) == 1, "870 s after the report"

    station.ticks(1)

    assert len(station.documents()) == 2
    assert station.documents()[-1]["gpuStandstill"] == STANDSTILL


@pytest.mark.parametrize("models", [{}, {ON_CPU: "READY"}], ids=["no-model", "cpu-model-alone"])
def test_the_key_alone_makes_a_report_due(tmp_path, monkeypatch, install, models):
    """A station whose repository holds no model, and one whose only model
    runs on the CPU: a Standstill changes no status there, and the report
    is due by the key."""
    station = Station(tmp_path, monkeypatch, models=models,
                      repo_has_models=lambda: bool(models))
    watch = FakeWatch()
    install(watch)
    station.ticks(3)
    assert [document["gpuStandstill"] for document in station.documents()] == [None]

    watch.current = dict(STANDSTILL)
    station.ticks(3)
    watch.current = None
    station.ticks(3)

    documents = station.documents()
    assert [document["gpuStandstill"] for document in documents] == [None, STANDSTILL, None]
    assert [states(document) for document in documents] == [models] * 3


def test_a_report_that_is_dropped_is_made_again_at_the_next_tick(station, install):
    """The reporter drops a report inside its debounce window. The start of
    a Standstill stays due until a report of it is taken."""
    watch = FakeWatch()
    install(watch)
    station.ticks(1)
    watch.current = dict(STANDSTILL)
    station.reports.result = "dropped"
    station.ticks(2)
    assert [document["gpuStandstill"] for document in station.documents()] == [
        None, STANDSTILL, STANDSTILL]

    station.reports.result = "scheduled"
    station.ticks(3)

    assert len(station.documents()) == 4


# ------------------------------------- the watchdog goes by Triton's statuses

@pytest.mark.parametrize("kill_file, decision", [(True, "disabled"), (False, "act")],
                         ids=["self-heal-off", "self-heal-on"])
def test_the_watchdog_decides_by_tritons_own_statuses(
        tmp_path, monkeypatch, install, kill_file, decision):
    """A load that is wedged while a Standstill is reported. The report
    shows the model as the overlay has it. The watchdog sees it LOADING, as
    Triton has it, finds it stalled, and decides as it does without a
    watch: with self-heal on, it restarts the backend."""
    install(FakeWatch(STANDSTILL))
    s = Scenario(tmp_path, lw, ra, kill_file=kill_file,
                 clock=FakeTime(start=5000.0, wall_start=WALL))
    monkeypatch.setattr(lw, "_WATCHDOG", s.watchdog)

    s.until_stalled()

    view = s.watchdog.view
    assert s.watchdog._last_obs.statuses == {MODEL: "LOADING"}
    assert view.stalled == (MODEL,)
    assert view.health[MODEL].state == "stalled"
    assert view.decision.kind == decision
    assert bool(s.killer.calls) is (decision == "act")
    # The report of the same tick.
    reported = s.reporter.calls[-1][0]
    assert reported["gpuStandstill"] == STANDSTILL
    assert reported["modelReadiness"]["models"] == [
        {"model": MODEL, "state": "UNAVAILABLE", "stalled": False}]


# --------------------------------------------------------------- the real watch

def test_the_real_watch_through_the_five_reads(station, install, tmp_path):
    """The GPU_Power_Watch itself, over a sysfs of the test's own in which
    the GPU's power status comes to stand at a transition."""
    real = RealWatch(tmp_path / "host")
    install(real.watch)
    station.ticks(1)
    assert [document["gpuStandstill"] for document in station.documents()] == [None]

    for _ in range(4):
        real.read("resuming")
    station.ticks(1)
    assert len(station.documents()) == 1, "four reads of a transition are no Standstill"

    real.read("resuming")
    station.ticks(1)

    assert len(station.documents()) == 2
    document = station.documents()[-1]
    # Since the first of the five reads, which was the watch's second.
    assert document["gpuStandstill"] == {"since": msr.utc_iso(RealWatch.EPOCH + 2.0),
                                         "runtimeStatus": "resuming"}
    assert states(document) == OVERLAID

    real.end()
    station.ticks(1)

    assert len(station.documents()) == 3
    assert station.documents()[-1]["gpuStandstill"] is None
    assert states(station.documents()[-1]) == TRITON
