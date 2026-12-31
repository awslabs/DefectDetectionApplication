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
"""The workflow LLM node's request to the device API under proxy
variables.

A Docker client configuration with ``proxies`` gives every container that
``docker compose`` starts the proxy's URL in proxy variables
(``docs/multi-runtime-inference.md``, section 23.5). The LLM node's
default invoker addresses the Text_Generation_API of its own backend as
``localhost``, so a request that follows those variables goes to the
proxy.

Here ``_default_llm_invoker`` sends its request over loopback sockets,
with a stand-in for the device API on one port and a stand-in for the
proxy on another. The URL keeps the host name ``localhost``; only its port
is the stand-in's. The request must arrive at the API's stand-in: under
the variables that a container gets for ``httpProxy`` and ``httpsProxy``,
and under those with ``ALL_PROXY`` and with the ``noProxy`` example of
Docker's documentation, which does not exempt ``localhost``. A control
sends a plain ``requests.post`` to the same URL under the same variables
and finds it at the proxy's stand-in, so the tests tell a request that
follows the variables from one that does not.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        --noconftest -q -p no:cacheprovider \
        test/backend-test/vllm_model_reload/test_llm_node_proxy_variables.py
"""
import http.server
import json
import threading

import pytest
import requests

from workflow_engine import output_bindings

MODEL = "model-llm-node-proxy-variables"
GENERATE_PATH = "/text-generation/{}/generate".format(MODEL)
PROMPT = "stand-in prompt"

#: The variables that name a proxy by its URL.
URL_VARIABLES = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy",
                 "ALL_PROXY", "all_proxy")

#: The ``noProxy`` example of Docker's documentation for the client
#: configuration's ``proxies``.
DOCKER_NO_PROXY_EXAMPLE = "*.test.example.com,.example.org,127.0.0.0/8"


class StandIn:
    """An HTTP server on a loopback port of its own. It answers every POST
    with one status and body, and records the method and the target of the
    request line and the body it received."""

    def __init__(self, status, body=b""):
        stand_in = self
        self.requests = []
        self.bodies = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                stand_in.bodies.append(self.rfile.read(length))
                stand_in.requests.append((self.command, self.path))
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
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
def api(monkeypatch):
    """A stand-in for the device API, at the URL the invoker asks: the
    module's URL with the stand-in's port."""
    server = StandIn(200, json.dumps({"generated_text": "ok"}).encode())
    monkeypatch.setattr(
        output_bindings, "TEXT_GENERATION_URL",
        "http://localhost:{}/text-generation/{{model_name}}/generate".format(
            server.port))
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


def variables_with_the_docker_example_exempt(monkeypatch, proxy):
    """Those variables, ``ALL_PROXY`` in both spellings, and the
    ``noProxy`` example of Docker's documentation. Requests still sends a
    request for ``localhost`` to the proxy under them."""
    url = "http://127.0.0.1:{}".format(proxy.port)
    for name in URL_VARIABLES:
        monkeypatch.setenv(name, url)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, DOCKER_NO_PROXY_EXAMPLE)


VARIABLE_SETS = (container_variables, variables_with_the_docker_example_exempt)


@pytest.mark.parametrize("variables", VARIABLE_SETS)
def test_the_request_arrives_at_the_device_api(
        monkeypatch, api, proxy, variables):
    variables(monkeypatch, proxy)

    assert output_bindings._default_llm_invoker(MODEL, PROMPT, {}) == "ok"

    assert api.requests == [("POST", GENERATE_PATH)]
    assert json.loads(api.bodies[0])["prompt"] == PROMPT
    assert proxy.requests == []


@pytest.mark.parametrize("variables", VARIABLE_SETS)
def test_a_plain_request_under_these_variables_goes_to_the_proxy(
        monkeypatch, api, proxy, variables):
    """The control of the test above."""
    variables(monkeypatch, proxy)
    url = output_bindings.TEXT_GENERATION_URL.format(model_name=MODEL)

    response = requests.post(url, json={"prompt": PROMPT}, timeout=10)

    assert response.status_code == 503
    assert proxy.requests == [("POST", url)]
    assert api.requests == []
