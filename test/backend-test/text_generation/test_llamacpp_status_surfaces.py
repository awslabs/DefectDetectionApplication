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
"""The model status surfaces with the llama.cpp runtime installed
(llamacpp-engine-support).

The real ``LlamaCppRuntimeManager`` on the fakes of ``llamacpp_fakes``,
installed through the two hooks ``app.py`` uses for either engine,
``text_generation.set_runtime`` and
``feature_configs_utils.set_vllm_manager``, with one model in each state a
staged model can have.

* ``GET /text-generation/models`` lists every model with the state names
  the vLLM runtime's models have: ``ready``, ``loading`` (also for a staged
  model), ``failed`` and ``unloaded``.
* ``get_features_vllm()``, which feeds the feature configuration and the
  model status shadow, reports every model as a ``VllmModel`` entry with
  the vLLM runtime's mapping: ``READY``, ``LOADING``, ``FAILED`` and
  ``STOPPED``. Only a ``FAILED`` model carries a reason there. The
  progress phrase of a loading model shows in the model list alone.
* A name that was never staged is on neither surface.

Needs the backend application, so it runs in the backend image.

**Validates: Requirements 3.8, 19.2**
"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from endpoints import text_generation
from llamacpp_fakes import ChildScript, FakePopen, RuntimeHarness, wait_until
from llamacpp_runtime import manager as manager_module
from utils import feature_configs_utils
from utils.auth import authorize_request
from vllm_runtime.manager import ModelState

FAILED = "model-failed"
LOADING = "model-loading"
READY = "model-ready"
STAGED = "model-staged"
UNLOADED = "model-unloaded"


@pytest.fixture
def runtime(tmp_path):
    """A manager on the fakes, installed through the two hooks."""
    runtime = RuntimeHarness(tmp_path)
    earlier = (text_generation._runtime,
               feature_configs_utils.get_vllm_manager())
    text_generation.set_runtime(runtime.manager)
    feature_configs_utils.set_vllm_manager(runtime.manager)
    yield runtime
    text_generation.set_runtime(earlier[0])
    feature_configs_utils.set_vllm_manager(earlier[1])
    runtime.close()


@pytest.fixture
def client():
    """The text-generation router, with the runtime the hook installed."""
    app = FastAPI()
    app.include_router(text_generation.router)
    app.dependency_overrides[authorize_request] = lambda: None
    return TestClient(app)


def one_model_in_every_state(runtime):
    """Bring five staged models into the five states. Returns the reason
    of the failed one."""
    for name in (FAILED, LOADING, READY, STAGED, UNLOADED):
        # The failed model has no weights in the weights store.
        runtime.stage(name, weights=name != FAILED)
    assert runtime.load(READY).state is ModelState.READY
    assert runtime.load(UNLOADED).state is ModelState.READY
    assert runtime.manager.unload(UNLOADED) is True
    failed = runtime.load(FAILED)
    assert failed.state is ModelState.FAILED
    # Last, because loads run one at a time: an engine that never answers
    # its health check keeps this model loading.
    runtime.popen = FakePopen(default=ChildScript(health=503))
    runtime.manager.request_load(LOADING)
    assert wait_until(lambda: runtime.manager.state(LOADING).reason
                      == manager_module.PROGRESS_ENGINE)
    return failed.reason


def test_the_model_list_names_every_state_as_for_vllm_models(runtime, client):
    reason = one_model_in_every_state(runtime)

    response = client.get("/text-generation/models")

    assert response.status_code == 200, response.text
    assert response.json() == [
        {"model_name": FAILED, "state": "failed", "reason": reason},
        {"model_name": LOADING, "state": "loading",
         "reason": "starting engine"},
        {"model_name": READY, "state": "ready"},
        {"model_name": STAGED, "state": "loading"},
        {"model_name": UNLOADED, "state": "unloaded"},
    ]
    assert reason.startswith("weights-unavailable: ")


def test_the_feature_configuration_maps_every_state_as_for_vllm_models(
        runtime):
    reason = one_model_in_every_state(runtime)

    entries = feature_configs_utils.get_features_vllm()

    assert [(entry.type, entry.modelName, entry.status,
             entry.defaultConfiguration) for entry in entries] == [
        ("VllmModel", FAILED, "FAILED",
         {"modelAlias": FAILED, "failureReason": reason}),
        ("VllmModel", LOADING, "LOADING", {"modelAlias": LOADING}),
        ("VllmModel", READY, "READY", {"modelAlias": READY}),
        ("VllmModel", STAGED, "LOADING", {"modelAlias": STAGED}),
        ("VllmModel", UNLOADED, "STOPPED", {"modelAlias": UNLOADED}),
    ]


def test_both_surfaces_report_the_states_the_manager_reports(runtime, client):
    one_model_in_every_state(runtime)

    statuses = runtime.manager.list_models()
    listed = {entry["model_name"]: entry["state"]
              for entry in client.get("/text-generation/models").json()}
    features = {entry.modelName: entry.status
                for entry in feature_configs_utils.get_features_vllm()}

    assert {name: status.state for name, status in statuses.items()} == {
        FAILED: ModelState.FAILED, LOADING: ModelState.LOADING,
        READY: ModelState.READY, STAGED: ModelState.STAGED,
        UNLOADED: ModelState.UNLOADED}
    # The two mappings are the ones the vLLM runtime's models go through.
    assert listed == {
        name: text_generation.state_category(status.state)
        for name, status in statuses.items()}
    assert features == {
        name: feature_configs_utils._VLLM_STATUS_MAP[status.state.value]
        for name, status in statuses.items()}


def test_a_name_that_was_never_staged_is_on_neither_surface(runtime, client):
    runtime.stage(READY)
    assert runtime.load(READY).state is ModelState.READY

    assert runtime.manager.state("model-unknown").state is ModelState.UNKNOWN
    assert client.get("/text-generation/models").json() == [
        {"model_name": READY, "state": "ready"}]
    assert [entry.modelName
            for entry in feature_configs_utils.get_features_vllm()] == [READY]


def test_without_models_both_surfaces_are_empty(runtime, client):
    assert client.get("/text-generation/models").json() == []
    assert feature_configs_utils.get_features_vllm() == []


def test_a_model_whose_engine_exits_shows_failed_with_its_reason(
        runtime, client):
    runtime.stage(READY)
    assert runtime.load(READY).state is ModelState.READY

    runtime.child(READY).exit(139)
    assert runtime.wait_for_state(READY, "FAILED")

    reason = runtime.manager.state(READY).reason
    assert reason.startswith("engine-exited: ")
    assert client.get("/text-generation/models").json() == [
        {"model_name": READY, "state": "failed", "reason": reason}]
    [entry] = feature_configs_utils.get_features_vllm()
    assert (entry.status, entry.defaultConfiguration) == (
        "FAILED", {"modelAlias": READY, "failureReason": reason})
