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
"""The device API's generate route asks for a credential as before, and the
text-generation bridge answers a caller inside the backend.

The app of these tests has the real router of
``endpoints/text_generation.py``, which carries the device API's
authorization (``utils.auth.authorize_request``), and a stand-in runtime.
The station's sign-in state is set as
``api-endpoints/test_authorize_request.py`` sets it.

* While local login or token authentication is on, the route answers a
  request without a credential 401, and the runtime is not called.
* In the same state the bridge returns the runtime's answer to a caller
  inside the backend, and a request to the route with a local session gets
  the status and the payload that the bridge returns.
* With neither sign-in on, the route answers a request without a
  credential, as before.
* ``device_api_asks_for_credential`` is true exactly while a sign-in is on.
* The workflow engine's invoker, the bridge and the route's function
  together: while a sign-in is on, ``_default_llm_invoker`` returns the
  runtime's answer and posts nothing. With neither sign-in on it posts its
  request, and nothing is generated through the bridge.

Each test that registers a loop puts the bridge's registration back as it
found it.

Runs with and without the shared conftest, and needs pytest, FastAPI and
httpx.
"""
import asyncio
import contextlib
import threading
import time
import types
from unittest import mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from endpoints import text_generation
from endpoints import text_generation_bridge as bridge
from local_auth import session_tokens
from vllm_runtime.manager import ModelState
from workflow_engine import output_bindings
from workflow_engine.output_bindings import _default_llm_invoker

MODEL = "model-a"
URL = "/text-generation/{0}/generate".format(MODEL)
PROMPT = "Describe the part on the conveyor"
ANSWER = "The part has a scratch on its left edge"
SECRET = b"\x07" * 32
USERNAME = "made-up-login"

#: (local login, token authentication), for each state in which the device
#: API asks for a credential.
SIGN_IN_ON = pytest.mark.parametrize(
    "local_login, token_authentication",
    [(True, False), (False, True), (True, True)],
    ids=["local login", "token authentication", "both"])


@contextlib.contextmanager
def sign_in(local_login, token_authentication):
    """The station's sign-in state, with the secret and the accounts that a
    local session is checked against."""
    accounts = {"accounts": {USERNAME: {"email": "made-up-login@example.com",
                                        "role": "Operator", "enabled": True}}}
    with mock.patch("local_auth.config.is_local_login_enabled", return_value=local_login), \
            mock.patch("utils.utils.is_authorization_enabled_on_station",
                       return_value=token_authentication), \
            mock.patch("local_auth.session_tokens.get_or_create_secret", return_value=SECRET), \
            mock.patch("local_auth.credential_cache.get_default_cache", return_value=accounts):
        yield


class Runtime:
    """A stand-in runtime with the surface that the generate route uses for
    a request without an image: one model, in ``state``, that answers
    ``ANSWER``."""

    def __init__(self, state=ModelState.READY):
        self._state = state
        self.calls = []

    def state(self, model_name):
        return types.SimpleNamespace(state=self._state, reason=None)

    def engine_args(self, model_name):
        return {"max_model_len": 4096}

    async def generate(self, model_name, prompt, sampling_params, **kwargs):
        self.calls.append((model_name, prompt, dict(sampling_params), dict(kwargs)))
        return ANSWER


def device_api(runtime):
    """A client of an app with the device API's own text-generation router."""
    app = FastAPI()
    app.include_router(text_generation.router)
    app.dependency_overrides[text_generation.get_runtime] = lambda: runtime
    return TestClient(app)


@pytest.fixture
def api():
    """A running event loop, registered with the bridge as ``app.py``
    registers the loop that serves the device API."""
    before, set_api_loop = bridge.api_loop(), bridge.set_api_loop
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, name="stand-in-api-loop", daemon=True)
    thread.start()
    bridge.set_api_loop(loop)
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    thread.join(timeout=10)
    loop.close()
    set_api_loop(before)


@SIGN_IN_ON
def test_the_route_answers_a_request_without_a_credential_401(local_login, token_authentication):
    runtime = Runtime()
    with sign_in(local_login, token_authentication):
        response = device_api(runtime).post(URL, json={"prompt": PROMPT})
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert runtime.calls == []


@SIGN_IN_ON
def test_the_bridge_returns_the_runtime_s_answer(api, monkeypatch, local_login,
                                                 token_authentication):
    runtime = Runtime()
    monkeypatch.setattr(text_generation, "_runtime", runtime)
    with sign_in(local_login, token_authentication):
        answer = bridge.generate(MODEL, {"prompt": PROMPT}, 30)
    assert answer == (200, {"model_name": MODEL, "generated_text": ANSWER})
    assert runtime.calls == [(MODEL, PROMPT, dict(text_generation.GENERATION_DEFAULTS), {})]


@pytest.mark.parametrize("state, body, status", [
    (ModelState.READY, {"prompt": PROMPT, "max_tokens": 32}, 200),
    (ModelState.LOADING, {"prompt": PROMPT}, 409),
    (ModelState.READY, {"prompt": ""}, 422),
], ids=["a READY model", "a model that is loading", "a body that fails the validation"])
def test_a_request_with_a_local_session_gets_from_the_route_what_the_bridge_returns(
        api, monkeypatch, state, body, status):
    runtime = Runtime(state)
    monkeypatch.setattr(text_generation, "_runtime", runtime)
    with sign_in(local_login=True, token_authentication=False):
        token = session_tokens.issue_token(SECRET, USERNAME, "Operator", int(time.time()))
        response = device_api(runtime).post(
            URL, json=body, headers={"Authorization": "Bearer {0}".format(token)})
        answer = bridge.generate(MODEL, body, 30)
    assert response.status_code == status
    assert answer == (response.status_code, response.json())
    # The runtime is called alike for the two, or for neither.
    assert len(runtime.calls) == (2 if status == 200 else 0)
    assert runtime.calls[:1] == runtime.calls[1:]


def test_a_backend_without_a_runtime_is_answered_503_by_the_bridge(api, monkeypatch):
    monkeypatch.setattr(text_generation, "_runtime", None)
    with sign_in(local_login=True, token_authentication=False):
        answer = bridge.generate(MODEL, {"prompt": PROMPT}, 30)
    assert answer == (503, {"detail": "The vLLM runtime is not available on this device."})


def test_with_neither_sign_in_the_route_answers_a_request_without_a_credential():
    runtime = Runtime()
    with sign_in(local_login=False, token_authentication=False):
        response = device_api(runtime).post(URL, json={"prompt": PROMPT})
    assert response.status_code == 200
    assert response.json() == {"model_name": MODEL, "generated_text": ANSWER}
    assert len(runtime.calls) == 1


@pytest.mark.parametrize("local_login, token_authentication, asks", [
    (False, False, False),
    (True, False, True),
    (False, True, True),
    (True, True, True),
], ids=["neither", "local login", "token authentication", "both"])
def test_the_device_api_asks_for_a_credential_exactly_while_a_sign_in_is_on(
        local_login, token_authentication, asks):
    with sign_in(local_login, token_authentication):
        assert bridge.device_api_asks_for_credential() is asks


# ---------------------------------------------------------------------------
# The workflow engine's invoker, the bridge and the route's function together
# ---------------------------------------------------------------------------

class Posted:
    """In the place of the invoker's HTTP call: it records each request and
    answers 200 with ``ANSWER``."""

    status_code = 200

    def __init__(self):
        self.requests = []

    def post(self, url, json=None, timeout=None):
        self.requests.append((url, json, timeout))
        return self

    def json(self):
        return {"model_name": MODEL, "generated_text": ANSWER}


@SIGN_IN_ON
def test_with_a_sign_in_on_the_invoker_gets_the_runtime_s_answer_and_posts_nothing(
        api, monkeypatch, local_login, token_authentication):
    runtime = Runtime()
    monkeypatch.setattr(text_generation, "_runtime", runtime)
    posted = Posted()
    monkeypatch.setattr(output_bindings, "post_to_text_generation_api", posted.post)

    with sign_in(local_login, token_authentication):
        text = _default_llm_invoker(MODEL, PROMPT, {"max_tokens": 32})

    assert text == ANSWER
    assert posted.requests == []
    assert runtime.calls == [
        (MODEL, PROMPT, dict(text_generation.GENERATION_DEFAULTS, max_tokens=32), {})]


def test_with_a_sign_in_on_a_model_that_is_loading_is_the_invoker_s_error(api, monkeypatch):
    runtime = Runtime(ModelState.LOADING)
    monkeypatch.setattr(text_generation, "_runtime", runtime)
    monkeypatch.setattr(output_bindings, "LLM_LOADING_BUDGET_SEC", 0)
    posted = Posted()
    monkeypatch.setattr(output_bindings, "post_to_text_generation_api", posted.post)

    with sign_in(local_login=True, token_authentication=False):
        with pytest.raises(RuntimeError) as raised:
            _default_llm_invoker(MODEL, PROMPT, {"max_tokens": 32})

    assert str(raised.value) == ("Text_Generation_API returned 409 for model 'model-a': "
                                 "{'model_name': 'model-a', 'state': 'loading'}")
    assert posted.requests == []
    assert runtime.calls == []


def test_with_neither_sign_in_the_invoker_posts_and_nothing_is_generated_through_the_bridge(
        api, monkeypatch):
    runtime = Runtime()
    monkeypatch.setattr(text_generation, "_runtime", runtime)
    posted = Posted()
    monkeypatch.setattr(output_bindings, "post_to_text_generation_api", posted.post)

    with sign_in(local_login=False, token_authentication=False):
        text = _default_llm_invoker(MODEL, PROMPT, {"max_tokens": 32})

    assert text == ANSWER
    assert posted.requests == [("http://localhost:5000/text-generation/model-a/generate",
                                {"prompt": PROMPT, "max_tokens": 32}, 130)]
    assert runtime.calls == []
