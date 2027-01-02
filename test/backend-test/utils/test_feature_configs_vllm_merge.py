# Copyright 2025 Amazon Web Services, Inc.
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
"""Verification for the vLLM model-state merge into the feature-config
status (vllm-triton-inference task 12.1; Requirements 4.6, 4.7, 4.10).

Runs without the device container: only the runtime-image-only ``awsiot``
modules are stubbed while ``utils.feature_configs_utils`` is imported
(the established sys.modules-stubbing pattern in this test tree),
everything else is imported for real. The stubs are removed from
``sys.modules`` immediately after the import so they cannot leak into
other test modules collected in the same session (the imported module
keeps its own references).

The second part holds the Standstill overlay of the feature-config list
(rainier-vl-engine-support, design DD19): while the GPU_Power_Watch reports
a power transition of the GPU that does not end, the entry of each model
that needs the GPU reads ``UNAVAILABLE`` and says why. The watch is the
stand-in of ``gpu_standstill_fakes``, and in one case the real watch over a
sysfs of the test's own.
"""
import json
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

from data_models.common import (
    FeatureConfigurationAPIModel,
    ListFeatureConfigurationAPIModel,
)
from dda_triton import load_watchdog, model_status_records, provider_visibility
from gpu_standstill_fakes import FakeWatch, RealWatch


_installed_stub_names = []


def _register_stub(name, module):
    if name in sys.modules:
        return
    try:
        __import__(name)
    except ImportError:
        sys.modules[name] = module
        _installed_stub_names.append(name)


_awsiot = types.ModuleType("awsiot")
_awsiot_ggipc = types.ModuleType("awsiot.greengrasscoreipc")
_awsiot_ggipc.connect = MagicMock()
_awsiot_ggipc_model = types.ModuleType("awsiot.greengrasscoreipc.model")
_awsiot_ggipc_model.ResourceNotFoundError = type(
    "ResourceNotFoundError", (Exception,), {}
)
_awsiot_ggipc_model.UnauthorizedError = type("UnauthorizedError", (Exception,), {})
_awsiot_ggipc_model.GetConfigurationRequest = MagicMock()
_awsiot.greengrasscoreipc = _awsiot_ggipc
_awsiot_ggipc.model = _awsiot_ggipc_model
_register_stub("awsiot", _awsiot)
_register_stub("awsiot.greengrasscoreipc", _awsiot_ggipc)
_register_stub("awsiot.greengrasscoreipc.model", _awsiot_ggipc_model)

try:
    import utils.feature_configs_utils as feature_utils  # noqa: E402
    from vllm_runtime import ModelState, ModelStatus  # noqa: E402
finally:
    # Drop only the stubs this module installed so later test modules see
    # the host's real import behavior (clean ModuleNotFoundError, or the
    # real package). feature_utils retains its references to the stubs.
    for _name in _installed_stub_names:
        sys.modules.pop(_name, None)
    # Also drop the module imported under the stubs from the cache: later
    # importers must re-evaluate it against the real environment instead
    # of receiving a copy silently wired to the stubs. This module keeps
    # working through its direct ``feature_utils`` reference.
    if _installed_stub_names:
        sys.modules.pop("utils.feature_configs_utils", None)

_DEFAULT_CONFIGS = {
    "modelAlias": "model1",
    "modelMetaData": {},
    "modelVersion": "1.0.0",
    "modelConfidenceThresholds": {},
}

_TRITON_MODELS = [
    {"model_component": "model1", "status": "READY"},
    {"model_component": "model2", "status": "UNAVAILABLE"},
]


@pytest.fixture(autouse=True)
def _no_manager_leak():
    yield
    feature_utils.set_vllm_manager(None)
    feature_utils.set_gpu_power_watch(None)


def _mock_triton_server():
    server = MagicMock()
    server.list_triton_models.return_value = list(_TRITON_MODELS)
    return server


@patch.object(feature_utils, "get_default_configs_lfv", return_value=_DEFAULT_CONFIGS)
def test_no_manager_installed_output_unchanged(_mock_defaults):
    """vLLM-free images: no manager installed, get_features_triton output is
    identical to pre-feature."""
    result = feature_utils.get_features_triton(_mock_triton_server())
    assert [(r.type, r.modelName, r.status) for r in result] == [
        ("TritonModel", "model1", "READY"),
        ("TritonModel", "model2", "UNAVAILABLE"),
    ]


@patch.object(feature_utils, "get_default_configs_lfv", return_value=_DEFAULT_CONFIGS)
def test_manager_states_merge_beside_triton_entries(_mock_defaults):
    """Manager states map LOADING→LOADING, READY→READY, FAILED→FAILED (reason
    retained) as VllmModel entries beside unaltered Triton vision entries."""
    manager = MagicMock()
    manager.list_models.return_value = {
        "llm-ready": ModelStatus(ModelState.READY),
        "llm-loading": ModelStatus(ModelState.LOADING),
        "llm-failed": ModelStatus(ModelState.FAILED, reason="CUDA out of memory"),
        "llm-staged": ModelStatus(ModelState.STAGED),
    }
    feature_utils.set_vllm_manager(manager)

    result = feature_utils.get_features_triton(_mock_triton_server())

    # Vision entries first, unaltered.
    assert [(r.type, r.modelName, r.status) for r in result[:2]] == [
        ("TritonModel", "model1", "READY"),
        ("TritonModel", "model2", "UNAVAILABLE"),
    ]
    vllm = {r.modelName: r for r in result[2:]}
    assert all(r.type == "VllmModel" for r in vllm.values())
    assert vllm["llm-ready"].status == "READY"
    assert vllm["llm-loading"].status == "LOADING"
    assert vllm["llm-staged"].status == "LOADING"
    assert vllm["llm-failed"].status == "FAILED"
    # The backend failure reason is retained (4.6).
    assert vllm["llm-failed"].defaultConfiguration["failureReason"] == (
        "CUDA out of memory"
    )


def test_get_features_vllm_empty_without_manager():
    assert feature_utils.get_features_vllm() == []


# ---------------------------------------------------------------------------
# The Standstill overlay (rainier-vl-engine-support, design DD19)
# ---------------------------------------------------------------------------

#: What the stand-in reports during the Standstill of these tests, and the
#: text that it gives an operator then.
STANDSTILL = {"since": "the time of the first read", "runtimeStatus": "suspending"}
REASON = FakeWatch(STANDSTILL).reason()

#: One vision model of each kind that the rule tells apart, by its
#: Active_Provider_Record: one that runs on the GPU, one that runs on the
#: CPU by design, and one without a record.
ON_GPU, ON_CPU, NO_RECORD = "model-gpu", "model-cpu", "model-bare"
RECORDS = {
    ON_GPU: {"runtime": "onnx", "gpuRequested": True, "gpuActive": True},
    ON_CPU: {"runtime": "onnx", "gpuRequested": False, "gpuActive": False},
}


@pytest.fixture
def repository(tmp_path, monkeypatch):
    """A Triton repository of the test's own that holds the two records,
    where the stub of each model writes its own."""
    for model, record in RECORDS.items():
        version = tmp_path / ("base_" + model) / "1"
        version.mkdir(parents=True)
        (version / provider_visibility.ACTIVE_PROVIDER_RECORD).write_text(
            json.dumps(record), encoding="utf-8")
    monkeypatch.setattr(provider_visibility, "TRITON_MODEL_DIR", str(tmp_path))
    return tmp_path


def listed(kind, name, status="READY", **configuration):
    """An entry of the feature-config list."""
    return ListFeatureConfigurationAPIModel(
        type=kind, modelName=name, status=status,
        defaultConfiguration=dict(configuration, modelAlias=name))


def answered(kind, name, status):
    """The answer of a start or a stop: it has no configuration."""
    return FeatureConfigurationAPIModel(type=kind, modelName=name, status=status)


def one_entry_of_each_kind():
    return [
        listed("TritonModel", ON_GPU),
        listed("TritonModel", ON_CPU),
        listed("TritonModel", NO_RECORD, status="LOADING"),
        listed("VllmModel", "llm-ready"),
        listed("VllmModel", "llm-failed", status="FAILED", failureReason="CUDA out of memory"),
        listed("LFVModel", "model-lfv", status="RUNNING"),
        answered("TritonModel", ON_GPU, "LOADING"),
        answered("TritonModel", ON_CPU, "LOADING"),
    ]


def as_reported(entries):
    return [entry.model_dump() for entry in entries]


def test_with_no_watch_the_overlay_returns_the_entries_as_they_are(repository):
    entries = one_entry_of_each_kind()

    assert feature_utils.standstill_overlay(entries) is entries


def test_with_a_watch_and_no_standstill_the_overlay_returns_the_entries_as_they_are(
        repository):
    feature_utils.set_gpu_power_watch(FakeWatch())
    entries = one_entry_of_each_kind()

    assert feature_utils.standstill_overlay(entries) is entries


def test_the_rule_of_the_overlay_with_one_entry_of_each_kind(repository):
    """In a Standstill: a vision model needs the GPU unless its record reads
    ``gpuActive: false``, so one without a record needs it. A vLLM model
    needs it. The rule fails closed, so a model of any other type needs it."""
    feature_utils.set_gpu_power_watch(FakeWatch(STANDSTILL))
    entries = one_entry_of_each_kind()
    before = as_reported(entries)

    overlaid = feature_utils.standstill_overlay(entries)

    assert as_reported(overlaid) == [
        {"type": "TritonModel", "modelName": ON_GPU, "status": "UNAVAILABLE",
         "defaultConfiguration": {"modelAlias": ON_GPU, "failureReason": REASON}},
        # The one model that a Standstill leaves usable.
        {"type": "TritonModel", "modelName": ON_CPU, "status": "READY",
         "defaultConfiguration": {"modelAlias": ON_CPU}},
        {"type": "TritonModel", "modelName": NO_RECORD, "status": "UNAVAILABLE",
         "defaultConfiguration": {"modelAlias": NO_RECORD, "failureReason": REASON}},
        {"type": "VllmModel", "modelName": "llm-ready", "status": "UNAVAILABLE",
         "defaultConfiguration": {"modelAlias": "llm-ready", "failureReason": REASON}},
        # The reason of the Standstill stands in the place of the model's own.
        {"type": "VllmModel", "modelName": "llm-failed", "status": "UNAVAILABLE",
         "defaultConfiguration": {"modelAlias": "llm-failed", "failureReason": REASON}},
        {"type": "LFVModel", "modelName": "model-lfv", "status": "UNAVAILABLE",
         "defaultConfiguration": {"modelAlias": "model-lfv", "failureReason": REASON}},
        # The answer of a start or a stop carries the status alone.
        {"type": "TritonModel", "modelName": ON_GPU, "status": "UNAVAILABLE"},
        {"type": "TritonModel", "modelName": ON_CPU, "status": "LOADING"},
    ]
    # Copies: no entry that was passed in has changed, and an entry that
    # the overlay leaves as it is stays the same object.
    assert as_reported(entries) == before
    assert [new is old for new, old in zip(overlaid, entries)] == [
        False, True, False, False, False, False, False, True]
    assert [type(new) is type(old) for new, old in zip(overlaid, entries)] == [True] * 8


def test_an_entry_without_a_configuration_gets_one_with_the_reason(repository):
    feature_utils.set_gpu_power_watch(FakeWatch(STANDSTILL))
    entry = ListFeatureConfigurationAPIModel(type="VllmModel", modelName="llm", status="READY")

    [overlaid] = feature_utils.standstill_overlay([entry])

    assert overlaid.model_dump() == {
        "type": "VllmModel", "modelName": "llm", "status": "UNAVAILABLE",
        "defaultConfiguration": {"failureReason": REASON}}
    assert entry.defaultConfiguration is None


def test_the_overlay_asks_the_watch_for_its_text_once():
    """The watch's text is None once a Standstill has ended. So the overlay
    asks once, and goes by what it got for every entry."""
    class Ending(FakeWatch):
        asked = 0

        def reason(self):
            self.asked += 1
            return super().reason() if self.asked == 1 else None

    watch = Ending(STANDSTILL)
    feature_utils.set_gpu_power_watch(watch)

    overlaid = feature_utils.standstill_overlay(
        [listed("VllmModel", "llm-a"), listed("VllmModel", "llm-b")])

    assert watch.asked == 1
    assert [(entry.status, entry.defaultConfiguration["failureReason"])
            for entry in overlaid] == [("UNAVAILABLE", REASON)] * 2


def _manager():
    manager = MagicMock()
    manager.list_models.return_value = {
        "llm-ready": ModelStatus(ModelState.READY),
        "llm-failed": ModelStatus(ModelState.FAILED, reason="CUDA out of memory"),
    }
    return manager


def test_the_text_generation_entries_are_the_vllm_entries_outside_a_standstill():
    assert feature_utils.get_features_text_generation() == []

    feature_utils.set_vllm_manager(_manager())
    for watch in (None, FakeWatch()):
        feature_utils.set_gpu_power_watch(watch)
        assert (as_reported(feature_utils.get_features_text_generation())
                == as_reported(feature_utils.get_features_vllm()) == [
            {"type": "VllmModel", "modelName": "llm-failed", "status": "FAILED",
             "defaultConfiguration": {"modelAlias": "llm-failed",
                                      "failureReason": "CUDA out of memory"}},
            {"type": "VllmModel", "modelName": "llm-ready", "status": "READY",
             "defaultConfiguration": {"modelAlias": "llm-ready"}},
        ])


def test_the_text_generation_entries_in_a_standstill():
    feature_utils.set_vllm_manager(_manager())
    feature_utils.set_gpu_power_watch(FakeWatch(STANDSTILL))

    assert as_reported(feature_utils.get_features_text_generation()) == [
        {"type": "VllmModel", "modelName": name, "status": "UNAVAILABLE",
         "defaultConfiguration": {"modelAlias": name, "failureReason": REASON}}
        for name in ("llm-failed", "llm-ready")]
    # What the list of the vLLM runtime itself gives has not changed.
    assert [entry.status for entry in feature_utils.get_features_vllm()] == ["FAILED", "READY"]


def _triton_server(models):
    server = MagicMock()
    server.list_triton_models.return_value = [
        {"model_component": name, "status": status} for name, status in models]
    return server


#: What Triton lists for the three vision models, with the entries of
#: their steps, which the list leaves out.
_LISTED = [(ON_GPU, "READY"), ("base_" + ON_GPU, "READY"), ("marshal_" + ON_GPU, "READY"),
           (ON_CPU, "READY"), (NO_RECORD, "LOADING")]


def test_the_list_of_a_repository_with_models_in_a_standstill(repository):
    """``get_features_triton``: its Triton entries and the text-generation
    entries behind them, each after it was computed as before."""
    defaults = {"modelAlias": "an alias", "modelMetaData": {}}
    feature_utils.set_vllm_manager(_manager())
    feature_utils.set_gpu_power_watch(FakeWatch(STANDSTILL))

    with patch.object(feature_utils, "get_default_configs_lfv", return_value=defaults):
        result = feature_utils.get_features_triton(_triton_server(_LISTED))

    assert [(entry.type, entry.modelName, entry.status) for entry in result] == [
        ("TritonModel", ON_GPU, "UNAVAILABLE"),
        ("TritonModel", ON_CPU, "READY"),
        ("TritonModel", NO_RECORD, "UNAVAILABLE"),
        ("VllmModel", "llm-failed", "UNAVAILABLE"),
        ("VllmModel", "llm-ready", "UNAVAILABLE"),
    ]
    by_name = {entry.modelName: entry.defaultConfiguration for entry in result}
    for name in (ON_GPU, NO_RECORD, "llm-failed", "llm-ready"):
        assert by_name[name]["failureReason"] == REASON
    assert "failureReason" not in by_name[ON_CPU]
    # What the entry held before the overlay is still there.
    assert by_name[ON_GPU]["modelAlias"] == "an alias"
    assert by_name[ON_GPU]["executionProviderInfo"]["gpuActive"] is True
    assert by_name[ON_CPU]["executionProviderInfo"]["gpuActive"] is False
    # The dictionary of the defaults, which the real function caches, was
    # not written into.
    assert defaults == {"modelAlias": "an alias", "modelMetaData": {}}


def test_a_model_that_triton_does_not_list_is_overlaid_as_well(
        repository, tmp_path, monkeypatch):
    """A model whose Startup recorded a load outcome and that Triton does
    not list gets an ``UNKNOWN`` entry behind the listed ones. It is a
    Triton entry, and in a Standstill it reads as the others do."""
    records = tmp_path / "records"
    monkeypatch.setattr(model_status_records, "MODEL_STATUS_DIR", str(records))
    monkeypatch.setattr(load_watchdog, "_WATCHDOG", None)
    (repository / "model-unlisted").mkdir()
    assert model_status_records.write_load_outcome(
        "model-unlisted", state=None, reason="the load request was refused",
        records_dir=str(records))
    server = _triton_server([(ON_CPU, "READY")])
    server.model_dir = str(repository)

    def entries():
        with patch.object(feature_utils, "get_default_configs_lfv",
                          return_value=_DEFAULT_CONFIGS):
            return [(entry.modelName, entry.status,
                     entry.defaultConfiguration.get("failureReason"))
                    for entry in feature_utils.get_features_triton(server)]

    assert entries() == [(ON_CPU, "READY", None), ("model-unlisted", "UNKNOWN", None)]

    feature_utils.set_gpu_power_watch(FakeWatch(STANDSTILL))

    assert entries() == [(ON_CPU, "READY", None), ("model-unlisted", "UNAVAILABLE", REASON)]


@pytest.mark.parametrize("watch", [None, FakeWatch()], ids=["no-watch", "no-standstill"])
def test_the_list_of_a_repository_with_models_outside_a_standstill(repository, watch):
    feature_utils.set_vllm_manager(_manager())
    feature_utils.set_gpu_power_watch(watch)

    with patch.object(feature_utils, "get_default_configs_lfv", return_value=_DEFAULT_CONFIGS):
        result = feature_utils.get_features_triton(_triton_server(_LISTED))

    assert [(entry.type, entry.modelName, entry.status) for entry in result] == [
        ("TritonModel", ON_GPU, "READY"),
        ("TritonModel", ON_CPU, "READY"),
        ("TritonModel", NO_RECORD, "LOADING"),
        ("VllmModel", "llm-failed", "FAILED"),
        ("VllmModel", "llm-ready", "READY"),
    ]
    assert [entry.defaultConfiguration.get("failureReason") for entry in result] == [
        None, None, None, "CUDA out of memory", None]


def test_the_real_watch_gives_the_entries_its_own_text(repository, tmp_path):
    """The GPU_Power_Watch itself, over a sysfs of the test's own, through
    a Standstill and its end."""
    real = RealWatch(tmp_path / "host")
    feature_utils.set_gpu_power_watch(real.watch)
    entries = [listed("TritonModel", ON_GPU), listed("TritonModel", ON_CPU),
               listed("VllmModel", "llm-ready")]
    assert feature_utils.standstill_overlay(entries) is entries

    real.begin()

    overlaid = feature_utils.standstill_overlay(entries)
    text = real.watch.reason()
    assert text.startswith("The GPU's power status has read suspending for 4 s")
    assert text.endswith("reboot the device.")
    assert [(entry.status, entry.defaultConfiguration.get("failureReason"))
            for entry in overlaid] == [
        ("UNAVAILABLE", text), ("READY", None), ("UNAVAILABLE", text)]

    real.end()

    assert feature_utils.standstill_overlay(entries) is entries
