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
"""The Control_Server of the llama.cpp runtime (llamacpp-engine-support).

The app of ``control_server.create_app`` under FastAPI's ``TestClient``,
over the real manager on ``llamacpp_fakes.RuntimeHarness``: every route and
status, the 422 for a name that is no model name, both 409 answers of the
load route, a load that answers 202 without waiting for the load to
finish, and the 500 of an unload whose engine is still running after
``SIGKILL``. And ``ControlServer`` itself, on a loopback port: its start, its
stop, a port that is taken, and an unload that does not hold up the other
routes.

Runs under ``--noconftest`` and needs pytest, FastAPI, uvicorn, Requests
and httpx.

**Validates: Requirements 3.3, 3.4, 3.6, 3.7, 3.11**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_control_server.py \
        -q -p no:cacheprovider --noconftest
"""
import os
import shutil
import signal
import socket
import threading
import time

import pytest
import requests
from fastapi.testclient import TestClient

from llamacpp_fakes import (
    ChildScript,
    FakePopen,
    RuntimeHarness,
    free_port_range,
    wait_until,
)
from llamacpp_runtime import constants, control_server, engine_process
from llamacpp_runtime.control_server import ControlServer, create_app
from llamacpp_runtime.manager import EngineStopFailed
from vllm_runtime.manager import ModelState, ModelStatus

MODEL = "model-a"
LOAD = "/v2/repository/models/{0}/load"
UNLOAD = "/v2/repository/models/{0}/unload"
READY = "/v2/models/{0}/ready"
INDEX = "/v2/repository/index"

#: Names that are not model names, as they stand in a request path, and
#: the name each stands for.
BAD_NAMES = [
    (".hidden", ".hidden"), ("-model", "-model"), ("_model", "_model"),
    ("model%20a", "model a"), ("model-a%0A", "model-a\n"),
    ("%2E%2E", ".."), ("m" * 129, "m" * 129), ("mod%C3%A9le", "modéle"),
    ("model-a;rm", "model-a;rm"), ("model:a", "model:a"),
]


@pytest.fixture
def runtime(tmp_path):
    runtime = RuntimeHarness(tmp_path)
    yield runtime
    runtime.close()


@pytest.fixture
def client(runtime):
    return TestClient(create_app(runtime.manager))


def never_healthy(runtime):
    """Let the engines of the loads that follow answer their health check
    with 503, so that a load stays in its engine step."""
    runtime.popen = FakePopen(default=ChildScript(health=503))


class Untouched:
    """A manager that no route may reach."""

    def __getattr__(self, name):
        raise AssertionError("the manager's {0} was reached".format(name))


# ---------------------------------------------------------------------------
# The routes
# ---------------------------------------------------------------------------


def test_the_app_has_the_four_routes_and_no_generate_route(runtime, client):
    routes = sorted((route.path, sorted(route.methods))
                    for route in create_app(runtime.manager).routes)

    assert routes == [
        ("/v2/models/{model_name}/ready", ["GET"]),
        ("/v2/repository/index", ["GET"]),
        ("/v2/repository/models/{model_name}/load", ["POST"]),
        ("/v2/repository/models/{model_name}/unload", ["POST"]),
    ]
    runtime.stage(MODEL)
    for path in ("/v2/models/model-a/generate",
                 "/v2/models/model-a/generate_stream"):
        assert client.post(path, json={"text_input": "hi"}).status_code == 404
    for path in ("/openapi.json", "/docs", "/redoc"):
        assert client.get(path).status_code == 404
    assert runtime.popen.calls == []


def test_a_load_answers_202_without_waiting_for_the_load(runtime, client):
    never_healthy(runtime)
    runtime.stage(MODEL)

    started = time.monotonic()
    response = client.post(LOAD.format(MODEL))
    elapsed = time.monotonic() - started

    assert response.status_code == 202
    assert response.json() == {"name": MODEL, "state": "LOADING"}
    assert elapsed < 5.0
    # The load is still under way, and a second request changes nothing.
    assert wait_until(lambda: len(runtime.popen.children) == 1)
    assert runtime.state(MODEL) == "LOADING"
    assert client.post(LOAD.format(MODEL)).json() == {
        "name": MODEL, "state": "LOADING"}
    assert client.get(READY.format(MODEL)).status_code == 409

    runtime.engine(MODEL).health = 200
    assert runtime.wait_for_state(MODEL, "READY")
    assert len(runtime.popen.children) == 1


def test_a_load_of_a_ready_model_answers_200(runtime, client):
    runtime.stage(MODEL)
    assert client.post(LOAD.format(MODEL)).status_code == 202
    assert runtime.wait_for_state(MODEL, "READY")

    response = client.post(LOAD.format(MODEL))

    assert response.status_code == 200
    assert response.json() == {"name": MODEL, "state": "READY"}
    assert len(runtime.popen.children) == 1


def test_a_load_of_an_invalid_repository_answers_409_with_the_reason(
        runtime, client):
    runtime.stage(MODEL, document="{not json")

    response = client.post(LOAD.format(MODEL))

    assert response.status_code == 409
    body = response.json()
    assert sorted(body) == ["name", "reason", "state"]
    assert (body["name"], body["state"]) == (MODEL, "FAILED")
    assert body["reason"].startswith("repository-invalid: model.json: ")
    assert body["reason"] == runtime.manager.state(MODEL).reason
    assert runtime.popen.calls == []


def test_a_load_of_a_name_that_is_not_staged_answers_409_unknown(
        runtime, client):
    response = client.post(LOAD.format("never-staged"))

    assert response.status_code == 409
    assert response.json() == {"name": "never-staged", "state": "UNKNOWN"}
    assert runtime.manager.list_models() == {}


def test_an_unload_answers_200_and_is_idempotent(runtime, client):
    runtime.stage(MODEL)
    assert runtime.load(MODEL).state.value == "READY"
    child = runtime.child(MODEL)

    response = client.post(UNLOAD.format(MODEL))

    assert response.status_code == 200
    assert response.json() == {"name": MODEL, "unloaded": True}
    # The engine had exited before the answer.
    assert child.received(signal.SIGTERM) and child.returncode is not None
    assert runtime.state(MODEL) == "UNLOADED"
    assert os.path.exists(os.path.join(
        runtime.model_dir, MODEL, ".dda_explicit_unload"))

    for name in (MODEL, "never-staged"):
        response = client.post(UNLOAD.format(name))
        assert response.status_code == 200
        assert response.json() == {"name": name, "unloaded": False}


def test_an_unload_whose_engine_does_not_exit_answers_500(
        tmp_path, monkeypatch):
    """The engine is still running after ``SIGKILL`` and the wait. The
    unload stands and is answered with an error, again at every later
    unload while the process runs, and the other routes report the
    process."""
    # A device waits 5 s after SIGKILL.
    monkeypatch.setattr(engine_process, "KILL_WAIT_S", 0.1)
    runtime = RuntimeHarness(tmp_path, popen=FakePopen(default=ChildScript(
        ignore_sigterm=True, survive_sigkill=True)))
    runtime.engine_options["stop_grace_s"] = 0.05
    client = TestClient(create_app(runtime.manager))
    try:
        runtime.stage(MODEL)
        assert runtime.load(MODEL).state.value == "READY"
        child = runtime.child(MODEL)
        answer = {
            "name": MODEL, "state": "UNLOADED",
            "reason": "the engine was still running after SIGKILL (process "
                      "id {0}), and the memory of its GPU may still be in "
                      "use".format(child.pid)}

        response = client.post(UNLOAD.format(MODEL))

        assert response.status_code == 500
        assert response.json() == answer
        assert child.received(signal.SIGKILL) and child.returncode is None
        # The unload was recorded, and the name reports the process.
        assert os.path.exists(os.path.join(
            runtime.model_dir, MODEL, ".dda_explicit_unload"))
        response = client.get(READY.format(MODEL))
        assert (response.status_code, response.json()) == (409, answer)
        assert client.get(INDEX).json() == [answer]

        # What a component's cleanup does next changes none of it.
        shutil.rmtree(os.path.join(runtime.model_dir, MODEL))
        response = client.post(UNLOAD.format(MODEL))
        assert (response.status_code, response.json()) == (500, answer)
        assert client.get(INDEX).json() == [answer]

        # Once the process has exited, the unload answers as for any name.
        child.exit(-signal.SIGKILL)
        assert wait_until(lambda: not runtime.processes[0].is_running)
        response = client.post(UNLOAD.format(MODEL))
        assert response.status_code == 200
        assert response.json() == {"name": MODEL, "unloaded": False}
        assert client.get(INDEX).json() == []
    finally:
        runtime.popen.close()
        runtime.close()


def test_the_500_has_the_state_the_manager_reports_and_the_errors_reason():
    """The state is read after the unload, and the reason is the one of
    the error, whatever reason the state has."""
    class Manager:
        def unload(self, model_name):
            raise EngineStopFailed(model_name, [7, 8])

        def state(self, model_name):
            return ModelStatus(ModelState.LOADING, "starting engine")

    response = TestClient(create_app(Manager())).post(UNLOAD.format(MODEL))

    assert response.status_code == 500
    assert response.json() == {
        "name": MODEL, "state": "LOADING",
        "reason": "the engine was still running after SIGKILL (process ids "
                  "7, 8), and the memory of its GPU may still be in use"}


def test_the_index_lists_every_known_model_with_state_and_reason(
        runtime, client):
    assert client.get(INDEX).json() == []
    for name in ("model-a", "model-b", "model-c", "model-d", "model-e"):
        runtime.stage(name)
    assert runtime.load("model-a").state.value == "READY"
    runtime.stage("model-b", document="{not json")
    runtime.manager.request_load("model-b")
    runtime.manager.unload("model-d")
    never_healthy(runtime)
    runtime.manager.request_load("model-e")
    assert wait_until(lambda: runtime.manager.state(
        "model-e").reason == "starting engine")

    response = client.get(INDEX)

    assert response.status_code == 200
    assert response.json() == [
        {"name": "model-a", "state": "READY"},
        {"name": "model-b", "state": "FAILED",
         "reason": runtime.manager.state("model-b").reason},
        {"name": "model-c", "state": "STAGED"},
        {"name": "model-d", "state": "UNLOADED"},
        {"name": "model-e", "state": "LOADING", "reason": "starting engine"},
    ]


def test_ready_answers_200_only_for_a_ready_model(runtime, client):
    runtime.stage(MODEL)
    runtime.stage("model-b", weights=False)
    assert runtime.load(MODEL).state.value == "READY"
    assert runtime.load("model-b").state.value == "FAILED"
    runtime.stage("model-c")

    response = client.get(READY.format(MODEL))
    assert response.status_code == 200 and response.content == b""

    response = client.get(READY.format("model-b"))
    assert response.status_code == 409
    assert response.json() == {
        "name": "model-b", "state": "FAILED",
        "reason": runtime.manager.state("model-b").reason}
    assert response.json()["reason"].startswith("weights-unavailable: ")

    response = client.get(READY.format("model-c"))
    assert response.status_code == 409
    assert response.json() == {"name": "model-c", "state": "STAGED"}

    response = client.get(READY.format("never-staged"))
    assert response.status_code == 409
    assert response.json() == {"name": "never-staged", "state": "UNKNOWN"}


@pytest.mark.parametrize("in_path, name", BAD_NAMES)
def test_a_name_that_is_no_model_name_is_answered_422(in_path, name):
    """The name never reaches the manager."""
    client = TestClient(create_app(Untouched()))

    for response in (client.post(LOAD.format(in_path)),
                     client.post(UNLOAD.format(in_path)),
                     client.get(READY.format(in_path))):
        assert response.status_code == 422
        assert "must match" in response.json()["detail"]


@pytest.mark.parametrize("name", [
    "model-a", "Model.A_1", "0", "m" * 128, "a.b-c_d"])
def test_a_model_name_reaches_the_manager(runtime, client, name):
    runtime.stage(name)

    assert client.get(READY.format(name)).json() == {
        "name": name, "state": "STAGED"}
    assert client.post(UNLOAD.format(name)).json() == {
        "name": name, "unloaded": False}
    assert client.get(READY.format(name)).json() == {
        "name": name, "state": "UNLOADED"}


# ---------------------------------------------------------------------------
# The server
# ---------------------------------------------------------------------------


@pytest.fixture
def server(runtime):
    server = ControlServer(runtime.manager, port=free_port_range(1)[0])
    yield server
    server.stop()


def url(server, path):
    return "http://{0}:{1}{2}".format(server.host, server.port, path)


def accepts_connections(server):
    """What the health endpoint's probe does with the server's ``host``
    and ``port``."""
    try:
        with socket.create_connection((server.host, server.port), timeout=1):
            return True
    except OSError:
        return False


def test_the_server_listens_on_loopback_and_stops(runtime, server):
    assert server.host == "127.0.0.1"
    assert server.manager is runtime.manager
    assert not accepts_connections(server)

    server.start()
    server.start()   # does nothing while the server runs

    assert accepts_connections(server)
    runtime.stage(MODEL)
    assert requests.get(url(server, INDEX), timeout=5).json() == [
        {"name": MODEL, "state": "STAGED"}]
    threads = [thread for thread in threading.enumerate()
               if thread.name == "llamacpp-control-http"]
    assert len(threads) == 1 and threads[0].daemon

    server.stop()
    server.stop()    # safe when it has stopped

    assert not accepts_connections(server)
    assert not threads[0].is_alive()


def test_the_server_runs_uvicorn_on_loopback_with_the_asyncio_loop(
        server, monkeypatch):
    """uvicorn's default loop would install another event loop policy for
    the whole backend process where uvloop is installed."""
    configured = []
    original = control_server.uvicorn.Config

    def recording(app, **options):
        configured.append((app, options))
        return original(app, **options)

    monkeypatch.setattr(control_server.uvicorn, "Config", recording)

    server.start()

    (app, options), = configured
    assert app is server.app
    assert (options["host"], options["port"]) == ("127.0.0.1", server.port)
    assert options["loop"] == "asyncio"
    assert options["access_log"] is False


def test_the_default_port_is_the_runtime_port(runtime):
    server = ControlServer(runtime.manager)

    assert constants.DEFAULT_LLAMACPP_RUNTIME_PORT == 8902
    assert server.port == constants.LLAMACPP_RUNTIME_PORT
    assert server.host == constants.LLAMACPP_RUNTIME_HOST == "127.0.0.1"
    # Never started: stopping it is safe.
    server.stop()


def test_a_port_that_is_taken_fails_the_start(runtime, server):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as taken:
        taken.bind(("127.0.0.1", server.port))
        taken.listen(1)

        with pytest.raises(RuntimeError) as raised:
            server.start()

    assert str(raised.value) == (
        "the llama.cpp Control_Server failed to start on 127.0.0.1:"
        "{0}".format(server.port))


def test_an_unload_does_not_hold_up_the_other_routes(tmp_path):
    """The engine ignores ``SIGTERM``, so its unload takes the stop grace
    period. A load request for another model is answered meanwhile."""
    grace = 0.4
    runtime = RuntimeHarness(
        tmp_path, popen=FakePopen(default=ChildScript(ignore_sigterm=True)))
    runtime.engine_options["stop_grace_s"] = grace
    server = ControlServer(runtime.manager, port=free_port_range(1)[0])
    try:
        runtime.stage(MODEL)
        runtime.stage("model-b", document="{not json")
        assert runtime.load(MODEL).state.value == "READY"
        server.start()
        answers = {}

        def unload():
            started = time.monotonic()
            response = requests.post(url(server, UNLOAD.format(MODEL)),
                                     timeout=10)
            answers["unload"] = (response.status_code, response.json(),
                                 time.monotonic() - started)

        unloading = threading.Thread(target=unload)
        unloading.start()
        assert wait_until(
            lambda: runtime.child(MODEL).received(signal.SIGTERM))

        started = time.monotonic()
        load = requests.post(url(server, LOAD.format("model-b")), timeout=10)
        index = requests.get(url(server, INDEX), timeout=10)
        elapsed = time.monotonic() - started
        still_unloading = unloading.is_alive()
        unloading.join(10)

        assert load.status_code == 409 and index.status_code == 200
        assert still_unloading and elapsed < grace
        status, body, took = answers["unload"]
        assert (status, body) == (200, {"name": MODEL, "unloaded": True})
        assert took >= grace
        assert runtime.child(MODEL).returncode == -signal.SIGKILL
    finally:
        server.stop()
        runtime.close()
