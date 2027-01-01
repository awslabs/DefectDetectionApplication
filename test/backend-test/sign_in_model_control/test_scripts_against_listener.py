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
"""The model scripts against a real model-control listener: a
``ModelControlServer`` with stand-in operations on a free loopback port, the
helper's port set to it, and the real ``choose_backend``,
``start_model_detailed`` and ``release_model`` over real connections. The
scripts' requests pass the admission, and the operations see one load and
one unload. One case sets the proxy variables that Greengrass gives a
lifecycle step, naming a proxy at which nothing listens: the requests still
reach the listener.

Runs under ``--noconftest`` and needs pytest, FastAPI, uvicorn and Requests.
"""
import logging
import os
import socket
import threading

import pytest

import dda_triton.convert_model_cleanup as ccm
import dda_triton.model_convertor as mc
from dda_triton import model_autostart_utils as helper
from dda_triton import model_control_server as mcs
from triton_cleanup_wedge.fakes import published_dirs, write_entry

M = "model-against-listener"
LOGGER = "dda_triton.model_control_server"
PROXY_VARIABLES = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY",
                   "all_proxy")


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Operations:
    """A model that a load makes READY and an unload makes UNKNOWN."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = "UNKNOWN"
        self.calls = []

    def states(self):
        with self.lock:
            return [{"type": "TritonModel", "modelName": M, "status": self.state,
                     "defaultConfiguration": {}}]

    def load(self, model_name):
        with self.lock:
            self.calls.append(("load", model_name))
            self.state = "READY"
        return {"type": "TritonModel", "modelName": model_name, "status": "LOADING"}

    def unload(self, model_name):
        with self.lock:
            self.calls.append(("unload", model_name))
            self.state = "UNKNOWN"
        return {"type": "TritonModel", "modelName": model_name, "status": "UNLOADING"}


@pytest.fixture
def listener(monkeypatch):
    operations = Operations()
    server = mcs.ModelControlServer(operations, port=free_port())
    server.start()
    monkeypatch.setattr(helper, "MODEL_CONTROL_PORT", server.port)
    for name in PROXY_VARIABLES + ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    try:
        yield server
    finally:
        server.stop()


def run_both(server, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    arguments = mc._backend_arguments()
    assert (arguments["host"], arguments["port"]) == ("localhost", server.port)
    outcome = mc.start_model_detailed(M, **arguments)
    assert outcome.ready, outcome
    repo = str(tmp_path / "repo")
    write_entry(repo, M)
    result = ccm.release_model(M, repo=repo, lock_dir=str(tmp_path / "locks"),
                               records_dir=str(tmp_path / "records"))
    assert result == "removed"
    assert [p for p in published_dirs(repo, M) if os.path.isdir(p)] == []
    assert server.operations.calls == [("load", M), ("unload", M)]
    refused = [r.getMessage() for r in caplog.records
               if r.name == LOGGER and r.getMessage().startswith("model-control: refused")]
    assert refused == []
    used = [r.getMessage() for r in caplog.records
            if "using the model-control listener at" in r.getMessage()]
    assert used == ["StartModel: using the model-control listener at localhost:{0}".format(
        server.port), "StopModel: using the model-control listener at localhost:{0}".format(
            server.port)]
    answered = [r.getMessage() for r in caplog.records
                if r.name == LOGGER and " answered " in r.getMessage()]
    assert answered == ["model-control: load of {0} answered 200".format(M),
                        "model-control: unload of {0} answered 200".format(M)]


def test_the_scripts_load_and_unload_through_the_listener(listener, tmp_path, caplog):
    run_both(listener, tmp_path, caplog)


def test_the_scripts_reach_the_listener_under_a_lifecycle_steps_proxy_variables(
        listener, tmp_path, caplog, monkeypatch):
    dead_proxy = "http://127.0.0.1:{0}".format(free_port())
    for name in PROXY_VARIABLES:
        monkeypatch.setenv(name, dead_proxy)
    monkeypatch.setenv("NO_PROXY", "localhost")
    monkeypatch.setenv("no_proxy", "localhost")
    run_both(listener, tmp_path, caplog)


def test_a_request_without_the_control_header_is_refused_by_the_real_listener(listener):
    import requests
    with requests.Session() as session:
        session.trust_env = False
        response = session.get("http://localhost:{0}/feature-configurations".format(
            listener.port), timeout=10)
    assert response.status_code == 403
    assert response.json() == {"detail": "missing_control_header"}
    assert listener.operations.calls == []
