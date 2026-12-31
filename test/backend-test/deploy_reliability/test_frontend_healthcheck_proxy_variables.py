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
"""The web UI container's health check under proxy variables.

A Docker client configuration with ``proxies`` gives every container that
``docker compose`` starts the proxy's URL in proxy variables
(``docs/multi-runtime-inference.md``, section 23.5). The health check of
the ``frontend`` service runs BusyBox ``wget`` inside that container.
BusyBox ``wget`` reads ``http_proxy`` and knows no exemption, so a check
that reads the variable asks the proxy for ``127.0.0.1``, and the container
reads unhealthy.

Two tests:

* The check in ``src/docker-compose.yaml`` is the command with wget's proxy
  switched off (``-Y off``), and no service's ``environment`` names a proxy
  variable. The compose file sets none of them, so what the operator's
  Docker configuration gives the containers, its ``noProxy`` included,
  reaches them as it is.
* That command, run with BusyBox ``wget`` against a stand-in for nginx on a
  loopback socket while the proxy variables name a second stand-in, arrives
  at nginx's stand-in. The control runs the same command without
  ``-Y off``, the form before the change, and finds the request at the
  proxy's stand-in.

The second test needs a ``busybox`` with the ``wget`` applet on ``PATH`` and
skips without one. GNU ``wget`` has no ``-Y`` and is not used.

Run (finite, non-watch), from ``test/backend-test/deploy_reliability``:
    python3 -m pytest --noconftest -q -p no:cacheprovider \
        test_frontend_healthcheck_proxy_variables.py
"""
import http.server
import os
import shutil
import subprocess
import threading

import pytest
import yaml

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))
COMPOSE_PATH = os.path.join(REPO_ROOT, "src", "docker-compose.yaml")

#: The frontend service's health check, as the compose file has it.
EXPECTED_CHECK = ["CMD", "wget", "-Y", "off", "-q", "-O", "/dev/null",
                  "http://127.0.0.1:80/"]

#: The proxy variables, in lower case. The test compares names without
#: regard to case, so it covers both spellings.
PROXY_VARIABLES = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")


class StandIn:
    """An HTTP server on a loopback port of its own. It answers every GET
    with one status and body, and records the method and the target of the
    request line."""

    def __init__(self, status, body=b""):
        stand_in = self
        self.requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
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
def nginx():
    """A stand-in for the web UI container's nginx."""
    server = StandIn(200, b"stand-in page")
    yield server
    server.stop()


@pytest.fixture
def proxy():
    """A stand-in for the proxy, which answers every request with 503."""
    server = StandIn(503, b"stand-in proxy")
    yield server
    server.stop()


def compose_services():
    with open(COMPOSE_PATH, encoding="utf-8") as handle:
        return yaml.safe_load(handle)["services"]


def environment_names(service):
    """The variable names of a service's ``environment``, which Compose
    takes as a list of ``NAME=value`` entries or as a mapping."""
    environment = service.get("environment") or []
    if isinstance(environment, dict):
        return [str(name) for name in environment]
    return [str(entry).split("=", 1)[0].strip() for entry in environment]


def busybox_with_wget():
    """The path of a ``busybox`` that has the ``wget`` applet, or
    ``None``."""
    busybox = shutil.which("busybox")
    if busybox is None:
        return None
    listed = subprocess.run(
        [busybox, "--list"], capture_output=True, text=True, timeout=30)
    return busybox if "wget" in listed.stdout.split() else None


def test_the_check_switches_wgets_proxy_off_and_no_service_names_a_proxy():
    services = compose_services()

    assert services["frontend"]["healthcheck"]["test"] == EXPECTED_CHECK
    assert "environment" not in services["frontend"]
    for name, service in services.items():
        for variable in environment_names(service):
            assert variable.lower() not in PROXY_VARIABLES, (name, variable)


def test_the_check_arrives_at_nginx_under_proxy_variables(nginx, proxy):
    busybox = busybox_with_wget()
    if busybox is None:
        pytest.skip("needs a busybox with the wget applet on PATH")
    check = compose_services()["frontend"]["healthcheck"]["test"]
    assert check[:2] == ["CMD", "wget"]
    # The file's command, with BusyBox's wget and the stand-in's port.
    command = [busybox] + [
        word.replace("127.0.0.1:80", "127.0.0.1:{}".format(nginx.port))
        for word in check[1:]]
    proxy_url = "http://127.0.0.1:{}".format(proxy.port)
    environment = {"PATH": os.environ["PATH"]}
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        environment[name] = proxy_url

    done = subprocess.run(
        command, env=environment, capture_output=True, timeout=30)

    assert done.returncode == 0, done.stderr
    assert nginx.requests == [("GET", "/")]
    assert proxy.requests == []

    # The control: the same command without `-Y off`, the form before the
    # change, under the same variables.
    before = [word for word in command if word not in ("-Y", "off")]
    assert before != command
    done = subprocess.run(
        before, env=environment, capture_output=True, timeout=30)

    assert done.returncode != 0
    assert proxy.requests == [
        ("GET", "http://127.0.0.1:{}/".format(nginx.port))]
    assert nginx.requests == [("GET", "/")]
