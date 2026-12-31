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
"""**Feature: sign-in-model-control, Property 1: Admission**

For any peer address, ``Host`` header, control header value, ``Origin``
header and port, ``admission_refusal`` returns None exactly when the peer is
a loopback address, the ``Host`` header is ``127.0.0.1:<port>`` or
``localhost:<port>``, the control header is ``1`` and no ``Origin`` header is
present, and otherwise the code of the first rule that fails. For every
refused request the app answers 403 and calls no operation.

Hypothesis conventions of the directory: ``@settings(deadline=None)`` and no
fixed number of examples (the directory runs ``--noconftest``).
"""
import string

from hypothesis import given, settings
from hypothesis import strategies as st
from fastapi.testclient import TestClient

from dda_triton import model_control_server as mcs

LOOPBACK = st.one_of(
    st.builds("127.{0}.{1}.{2}".format, st.integers(0, 255), st.integers(0, 255),
              st.integers(0, 255)),
    st.just("::1"),
)
NOT_LOOPBACK = st.one_of(
    st.builds("192.0.2.{0}".format, st.integers(0, 255)),
    st.builds("198.51.100.{0}".format, st.integers(0, 255)),
    st.builds("10.{0}.{1}.{2}".format, st.integers(0, 255), st.integers(0, 255),
              st.integers(0, 255)),
    st.sampled_from(["0.0.0.0", "::", "2001:db8::1", "::ffff:192.0.2.1"]),
)
NO_ADDRESS = st.one_of(
    st.none(),
    st.sampled_from(["", "testclient", "localhost", "127.0.0.1:8903", "127.0.0.256"]),
    # No digit and no colon, so no address.
    st.text(alphabet=string.ascii_letters + " -_.", max_size=20),
    st.integers(),
    st.binary(max_size=8),
)
PEERS = st.one_of(st.tuples(st.just(True), LOOPBACK),
                  st.tuples(st.just(False), st.one_of(NOT_LOOPBACK, NO_ADDRESS)))
PORTS = st.integers(1, 65535)
HEADER_TEXT = st.text(alphabet=string.ascii_letters + string.digits + ".:-/ ", max_size=30)


def hosts(port):
    good = st.sampled_from(["127.0.0.1:{0}".format(port), "localhost:{0}".format(port)])
    bad = st.one_of(
        st.none(),
        st.sampled_from(["127.0.0.1", "localhost", "LOCALHOST:{0}".format(port),
                         "127.0.0.1:{0}".format(port + 1), "[::1]:{0}".format(port),
                         "device.example.invalid:{0}".format(port), " 127.0.0.1:{0}".format(port)]),
        HEADER_TEXT,
    ).filter(lambda h: h not in ("127.0.0.1:{0}".format(port), "localhost:{0}".format(port)))
    return st.one_of(st.tuples(st.just(True), good), st.tuples(st.just(False), bad))


CONTROLS = st.one_of(
    st.tuples(st.just(True), st.just("1")),
    st.tuples(st.just(False), st.one_of(
        st.none(), st.sampled_from(["", "0", "true", " 1", "1 ", "01", "yes"]),
        HEADER_TEXT.filter(lambda v: v != "1"))),
)
ORIGINS = st.one_of(
    st.tuples(st.just(True), st.none()),
    st.tuples(st.just(False), st.one_of(
        st.sampled_from(["", "null", "http://127.0.0.1:8903", "http://localhost:8903",
                         "https://device.example.invalid"]), HEADER_TEXT)),
)


@settings(deadline=None)
@given(data=st.data(), peer=PEERS, control=CONTROLS, origin=ORIGINS, port=PORTS)
def test_admission_refusal_gives_the_first_rule_that_fails(data, peer, control, origin, port):
    host = data.draw(hosts(port))
    expected = None
    for ok, code in zip((peer[0], host[0], control[0], origin[0]), mcs.REFUSAL_CODES):
        if not ok:
            expected = code
            break
    assert mcs.admission_refusal(peer[1], host[1], control[1], origin[1], port) == expected


class Operations:
    def __init__(self):
        self.calls = []

    def states(self):
        self.calls.append("states")
        return []

    def load(self, model_name):
        self.calls.append("load")
        return {"type": "TritonModel", "modelName": model_name, "status": "LOADING"}

    def unload(self, model_name):
        self.calls.append("unload")
        return {"type": "TritonModel", "modelName": model_name, "status": "UNLOADING"}


def with_peer(app, peer):
    async def wrapped(scope, receive, send):
        await app(dict(scope, client=peer) if scope["type"] == "http" else scope, receive, send)
    return wrapped


PATHS = st.sampled_from(["/model-control", "/feature-configurations",
                         "/feature-configurations/models/model-a/start",
                         "/feature-configurations/models/model-a/stop"])
REQUEST_PEERS = st.one_of(st.tuples(st.just(True), LOOPBACK.filter(lambda p: p != "::1")),
                          st.tuples(st.just(False), st.one_of(
                              NOT_LOOPBACK, st.sampled_from(["testclient", "localhost"]))))
REQUEST_HOSTS = st.one_of(
    st.tuples(st.just(True), st.sampled_from(["127.0.0.1:8903", "localhost:8903"])),
    st.tuples(st.just(False), st.sampled_from(["127.0.0.1:5000", "localhost",
                                               "device.example.invalid:8903"])),
)
REQUEST_CONTROLS = st.one_of(
    st.tuples(st.just(True), st.just("1")),
    st.tuples(st.just(False), st.sampled_from([None, "", "0", "true"])),
)
REQUEST_ORIGINS = st.one_of(
    st.tuples(st.just(True), st.none()),
    st.tuples(st.just(False), st.sampled_from(["null", "http://127.0.0.1:8903",
                                               "https://device.example.invalid"])),
)


@settings(deadline=None)
@given(path=PATHS, peer=REQUEST_PEERS, host=REQUEST_HOSTS, control=REQUEST_CONTROLS,
       origin=REQUEST_ORIGINS)
def test_a_refused_request_answers_403_and_calls_no_operation(path, peer, host, control,
                                                              origin):
    operations = Operations()
    client = TestClient(with_peer(mcs.create_app(operations), (peer[1], 50000)),
                        base_url="http://127.0.0.1:8903")
    headers = {"Host": host[1]}
    if control[1] is not None:
        headers[mcs.CONTROL_HEADER] = control[1]
    if origin[1] is not None:
        headers["Origin"] = origin[1]
    response = client.get(path, headers=headers)
    code = mcs.admission_refusal(peer[1], host[1], control[1], origin[1], 8903)
    assert response.headers[mcs.CONTROL_HEADER] == "1"
    if code is None:
        assert peer[0] and host[0] and control[0] and origin[0]
        assert response.status_code == 200
        assert len(operations.calls) == (0 if path == "/model-control" else 1)
    else:
        assert response.status_code == 403
        assert response.json() == {"detail": code}
        assert operations.calls == []
