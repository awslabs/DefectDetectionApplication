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
"""``ModelControlServer`` on a free loopback port, over a real connection:
it listens on ``127.0.0.1`` alone, a request with a forwarding header is
still admitted as a loopback peer, a state read is answered while an unload
of another model has not returned, a taken port makes ``start()`` raise, and
``stop()`` ends the thread.

The requests go through a ``requests`` session that ignores the
environment's proxy variables.

Runs under ``--noconftest`` and needs pytest, FastAPI, uvicorn and Requests.
"""
import logging
import socket
import threading
import time

import pytest
import requests

from dda_triton import model_control_server as mcs

LOGGER = "dda_triton.model_control_server"
HEADERS = {"X-DDA-Model-Control": "1"}


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Operations:
    """Stand-in operations whose unload of ``model-slow`` waits for a release."""

    def __init__(self):
        self.calls = []
        self.unload_entered = threading.Event()
        self.release = threading.Event()

    def states(self):
        self.calls.append(("states",))
        return [{"type": "TritonModel", "modelName": "model-a", "status": "READY",
                 "defaultConfiguration": {}}]

    def load(self, model_name):
        self.calls.append(("load", model_name))
        return {"type": "TritonModel", "modelName": model_name, "status": "LOADING"}

    def unload(self, model_name):
        self.calls.append(("unload", model_name))
        if model_name == "model-slow":
            self.unload_entered.set()
            self.release.wait(30)
        return {"type": "TritonModel", "modelName": model_name, "status": "UNLOADING"}


@pytest.fixture
def session():
    with requests.Session() as s:
        s.trust_env = False
        yield s


@pytest.fixture
def server():
    operations = Operations()
    listener = mcs.ModelControlServer(operations, port=free_port())
    listener.start()
    try:
        yield listener
    finally:
        operations.release.set()
        listener.stop()


def url(listener, path):
    return "http://127.0.0.1:{0}{1}".format(listener.port, path)


def test_the_server_answers_and_logs_its_start(caplog, session):
    caplog.set_level(logging.INFO, logger=LOGGER)
    listener = mcs.ModelControlServer(Operations(), port=free_port())
    listener.start()
    try:
        response = session.get(url(listener, "/model-control"), headers=HEADERS, timeout=10)
        assert response.status_code == 200
        assert response.json() == {"service": "dda-model-control", "api": 1}
        assert response.headers["X-DDA-Model-Control"] == "1"
    finally:
        listener.stop()
    starts = [r.getMessage() for r in caplog.records
              if r.name == LOGGER and r.getMessage().startswith("model-control listener listening")]
    assert starts == ["model-control listener listening on 127.0.0.1:{0}".format(listener.port)]


def test_it_listens_on_127_0_0_1_alone(server):
    assert server.host == "127.0.0.1"
    bound = [sock.getsockname() for s in server._server.servers for sock in s.sockets]
    assert bound and all(address[0] == "127.0.0.1" for address in bound), bound
    assert all(address[1] == server.port for address in bound), bound
    assert server._thread.name == "model-control-http"
    assert server._thread.daemon is True


def test_the_host_cannot_be_chosen():
    with pytest.raises(TypeError):
        mcs.ModelControlServer(Operations(), host="0.0.0.0")  # pylint: disable=unexpected-keyword-arg


@pytest.mark.parametrize("forwarding", [
    {"X-Forwarded-For": "192.0.2.7"},
    {"X-Forwarded-For": "192.0.2.7", "X-Forwarded-Proto": "https"},
    {"Forwarded": "for=192.0.2.7"},
    {"X-Real-IP": "192.0.2.7"},
])
def test_a_forwarding_header_does_not_change_the_peer(server, session, forwarding, caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    response = session.get(url(server, "/feature-configurations"),
                           headers=dict(HEADERS, **forwarding), timeout=10)
    assert response.status_code == 200
    assert response.json()[0]["modelName"] == "model-a"
    assert [r for r in caplog.records if r.name == LOGGER and r.levelno >= logging.WARNING] == []


def test_a_request_without_the_control_header_is_refused_over_the_wire(server, session):
    response = session.get(url(server, "/feature-configurations"), timeout=10)
    assert response.status_code == 403
    assert response.json() == {"detail": "missing_control_header"}
    assert response.headers["X-DDA-Model-Control"] == "1"
    assert server.operations.calls == []


def test_a_state_read_is_answered_while_an_unload_of_another_model_waits(server, session):
    answers = {}

    def unload():
        with requests.Session() as other:
            other.trust_env = False
            answers["unload"] = other.get(
                url(server, "/feature-configurations/models/model-slow/stop"),
                headers=HEADERS, timeout=30)

    worker = threading.Thread(target=unload, daemon=True)
    worker.start()
    assert server.operations.unload_entered.wait(10), "the unload never started"
    started = time.monotonic()
    response = session.get(url(server, "/feature-configurations"), headers=HEADERS, timeout=10)
    elapsed = time.monotonic() - started
    assert response.status_code == 200
    assert "unload" not in answers, "the unload returned before the state read was answered"
    assert elapsed < 5, elapsed
    server.operations.release.set()
    worker.join(10)
    assert answers["unload"].status_code == 200


def test_a_taken_port_makes_start_raise():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        port = holder.getsockname()[1]
        listener = mcs.ModelControlServer(Operations(), port=port)
        with pytest.raises(RuntimeError) as info:
            listener.start(startup_timeout_seconds=10)
        assert "127.0.0.1:{0}".format(port) in str(info.value)
        listener.stop()


def test_stop_ends_the_thread_and_closes_the_port(session, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    listener = mcs.ModelControlServer(Operations(), port=free_port())
    listener.start()
    thread = listener._thread
    assert session.get(url(listener, "/model-control"), headers=HEADERS,
                       timeout=10).status_code == 200
    session.close()
    listener.stop()
    assert not thread.is_alive()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", listener.port), timeout=2).close()
    assert [r for r in caplog.records if r.name == LOGGER and r.levelno >= logging.ERROR] == []
    listener.stop()  # a second stop does nothing


def test_a_server_that_ends_without_a_stop_logs_one_error(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    listener = mcs.ModelControlServer(Operations(), port=free_port())
    listener.start()
    thread = listener._thread
    listener._server.should_exit = True  # the server ends, nobody called stop()
    thread.join(10)
    assert not thread.is_alive()
    errors = [r.getMessage() for r in caplog.records
              if r.name == LOGGER and r.levelno == logging.ERROR]
    assert errors == [
        "model-control listener on 127.0.0.1:{0} ended; the model components' scripts use "
        "the device API until the backend restarts".format(listener.port)]
    listener.stop()


def test_start_while_running_does_nothing(server):
    thread = server._thread
    server.start()
    assert server._thread is thread
