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
"""A vision model component's Shutdown (``dda_triton/convert_model_cleanup.py``)
and the endpoint it talks to. The script runs as its recipe runs it
(``runpy``, ``__main__``) against the stand-in backend of
``triton_cleanup_wedge/fakes.py``, which also answers the helper's probe.

The state reads and the unload go to the chosen endpoint and carry the
control header; a model read as READY there is unloaded before its entries
are removed; without a listener the device API is used after the WARNING;
with no backend the Shutdown relies on the model lock, as before; a helper
that lacks the new names leaves the script as before; and a call of
``release_model`` with a ``server_waiter`` behaves as before.

Written for Python 3.8 as well; imports neither FastAPI nor uvicorn.
"""
import logging
import os
import runpy
import sys
import types

import pytest
import requests

import dda_triton
import dda_triton.convert_model_cleanup as ccm
from dda_triton import constants
from dda_triton import model_autostart_utils as autostart
from dda_triton import model_status_records as records
from triton_cleanup_wedge.fakes import (
    STATE_READY,
    STATE_UNKNOWN,
    FakeBackend,
    FakeResponse,
    FakeTime,
    published_dirs,
    write_entry,
)

M = "model-shutdown-endpoint"
LISTENER_PORT = 8903
CONTROL = {"X-DDA-Model-Control": "1"}


class ProbeAnswer(FakeResponse):
    def __init__(self, status_code, headers):
        super().__init__(status_code, {"service": "dda-model-control", "api": 1})
        self.headers = requests.structures.CaseInsensitiveDict(headers)


class Backend(FakeBackend):
    """The stand-in backend, which records each request with its headers and
    whether the model's entries existed when it came, and answers the probe:
    ``probe`` is ``"listener"``, ``"other"`` (404) or None (no HTTP answer).
    A backend that is ``down`` answers no request at all."""

    def __init__(self, repo, probe=None, down=False, **kwargs):
        super().__init__(**kwargs)
        self.repo = repo
        self.probe = probe
        self.down = down
        self.sent = []

    def get(self, url, headers=None, timeout=None):
        self.sent.append((url, dict(headers or {}), os.path.isdir(os.path.join(self.repo, M))))
        if self.down:
            raise requests.exceptions.ConnectionError("connection refused")
        if url.endswith("/model-control"):
            if self.probe is None:
                raise requests.exceptions.ConnectionError("connection refused")
            if self.probe == "listener":
                return ProbeAnswer(200, CONTROL)
            return FakeResponse(404, None, text="not found")
        return super().get(url, headers=headers, timeout=timeout)

    def requests_but_the_probe(self):
        return [s for s in self.sent if not s[0].endswith("/model-control")]


@pytest.fixture
def shutdown(tmp_path, monkeypatch):
    """``run(backend, open_ports)`` runs the Shutdown as its recipe does and
    returns ``(exit_code, waits)``."""
    repo = str(tmp_path / "dda_triton" / "triton_model_repo")
    write_entry(repo, M)
    monkeypatch.setattr(records, "MODEL_STATUS_DIR", str(tmp_path / "dda_triton" / "model_status"))
    monkeypatch.setattr(constants, "TRITON_MODEL_DIR", repo)
    FakeTime().install(monkeypatch)

    def run(backend, open_ports):
        waits = []

        def waiter(host, port, requestBy, **_kwargs):
            waits.append((host, port, requestBy))
            return port in open_ports

        monkeypatch.setattr(autostart, "wait_for_server", waiter)
        monkeypatch.setattr(requests, "get", backend.get)
        monkeypatch.setattr(sys, "argv", ["convert_model_cleanup.py", "--model_name", M])
        monkeypatch.delitem(sys.modules, "dda_triton.convert_model_cleanup", raising=False)
        exit_code = 0
        try:
            runpy.run_module("dda_triton.convert_model_cleanup", run_name="__main__")
        except SystemExit as exc:
            exit_code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        return exit_code, waits

    run.repo = repo
    return run


def _lines(caplog, text):
    return [(r.levelname, r.getMessage()) for r in caplog.records if text in r.getMessage()]


def test_a_ready_model_is_unloaded_through_the_listener_before_its_entries_go(shutdown, caplog):
    caplog.set_level(logging.DEBUG)
    backend = Backend(shutdown.repo, probe="listener", states={M: STATE_READY})
    code, waits = shutdown(backend, {LISTENER_PORT, 5000})
    assert code == 0
    assert waits == [("localhost", LISTENER_PORT, "StopModel")]
    sent = backend.requests_but_the_probe()
    assert sent and all(url.startswith("http://localhost:8903/") for url, _, _ in sent)
    assert all(headers == {"accept": "application/json", "X-DDA-Model-Control": "1"}
               for _, headers, _ in sent)
    stops = [entries for url, _, entries in sent if url.endswith("/stop")]
    assert stops == [True], "the unload came before the entries were removed"
    assert [p for p in published_dirs(shutdown.repo, M) if os.path.isdir(p)] == []
    assert _lines(caplog, "model-control listener") == [
        ("INFO", "StopModel: using the model-control listener at localhost:8903")]
    assert _lines(caplog, "Model stopped successfully!") == [("INFO", "Model stopped successfully!")]


@pytest.mark.parametrize("probe, open_ports, reason", [
    (None, {5000}, "the port is closed"),
    ("other", {LISTENER_PORT, 5000}, "the service there did not answer as the listener"),
])
def test_without_the_listener_the_device_api_is_used_after_one_warning(shutdown, caplog, probe,
                                                                       open_ports, reason):
    caplog.set_level(logging.DEBUG)
    backend = Backend(shutdown.repo, probe=probe, states={M: STATE_READY})
    code, waits = shutdown(backend, open_ports)
    assert code == 0
    assert waits == [("localhost", LISTENER_PORT, "StopModel"), ("localhost", 5000, "StopModel")]
    sent = backend.requests_but_the_probe()
    assert sent and all(url.startswith("http://localhost:5000/") for url, _, _ in sent)
    assert [entries for url, _, entries in sent if url.endswith("/stop")] == [True]
    assert [p for p in published_dirs(shutdown.repo, M) if os.path.isdir(p)] == []
    assert _lines(caplog, "model-control listener") == [
        ("WARNING", "StopModel: not using the model-control listener at localhost:8903 ({0}); "
                    "using the device API at localhost:5000".format(reason))]


def test_with_no_backend_the_shutdown_relies_on_the_model_lock(shutdown, caplog):
    caplog.set_level(logging.DEBUG)
    backend = Backend(shutdown.repo, probe=None, down=True, states={M: STATE_READY})
    code, waits = shutdown(backend, set())
    assert code == 0
    assert waits == [("localhost", LISTENER_PORT, "StopModel"), ("localhost", 5000, "StopModel")]
    # As before, the one read under the model lock still tries the device API.
    assert [url for url, _, _ in backend.requests_but_the_probe()] == [
        "http://localhost:5000/feature-configurations"]
    assert [p for p in published_dirs(shutdown.repo, M) if os.path.isdir(p)] == []
    assert _lines(caplog, "backend not reachable") == [
        ("INFO", "Release {0}: backend not reachable; relying on the model lock".format(M))]


def test_a_helper_without_the_new_names_leaves_the_shutdown_as_before(shutdown, monkeypatch,
                                                                      caplog):
    caplog.set_level(logging.DEBUG)
    old_helper = types.ModuleType("dda_triton.model_autostart_utils")
    old_helper.is_port_open = autostart.is_port_open
    monkeypatch.setitem(sys.modules, "dda_triton.model_autostart_utils", old_helper)
    monkeypatch.setattr(dda_triton, "model_autostart_utils", old_helper, raising=False)
    backend = Backend(shutdown.repo, probe="listener", states={M: STATE_READY})
    waits = []

    def waiter(host, port, requestBy, **_kwargs):
        waits.append((host, port, requestBy))
        return True

    old_helper.wait_for_server = waiter
    monkeypatch.setattr(requests, "get", backend.get)
    monkeypatch.setattr(sys, "argv", ["convert_model_cleanup.py", "--model_name", M])
    monkeypatch.delitem(sys.modules, "dda_triton.convert_model_cleanup", raising=False)
    namespace = runpy.run_module("dda_triton.convert_model_cleanup", run_name="not_main")
    assert namespace["choose_backend"] is None
    assert namespace["REQUEST_HEADERS"] == {"accept": "application/json"}
    assert namespace["main"](["--model_name", M]) == 0
    assert waits == [("localhost", 5000, "StopModel")]
    assert backend.sent and all(url.startswith("http://localhost:5000/")
                                and headers == {"accept": "application/json"}
                                for url, headers, _ in backend.sent)
    assert [p for p in published_dirs(shutdown.repo, M) if os.path.isdir(p)] == []


def test_release_model_with_a_server_waiter_behaves_as_before(tmp_path, monkeypatch):
    ft = FakeTime().install(monkeypatch)
    repo = str(tmp_path / "repo")
    write_entry(repo, M)
    backend = Backend(repo, probe="listener", states={M: STATE_READY})
    waits = []

    def waiter(host, port, requestBy):
        waits.append((host, port, requestBy))
        return True

    result = ccm.release_model(M, repo=repo, http=backend, clock=ft.monotonic, sleep=ft.sleep,
                               server_waiter=waiter, lock_dir=str(tmp_path / "locks"),
                               records_dir=str(tmp_path / "records"))
    assert result == "removed"
    assert waits == [("localhost", 5000, "StopModel")]
    assert [s for s in backend.sent if s[0].endswith("/model-control")] == []
    assert all(url.startswith("http://localhost:5000/") for url, _, _ in backend.sent)


def test_release_model_with_another_host_or_port_does_not_choose(tmp_path, monkeypatch):
    ft = FakeTime().install(monkeypatch)
    repo = str(tmp_path / "repo")
    write_entry(repo, M)
    backend = Backend(repo, probe="listener", states={M: STATE_UNKNOWN})
    waits = []
    monkeypatch.setattr(ccm, "wait_for_server",
                        lambda host, port, by: waits.append((host, port, by)) or True)
    monkeypatch.setattr(requests, "get", backend.get)
    result = ccm.release_model(M, repo=repo, http=backend, clock=ft.monotonic, sleep=ft.sleep,
                               lock_dir=str(tmp_path / "locks"),
                               records_dir=str(tmp_path / "records"), port=15000)
    assert result == "removed"
    assert waits == [("localhost", 15000, "StopModel")]
    assert [s for s in backend.sent if s[0].endswith("/model-control")] == []
