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
"""The model-control listener's operations against the device API's routes,
in a backend image: for the same stand-in of ``start_model_triton`` and
``stop_model_triton``, the device API's route and a ``BackendOperations``
with its defaults (the route functions of ``endpoints/feature_config.py``)
give the same status, and so does the listener's app over those operations.

Needs the backend's packages, so it runs in a backend image, in the form of
``test_feature_configuration_api.py`` (the shared conftest loaded). No
workflow runs it.
"""
import os
import unittest
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from dda_triton.model_control_server import BackendOperations, create_app
from dda_triton.triton_edge_client import TritonEdgeClient
from local_server_base_test_case import LocalServerBaseTestCase

HEADERS = {"X-DDA-Model-Control": "1"}


def _listener(operations):
    app = create_app(operations)

    async def wrapped(scope, receive, send):
        await app(dict(scope, client=("127.0.0.1", 50000)) if scope["type"] == "http" else scope,
                  receive, send)
    return TestClient(wrapped, base_url="http://127.0.0.1:8903")


def _raises(status):
    def stand_in(*_args, **_kwargs):
        raise HTTPException(status_code=status, detail="stand-in answer {0}".format(status))
    return stand_in


def _returns(status):
    def stand_in(_server, model_name):
        return {"type": "TritonModel", "modelName": model_name, "status": status}
    return stand_in


class TestModelControlBackendOperations(LocalServerBaseTestCase):

    def _statuses(self, route, function, stand_in, model_name="model-1"):
        """The device API's status, the operation's status and the listener's
        status for one request, with ``function`` replaced by ``stand_in``."""
        with patch.dict(os.environ, {"is_triton": "True"}), \
                patch.object(TritonEdgeClient, "get_instance", return_value=MagicMock()), \
                patch("utils.feature_configs_utils.{0}".format(function), side_effect=stand_in):
            device_api = self.client.get(
                "/feature-configurations/models/{0}/{1}".format(model_name, route)).status_code
            operations = BackendOperations()
            operation = operations.load if route == "start" else operations.unload
            try:
                operation(model_name)
                direct = 200
            except HTTPException as error:
                direct = error.status_code
            listener = _listener(operations).get(
                "/feature-configurations/models/{0}/{1}".format(model_name, route),
                headers=HEADERS).status_code
        return device_api, direct, listener

    def test_a_start_gives_the_same_status_on_both_routes(self):
        for stand_in, status in ((_returns("LOADING"), 200), (_raises(403), 403),
                                 (_raises(409), 409), (_raises(400), 400)):
            with self.subTest(status=status):
                self.assertEqual(self._statuses("start", "start_model_triton", stand_in),
                                 (status, status, status))

    def test_a_stop_gives_the_same_status_on_both_routes(self):
        for stand_in, status in ((_returns("UNLOADING"), 200), (_raises(403), 403)):
            with self.subTest(status=status):
                self.assertEqual(self._statuses("stop", "stop_model_triton", stand_in),
                                 (status, status, status))

    def test_a_name_without_the_model_prefix_is_400_on_both_routes(self):
        for route, function in (("start", "start_model_triton"), ("stop", "stop_model_triton")):
            with self.subTest(route=route):
                self.assertEqual(
                    self._statuses(route, function, _returns("LOADING"), "wrong-model-name"),
                    (400, 400, 400))

    def test_the_answer_of_a_start_has_the_same_fields(self):
        with patch.dict(os.environ, {"is_triton": "True"}), \
                patch.object(TritonEdgeClient, "get_instance", return_value=MagicMock()), \
                patch("utils.feature_configs_utils.start_model_triton",
                      side_effect=_returns("LOADING")):
            device_api = self.client.get("/feature-configurations/models/model-1/start").json()
            listener = _listener(BackendOperations()).get(
                "/feature-configurations/models/model-1/start", headers=HEADERS).json()
        self.assertEqual({k: device_api.get(k) for k in ("type", "modelName", "status")}, listener)


if __name__ == "__main__":
    unittest.main()
