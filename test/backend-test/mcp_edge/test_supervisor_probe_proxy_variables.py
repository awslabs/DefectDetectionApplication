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
"""The Edge MCP supervisor's readiness probe under proxy variables.

A Docker client configuration with ``proxies`` gives every container that
``docker compose`` starts the proxy's URL in proxy variables
(``docs/multi-runtime-inference.md``, section 23.5). The supervisor runs in
the backend's process and asks its child for ``/healthz`` at ``127.0.0.1``,
so a probe that follows those variables goes to the proxy, and the child
never counts as ready.

Here the supervisor's default probe asks a stand-in for the child on a
loopback socket, with a stand-in for the proxy on another port. The probe
must arrive at the child's stand-in: under the variables that a container
gets for ``httpProxy`` and ``httpsProxy``, and under those with
``ALL_PROXY`` and with the ``noProxy`` example of Docker's documentation,
which exempts nothing for urllib: it knows no address block. A control
sends a plain ``urllib.request.urlopen`` to the same URL under the same
variables and finds it at the proxy's stand-in, so the tests tell a probe
that follows the variables from one that does not.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        --noconftest -q -p no:cacheprovider \
        test/backend-test/mcp_edge/test_supervisor_probe_proxy_variables.py
"""
import http.server
import threading
import urllib.error
import urllib.request

import pytest

from mcp_edge import supervisor

#: The variables that name a proxy by its URL.
URL_VARIABLES = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy",
                 "ALL_PROXY", "all_proxy")

#: The ``noProxy`` example of Docker's documentation for the client
#: configuration's ``proxies``.
DOCKER_NO_PROXY_EXAMPLE = "*.test.example.com,.example.org,127.0.0.0/8"


class StandIn:
    """An HTTP server on a loopback port of its own. It answers every GET
    with one status, and records the method and the target of the request
    line."""

    def __init__(self, status):
        stand_in = self
        self.requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                stand_in.requests.append((self.command, self.path))
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()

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


@pytest.fixture(autouse=True)
def no_kept_opener(monkeypatch):
    """urllib keeps the opener of a process's first plain ``urlopen``, with
    the proxies of that moment. Every test starts without one, so that a
    control reads the variables its test sets."""
    monkeypatch.setattr(urllib.request, "_opener", None)


@pytest.fixture
def child():
    """A stand-in for the Edge MCP child, which answers ``/healthz`` with
    200."""
    server = StandIn(200)
    yield server
    server.stop()


@pytest.fixture
def proxy():
    """A stand-in for the proxy, which answers every request with 503."""
    server = StandIn(503)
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
    ``noProxy`` example of Docker's documentation. urllib still sends a
    request for ``127.0.0.1`` to the proxy under them."""
    url = "http://127.0.0.1:{}".format(proxy.port)
    for name in URL_VARIABLES:
        monkeypatch.setenv(name, url)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, DOCKER_NO_PROXY_EXAMPLE)


VARIABLE_SETS = (container_variables, variables_with_the_docker_example_exempt)


@pytest.mark.parametrize("variables", VARIABLE_SETS)
def test_the_probe_arrives_at_the_child(monkeypatch, child, proxy, variables):
    variables(monkeypatch, proxy)

    assert supervisor._default_probe(child.port) is True

    assert child.requests == [("GET", "/healthz")]
    assert proxy.requests == []


@pytest.mark.parametrize("variables", VARIABLE_SETS)
def test_a_plain_urlopen_under_these_variables_goes_to_the_proxy(
        monkeypatch, child, proxy, variables):
    """The control of the test above."""
    variables(monkeypatch, proxy)
    url = "http://127.0.0.1:{}/healthz".format(child.port)

    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(url, timeout=1.0)

    assert caught.value.code == 503
    assert proxy.requests == [("GET", url)]
    assert child.requests == []
