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
"""The load and the unload request of the vLLM reconciler under proxy
variables.

A Docker client configuration with ``proxies`` gives every container that
``docker compose`` starts the proxy's URL in proxy variables
(``docs/multi-runtime-inference.md``, section 23.5). The reconciler
addresses the runtime server of its own backend as ``127.0.0.1``, so a
request that follows those variables goes to the proxy.

Here a ``VllmReconciler`` with its default sender sends its load and its
unload request over loopback sockets, with a stand-in for the runtime
server on one port and a stand-in for the proxy on another. Both requests
must arrive at the runtime's stand-in: under the variables that a container
gets for ``httpProxy`` and ``httpsProxy``, and under those with
``ALL_PROXY`` and with ``localhost`` as the one exempt address, which does
not exempt ``127.0.0.1``. A control sends a plain ``requests.post`` to the
same URL under the same variables and finds it at the proxy's stand-in, so
the tests tell a request that follows the variables from one that does not.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        --noconftest -q -p no:cacheprovider \
        test/backend-test/vllm_model_reload/test_reconciler_proxy_variables.py
"""
import http.server
import threading

import pytest
import requests

from vllm_runtime.constants import VLLM_RUNTIME_HOST
from vllm_runtime.reconciler import VllmReconciler

MODEL = "model-reconciler-proxy-variables"
LOAD_PATH = "/v2/repository/models/{}/load".format(MODEL)
UNLOAD_PATH = "/v2/repository/models/{}/unload".format(MODEL)

#: The variables that name a proxy by its URL.
URL_VARIABLES = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy",
                 "ALL_PROXY", "all_proxy")


class StandIn:
    """An HTTP server on a loopback port of its own. It answers every POST
    with one status and body, and records the method and the target of the
    request line."""

    def __init__(self, status, body=b""):
        stand_in = self
        self.requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                stand_in.requests.append((self.command, self.path))
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self._server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)
        self._thread.start()

    def stop(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


@pytest.fixture
def runtime():
    """A stand-in for the runtime server, which answers every request
    with 200."""
    server = StandIn(200)
    yield server
    server.stop()


@pytest.fixture
def proxy():
    """A stand-in for the proxy, which answers every request with 503."""
    server = StandIn(503, b"stand-in proxy")
    yield server
    server.stop()


def container_variables(monkeypatch, proxy):
    """What a container gets for ``httpProxy`` and ``httpsProxy`` of a
    Docker client configuration: each URL in both spellings, and no
    exemption."""
    url = "http://127.0.0.1:{}".format(proxy.port)
    for name in URL_VARIABLES[:4]:
        monkeypatch.setenv(name, url)
    for name in URL_VARIABLES[4:] + ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)


def variables_with_localhost_exempt(monkeypatch, proxy):
    """Those variables, ``ALL_PROXY`` in both spellings, and ``localhost``
    as the one exempt address. Requests still sends a request for
    ``127.0.0.1`` to the proxy under them."""
    url = "http://127.0.0.1:{}".format(proxy.port)
    for name in URL_VARIABLES:
        monkeypatch.setenv(name, url)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "localhost")


VARIABLE_SETS = (container_variables, variables_with_localhost_exempt)


@pytest.mark.parametrize("variables", VARIABLE_SETS)
def test_the_load_and_the_unload_arrive_at_the_runtime(
        monkeypatch, runtime, proxy, variables):
    variables(monkeypatch, proxy)
    reconciler = VllmReconciler(None, port=runtime.port)

    assert reconciler._request_load(MODEL) == (True, None)
    assert reconciler._request_unload(MODEL) is True

    assert runtime.requests == [("POST", LOAD_PATH), ("POST", UNLOAD_PATH)]
    assert proxy.requests == []


@pytest.mark.parametrize("variables", VARIABLE_SETS)
def test_a_plain_request_under_these_variables_goes_to_the_proxy(
        monkeypatch, runtime, proxy, variables):
    """The control of the test above."""
    variables(monkeypatch, proxy)
    url = "http://{}:{}{}".format(VLLM_RUNTIME_HOST, runtime.port, LOAD_PATH)

    assert requests.post(url, timeout=10).status_code == 503

    assert proxy.requests == [("POST", url)]
    assert runtime.requests == []
