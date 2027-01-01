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
"""A vision model component's Startup (``dda_triton/model_convertor.py``)
and the endpoint it talks to: ``main()`` against the stand-in backend of
``triton_cleanup_wedge/fakes.py``, which also answers the helper's probe.

The requests go to the endpoint that ``choose_backend`` gave and carry the
control header; without a listener they go to ``localhost:5000`` after the
WARNING; with neither, the load outcome record holds the reason of a backend
that was not reachable and the Startup exits 0; with a helper that lacks the
new names the script runs as before; and the ERROR line of a start answered
neither 200 nor 403 holds at most the first 200 characters of the body.

Written for Python 3.8 as well; imports neither FastAPI nor uvicorn.
"""
import importlib
import logging
import signal
import sys
import types

import pytest
import requests

import dda_triton
import dda_triton.model_convertor as mc
from dda_triton import model_autostart_utils as autostart
from dda_triton import model_status_records as records
from triton_cleanup_wedge.fakes import (
    STATE_READY,
    STATE_UNKNOWN,
    FakeBackend,
    FakeResponse,
    FakeTime,
    write_fixture_model,
)

M = "model-startup-endpoint"
LISTENER_PORT = 8903
CONTROL = {"X-DDA-Model-Control": "1"}


class ProbeAnswer(FakeResponse):
    def __init__(self, status_code, headers):
        super().__init__(status_code, {"service": "dda-model-control", "api": 1})
        self.headers = requests.structures.CaseInsensitiveDict(headers)


class Backend(FakeBackend):
    """The stand-in backend, which records the headers of each request and
    answers the probe: ``probe`` is ``"listener"`` (200 with the header),
    ``"other"`` (404) or None (no HTTP answer)."""

    def __init__(self, probe=None, start_text=None, **kwargs):
        super().__init__(**kwargs)
        self.probe = probe
        self.start_text = start_text
        self.sent = []

    def get(self, url, headers=None, timeout=None):
        self.sent.append((url, dict(headers or {})))
        if url.endswith("/model-control"):
            if self.probe is None:
                raise requests.exceptions.ConnectionError("connection refused")
            if self.probe == "listener":
                return ProbeAnswer(200, CONTROL)
            return FakeResponse(404, None, text="not found")
        if self.start_text is not None and url.endswith("/start"):
            self.calls.append({"url": url, "timeout": timeout})
            return FakeResponse(self.start_status, None, text=self.start_text)
        return super().get(url, headers=headers, timeout=timeout)

    def requests_but_the_probe(self):
        return [(url, headers) for url, headers in self.sent if not url.endswith("/model-control")]


def waiter_for(open_ports, waits):
    def waiter(host, port, requestBy, **_kwargs):
        waits.append((host, port, requestBy))
        return port in open_ports
    return waiter


@pytest.fixture
def startup(tmp_path, monkeypatch):
    """``run(backend, open_ports, module=mc)`` runs the Startup's ``main()``
    and returns ``(exit_code, records, waits)``."""
    repo = str(tmp_path / "dda_triton" / "triton_model_repo")
    d = str(tmp_path / "dda_triton" / "model_status")
    deployed = write_fixture_model(str(tmp_path / "deployed"))
    FakeTime().install(monkeypatch)
    monkeypatch.setattr(records, "MODEL_STATUS_DIR", d)
    previous = signal.getsignal(signal.SIGTERM)

    def run(backend, open_ports, module=mc):
        waits = []
        monkeypatch.setattr(module, "TRITON_MODEL_DIR", repo)
        monkeypatch.setattr(module, "capture_pb_stub_missing_file", lambda m, since: None)
        monkeypatch.setattr(requests, "get", backend.get)
        monkeypatch.setattr(module, "wait_for_server", waiter_for(open_ports, waits))
        code = module.main(["--unarchived_model_path", deployed, "--model_version", "8.0.0",
                            "--model_name", M])
        return code, records.read_load_outcomes(d), waits

    yield run
    signal.signal(signal.SIGTERM, previous)


def _lines(caplog, text):
    return [(r.levelname, r.getMessage()) for r in caplog.records if text in r.getMessage()]


def test_the_requests_go_to_the_listener_with_the_control_header(startup, caplog):
    caplog.set_level(logging.DEBUG)
    backend = Backend(probe="listener", states={M: [STATE_UNKNOWN, STATE_READY]})
    code, recorded, waits = startup(backend, {LISTENER_PORT, 5000})
    assert code == 0
    assert M not in recorded
    assert waits == [("localhost", LISTENER_PORT, "StartModel")]
    sent = backend.requests_but_the_probe()
    assert [url for url, _ in sent] == [
        "http://localhost:8903/feature-configurations",
        "http://localhost:8903/feature-configurations/models/{0}/start".format(M),
        "http://localhost:8903/feature-configurations",
    ]
    assert all(headers == {"accept": "application/json", "X-DDA-Model-Control": "1"}
               for _, headers in sent)
    assert _lines(caplog, "model-control listener") == [
        ("INFO", "StartModel: using the model-control listener at localhost:8903")]


@pytest.mark.parametrize("probe, open_ports, reason", [
    (None, {5000}, "the port is closed"),
    ("other", {LISTENER_PORT, 5000}, "the service there did not answer as the listener"),
    (None, {LISTENER_PORT, 5000}, "the service there gave no HTTP answer"),
])
def test_without_the_listener_the_requests_go_to_the_device_api_after_one_warning(
        startup, caplog, probe, open_ports, reason):
    caplog.set_level(logging.DEBUG)
    backend = Backend(probe=probe, states={M: [STATE_UNKNOWN, STATE_READY]})
    code, recorded, waits = startup(backend, open_ports)
    assert code == 0
    assert M not in recorded
    assert waits == [("localhost", LISTENER_PORT, "StartModel"), ("localhost", 5000, "StartModel")]
    sent = backend.requests_but_the_probe()
    assert sent and all(url.startswith("http://localhost:5000/") for url, _ in sent)
    assert all(headers["X-DDA-Model-Control"] == "1" for _, headers in sent)
    assert _lines(caplog, "model-control listener") == [
        ("WARNING", "StartModel: not using the model-control listener at localhost:8903 ({0}); "
                    "using the device API at localhost:5000".format(reason))]
    assert [s for s in backend.sent if s[0].endswith("/model-control")] == [
        ("http://localhost:8903/model-control",
         {"accept": "application/json", "X-DDA-Model-Control": "1"})] * (
             2 if probe is None and LISTENER_PORT in open_ports else 1)


def test_with_neither_the_record_holds_the_reason_of_an_unreachable_backend(startup, caplog):
    caplog.set_level(logging.DEBUG)
    backend = Backend(probe=None, states={M: STATE_UNKNOWN})
    code, recorded, waits = startup(backend, set())
    assert code == 0
    assert backend.requests_but_the_probe() == []
    assert recorded[M]["reason"] == "LocalServer backend was not reachable; no load was requested"
    assert recorded[M]["backendReachable"] is False
    assert recorded[M]["attempts"] == 0
    assert _lines(caplog, "is not reachable; cannot start") == [
        ("ERROR", "StartModel: localhost:5000 is not reachable; cannot start {0}".format(M))]


def test_a_start_answer_that_is_neither_200_nor_403_is_logged_with_200_characters_at_most(
        startup, caplog):
    caplog.set_level(logging.DEBUG)
    body = "x" * 200 + "TAIL" * 300
    backend = Backend(probe="listener", states={M: STATE_UNKNOWN}, start_status=500,
                      start_text=body)
    code, recorded, _ = startup(backend, {LISTENER_PORT})
    assert code == 0
    lines = [m for level, m in _lines(caplog, "failed with status 500") if level == "ERROR"]
    assert lines == ["StartModel: attempt {0}/3 failed with status 500: {1}".format(n, "x" * 200)
                     for n in (1, 2, 3)]
    assert recorded[M]["reason"] == (
        "the load request was not accepted (last state UNKNOWN, last start answer HTTP 500)")


def _helper_without_the_new_names():
    module = types.ModuleType("dda_triton.model_autostart_utils")
    module.wait_for_server = autostart.wait_for_server
    module.is_port_open = autostart.is_port_open
    return module


def test_a_helper_without_the_new_names_leaves_the_startup_as_before(startup, monkeypatch,
                                                                     caplog):
    caplog.set_level(logging.DEBUG)
    old_helper = _helper_without_the_new_names()
    monkeypatch.setitem(sys.modules, "dda_triton.model_autostart_utils", old_helper)
    monkeypatch.setattr(dda_triton, "model_autostart_utils", old_helper, raising=False)
    monkeypatch.delitem(sys.modules, "dda_triton.model_convertor")
    monkeypatch.setattr(dda_triton, "model_convertor", mc, raising=False)
    fresh = importlib.import_module("dda_triton.model_convertor")
    assert fresh is not mc
    assert fresh.choose_backend is None
    assert fresh.REQUEST_HEADERS == {"accept": "application/json"}
    backend = Backend(probe="listener", states={M: [STATE_UNKNOWN, STATE_READY]})
    code, recorded, waits = startup(backend, {LISTENER_PORT, 5000}, module=fresh)
    assert code == 0
    assert M not in recorded
    assert waits == [("localhost", 5000, "StartModel")]
    assert [s for s in backend.sent if s[0].endswith("/model-control")] == []
    assert backend.sent and all(url.startswith("http://localhost:5000/")
                                and headers == {"accept": "application/json"}
                                for url, headers in backend.sent)
    warnings = [m for level, m in _lines(caplog, "cannot look for the model-control listener")]
    assert len(warnings) == 1
    assert warnings[0].startswith(
        "StartModel: the helper on this device cannot look for the model-control listener (")
    assert warnings[0].endswith("); using the device API at localhost:5000")


def test_start_model_detailed_with_its_defaults_talks_to_the_device_api(monkeypatch):
    FakeTime().install(monkeypatch)
    backend = Backend(probe="listener", states={M: [STATE_UNKNOWN, STATE_READY]})
    waits = []
    monkeypatch.setattr(requests, "get", backend.get)
    monkeypatch.setattr(mc, "wait_for_server", waiter_for({5000, LISTENER_PORT}, waits))
    assert mc.start_model_detailed(M).ready
    assert waits == [("localhost", 5000, "StartModel")]
    assert all(url.startswith("http://localhost:5000/") for url, _ in backend.sent)


def test_a_server_waiter_replaces_the_wait_for_the_port(monkeypatch):
    FakeTime().install(monkeypatch)
    backend = Backend(states={M: [STATE_UNKNOWN, STATE_READY]})
    monkeypatch.setattr(requests, "get", backend.get)
    monkeypatch.setattr(mc, "wait_for_server", lambda *a, **k: pytest.fail("waited twice"))
    outcome = mc.start_model_detailed(M, host="localhost", port=LISTENER_PORT,
                                      server_waiter=lambda *a, **k: True)
    assert outcome.ready
    unreachable = mc.start_model_detailed(M, server_waiter=lambda *a, **k: False)
    assert not unreachable.ready and unreachable.backend_reachable is False
    assert unreachable.reason == "LocalServer backend was not reachable; no load was requested"
