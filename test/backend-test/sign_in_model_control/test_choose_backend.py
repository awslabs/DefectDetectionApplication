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
"""The model scripts' helper (``dda_triton/model_autostart_utils.py``):
``choose_backend`` as a table, with stand-ins for the port wait and the
probe and the log line of each case, the three answers of
``is_model_control_listener``, and what Requests does with the listener's
URL under the proxy variables of a lifecycle step.

Written for Python 3.8 as well (the host interpreter of a JetPack 5
device); imports neither FastAPI nor uvicorn.
"""
import logging
import subprocess
import sys

import pytest
import requests

from dda_triton import model_autostart_utils as helper

L = ("localhost", 8903)
API = ("localhost", 5000)
LISTENER = helper.BackendEndpoint("localhost", 8903, "model_control")
DEVICE_API = helper.BackendEndpoint("localhost", 5000, "device_api")
USING = "StartModel: using the model-control listener at localhost:8903"
NOT_USING = ("StartModel: not using the model-control listener at localhost:8903 ({0}); "
             "using the device API at localhost:5000")
CLOSED = "the port is closed"
NO_ANSWER = "the service there gave no HTTP answer"
OTHER = "the service there did not answer as the listener"


class Stand:
    """The waits and the probes of one case."""

    def __init__(self, open_ports, probes):
        self.open_ports = set(open_ports)
        self.probes = list(probes)
        self.waits = []
        self.probed = []

    def waiter(self, host, port, requestBy):
        self.waits.append((host, port, requestBy))
        return (host, port) in self.open_ports

    def probe(self, host, port, requestBy):
        self.probed.append((host, port, requestBy))
        return self.probes.pop(0)


# (open ports, probe answers, endpoint, the waits, number of probes, the log line)
CASES = [
    # 1. The listener's port is open and the probe answers as the listener.
    ({L, API}, [True], LISTENER, [L], 1, ("INFO", USING)),
    ({L}, [True], LISTENER, [L], 1, ("INFO", USING)),
    # 2 and 4. Another answer on the listener's port: the device API, if open.
    ({L, API}, [False], DEVICE_API, [L, API], 1, ("WARNING", NOT_USING.format(OTHER))),
    ({L}, [False], None, [L, API], 1, None),
    # 3. No HTTP answer at first: one more probe after the device API's wait.
    ({L, API}, [None, None], DEVICE_API, [L, API], 2, ("WARNING", NOT_USING.format(NO_ANSWER))),
    ({L, API}, [None, True], LISTENER, [L, API], 2, ("INFO", USING)),
    ({L, API}, [None, False], DEVICE_API, [L, API], 2, ("WARNING", NOT_USING.format(OTHER))),
    ({L}, [None, None], None, [L, API], 2, None),
    ({L}, [None, True], LISTENER, [L, API], 2, ("INFO", USING)),
    # The listener's port is closed: the probe after the device API's wait.
    ({API}, [None], DEVICE_API, [L, API], 1, ("WARNING", NOT_USING.format(CLOSED))),
    ({API}, [True], LISTENER, [L, API], 1, ("INFO", USING)),
    ({API}, [False], DEVICE_API, [L, API], 1, ("WARNING", NOT_USING.format(OTHER))),
    # 5. Neither is reachable.
    (set(), [None], None, [L, API], 1, None),
    (set(), [True], LISTENER, [L, API], 1, ("INFO", USING)),
    (set(), [False], None, [L, API], 1, None),
]


@pytest.mark.parametrize("open_ports, probes, endpoint, waits, probe_count, line", CASES)
def test_choose_backend(open_ports, probes, endpoint, waits, probe_count, line, caplog):
    caplog.set_level(logging.DEBUG)
    stand = Stand(open_ports, probes)
    assert helper.choose_backend("StartModel", waiter=stand.waiter, probe=stand.probe) == endpoint
    assert stand.waits == [(h, p, "StartModel") for h, p in waits]
    assert stand.probed == [("localhost", 8903, "StartModel")] * probe_count
    lines = [(r.levelname, r.getMessage()) for r in caplog.records
             if "model-control listener" in r.getMessage()]
    assert lines == ([line] if line else [])


def test_a_probe_answer_that_is_not_a_boolean_counts_as_no_answer():
    stand = Stand({L, API}, ["yes", 1])
    assert helper.choose_backend("StopModel", waiter=stand.waiter, probe=stand.probe) == DEVICE_API
    assert len(stand.probed) == 2


def test_the_defaults_are_wait_for_server_and_the_probe(monkeypatch):
    stand = Stand({L, API}, [True])
    monkeypatch.setattr(helper, "wait_for_server", stand.waiter)
    monkeypatch.setattr(helper, "is_model_control_listener", stand.probe)
    assert helper.choose_backend("StopModel") == LISTENER
    assert stand.waits == [("localhost", 8903, "StopModel")]


def test_the_constants():
    assert helper.MODEL_CONTROL_HOST == "localhost"
    assert helper.MODEL_CONTROL_PORT == 8903
    assert helper.CONTROL_HEADER == "X-DDA-Model-Control"
    assert helper.CONTROL_HEADERS == {"X-DDA-Model-Control": "1"}
    assert helper.PROBE_PATH == "/model-control"
    assert (helper.DEVICE_API_HOST, helper.DEVICE_API_PORT) == ("localhost", 5000)
    assert helper.BackendEndpoint._fields == ("host", "port", "kind")


class Answer:
    def __init__(self, status_code, headers=None):
        self.status_code = status_code
        self.headers = requests.structures.CaseInsensitiveDict(headers or {})


@pytest.mark.parametrize("answer, expected", [
    (Answer(200, {"X-DDA-Model-Control": "1"}), True),
    (Answer(200, {"x-dda-model-control": "1"}), True),
    (Answer(200, {"X-DDA-Model-Control": "0"}), False),
    (Answer(200), False),
    (Answer(404, {"X-DDA-Model-Control": "1"}), False),
    (Answer(403), False),
    (Answer(500), False),
    (requests.exceptions.ConnectionError("refused"), None),
    (requests.exceptions.Timeout("slow"), None),
    (ValueError("no answer"), None),
])
def test_is_model_control_listener(monkeypatch, answer, expected):
    sent = []

    def get(url, headers=None, timeout=None):
        sent.append((url, dict(headers or {}), timeout))
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(requests, "get", get)
    assert helper.is_model_control_listener("localhost", 8903, "StartModel") is expected
    assert sent == [("http://localhost:8903/model-control",
                     {"accept": "application/json", "X-DDA-Model-Control": "1"}, 10)]


def test_the_status_is_read_before_the_headers(monkeypatch):
    class NoHeaders:
        status_code = 404

    monkeypatch.setattr(requests, "get", lambda *a, **k: NoHeaders())
    assert helper.is_model_control_listener("localhost", 8903, "StopModel") is False


GREENGRASS_PROXY = "http://proxy.example.invalid:3128"


def test_requests_sends_the_listeners_url_directly_under_a_lifecycle_steps_proxy(monkeypatch):
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY",
                 "all_proxy"):
        monkeypatch.setenv(name, GREENGRASS_PROXY)
    monkeypatch.setenv("NO_PROXY", "localhost")
    monkeypatch.setenv("no_proxy", "localhost")
    url = "http://{0}:{1}{2}".format(helper.MODEL_CONTROL_HOST, helper.MODEL_CONTROL_PORT,
                                     helper.PROBE_PATH)
    assert requests.utils.should_bypass_proxies(url, no_proxy=None) is True
    assert requests.utils.get_environ_proxies(url, no_proxy=None) == {}


def test_the_helper_imports_the_standard_library_alone():
    code = ("import sys; import dda_triton.model_autostart_utils; "
            "print(sorted(m for m in ('requests', 'urllib3', 'fastapi', 'uvicorn') "
            "if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE,
                         universal_newlines=True, check=True)
    assert out.stdout.strip() == "[]"
