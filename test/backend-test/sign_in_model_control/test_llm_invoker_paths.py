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
"""Which way the workflow engine's LLM invoker sends a request, and what it
sends.

``_default_llm_invoker`` hands a request to the text-generation bridge inside
the backend only while the bridge has the device API's event loop and the
device API would refuse a request without a credential, which is local login
or token authentication on. In every other case it posts to the device API,
with the address, the body and the time limit it has always used: with
neither sign-in on, in a process without a registered loop, and where the
bridge cannot be asked.

The HTTP call (``post_to_text_generation_api``) and the bridge's ``generate``
are recorders here and the registered loop is a stand-in value, so nothing is
sent and nothing runs on a loop. Where a test names a sign-in state, the
state is set as ``api-endpoints/test_authorize_request.py`` sets it and the
bridge asks the device API's own decision. The other tests put a stand-in in
the place of that decision.

A score job runner of prompt tuning that is given no invoker of its own
sends through this invoker, so what holds for a workflow's node here holds
for a score job.

Each test puts the bridge's registration back as it found it.

Runs with and without the shared conftest, and needs pytest and FastAPI.
"""
import sys
import time

import pytest

import endpoints
from endpoints import text_generation_bridge as bridge
from workflow_engine import output_bindings
from workflow_engine.output_bindings import _default_llm_invoker
from workflow_engine.tuning.job_runner import JobRunner

MODEL = "model-a"
PROMPT = "Describe the part on the conveyor"
SYSTEM_PROMPT = "Answer in one sentence"
IMAGE_B64 = "c3RhbmQtaW4gaW1hZ2UgYnl0ZXM="
REFERENCE_B64 = "c3RhbmQtaW4gcmVmZXJlbmNlIGJ5dGVz"
ANSWER = "The part has a scratch on its left edge"
PARAMETERS = {"max_tokens": 64, "temperature": 0.2}
BODY = {"prompt": PROMPT, "max_tokens": 64, "temperature": 0.2}
#: The address, the body and the time limit of the invoker's HTTP call.
POSTED = {"url": "http://localhost:5000/text-generation/model-a/generate", "json": BODY,
          "timeout": 130}
#: The arguments of the invoker's call of the bridge.
HANDED_OVER = (MODEL, BODY, 130)
LOADING = {"model_name": MODEL, "state": "loading"}
#: A stand-in for the registered loop. The invoker only asks whether there is one.
LOOP = object()

#: (local login, token authentication), for each state in which the device
#: API asks for a credential.
SIGN_IN_ON = pytest.mark.parametrize(
    "local_login, token_authentication",
    [(True, False), (False, True), (True, True)],
    ids=["local login", "token authentication", "both"])
EVERY_SIGN_IN_STATE = pytest.mark.parametrize(
    "local_login, token_authentication",
    [(False, False), (True, False), (False, True), (True, True)],
    ids=["neither", "local login", "token authentication", "both"])


class Response:
    """The parts of an HTTP answer that the invoker reads."""

    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


class Recorder:
    """In the place of the HTTP call and of the bridge's ``generate``: it
    records each call and gives out ``answers`` in order. An answer that is
    an exception is raised."""

    def __init__(self):
        self.answers = []
        self.calls = []

    def _answer(self):
        assert self.answers, "one request more than the test has answers for"
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def post(self, url, json=None, timeout=None):
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        return self._answer()

    def generate(self, model_name, body, timeout_s):
        self.calls.append((model_name, body, timeout_s))
        return self._answer()


@pytest.fixture
def http(monkeypatch):
    """The invoker's HTTP call, as a recorder."""
    recorder = Recorder()
    monkeypatch.setattr(output_bindings, "post_to_text_generation_api", recorder.post)
    return recorder


@pytest.fixture
def handed_over(monkeypatch):
    """The bridge's ``generate``, as a recorder. The bridge's registration
    is put back after the test."""
    before, set_api_loop = bridge.api_loop(), bridge.set_api_loop
    recorder = Recorder()
    monkeypatch.setattr(bridge, "generate", recorder.generate)
    yield recorder
    set_api_loop(before)


@pytest.fixture
def waits(monkeypatch):
    """The invoker's waits for a model that is loading. None is slept."""
    slept = []
    monkeypatch.setattr(time, "sleep", slept.append)
    return slept


def station(monkeypatch, local_login, token_authentication):
    """Set the station's sign-in state, which the device API's decision
    reads."""
    monkeypatch.setattr("local_auth.config.is_local_login_enabled", lambda: local_login)
    monkeypatch.setattr("utils.utils.is_authorization_enabled_on_station",
                        lambda: token_authentication)


def decision(monkeypatch, asks):
    """Put a stand-in in the place of the device API's decision."""
    monkeypatch.setattr(bridge, "device_api_asks_for_credential", lambda: asks)


# ---------------------------------------------------------------------------
# With a registered loop and a sign-in on: the bridge
# ---------------------------------------------------------------------------

@SIGN_IN_ON
def test_with_a_loop_and_a_sign_in_on_the_request_is_handed_to_the_bridge(
        monkeypatch, http, handed_over, local_login, token_authentication):
    bridge.set_api_loop(LOOP)
    station(monkeypatch, local_login, token_authentication)
    handed_over.answers = [(200, {"model_name": MODEL, "generated_text": ANSWER})]

    assert _default_llm_invoker(MODEL, PROMPT, dict(PARAMETERS)) == ANSWER

    assert handed_over.calls == [HANDED_OVER]
    assert http.calls == []


def test_the_images_and_the_system_prompt_ride_the_body_to_the_bridge(
        monkeypatch, http, handed_over):
    bridge.set_api_loop(LOOP)
    decision(monkeypatch, True)
    handed_over.answers = [(200, {"generated_text": ANSWER})]

    _default_llm_invoker(MODEL, PROMPT, {"top_p": 0.9}, image_b64=IMAGE_B64,
                         reference_b64=REFERENCE_B64, system_prompt=SYSTEM_PROMPT)

    assert handed_over.calls == [(MODEL, {
        "prompt": PROMPT, "top_p": 0.9, "image": IMAGE_B64, "reference_image": REFERENCE_B64,
        "system_prompt": SYSTEM_PROMPT}, 130)]
    assert http.calls == []


def test_a_model_that_is_loading_is_asked_again_through_the_bridge(
        monkeypatch, http, handed_over, waits):
    bridge.set_api_loop(LOOP)
    decision(monkeypatch, True)
    handed_over.answers = [(409, dict(LOADING)), (409, dict(LOADING)),
                           (200, {"generated_text": ANSWER})]

    assert _default_llm_invoker(MODEL, PROMPT, dict(PARAMETERS)) == ANSWER

    assert handed_over.calls == [HANDED_OVER] * 3
    assert waits == [5, 5]
    assert http.calls == []


def test_a_model_that_is_still_loading_at_the_end_of_the_budget_is_the_error(
        monkeypatch, http, handed_over, waits):
    bridge.set_api_loop(LOOP)
    decision(monkeypatch, True)
    monkeypatch.setattr(output_bindings, "LLM_LOADING_BUDGET_SEC", 0)
    handed_over.answers = [(409, dict(LOADING))]

    with pytest.raises(RuntimeError) as raised:
        _default_llm_invoker(MODEL, PROMPT, dict(PARAMETERS))

    assert str(raised.value) == ("Text_Generation_API returned 409 for model 'model-a': "
                                 "{'model_name': 'model-a', 'state': 'loading'}")
    assert waits == []
    assert http.calls == []


@pytest.mark.parametrize("status, payload", [
    (503, {"detail": "The vLLM runtime is not available on this device."}),
    (500, {"detail": "internal error; see the LocalServer log"}),
    (409, {"model_name": MODEL, "state": "failed", "reason": "the engine process exited"}),
    (502, {"model_name": MODEL, "reason": "the engine process exited"}),
    (504, {"model_name": MODEL, "timeout_seconds": 120.0}),
])
def test_another_answer_of_the_bridge_is_raised_with_the_invoker_s_error_text(
        monkeypatch, http, handed_over, waits, status, payload):
    bridge.set_api_loop(LOOP)
    decision(monkeypatch, True)
    handed_over.answers = [(status, dict(payload))]

    with pytest.raises(RuntimeError) as raised:
        _default_llm_invoker(MODEL, PROMPT, dict(PARAMETERS))

    assert str(raised.value) == "Text_Generation_API returned {0} for model 'model-a': {1}".format(
        status, payload)
    assert handed_over.calls == [HANDED_OVER]
    assert waits == []
    assert http.calls == []


@pytest.mark.parametrize("payload, metrics", [
    ({"generated_text": ANSWER, "generation_metrics": {"prefill_ms": 42, "decode_ms": 120}},
     {"prefill_ms": 42, "decode_ms": 120}),
    ({"generated_text": ANSWER}, None),
], ids=["an answer with metrics", "an answer without metrics"])
def test_the_metrics_sink_gets_the_generation_metrics_of_the_bridge_s_answer(
        monkeypatch, http, handed_over, payload, metrics):
    bridge.set_api_loop(LOOP)
    decision(monkeypatch, True)
    handed_over.answers = [(200, payload)]
    received = []

    text = _default_llm_invoker(MODEL, PROMPT, dict(PARAMETERS), metrics_sink=received.append)

    assert text == ANSWER
    assert received == [metrics]
    assert http.calls == []


def test_the_bridge_s_time_limit_reaches_the_caller(monkeypatch, http, handed_over):
    bridge.set_api_loop(LOOP)
    decision(monkeypatch, True)
    handed_over.answers = [
        TimeoutError("text generation for model 'model-a' gave no answer within 130 s")]

    with pytest.raises(TimeoutError, match="gave no answer within 130 s"):
        _default_llm_invoker(MODEL, PROMPT, dict(PARAMETERS))

    assert handed_over.calls == [HANDED_OVER]
    assert http.calls == []


# ---------------------------------------------------------------------------
# In every other case: the HTTP call, as before
# ---------------------------------------------------------------------------

def test_with_a_loop_and_neither_sign_in_the_request_is_posted_as_before(
        monkeypatch, http, handed_over):
    bridge.set_api_loop(LOOP)
    station(monkeypatch, local_login=False, token_authentication=False)
    http.answers = [Response(200, {"model_name": MODEL, "generated_text": ANSWER})]

    assert _default_llm_invoker(MODEL, PROMPT, dict(PARAMETERS)) == ANSWER

    assert http.calls == [POSTED]
    assert handed_over.calls == []


@EVERY_SIGN_IN_STATE
def test_without_a_loop_the_request_is_posted_as_before(
        monkeypatch, http, handed_over, local_login, token_authentication):
    bridge.set_api_loop(None)
    station(monkeypatch, local_login, token_authentication)
    http.answers = [Response(200, {"model_name": MODEL, "generated_text": ANSWER})]

    assert _default_llm_invoker(MODEL, PROMPT, dict(PARAMETERS)) == ANSWER

    assert http.calls == [POSTED]
    assert handed_over.calls == []


def test_without_a_loop_the_device_api_s_decision_is_not_asked(monkeypatch, http, handed_over):
    bridge.set_api_loop(None)
    asked = []
    monkeypatch.setattr(bridge, "device_api_asks_for_credential",
                        lambda: asked.append("asked") or True)
    http.answers = [Response(200, {"generated_text": ANSWER})]

    assert _default_llm_invoker(MODEL, PROMPT, dict(PARAMETERS)) == ANSWER

    assert asked == []
    assert http.calls == [POSTED]
    assert handed_over.calls == []


@pytest.mark.parametrize("answer", [None, "yes", 1], ids=repr)
def test_a_decision_that_is_not_true_posts_as_before(monkeypatch, http, handed_over, answer):
    bridge.set_api_loop(LOOP)
    decision(monkeypatch, answer)
    http.answers = [Response(200, {"generated_text": ANSWER})]

    assert _default_llm_invoker(MODEL, PROMPT, dict(PARAMETERS)) == ANSWER

    assert http.calls == [POSTED]
    assert handed_over.calls == []


def test_a_decision_that_cannot_be_made_posts_as_before(monkeypatch, http, handed_over):
    def no_decision():
        raise RuntimeError("the stand-in decision failed")

    bridge.set_api_loop(LOOP)
    monkeypatch.setattr(bridge, "device_api_asks_for_credential", no_decision)
    http.answers = [Response(200, {"generated_text": ANSWER})]

    assert _default_llm_invoker(MODEL, PROMPT, dict(PARAMETERS)) == ANSWER

    assert http.calls == [POSTED]
    assert handed_over.calls == []


def test_a_bridge_that_cannot_be_imported_posts_as_before(monkeypatch, http, handed_over):
    bridge.set_api_loop(LOOP)
    decision(monkeypatch, True)
    monkeypatch.delattr(endpoints, "text_generation_bridge")
    monkeypatch.setitem(sys.modules, "endpoints.text_generation_bridge", None)
    http.answers = [Response(200, {"generated_text": ANSWER})]

    assert _default_llm_invoker(MODEL, PROMPT, dict(PARAMETERS)) == ANSWER

    assert http.calls == [POSTED]
    assert handed_over.calls == []


# ---------------------------------------------------------------------------
# The way is chosen for each request
# ---------------------------------------------------------------------------

def test_the_way_is_chosen_anew_for_each_request(monkeypatch, http, handed_over, waits):
    bridge.set_api_loop(LOOP)
    decisions = [True, False]
    monkeypatch.setattr(bridge, "device_api_asks_for_credential", lambda: decisions.pop(0))
    handed_over.answers = [(409, dict(LOADING))]
    http.answers = [Response(200, {"generated_text": ANSWER})]

    assert _default_llm_invoker(MODEL, PROMPT, dict(PARAMETERS)) == ANSWER

    assert handed_over.calls == [HANDED_OVER]
    assert http.calls == [POSTED]
    assert waits == [5]
    assert decisions == []


# ---------------------------------------------------------------------------
# The score jobs of prompt tuning
# ---------------------------------------------------------------------------

def test_a_score_job_runner_without_an_invoker_of_its_own_sends_through_this_invoker():
    # A runner without a configuration is inert: it reads no shadow and
    # starts no worker.
    assert JobRunner(None)._invoker is _default_llm_invoker
