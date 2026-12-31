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
"""**Feature: sign-in-model-control, Property 2: The listener answers what the backend's operation answers**

For any model name and any outcome of an operation (a result, an
``HTTPException`` with any status from 400 to 599, or another exception), an
admitted start or stop answers with the result and 200, with the
``HTTPException``'s status, or with 500. A name that fails
``valid_model_name`` answers 400 and the operation is not called. For any
Triton index and any set of recorded names, ``state_entries`` holds exactly
the names of the index that do not start with ``base_``, ``marshal_`` or
``.``, each with its state, and the recorded names that the index does not
hold, each ``UNKNOWN``, and it gives a ``failureReason`` exactly to an
``UNAVAILABLE`` entry of the index that has a reason.

Hypothesis conventions of the directory: ``@settings(deadline=None)`` and no
fixed number of examples (the directory runs ``--noconftest``).
"""
import string
from urllib.parse import quote

from hypothesis import given, settings
from hypothesis import strategies as st
from fastapi import HTTPException
from fastapi.testclient import TestClient

from dda_triton import model_control_server as mcs

HEADERS = {"X-DDA-Model-Control": "1"}
NAME_TAIL = st.text(alphabet=string.ascii_letters + string.digits + "._-", max_size=40)
VALID_NAMES = st.builds("model-{0}".format, NAME_TAIL)
TEXT = st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=60)
INVALID_NAMES = st.one_of(
    TEXT,
    st.builds("model-{0}{1}{2}".format, NAME_TAIL,
              st.sampled_from(list(" \n\t%?#&+=!~*'()[]{}:;,@$\\\"<>|^`") + ["\u00e9", "\u4e2d"]),
              NAME_TAIL),
    st.builds("model-{0}".format, st.text(alphabet="ab", min_size=250, max_size=260)),
).filter(lambda n: n and "/" not in n and n not in (".", "..") and not mcs.valid_model_name(n))

OUTCOMES = st.one_of(
    st.tuples(st.just("result"), st.builds(
        lambda status: {"type": "TritonModel", "modelName": None, "status": status},
        st.sampled_from(["LOADING", "UNLOADING", "READY", "UNKNOWN"]))),
    st.tuples(st.just("http"), st.builds(
        lambda status, detail: HTTPException(status_code=status, detail=detail),
        st.integers(400, 599), st.text(alphabet=string.printable, max_size=40))),
    st.tuples(st.just("other"), st.builds(
        lambda kind, text: kind(text),
        st.sampled_from([RuntimeError, ValueError, KeyError, OSError, TimeoutError]),
        st.text(max_size=20))),
)


class Operations:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    def _run(self, kind, model_name):
        self.calls.append((kind, model_name))
        tag, value = self.outcome
        if tag == "result":
            return dict(value, modelName=model_name)
        raise value

    def states(self):
        return []

    def load(self, model_name):
        return self._run("load", model_name)

    def unload(self, model_name):
        return self._run("unload", model_name)


def with_peer(app, peer=("127.0.0.1", 50000)):
    async def wrapped(scope, receive, send):
        await app(dict(scope, client=peer) if scope["type"] == "http" else scope, receive, send)
    return wrapped


def request(operations, name, route):
    client = TestClient(with_peer(mcs.create_app(operations)), base_url="http://127.0.0.1:8903")
    path = "/feature-configurations/models/{0}/{1}".format(quote(name, safe=""), route)
    return client.get(path, headers=HEADERS)


@settings(deadline=None)
@given(name=VALID_NAMES, outcome=OUTCOMES, route=st.sampled_from(["start", "stop"]))
def test_an_admitted_start_or_stop_answers_what_the_operation_answers(name, outcome, route):
    operations = Operations(outcome)
    response = request(operations, name, route)
    kind = "load" if route == "start" else "unload"
    assert operations.calls == [(kind, name)]
    tag, value = outcome
    if tag == "result":
        assert response.status_code == 200
        assert response.json() == dict(value, modelName=name)
    elif tag == "http":
        assert response.status_code == value.status_code
        assert response.json() == {"detail": value.detail}
    else:
        assert response.status_code == 500
        assert response.json() == {"detail": "internal error; see the LocalServer log"}
    assert response.headers["X-DDA-Model-Control"] == "1"


@settings(deadline=None)
@given(name=INVALID_NAMES, outcome=OUTCOMES, route=st.sampled_from(["start", "stop"]))
def test_a_name_that_fails_the_check_answers_400_and_calls_no_operation(name, outcome, route):
    operations = Operations(outcome)
    response = request(operations, name, route)
    assert response.status_code == 400
    assert operations.calls == []


STATES = st.one_of(st.sampled_from(["READY", "UNAVAILABLE", "UNKNOWN", "LOADING", "UNLOADING"]),
                   st.text(max_size=10))
REASONS = st.one_of(st.none(), st.just(""), st.text(max_size=30))
INDEX_NAMES = st.one_of(
    VALID_NAMES,
    st.builds("{0}{1}".format, st.sampled_from(["base_", "marshal_", "."]), VALID_NAMES),
    st.text(max_size=12),
)
INDEXES = st.dictionaries(INDEX_NAMES, st.tuples(STATES, REASONS), max_size=8)


@settings(deadline=None)
@given(index=INDEXES, data=st.data())
def test_state_entries_holds_the_index_and_the_unlisted_recorded_models(index, data):
    recorded = data.draw(st.lists(st.one_of(st.sampled_from(sorted(index) or ["model-x"]),
                                            VALID_NAMES), max_size=6))
    entries = mcs.state_entries(index, recorded)
    by_name = {}
    for entry in entries:
        assert entry["modelName"] not in by_name, "one entry per name"
        assert entry["type"] == "TritonModel"
        by_name[entry["modelName"]] = entry
    listed = {n for n in index if not n.startswith(("base_", "marshal_", "."))}
    unlisted = {n for n in recorded if n not in index}
    assert set(by_name) == listed | unlisted
    assert [e["modelName"] for e in entries] == sorted(by_name)
    for name in listed:
        state, reason = index[name]
        assert by_name[name]["status"] == state
        if state == "UNAVAILABLE" and reason:
            assert by_name[name]["defaultConfiguration"] == {"failureReason": reason}
        else:
            assert by_name[name]["defaultConfiguration"] == {}
    for name in unlisted:
        assert by_name[name]["status"] == "UNKNOWN"
        assert by_name[name]["defaultConfiguration"] == {}
