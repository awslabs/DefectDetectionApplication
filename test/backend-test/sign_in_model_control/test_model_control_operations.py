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
"""``BackendOperations`` of the model-control listener over the backend's
real ``start_model_triton`` and ``stop_model_triton`` with a stand-in
Triton client (``triton_cleanup_wedge/fakes.py``), imported with the
image-only ``awsiot`` modules stubbed, as ``test_load_tracker.py`` drives
them: each status of the device API's start and stop comes through the
listener. Also the state list's guard and its recorded models.

The device API's route functions need the backend's packages; here a
stand-in of each calls the real ``start_model_triton`` or
``stop_model_triton`` as the route does. The image test
``api-endpoints/test_model_control_backend_operations.py`` runs the real
route functions.

Runs under ``--noconftest`` and needs pytest, FastAPI and httpx.
"""
import logging

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from dda_triton import model_control_server as mcs
from dda_triton import model_status_records
from dda_triton.load_tracker import ModelReleaseInProgress
from triton_cleanup_wedge.fakes import FakeTritonClient, import_with_awsiot_stubs

LOGGER = "dda_triton.model_control_server"
HEADERS = {"X-DDA-Model-Control": "1"}
M = "model-a"


@pytest.fixture(scope="module")
def feature_utils():
    return import_with_awsiot_stubs("utils.feature_configs_utils")


class TritonClient(FakeTritonClient):
    """The stand-in Triton client, with what ``stop_model_triton`` calls."""

    def __init__(self, statuses=None, start_raises=None):
        super().__init__(statuses, start_raises)
        self.stop_calls = []

    def get_model_description(self, model_id):
        return {"model_component": model_id, "status": self.get_model_status(model_id)}

    def stop_triton_model(self, model_id):
        self.stop_calls.append(model_id)
        return {"model_component": model_id, "status": "UNLOADING"}


def operations_for(feature_utils, client, **kwargs):
    return mcs.BackendOperations(
        start_feature_config=lambda name: feature_utils.start_model_triton(client, name),
        stop_feature_configs=lambda name: feature_utils.stop_model_triton(client, name),
        **kwargs)


def listener(operations):
    async def wrapped(scope, receive, send):
        await app(dict(scope, client=("127.0.0.1", 50000)) if scope["type"] == "http" else scope,
                  receive, send)
    app = mcs.create_app(operations)
    return TestClient(wrapped, base_url="http://127.0.0.1:8903")


def test_a_load_of_a_startable_model_returns_its_fields(feature_utils):
    client = TritonClient(["UNKNOWN"])
    result = operations_for(feature_utils, client).load(M)
    assert result == {"type": "TritonModel", "modelName": M, "status": "LOADING"}
    assert client.start_calls == [M]


@pytest.mark.parametrize("statuses, start_raises, name, status", [
    (["LOADING"], None, M, 403),
    (["READY"], None, M, 403),
    (["UNKNOWN"], ModelReleaseInProgress(M), M, 409),
    (["UNKNOWN"], None, "model-a/../../etc", 400),
])
def test_each_refusal_of_the_start_passes_through(feature_utils, statuses, start_raises, name,
                                                 status):
    client = TritonClient(statuses, start_raises)
    with pytest.raises(HTTPException) as info:
        operations_for(feature_utils, client).load(name)
    assert info.value.status_code == status


@pytest.mark.parametrize("statuses, status, answer", [
    (["UNKNOWN"], 200, {"type": "TritonModel", "modelName": M, "status": "LOADING"}),
    (["UNAVAILABLE"], 200, {"type": "TritonModel", "modelName": M, "status": "LOADING"}),
    (["LOADING"], 403, None),
    (["READY"], 403, None),
])
def test_the_listener_answers_the_start_with_the_device_apis_status(feature_utils, statuses,
                                                                    status, answer):
    client = TritonClient(statuses)
    response = listener(operations_for(feature_utils, client)).get(
        "/feature-configurations/models/{0}/start".format(M), headers=HEADERS)
    assert response.status_code == status
    if answer is not None:
        assert response.json() == answer
    else:
        assert "Can only attempt to start UNKNOWN or UNAVAILABLE models." in response.json()["detail"]


def test_the_listener_answers_409_while_the_models_lock_is_held(feature_utils):
    client = TritonClient(["UNKNOWN"], ModelReleaseInProgress(M))
    response = listener(operations_for(feature_utils, client)).get(
        "/feature-configurations/models/{0}/start".format(M), headers=HEADERS)
    assert response.status_code == 409
    assert "repository entries are being removed or replaced" in response.json()["detail"]


@pytest.mark.parametrize("statuses, status", [(["READY"], 200), (["LOADING"], 403),
                                              (["UNKNOWN"], 403), (["UNAVAILABLE"], 403)])
def test_the_listener_answers_the_stop_with_the_device_apis_status(feature_utils, statuses,
                                                                   status):
    client = TritonClient(statuses)
    response = listener(operations_for(feature_utils, client)).get(
        "/feature-configurations/models/{0}/stop".format(M), headers=HEADERS)
    assert response.status_code == status
    if status == 200:
        assert response.json() == {"type": "TritonModel", "modelName": M, "status": "UNLOADING"}
        assert client.stop_calls == [M]
    else:
        assert client.stop_calls == []


def test_the_fields_of_a_model_object_are_returned():
    class Model:
        type = "TritonModel"
        modelName = M
        status = "LOADING"
        defaultConfiguration = {"x": 1}

    operations = mcs.BackendOperations(start_feature_config=lambda name: Model(),
                                       stop_feature_configs=lambda name: Model())
    assert operations.load(M) == {"type": "TritonModel", "modelName": M, "status": "LOADING"}
    assert operations.unload(M) == {"type": "TritonModel", "modelName": M, "status": "LOADING"}


class Reads:
    def __init__(self, triton=True, has_models=True, index=None, recorded=None):
        self.triton, self.has_models = triton, has_models
        self.index = index if index is not None else {}
        self.recorded = recorded
        self.calls = []

    def operations(self):
        def recorded(listed):
            self.calls.append(("recorded", sorted(listed)))
            if isinstance(self.recorded, BaseException):
                raise self.recorded
            return self.recorded or []

        def index_states():
            self.calls.append(("index",))
            if isinstance(self.index, BaseException):
                raise self.index
            return dict(self.index)

        return mcs.BackendOperations(
            get_is_triton=lambda: self.triton, triton_repo_has_models=lambda: self.has_models,
            index_states=index_states, unlisted_recorded_models=recorded)


def test_no_triton_means_no_models():
    reads = Reads(triton=False)
    assert reads.operations().states() == []
    assert reads.calls == []


def test_a_repository_without_a_model_does_not_touch_triton():
    reads = Reads(has_models=False)
    assert reads.operations().states() == []
    assert reads.calls == []


def test_the_index_and_the_unlisted_recorded_models():
    reads = Reads(index={M: ("READY", None), "base_" + M: ("READY", None),
                         "marshal_" + M: ("READY", None), "model-b": ("UNAVAILABLE", "no file")},
                  recorded=["model-c"])
    assert reads.operations().states() == [
        {"type": "TritonModel", "modelName": M, "status": "READY", "defaultConfiguration": {}},
        {"type": "TritonModel", "modelName": "model-b", "status": "UNAVAILABLE",
         "defaultConfiguration": {"failureReason": "no file"}},
        {"type": "TritonModel", "modelName": "model-c", "status": "UNKNOWN",
         "defaultConfiguration": {}},
    ]
    assert reads.calls == [("index",), ("recorded", ["base_" + M, "marshal_" + M, M, "model-b"])]


def test_a_failed_read_of_the_recorded_models_leaves_them_out(caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    reads = Reads(index={M: ("READY", None)}, recorded=OSError("no records directory"))
    assert [e["modelName"] for e in reads.operations().states()] == [M]
    assert [r.getMessage() for r in caplog.records if r.name == LOGGER] == [
        "model-control: the recorded models could not be read: no records directory"]


def test_a_failed_index_read_is_a_500_of_the_listener():
    reads = Reads(index=RuntimeError("the index is empty"))
    response = listener(reads.operations()).get("/feature-configurations", headers=HEADERS)
    assert response.status_code == 500
    assert response.json() == {
        "detail": "the model states could not be read; see the LocalServer log"}


def test_the_recorded_models_through_the_records_module(tmp_path):
    repo, records_dir = tmp_path / "repo", tmp_path / "records"
    (repo / "model-c").mkdir(parents=True)
    assert model_status_records.write_load_outcome(
        "model-c", state="UNKNOWN", reason="LocalServer backend was not reachable; no load was "
        "requested", failure_reason=None, backend_reachable=False, attempts=0,
        component_version="1.0.0", startup_started_at="2026-12-30T00:00:00Z",
        records_dir=str(records_dir))
    operations = mcs.BackendOperations(
        get_is_triton=lambda: True, triton_repo_has_models=lambda: True,
        index_states=lambda: {M: ("READY", None)},
        unlisted_recorded_models=lambda listed: [
            name for name, _ in model_status_records.unlisted_recorded_models(
                listed, str(repo), records_dir=str(records_dir))])
    assert [(e["modelName"], e["status"]) for e in operations.states()] == [
        (M, "READY"), ("model-c", "UNKNOWN")]


def test_the_defaults_are_imported_at_first_use():
    operations = mcs.BackendOperations()
    for name in ("_start_feature_config", "_stop_feature_configs", "_get_is_triton",
                 "_triton_repo_has_models", "_index_states", "_unlisted_recorded_models"):
        assert getattr(operations, name) is None
