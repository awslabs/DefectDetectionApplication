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
"""The model-control listener's app (``dda_triton/model_control_server.py``)
with stand-in operations: the four routes, their statuses and bodies, the
control header on every answer, the admission, and the log lines.

The test client gives a request no loopback peer, so the app is driven
through a wrapper that sets the scope's ``client``, with the listener's
address as the client's base URL (its ``Host`` header).

Runs under ``--noconftest`` and needs pytest, FastAPI and httpx.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \\
        test/backend-test/sign_in_model_control/test_model_control_app.py \\
        -q -p no:cacheprovider --noconftest
"""
import asyncio
import logging

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from dda_triton import model_control_server as mcs

LOGGER = "dda_triton.model_control_server"
BASE_URL = "http://127.0.0.1:8903"
HEADERS = {"X-DDA-Model-Control": "1"}
M = "model-a"


def with_peer(app, peer=("127.0.0.1", 50000)):
    async def wrapped(scope, receive, send):
        await app(dict(scope, client=peer) if scope["type"] == "http" else scope, receive, send)
    return wrapped


class Operations:
    """Stand-in operations: each records its call and answers what it was given."""

    def __init__(self, states=None, load=None, unload=None):
        self.calls = []
        self._states = states if states is not None else []
        self._load = load
        self._unload = unload

    def _answer(self, answer, model_name):
        if isinstance(answer, BaseException):
            raise answer
        if answer is None:
            return {"type": "TritonModel", "modelName": model_name, "status": "LOADING"}
        return answer

    def states(self):
        self.calls.append(("states",))
        return self._answer(self._states, None)

    def load(self, model_name):
        self.calls.append(("load", model_name))
        return self._answer(self._load, model_name)

    def unload(self, model_name):
        self.calls.append(("unload", model_name))
        return self._answer(self._unload, model_name)


def client_for(operations, peer=("127.0.0.1", 50000), port=8903):
    return TestClient(with_peer(mcs.create_app(operations, port=port), peer),
                      base_url="http://127.0.0.1:{0}".format(port))


def messages(caplog, level):
    return [r.getMessage() for r in caplog.records if r.name == LOGGER and r.levelno == level]


def test_the_constants():
    assert mcs.MODEL_CONTROL_HOST == "127.0.0.1"
    assert mcs.DEFAULT_MODEL_CONTROL_PORT == 8903
    assert mcs.CONTROL_HEADER == "X-DDA-Model-Control"
    assert mcs.CONTROL_HEADER_VALUE == "1"
    assert mcs.PROBE_PATH == "/model-control"


def test_the_probe_answers_as_the_listener():
    operations = Operations()
    response = client_for(operations).get("/model-control", headers=HEADERS)
    assert response.status_code == 200
    assert response.json() == {"service": "dda-model-control", "api": 1}
    assert response.headers["X-DDA-Model-Control"] == "1"
    assert operations.calls == []


def test_the_state_list_is_the_operations_list(caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    entries = [
        {"type": "TritonModel", "modelName": "model-a", "status": "READY",
         "defaultConfiguration": {}},
        {"type": "TritonModel", "modelName": "model-b", "status": "UNAVAILABLE",
         "defaultConfiguration": {"failureReason": "no file"}},
    ]
    response = client_for(Operations(states=entries)).get("/feature-configurations",
                                                          headers=HEADERS)
    assert response.status_code == 200
    assert response.json() == entries
    assert response.headers["X-DDA-Model-Control"] == "1"
    assert messages(caplog, logging.DEBUG) == ["model-control: state read, 2 models"]


def test_a_state_read_that_fails_answers_500(caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    operations = Operations(states=RuntimeError("the index is empty"))
    response = client_for(operations).get("/feature-configurations", headers=HEADERS)
    assert response.status_code == 500
    assert response.json() == {
        "detail": "the model states could not be read; see the LocalServer log"}
    assert response.headers["X-DDA-Model-Control"] == "1"
    assert messages(caplog, logging.WARNING) == [
        "model-control: the model states could not be read: the index is empty"]


@pytest.mark.parametrize("route, kind", [("start", "load"), ("stop", "unload")])
def test_a_start_and_a_stop_answer_the_operations_result(route, kind, caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    result = {"type": "TritonModel", "modelName": M, "status": "LOADING"}
    operations = Operations(**{kind: result})
    response = client_for(operations).get(
        "/feature-configurations/models/{0}/{1}".format(M, route), headers=HEADERS)
    assert response.status_code == 200
    assert response.json() == result
    assert response.headers["X-DDA-Model-Control"] == "1"
    assert operations.calls == [(kind, M)]
    assert messages(caplog, logging.INFO) == [
        "model-control: {0} of {1} answered 200".format(kind, M)]


@pytest.mark.parametrize("route, kind", [("start", "load"), ("stop", "unload")])
@pytest.mark.parametrize("status", [400, 403, 409])
def test_an_http_exception_of_the_operation_passes_through(route, kind, status, caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    detail = "Error while attempting to {0} model {1}.".format(route, M)
    operations = Operations(**{kind: HTTPException(status_code=status, detail=detail)})
    response = client_for(operations).get(
        "/feature-configurations/models/{0}/{1}".format(M, route), headers=HEADERS)
    assert response.status_code == status
    assert response.json() == {"detail": detail}
    assert response.headers["X-DDA-Model-Control"] == "1"
    assert messages(caplog, logging.INFO) == [
        "model-control: {0} of {1} answered {2}".format(kind, M, status)]


@pytest.mark.parametrize("route, kind", [("start", "load"), ("stop", "unload")])
def test_another_exception_of_the_operation_answers_500_with_a_fixed_text(route, kind, caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    operations = Operations(**{kind: ValueError("a secret detail of the backend")})
    response = client_for(operations).get(
        "/feature-configurations/models/{0}/{1}".format(M, route), headers=HEADERS)
    assert response.status_code == 500
    assert response.json() == {"detail": "internal error; see the LocalServer log"}
    assert "secret" not in response.text
    errors = [r for r in caplog.records if r.name == LOGGER and r.levelno == logging.ERROR]
    assert [r.getMessage() for r in errors] == ["model-control: {0} of {1} failed".format(kind, M)]
    assert errors[0].exc_info is not None


@pytest.mark.parametrize("route, kind", [("start", "load"), ("stop", "unload")])
@pytest.mark.parametrize("raw, name", [
    ("wrong-model-name", "wrong-model-name"),
    ("model-a%0Ab", "model-a\nb"),
    ("model-" + "x" * 300, "model-" + "x" * 300),
    ("model-a%20b", "model-a b"),
])
def test_a_name_that_fails_the_check_answers_400_and_calls_nothing(route, kind, raw, name,
                                                                   caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    operations = Operations()
    response = client_for(operations).get(
        "/feature-configurations/models/{0}/{1}".format(raw, route), headers=HEADERS)
    assert response.status_code == 400
    assert response.headers["X-DDA-Model-Control"] == "1"
    assert operations.calls == []
    assert messages(caplog, logging.INFO) == [
        "model-control: {0} of {1} answered 400".format(kind, repr(name[:64]))]


def test_valid_model_name():
    assert mcs.valid_model_name("model-a")
    assert mcs.valid_model_name("model-a.b_c-1")
    assert mcs.valid_model_name("model-" + "a" * 249)
    assert not mcs.valid_model_name("model-" + "a" * 250)
    for name in ("model-a\n", "model-a/b", "model-a b", "a-model", "Model-a", "", None, 7,
                 "model-a/../etc"):
        assert not mcs.valid_model_name(name), name


@pytest.mark.parametrize("path", ["/", "/docs", "/redoc", "/openapi.json", "/health",
                                  "/feature-configurations/gpu-status",
                                  "/text-generation/model-a/generate"])
def test_another_path_answers_404_with_the_control_header(path):
    operations = Operations()
    response = client_for(operations).get(path, headers=HEADERS)
    assert response.status_code == 404
    assert response.headers["X-DDA-Model-Control"] == "1"
    assert operations.calls == []


def test_another_method_answers_405_with_the_control_header():
    operations = Operations()
    response = client_for(operations).post("/feature-configurations/models/model-a/start",
                                           headers=HEADERS)
    assert response.status_code == 405
    assert response.headers["X-DDA-Model-Control"] == "1"
    assert operations.calls == []


@pytest.mark.parametrize("peer, headers, code", [
    (("192.0.2.10", 40000), HEADERS, "loopback_only"),
    (None, HEADERS, "loopback_only"),
    (("testclient", 50000), HEADERS, "loopback_only"),
    (("127.0.0.1", 50000), {}, "missing_control_header"),
    (("127.0.0.1", 50000), {"X-DDA-Model-Control": "0"}, "missing_control_header"),
    (("127.0.0.1", 50000), dict(HEADERS, Origin="http://127.0.0.1:8903"), "invalid_origin"),
    (("127.0.0.1", 50000), dict(HEADERS, Origin="null"), "invalid_origin"),
    (("127.0.0.1", 50000), dict(HEADERS, Host="device.example.invalid:8903"), "invalid_host"),
    (("127.0.0.1", 50000), dict(HEADERS, Host="127.0.0.1:5000"), "invalid_host"),
])
@pytest.mark.parametrize("path", ["/model-control", "/feature-configurations",
                                  "/feature-configurations/models/model-a/start",
                                  "/feature-configurations/models/model-a/stop", "/docs"])
def test_a_refused_request_answers_403_and_reaches_no_operation(peer, headers, code, path,
                                                                caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    operations = Operations()
    response = client_for(operations, peer=peer).get(path, headers=headers)
    assert response.status_code == 403
    assert response.json() == {"detail": code}
    assert response.headers["X-DDA-Model-Control"] == "1"
    assert operations.calls == []
    assert messages(caplog, logging.WARNING) == [
        "model-control: refused a request from {0}: {1}".format(
            peer[0] if peer else None, code)]


def test_the_host_may_be_named_localhost():
    response = TestClient(with_peer(mcs.create_app(Operations())),
                          base_url="http://localhost:8903").get("/model-control",
                                                                headers=HEADERS)
    assert response.status_code == 200


def test_the_host_names_the_port_the_app_was_made_for():
    client = client_for(Operations(), port=18903)
    assert client.get("/model-control", headers=HEADERS).status_code == 200
    response = client.get("/model-control", headers=dict(HEADERS, Host="127.0.0.1:8903"))
    assert response.status_code == 403
    assert response.json() == {"detail": "invalid_host"}


def test_the_lifespan_passes_through():
    with client_for(Operations()) as client:
        assert client.get("/model-control", headers=HEADERS).status_code == 200


class _Recorder:
    def __init__(self):
        self.scopes = []

    async def __call__(self, scope, receive, send):
        self.scopes.append(scope)


def _drive(app, scope):
    sent = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return sent


def test_a_websocket_scope_is_closed_without_the_inner_app():
    inner = _Recorder()
    scope = {"type": "websocket", "path": "/model-control", "client": ("127.0.0.1", 50000),
             "headers": [(b"host", b"127.0.0.1:8903"), (b"x-dda-model-control", b"1")]}
    sent = _drive(mcs._Admission(inner, 8903), scope)
    assert sent == [{"type": "websocket.close", "code": 1008}]
    assert inner.scopes == []


def test_another_scope_type_does_not_reach_the_inner_app():
    inner = _Recorder()
    assert _drive(mcs._Admission(inner, 8903), {"type": "something-else"}) == []
    assert inner.scopes == []


def test_a_lifespan_scope_reaches_the_inner_app():
    inner = _Recorder()
    _drive(mcs._Admission(inner, 8903), {"type": "lifespan"})
    assert [s["type"] for s in inner.scopes] == ["lifespan"]


def test_two_host_headers_are_refused():
    inner = _Recorder()
    scope = {"type": "http", "path": "/model-control", "client": ("127.0.0.1", 50000),
             "headers": [(b"host", b"127.0.0.1:8903"), (b"host", b"127.0.0.1:8903"),
                         (b"x-dda-model-control", b"1")]}
    sent = _drive(mcs._Admission(inner, 8903), scope)
    assert sent[0]["status"] == 403
    assert sent[1]["body"] == b'{"detail": "invalid_host"}'
    assert inner.scopes == []
