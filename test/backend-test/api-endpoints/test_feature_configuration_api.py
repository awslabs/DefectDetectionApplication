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
from local_server_base_test_case import LocalServerBaseTestCase
from unittest.mock import patch, MagicMock
import json
import os
import logging
import tempfile
from fastapi import HTTPException
from dda_triton import provider_visibility
from dda_triton.model_control_server import BackendOperations
from dda_triton.triton_edge_client import TritonEdgeClient
from gpu_standstill_fakes import FakeWatch
from utils import feature_configs_utils
import unittest
logger = logging.getLogger(__name__)

class TestFeatureConfigurations(LocalServerBaseTestCase):

    @patch("utils.feature_configs_utils.start_model_lfv", return_value={"type": "LFVModel","modelName": "model-1", "status": "STARTING"})
    @patch("endpoints.feature_config.__get_triton_instance", return_value=None)
    @patch.dict(os.environ, {'is_triton':'False'})
    def test_happy_path_start_feature_config_lfv(self, mock_start_model_lfv, mock_get_triton_instance):
        response = self.client.get("/feature-configurations/models/model-1/start")
        assert response.status_code == 200, f"status_code: {response.status_code}"
        mock_start_model_lfv.assert_called_once()

    @patch("utils.feature_configs_utils.start_model_triton", return_value={"type": "TritonModel","modelName": "model-1", "status": "UNKNOWN"})
    @patch.dict(os.environ, {'is_triton':'True'})
    @patch("utils.get_is_triton.get_is_triton")
    @patch.object(TritonEdgeClient, 'get_instance')
    def test_happy_path_start_feature_config_triton(self, mock_start_model_triton , mock_get_is_triton , mock_get_instance):
        mock_get_instance = MagicMock()
        mock_get_is_triton.return_value = mock_get_instance
        response = self.client.get("/feature-configurations/models/model-1/start")
        assert response.status_code == 200, f"status_code: {response.status_code}"
        mock_start_model_triton.assert_called_once()

    #update the response strings
    @patch("utils.feature_configs_utils.stop_model_lfv", return_value={"type": "LFVModel","modelName": "model-1", "status": "STOPPED"})
    @patch("endpoints.feature_config.__get_triton_instance", return_value=None)
    def test_happy_path_stop_feature_config_lfv(self, mock_stop_model_lfv, mock_get_triton_instance):
        response = self.client.get("/feature-configurations/models/model-1/stop")
        assert response.status_code == 200, f"status_code: {response.status_code}"
        mock_stop_model_lfv.assert_called_once()

    @patch("utils.feature_configs_utils.stop_model_triton", return_value={"type": "TritonModel","modelName": "model-1", "status": "UNAVAILABLE"})
    @patch.dict(os.environ, {'is_triton':'True'})
    @patch("utils.get_is_triton.get_is_triton")
    @patch.object(TritonEdgeClient, 'get_instance')
    def test_happy_path_stop_feature_config_triton(self, mock_stop_model_triton, mock_get_is_triton, mock_get_instance):
        mock_get_instance = MagicMock()
        mock_get_is_triton.return_value = mock_get_instance
        response = self.client.get("/feature-configurations/models/model-1/stop")
        assert response.status_code == 200, f"status_code: {response.status_code}"
        mock_stop_model_triton.assert_called_once()

    @patch("utils.feature_configs_utils.start_model_lfv", return_value={"type": "LFVModel","modelName": "model-1", "status": "STARTING"})
    @patch("endpoints.feature_config.__get_triton_instance", return_value=None)
    def test_invalid_model_name_start_feature_config_lfv(self, mock_start_model_lfv, mock_get_triton_instance):
        response = self.client.get("/feature-configurations/models/wrong-model-name/start")
        assert response.status_code == 400, f"status_code: {response.status_code}"
    
    @patch("utils.feature_configs_utils.start_model_triton", return_value={"type": "TritonModel","modelName": "model-1", "status": "READY"})
    @patch("utils.get_is_triton.get_is_triton")
    @patch.dict(os.environ, {'is_triton':'True'})
    @patch.object(TritonEdgeClient, 'get_instance')
    def test_invalid_model_name_start_feature_config_triton(self, mock_start_model_triton, mock_get_is_triton, mock_get_instance):
        mock_get_instance = MagicMock()
        mock_get_is_triton.return_value = mock_get_instance
        response = self.client.get("/feature-configurations/models/wrong-model-name/start")
        assert response.status_code == 400, f"status_code: {response.status_code}"
    
    @patch("utils.feature_configs_utils.stop_model_lfv", return_value={"type": "LFVModel","modelName": "model-1", "status": "STOPPED"})
    @patch("endpoints.feature_config.__get_triton_instance", return_value=None)
    def test_invalid_model_name_stop_feature_config_lfv(self, mock_stop_model_lfv, mock_get_triton_instance):
        response = self.client.get("/feature-configurations/models/wrong-model-name/stop")
        assert response.status_code == 400, f"status_code: {response.status_code}"

    @patch("utils.feature_configs_utils.stop_model_triton", return_value={"type": "TritonModel","modelName": "model-1", "status": "UNAVAILABLE"})
    @patch("utils.get_is_triton.get_is_triton")
    @patch.dict(os.environ, {'is_triton':'True'})
    @patch.object(TritonEdgeClient, 'get_instance')
    def test_invalid_model_name_stop_feature_config_triton(self, mock_stop_model_triton, mock_get_is_triton, mock_get_instance):
        mock_get_instance = MagicMock()
        mock_get_is_triton.return_value = mock_get_instance
        response = self.client.get("/feature-configurations/models/wrong-model-name/stop")
        assert response.status_code == 400, f"status_code: {response.status_code}"


class _Triton:
    """Stands in for the Triton client behind the routes: two vision models
    with the entries of their steps, and a start and a stop that answer as
    Triton does."""

    model_dir = None

    def __init__(self):
        self.started = []
        self.stopped = []

    def list_triton_models(self):
        return [{"model_component": name, "status": "READY"}
                for name in ("model-gpu", "base_model-gpu", "marshal_model-gpu", "model-cpu")]

    def get_model_status(self, model_name):
        return "UNKNOWN"

    def start_triton_model(self, model_name):
        self.started.append(model_name)
        return "LOADING"

    def get_model_description(self, model_name):
        return {"status": "READY"}

    def stop_triton_model(self, model_name):
        self.stopped.append(model_name)
        return {"status": "UNLOADING"}


class TestFeatureConfigurationsInAStandstill(LocalServerBaseTestCase):
    """The feature-config list and its start and stop answers while the
    GPU_Power_Watch reports a Standstill, a power transition of the GPU
    that does not end (rainier-vl-engine-support, design DD19). ``model-cpu``
    runs on the CPU by design, and its Active_Provider_Record says so.
    ``model-gpu`` has no record, so it counts as needing the GPU.

    A start and a stop are asked through the device API's routes. The list
    is asked of the route's function: under the conftest of this tree the
    list routes have a response model that takes no list."""

    STANDSTILL = {"since": "the time of the first read", "runtimeStatus": "suspending"}
    VLLM = {"type": "VllmModel", "modelName": "llm-ready"}

    def setUp(self):
        super().setUp()
        self.triton = _Triton()
        # The one record, in a Triton repository of the test's own.
        repository = tempfile.TemporaryDirectory()
        self.addCleanup(repository.cleanup)
        version = os.path.join(repository.name, "base_model-cpu", "1")
        os.makedirs(version)
        with open(os.path.join(version, provider_visibility.ACTIVE_PROVIDER_RECORD), "w",
                  encoding="utf-8") as handle:
            json.dump({"runtime": "onnx", "gpuRequested": False, "gpuActive": False}, handle)
        manager = MagicMock()
        manager.list_models.return_value = {"llm-ready": "READY"}
        self.addCleanup(feature_configs_utils.set_vllm_manager,
                        feature_configs_utils.get_vllm_manager())
        feature_configs_utils.set_vllm_manager(manager)
        self.addCleanup(feature_configs_utils.set_gpu_power_watch,
                        feature_configs_utils._gpu_power_watch)
        self.watch = FakeWatch(dict(self.STANDSTILL))
        feature_configs_utils.set_gpu_power_watch(self.watch)
        self.has_models = True
        for patcher in (
                patch.dict(os.environ, {"is_triton": "True"}),
                patch.object(provider_visibility, "TRITON_MODEL_DIR", repository.name),
                patch.object(TritonEdgeClient, "get_instance", side_effect=lambda: self.triton),
                patch("utils.feature_configs_utils.triton_repo_has_models",
                      side_effect=lambda: self.has_models),
                patch("utils.feature_configs_utils.get_default_configs_lfv",
                      side_effect=lambda model_id: {"modelAlias": model_id}),
                # The hand-off to the shadow's reporter is not this suite's.
                patch("utils.model_status_shadow.report")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _list(self):
        # Imported here: the base case has imported the app by now, and with
        # it this module, as every test of the tree gets it.
        from endpoints import feature_config
        return feature_config.list_feature_configs()

    def _reported(self, entries):
        return [(entry.type, entry.modelName, entry.status,
                 entry.defaultConfiguration.get("failureReason")) for entry in entries]

    def test_the_list_of_a_repository_with_a_model(self):
        reason = self.watch.reason()
        assert self._reported(self._list()) == [
            ("TritonModel", "model-gpu", "UNAVAILABLE", reason),
            ("TritonModel", "model-cpu", "READY", None),
            ("VllmModel", "llm-ready", "UNAVAILABLE", reason),
        ]

    def test_the_list_of_an_empty_repository(self):
        # The branch that creates no Triton server.
        self.has_models = False
        with patch.object(TritonEdgeClient, "get_instance") as get_instance:
            entries = self._list()
        assert self._reported(entries) == [
            ("VllmModel", "llm-ready", "UNAVAILABLE", self.watch.reason())]
        get_instance.assert_not_called()

    def test_both_branches_of_the_list_outside_a_standstill(self):
        for watch in (FakeWatch(), None):
            feature_configs_utils.set_gpu_power_watch(watch)
            for has_models, triton_entries in (
                    (True, [("TritonModel", "model-gpu", "READY", None),
                            ("TritonModel", "model-cpu", "READY", None)]),
                    (False, [])):
                with self.subTest(watch=watch is not None, has_models=has_models):
                    self.has_models = has_models
                    assert self._reported(self._list()) == triton_entries + [
                        ("VllmModel", "llm-ready", "READY", None)]

    def _answers(self, route, model_name):
        """The answer of the device API's route, and of the model-control
        listener's operation, which calls the same route function."""
        response = self.client.get(
            "/feature-configurations/models/{0}/{1}".format(model_name, route))
        assert response.status_code == 200, response.text
        operations = BackendOperations()
        operation = operations.load if route == "start" else operations.unload
        return response.json(), operation(model_name)

    def test_the_answers_of_a_start_and_of_a_stop(self):
        for route, status in (("start", "LOADING"), ("stop", "UNLOADING")):
            with self.subTest(route=route):
                # A model that needs the GPU reads UNAVAILABLE, as in the
                # list, on both ways.
                expected = {"type": "TritonModel", "modelName": "model-gpu",
                            "status": "UNAVAILABLE"}
                assert self._answers(route, "model-gpu") == (expected, expected)
                # One that runs on the CPU answers as Triton does.
                expected = {"type": "TritonModel", "modelName": "model-cpu", "status": status}
                assert self._answers(route, "model-cpu") == (expected, expected)
        # Each start and each stop was carried out: the overlay changes an
        # answer, not what the route does.
        assert self.triton.started == ["model-gpu"] * 2 + ["model-cpu"] * 2
        assert self.triton.stopped == ["model-gpu"] * 2 + ["model-cpu"] * 2

    def test_the_answers_of_a_start_and_of_a_stop_outside_a_standstill(self):
        for watch in (FakeWatch(), None):
            feature_configs_utils.set_gpu_power_watch(watch)
            for route, status in (("start", "LOADING"), ("stop", "UNLOADING")):
                with self.subTest(watch=watch is not None, route=route):
                    expected = {"type": "TritonModel", "modelName": "model-gpu",
                                "status": status}
                    assert self._answers(route, "model-gpu") == (expected, expected)

    def test_a_start_that_is_refused_is_refused_as_before(self):
        # A model that is READY cannot be started: 403 on both ways, with
        # no answer for the overlay to change.
        with patch.object(self.triton, "get_model_status", return_value="READY"):
            response = self.client.get("/feature-configurations/models/model-gpu/start")
            assert response.status_code == 403, response.text
            with self.assertRaises(HTTPException) as refused:
                BackendOperations().load("model-gpu")
        assert refused.exception.status_code == 403
        assert self.triton.started == []
