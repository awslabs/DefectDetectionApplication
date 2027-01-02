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
import grpc
from fastapi import HTTPException
import utils.feature_configs_utils as feature_utils
from unittest.mock import patch, MagicMock
from mock_edge_agent_pb2_grpc import edge_agent_pb2_grpc_module
from local_server_base_test_case import LocalServerBaseTestCase
from exceptions.api.grpc_exceptions import GrpcException
from gpu_standstill_fakes import FakeWatch
import logging
logger = logging.getLogger(__name__)
class TestFeatureConfigsUtils(LocalServerBaseTestCase):

    @patch('edge_agent_pb2_grpc.EdgeAgentStub', create=True)
    def test_get_features_lfv(self, mock_edge_agent_stub):
        from mock_edge_agent_pb2_grpc import edge_agent_pb2_grpc_module
        lfv_edge_agent = mock_edge_agent_stub.return_value
        lfv_edge_agent.list_models.return_value = [ 
                { "model_component" : "model-1", "status" : "RUNNING"},
                { "model_component" : "model-2", "status" : "STOPPED"},
            ]
        res = feature_utils.get_features_lfv(lfv_edge_agent)
        assert len(res) == 2
        assert res[0].type == "LFVModel" and res[0].modelName == "model-1" and res[0].status == "RUNNING"
        assert res[1].type == "LFVModel" and res[1].modelName == "model-2" and res[1].status == "STOPPED"


    @patch('edge_agent_pb2_grpc.EdgeAgentStub', create=True)
    def test_happy_path_start_model_lfv(self, mock_edge_agent_stub):
        from mock_edge_agent_pb2_grpc import edge_agent_pb2_grpc_module
        lfv_edge_agent = mock_edge_agent_stub.return_value
        lfv_edge_agent.get_model_description.return_value = { "model_component" : "model-1", "status" : "STOPPED"}
        lfv_edge_agent.start_model.return_value = "STARTING"
        res = feature_utils.start_model_lfv(lfv_edge_agent, "model-1")
        assert res.model_dump() == { "type": "LFVModel", "modelName": "model-1", "status": "STARTING" }


    @patch('edge_agent_pb2_grpc.EdgeAgentStub', create=True)
    def test_happy_path_stop_model_lfv(self, mock_edge_agent_stub):
        from mock_edge_agent_pb2_grpc import edge_agent_pb2_grpc_module
        lfv_edge_agent = mock_edge_agent_stub.return_value
        lfv_edge_agent.get_model_description.return_value = { "model_component" : "model-1", "status" : "RUNNING"}
        lfv_edge_agent.stop_model.return_value = "STOPPED"
        res = feature_utils.stop_model_lfv(lfv_edge_agent, "model-1")
        assert res.model_dump() == { "type": "LFVModel", "modelName": "model-1", "status": "STOPPED" }


    @patch('edge_agent_pb2_grpc.EdgeAgentStub', create=True)
    def test_incorrect_start_model_usage_lfv(self, mock_edge_agent_stub):
        from mock_edge_agent_pb2_grpc import edge_agent_pb2_grpc_module
        lfv_edge_agent = mock_edge_agent_stub.return_value
        lfv_edge_agent.get_model_description.return_value = { "model_component" : "model-1", "status" : "RUNNING"}
        with self.assertRaises(HTTPException) as err:
            feature_utils.start_model_lfv(lfv_edge_agent, "model-1")


    @patch('edge_agent_pb2_grpc.EdgeAgentStub', create=True)
    def test_incorrect_stop_model_usage_lfv(self, mock_edge_agent_stub):
        from mock_edge_agent_pb2_grpc import edge_agent_pb2_grpc_module
        lfv_edge_agent = mock_edge_agent_stub.return_value
        lfv_edge_agent.get_model_description.return_value = { "model_component" : "model-1", "status" : "STOPPING"}
        with self.assertRaises(HTTPException) as err:
            feature_utils.stop_model_lfv(lfv_edge_agent, "model-1")


    @patch('edge_agent_pb2_grpc.EdgeAgentStub', create=True)
    def test_invalid_start_model_lfv(self, mock_edge_agent_stub):
        from mock_edge_agent_pb2_grpc import edge_agent_pb2_grpc_module
        lfv_edge_agent = mock_edge_agent_stub.return_value
        # grpc.StatusCode.NOT_FOUND
        lfv_edge_agent.get_model_description.side_effect = GrpcException(message="test", status_code=grpc.StatusCode.NOT_FOUND)
        with self.assertRaises(GrpcException) as err:
            feature_utils.start_model_lfv(lfv_edge_agent, "model-1")
        # grpc.StatusCode.INTERNAL
        lfv_edge_agent.get_model_description.side_effect = GrpcException(message="test", status_code=grpc.StatusCode.INTERNAL)
        with self.assertRaises(GrpcException) as err:
            feature_utils.start_model_lfv(lfv_edge_agent, "model-1")
        # grpc.StatusCode.UNKNOWN
        lfv_edge_agent.get_model_description.return_value = { "model_component" : "model-1", "status" : "STOPPED"}
        lfv_edge_agent.start_model.side_effect = GrpcException(message="test", status_code=grpc.StatusCode.UNKNOWN)
        with self.assertRaises(GrpcException) as err:
            feature_utils.start_model_lfv(lfv_edge_agent, "model-1")

    @patch('edge_agent_pb2_grpc.EdgeAgentStub', create=True)
    def test_invalid_stop_model_lfv(self, mock_edge_agent_stub):
        from mock_edge_agent_pb2_grpc import edge_agent_pb2_grpc_module
        lfv_edge_agent = mock_edge_agent_stub.return_value 
        # grpc.StatusCode.NOT_FOUND
        lfv_edge_agent.get_model_description.side_effect = GrpcException(message="test", status_code=grpc.StatusCode.NOT_FOUND)
        with self.assertRaises(GrpcException) as err:
            feature_utils.stop_model_lfv(lfv_edge_agent, "model-1")
        # grpc.StatusCode.INTERNAL
        lfv_edge_agent.get_model_description.side_effect = GrpcException(message="test", status_code=grpc.StatusCode.INTERNAL)
        with self.assertRaises(GrpcException) as err:
            feature_utils.stop_model_lfv(lfv_edge_agent, "model-1")
        # grpc.StatusCode.UNKNOWN
        lfv_edge_agent.get_model_description.return_value = { "model_component" : "model-1", "status" : "RUNNING"}
        lfv_edge_agent.stop_model.side_effect = GrpcException(message="test", status_code=grpc.StatusCode.UNKNOWN)
        with self.assertRaises(GrpcException) as err:
            feature_utils.stop_model_lfv(lfv_edge_agent, "model-1")

class TestTritonFeatureConfigsUtils(LocalServerBaseTestCase):
    def test_get_features_triton(self):
        mock_triton_server = MagicMock()
        mock_triton_server.list_triton_models.return_value = [
            {"model_component": "model1", "status": "READY"},
            {"model_component": "model2", "status": "UNAVAILABLE"},
        ]
        result = feature_utils.get_features_triton(mock_triton_server)
        assert len(result) == 2
        assert result[0].type == "TritonModel"
        assert result[0].modelName == "model1"
        assert result[0].status == "READY"
        assert result[1].type == "TritonModel"
        assert result[1].modelName == "model2"
        assert result[1].status == "UNAVAILABLE"

        logger.info(f"Result is {result}")

    def test_get_features_triton_unavailable_reason_surfaces_as_failure_reason(self):
        # A model whose load failed (edgemlsdk wrapper marks it UNAVAILABLE with
        # Triton's error as `reason`) reports that reason as failureReason;
        # models without a reason, or in other states, are unchanged.
        mock_triton_server = MagicMock()
        mock_triton_server.list_triton_models.return_value = [
            {"model_component": "model1", "status": "READY", "reason": "ignored for READY"},
            {"model_component": "model2", "status": "UNAVAILABLE",
             "reason": "failed to load 'model2', failed to poll from model repository"},
            {"model_component": "model3", "status": "UNAVAILABLE"},
        ]
        result = feature_utils.get_features_triton(mock_triton_server)
        assert len(result) == 3
        assert "failureReason" not in result[0].defaultConfiguration
        assert result[1].status == "UNAVAILABLE"
        assert result[1].defaultConfiguration["failureReason"] == \
            "failed to load 'model2', failed to poll from model repository"
        assert "failureReason" not in result[2].defaultConfiguration
        # The lru_cached default-config dict must not have been mutated.
        assert "failureReason" not in feature_utils.get_default_configs_lfv("model2")

    def test_get_features_triton_no_server(self):
        with self.assertRaises(HTTPException) as e:
            feature_utils.get_features_triton(None)

    def test_start_model_triton(self):
        mock_triton_server = MagicMock()
        mock_triton_server.get_model_status.return_value = "UNKNOWN"
        mock_triton_server.start_triton_model.return_value = "LOADING"

        result = feature_utils.start_model_triton(mock_triton_server, "model1")
        assert result.type == "TritonModel"
        assert result.modelName == "model1"
        assert result.status == "LOADING"

    def test_start_model_triton_no_server(self):
        with self.assertRaises(HTTPException) as e:
            feature_utils.start_model_triton(None, "model1")

    def test_start_model_triton_invalid_status(self):
        mock_triton_server = MagicMock()
        mock_triton_server.get_model_status.return_value = "READY"
        with self.assertRaises(HTTPException) as exc:
            feature_utils.start_model_triton(mock_triton_server, "model1")
        self.assertEqual(exc.exception.status_code, 403)
        self.assertIn("Error while attempting to start model model1", str(exc.exception.detail))

    def test_stop_model_triton(self):
        mock_triton_server = MagicMock()
        mock_triton_server.get_model_description.return_value = {"status": "READY"}
        mock_triton_server.stop_triton_model.return_value = {"status": "STOPPED"}
        result = feature_utils.stop_model_triton(mock_triton_server, "model1")
        assert result.type == "TritonModel"
        assert result.modelName == "model1"
        assert result.status == "STOPPED"

    def test_stop_model_triton_no_server(self):
        with self.assertRaises(HTTPException) as e:
            feature_utils.stop_model_triton(None, "model1")


class TestStandstillOverlay(LocalServerBaseTestCase):
    """The Standstill overlay (rainier-vl-engine-support, design DD19) with
    the functions of the module as a backend image runs them: the cached
    defaults of a model, and the answers of a start and of a stop."""

    STANDSTILL = {"since": "the time of the first read", "runtimeStatus": "resuming"}

    def setUp(self):
        super().setUp()
        self.addCleanup(feature_utils.set_gpu_power_watch, feature_utils._gpu_power_watch)
        self.watch = FakeWatch(dict(self.STANDSTILL))
        feature_utils.set_gpu_power_watch(self.watch)

    @staticmethod
    def _triton_server():
        mock_triton_server = MagicMock()
        mock_triton_server.list_triton_models.return_value = [
            {"model_component": "model1", "status": "READY"},
            {"model_component": "model2", "status": "UNAVAILABLE",
             "reason": "failed to load 'model2', failed to poll from model repository"},
        ]
        return mock_triton_server

    def test_get_features_triton_in_a_standstill(self):
        # Neither model has an Active_Provider_Record here, so each counts
        # as needing the GPU.
        result = feature_utils.get_features_triton(self._triton_server())
        assert [(r.type, r.modelName, r.status) for r in result] == [
            ("TritonModel", "model1", "UNAVAILABLE"),
            ("TritonModel", "model2", "UNAVAILABLE"),
        ]
        # The reason of the Standstill, also in the place of the reason that
        # Triton gave for a load that failed.
        for entry in result:
            assert entry.defaultConfiguration["failureReason"] == self.watch.reason()
        # The lru_cached default-config dict must not have been mutated.
        assert "failureReason" not in feature_utils.get_default_configs_lfv("model1")
        assert "failureReason" not in feature_utils.get_default_configs_lfv("model2")

    def test_get_features_triton_once_the_standstill_has_ended(self):
        self.watch.current = None
        result = feature_utils.get_features_triton(self._triton_server())
        assert [(r.modelName, r.status) for r in result] == [
            ("model1", "READY"), ("model2", "UNAVAILABLE")]
        assert "failureReason" not in result[0].defaultConfiguration
        assert result[1].defaultConfiguration["failureReason"] == \
            "failed to load 'model2', failed to poll from model repository"

    def test_the_answer_of_a_start_and_of_a_stop_carries_the_status_alone(self):
        mock_triton_server = MagicMock()
        mock_triton_server.get_model_status.return_value = "UNKNOWN"
        mock_triton_server.start_triton_model.return_value = "LOADING"
        mock_triton_server.get_model_description.return_value = {"status": "READY"}
        mock_triton_server.stop_triton_model.return_value = {"status": "STOPPED"}
        started = feature_utils.start_model_triton(mock_triton_server, "model1")
        stopped = feature_utils.stop_model_triton(mock_triton_server, "model1")

        overlaid = feature_utils.standstill_overlay([started, stopped])

        assert [entry.model_dump() for entry in overlaid] == [
            {"type": "TritonModel", "modelName": "model1", "status": "UNAVAILABLE"}] * 2
        # The functions did what they do: the overlay changes an answer.
        assert (started.status, stopped.status) == ("LOADING", "STOPPED")
        mock_triton_server.start_triton_model.assert_called_once_with("model1")
        mock_triton_server.stop_triton_model.assert_called_once_with("model1")
