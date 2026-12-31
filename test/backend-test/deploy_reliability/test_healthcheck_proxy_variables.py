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
"""The backend container's health check under proxy variables.

A Docker client configuration with ``proxies`` gives every container that
``docker compose`` starts the proxy's URL in proxy variables
(``docs/multi-runtime-inference.md``, section 23.5). Docker runs
``python3 /healthcheck.py`` inside the backend's container, so the check
sees those variables, and both of its URLs name ``127.0.0.1``. A probe that
follows the variables goes to the proxy.

Here the helper probes stand-ins on loopback sockets, with a stand-in for
the proxy on another port:

* the plain HTTP probe must arrive at the stand-in for the backend;
* the HTTPS probe must arrive at a TLS stand-in whose certificate nothing
  trusts. It can only do so with the TLS context that ``probe`` makes for
  an ``https`` URL, so this also shows that the probe kept that context.
  No ``CONNECT`` may reach the proxy.

Both run under the variables that a container gets for ``httpProxy`` and
``httpsProxy``, and under those with ``ALL_PROXY`` and with the ``noProxy``
example of Docker's documentation, which exempts nothing for urllib: it
knows no address block. The controls show what the tests tell apart. A
plain ``urllib.request.urlopen`` under the same variables goes to the
proxy, for HTTP and, as a ``CONNECT``, for HTTPS. An opener without the
probe's TLS context refuses the stand-in's certificate.

Run (finite, non-watch):
    PYTHONPATH=src/backend python3 -m pytest --noconftest \
      -q -p no:cacheprovider \
      test/backend-test/deploy_reliability/test_healthcheck_proxy_variables.py
"""
import datetime
import http.server
import shutil
import ssl
import subprocess
import threading
import urllib.error
import urllib.request

import pytest

import healthcheck

#: The variables that name a proxy by its URL.
URL_VARIABLES = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy",
                 "ALL_PROXY", "all_proxy")

#: The ``noProxy`` example of Docker's documentation for the client
#: configuration's ``proxies``.
DOCKER_NO_PROXY_EXAMPLE = "*.test.example.com,.example.org,127.0.0.0/8"


class StandIn:
    """An HTTP server on a loopback port of its own. It answers every GET
    and every CONNECT with one status, and records the method and the
    target of the request line. With ``tls``, a server context that holds
    a certificate, it serves HTTPS."""

    def __init__(self, status, tls=None):
        stand_in = self
        self.requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def answer(self):
                stand_in.requests.append((self.command, self.path))
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_CONNECT = answer

            def log_message(self, *args):
                pass

        self._server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        if tls is not None:
            self._server.socket = tls.wrap_socket(
                self._server.socket, server_side=True)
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
def backend():
    """A stand-in for the backend's plain listener."""
    server = StandIn(200)
    yield server
    server.stop()


@pytest.fixture
def proxy():
    """A stand-in for the proxy, which answers every request with 503."""
    server = StandIn(503)
    yield server
    server.stop()


def make_certificate(folder):
    """``(cert, key)`` paths of a throwaway self-signed certificate, made
    with the ``openssl`` program or with the ``cryptography`` package;
    ``None`` when this host has neither."""
    cert, key = str(folder / "cert.pem"), str(folder / "key.pem")
    openssl = shutil.which("openssl")
    if openssl is not None:
        subprocess.run(
            [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
             "-days", "2", "-subj", "/CN=standin", "-keyout", key,
             "-out", cert],
            check=True, capture_output=True, timeout=60)
        return cert, key
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError:
        return None
    private_key = rsa.generate_private_key(
        public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "standin")])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=2))
        .sign(private_key, hashes.SHA256()))
    with open(key, "wb") as handle:
        handle.write(private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption()))
    with open(cert, "wb") as handle:
        handle.write(certificate.public_bytes(serialization.Encoding.PEM))
    return cert, key


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    pair = make_certificate(tmp_path_factory.mktemp("certificate"))
    if pair is None:
        pytest.skip("needs the openssl program or the cryptography package "
                    "for a throwaway certificate")
    return pair


@pytest.fixture
def tls_backend(certificate):
    """A stand-in for the backend's TLS listener, with a certificate that
    nothing trusts."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    # TLS 1.2 at the least, set here and not left to the interpreter's default.
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(*certificate)
    server = StandIn(200, tls=context)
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


def probe_context():
    """A TLS context made as ``healthcheck.probe`` makes its own."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


@pytest.mark.parametrize("variables", VARIABLE_SETS)
def test_the_http_probe_arrives_at_the_backend(
        monkeypatch, backend, proxy, variables):
    variables(monkeypatch, proxy)
    url = "http://127.0.0.1:{}/health".format(backend.port)

    assert healthcheck.main(urls=(url,)) == 0

    assert backend.requests == [("GET", "/health")]
    assert proxy.requests == []


@pytest.mark.parametrize("variables", VARIABLE_SETS)
def test_a_plain_urlopen_under_these_variables_goes_to_the_proxy(
        monkeypatch, backend, proxy, variables):
    """The control of the test above."""
    variables(monkeypatch, proxy)
    url = "http://127.0.0.1:{}/health".format(backend.port)

    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(url, timeout=10)

    assert caught.value.code == 503
    assert proxy.requests == [("GET", url)]
    assert backend.requests == []


@pytest.mark.parametrize("variables", VARIABLE_SETS)
def test_the_https_probe_arrives_and_keeps_its_tls_context(
        monkeypatch, tls_backend, proxy, variables):
    variables(monkeypatch, proxy)
    url = "https://127.0.0.1:{}/health".format(tls_backend.port)

    assert healthcheck.probe(url) is True

    assert tls_backend.requests == [("GET", "/health")]
    assert proxy.requests == []


def test_an_opener_without_the_probes_context_refuses_the_certificate(
        tls_backend):
    """A control of the HTTPS test: nothing trusts the stand-in's
    certificate, so the probe's ``True`` comes from its own context."""
    url = "https://127.0.0.1:{}/health".format(tls_backend.port)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    with pytest.raises(urllib.error.URLError) as caught:
        opener.open(url, timeout=10)

    assert isinstance(caught.value.reason, ssl.SSLCertVerificationError)
    assert tls_backend.requests == []


@pytest.mark.parametrize("variables", VARIABLE_SETS)
def test_a_plain_urlopen_with_that_context_goes_to_the_proxy(
        monkeypatch, tls_backend, proxy, variables):
    """A control of the HTTPS test: the form before the change asks the
    proxy for a tunnel."""
    variables(monkeypatch, proxy)
    url = "https://127.0.0.1:{}/health".format(tls_backend.port)

    with pytest.raises(urllib.error.URLError):
        urllib.request.urlopen(url, timeout=10, context=probe_context())

    assert proxy.requests == [
        ("CONNECT", "127.0.0.1:{}".format(tls_backend.port))]
    assert tls_backend.requests == []
