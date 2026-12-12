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
"""The details call of the non-streaming generate endpoint and the
``reasoning_text`` response field (llamacpp-engine-support).

Two shapes of fake runtime. One has ``generate_with_details``, as the
llama.cpp runtime manager has; its result is that manager's
``GenerationDetails``. The other has not, as the vLLM manager and the
fakes of the existing tests have not.

* With the details call, a non-empty reasoning text is returned as
  ``reasoning_text`` beside ``generated_text``. A result whose reasoning
  text is empty, absent or not a string adds no key.
* The details call takes the place of ``generate_with_breakdown``: the
  same arguments, the same wall-clock timeout, the same retry rule and the
  same error answers. A generation that used up ``max_tokens`` before its
  answer began answers 502 with that reason.
* A runtime without the details call is invoked and answered as before,
  byte for byte.
* The stream handler never makes the details call.

Needs the backend application, so it runs in the backend image.

**Validates: Requirements 4.1, 4.11, 4.12, 4.14, 15.3**
"""
import asyncio
import base64
import json
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from endpoints import text_generation
from endpoints.text_generation import GENERATION_DEFAULTS
from llamacpp_runtime import chat
from llamacpp_runtime.manager import GenerationDetails
from utils.auth import authorize_request
from vllm_runtime.generation_metrics import GenerationPhaseBreakdown
from vllm_runtime.manager import (
    GenerationError,
    ModelState,
    ModelStatus,
    ModelUnavailableError,
)

MODEL = "model-a"
URL = "/text-generation/{0}/generate".format(MODEL)
STREAM_URL = "/text-generation/{0}/generate-stream".format(MODEL)
PROMPT = "What is 17 times 23?"
ANSWER = "391"
REASONING = "17 times 23 is 17 times 20 plus 17 times 3, so 340 plus 51."
IMAGE = b"\xff\xd8\xff\xe0 a jpeg image"
IMAGE_B64 = base64.b64encode(IMAGE).decode("ascii")

BREAKDOWN = GenerationPhaseBreakdown(
    queueing_ms=None,
    prefill_ms=42,
    decode_ms=120,
    prompt_tokens=12,
    output_tokens=3,
    image_tokens=None,
    image_tokens_applicable=False,
    truncated=False,
    prefill_includes_queueing=False,
)

#: The reason of a generation that used up max_tokens before its answer
#: began, as the llama.cpp runtime words it.
TOKEN_LIMIT_REASON = chat.token_limit_reason(256, "high")

#: An outcome of a fake's call that never returns.
HANG = object()


def details(reasoning_text=REASONING, breakdown=BREAKDOWN):
    return GenerationDetails(
        text=ANSWER, breakdown=breakdown, reasoning_text=reasoning_text)


def transient(reason="the connection to the engine failed: ConnectError"):
    """The error the llama.cpp runtime raises for a failed connection."""
    error = GenerationError(MODEL, reason)
    error.retryable = True
    return error


class _ReadyStatus:
    state = ModelState.READY
    reason = None


class _PlainRuntime:
    """A runtime without the details call and without the breakdown call:
    the surface of the earliest fakes."""

    def __init__(self):
        self.generate_calls = []
        self.breakdown_calls = []
        self.details_calls = []
        self.stream_calls = []

    def state(self, model_name):
        return _ReadyStatus()

    def engine_args(self, model_name):
        return {"max_model_len": 4096}

    async def generate(self, model_name, prompt, sampling_params, **kwargs):
        self.generate_calls.append(
            (model_name, prompt, dict(sampling_params), dict(kwargs)))
        return ANSWER

    async def generate_stream(
        self, model_name, prompt, sampling_params, **kwargs
    ):
        self.stream_calls.append(
            (model_name, prompt, dict(sampling_params), dict(kwargs)))
        for token in ("3", "9", "1"):
            yield token


class _BreakdownRuntime(_PlainRuntime):
    """A runtime without the details call, as the vLLM manager is."""

    async def generate_with_breakdown(
        self, model_name, prompt, sampling_params, **kwargs
    ):
        self.breakdown_calls.append(
            (model_name, prompt, dict(sampling_params), dict(kwargs)))
        return ANSWER, BREAKDOWN


class _DetailsRuntime(_BreakdownRuntime):
    """A runtime with the details call, as the llama.cpp manager is.

    ``outcomes`` are the results of its calls in order, of which the last
    repeats: a result to return, an error to raise, or ``HANG``.
    """

    def __init__(self, *outcomes):
        super().__init__()
        self.outcomes = list(outcomes) or [details()]
        self.cancelled = 0

    async def generate_with_details(
        self, model_name, prompt, sampling_params, **kwargs
    ):
        self.details_calls.append(
            (model_name, prompt, dict(sampling_params), dict(kwargs)))
        outcome = (self.outcomes.pop(0) if len(self.outcomes) > 1
                   else self.outcomes[0])
        if outcome is HANG:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def make_client(runtime):
    app = FastAPI()
    app.include_router(text_generation.router)
    app.dependency_overrides[text_generation.get_runtime] = lambda: runtime
    app.dependency_overrides[authorize_request] = lambda: None
    return TestClient(app)


def compact(document):
    """The bytes of a JSON response body."""
    return json.dumps(
        document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


#: The call every runtime gets for the request ``{"prompt": PROMPT}``.
PLAIN_CALL = (MODEL, PROMPT, dict(GENERATION_DEFAULTS), {})


# ---------------------------------------------------------------------------
# A runtime with the details call
# ---------------------------------------------------------------------------


def test_a_reasoning_text_is_returned_beside_the_answer():
    runtime = _DetailsRuntime(details(REASONING))

    response = make_client(runtime).post(URL, json={"prompt": PROMPT})

    assert response.status_code == 200, response.text
    assert response.json() == {
        "model_name": MODEL,
        "generated_text": ANSWER,
        "generation_metrics": BREAKDOWN.to_payload(),
        "reasoning_text": REASONING,
    }


def test_the_details_call_takes_the_place_of_the_breakdown_call():
    runtime = _DetailsRuntime()

    make_client(runtime).post(URL, json={"prompt": PROMPT})

    assert runtime.details_calls == [PLAIN_CALL]
    assert runtime.breakdown_calls == []
    assert runtime.generate_calls == []


@pytest.mark.parametrize("result", [
    details(None),
    details(""),
    types.SimpleNamespace(text=ANSWER, breakdown=BREAKDOWN),
    details(0),
    details(True),
    details(["17 times 23"]),
    details({"text": "17 times 23"}),
], ids=["none", "empty", "absent", "zero", "true", "list", "mapping"])
def test_an_answer_without_a_reasoning_text_keeps_its_keys(result):
    """Empty, absent, or anything but a string: no key, and the body a
    runtime with only the breakdown call gives."""
    runtime = _DetailsRuntime(result)

    response = make_client(runtime).post(URL, json={"prompt": PROMPT})
    earlier = make_client(_BreakdownRuntime()).post(
        URL, json={"prompt": PROMPT})

    assert response.status_code == 200, response.text
    assert "reasoning_text" not in response.json()
    assert response.content == earlier.content


def test_a_details_result_without_a_breakdown_adds_no_metrics():
    runtime = _DetailsRuntime(details(REASONING, breakdown=None))

    response = make_client(runtime).post(URL, json={"prompt": PROMPT})

    assert response.status_code == 200, response.text
    assert response.json() == {
        "model_name": MODEL,
        "generated_text": ANSWER,
        "reasoning_text": REASONING,
    }


def test_the_details_call_gets_the_image_and_the_system_prompt():
    runtime = _DetailsRuntime()
    runtime.image_supported = lambda model_name: True

    response = make_client(runtime).post(URL, json={
        "prompt": PROMPT, "image": IMAGE_B64,
        "system_prompt": "Answer with the number only.",
        "max_tokens": 64, "temperature": 0.0})

    assert response.status_code == 200, response.text
    assert runtime.details_calls == [(
        MODEL, PROMPT,
        {"max_tokens": 64, "temperature": 0.0, "top_p": 1.0},
        {"image": IMAGE, "system_prompt": "Answer with the number only."})]
    assert response.json() == {
        "model_name": MODEL,
        "generated_text": ANSWER,
        "image_used": True,
        "generation_metrics": BREAKDOWN.to_payload(),
        "reasoning_text": REASONING,
    }


def test_a_token_limit_error_answers_502_with_its_reason():
    runtime = _DetailsRuntime(GenerationError(MODEL, TOKEN_LIMIT_REASON))

    response = make_client(runtime).post(URL, json={"prompt": PROMPT})

    assert response.status_code == 502, response.text
    assert response.json() == {
        "model_name": MODEL, "reason": TOKEN_LIMIT_REASON}
    assert "max_tokens 256" in TOKEN_LIMIT_REASON
    assert "reasoning effort high" in TOKEN_LIMIT_REASON
    # It is not transient, so the request was sent once.
    assert len(runtime.details_calls) == 1


def test_a_transient_error_of_the_details_call_is_retried():
    runtime = _DetailsRuntime(transient(), transient(), details())

    response = make_client(runtime).post(URL, json={"prompt": PROMPT})

    assert response.status_code == 200, response.text
    assert response.json()["reasoning_text"] == REASONING
    assert runtime.details_calls == [PLAIN_CALL] * 3


@pytest.mark.parametrize("limit", ["0", "1", None, "4"])
def test_the_details_call_is_retried_up_to_the_retry_limit(
        limit, monkeypatch):
    if limit is None:
        monkeypatch.delenv("TEXT_GEN_RETRY_LIMIT", raising=False)
    else:
        monkeypatch.setenv("TEXT_GEN_RETRY_LIMIT", limit)
    runtime = _DetailsRuntime(transient("the connection to the engine "
                                        "failed: ReadError"))

    response = make_client(runtime).post(URL, json={"prompt": PROMPT})

    assert response.status_code == 502, response.text
    assert response.json() == {
        "model_name": MODEL,
        "reason": "the connection to the engine failed: ReadError"}
    assert len(runtime.details_calls) == 1 + text_generation.get_retry_limit()
    assert text_generation.get_retry_limit() == int(limit or 2)


def test_the_details_call_is_under_the_wall_clock_timeout(monkeypatch):
    monkeypatch.setenv("TEXT_GEN_TIMEOUT_SECONDS", "0.05")
    runtime = _DetailsRuntime(HANG)

    response = make_client(runtime).post(URL, json={"prompt": PROMPT})

    assert response.status_code == 504, response.text
    assert response.json() == {"model_name": MODEL, "timeout_seconds": 0.05}
    assert len(runtime.details_calls) == 1
    # The call was cancelled, which is what closes a llama.cpp request's
    # connection to its engine.
    assert runtime.cancelled == 1


def test_the_timeout_covers_the_retries_of_the_details_call(monkeypatch):
    monkeypatch.setenv("TEXT_GEN_TIMEOUT_SECONDS", "0.05")
    runtime = _DetailsRuntime(transient(), HANG)

    response = make_client(runtime).post(URL, json={"prompt": PROMPT})

    assert response.status_code == 504, response.text
    assert len(runtime.details_calls) == 2
    assert runtime.cancelled == 1


@pytest.mark.parametrize("status, category", [
    (ModelStatus(ModelState.FAILED, "engine-exited: exit code 139"),
     "failed"),
    (ModelStatus(ModelState.UNLOADED), "unloaded"),
    (ModelStatus(ModelState.UNKNOWN), "unknown"),
])
def test_a_model_that_left_ready_answers_409_with_its_state(
        status, category):
    runtime = _DetailsRuntime(ModelUnavailableError(MODEL, status))

    response = make_client(runtime).post(URL, json={"prompt": PROMPT})

    expected = {"model_name": MODEL, "state": category}
    if status.reason:
        expected["reason"] = status.reason
    assert response.status_code == 409, response.text
    assert response.json() == expected
    assert len(runtime.details_calls) == 1


def test_an_unexpected_error_of_the_details_call_answers_502():
    runtime = _DetailsRuntime(RuntimeError("no such attribute"))

    response = make_client(runtime).post(URL, json={"prompt": PROMPT})

    assert response.status_code == 502, response.text
    assert response.json() == {
        "model_name": MODEL,
        "reason": "internal error; see the LocalServer log"}


def test_the_stream_handler_does_not_make_the_details_call():
    runtime = _DetailsRuntime()

    response = make_client(runtime).post(STREAM_URL, json={"prompt": PROMPT})

    assert response.status_code == 200, response.text
    assert response.text == (
        'data: {"token": "3"}\n\ndata: {"token": "9"}\n\n'
        'data: {"token": "1"}\n\ndata: {"done": true}\n\n')
    assert REASONING not in response.text
    assert runtime.stream_calls == [PLAIN_CALL]
    assert runtime.details_calls == []


# ---------------------------------------------------------------------------
# A runtime without the details call
# ---------------------------------------------------------------------------


def test_a_runtime_with_the_breakdown_call_answers_as_before():
    runtime = _BreakdownRuntime()

    response = make_client(runtime).post(URL, json={"prompt": PROMPT})

    assert response.status_code == 200, response.text
    assert response.content == compact({
        "model_name": MODEL,
        "generated_text": ANSWER,
        "generation_metrics": BREAKDOWN.to_payload(),
    })
    assert runtime.breakdown_calls == [PLAIN_CALL]
    assert runtime.generate_calls == []


def test_a_runtime_with_generate_alone_answers_as_before():
    runtime = _PlainRuntime()

    response = make_client(runtime).post(URL, json={"prompt": PROMPT})

    assert response.status_code == 200, response.text
    assert response.content == (
        b'{"model_name":"model-a","generated_text":"391"}')
    assert runtime.generate_calls == [PLAIN_CALL]


def test_an_image_request_without_the_details_call_answers_as_before():
    runtime = _BreakdownRuntime()

    response = make_client(runtime).post(
        URL, json={"prompt": PROMPT, "image": IMAGE_B64})

    assert response.status_code == 200, response.text
    assert response.content == compact({
        "model_name": MODEL,
        "generated_text": ANSWER,
        "image_used": False,
        "generation_metrics": BREAKDOWN.to_payload(),
    })
    assert runtime.breakdown_calls == [
        (MODEL, PROMPT, dict(GENERATION_DEFAULTS), {"image": IMAGE})]


@pytest.mark.parametrize("value", [None, "generate_with_details", 7])
def test_a_details_attribute_that_is_not_callable_is_not_called(value):
    runtime = _BreakdownRuntime()
    runtime.generate_with_details = value

    response = make_client(runtime).post(URL, json={"prompt": PROMPT})

    assert response.status_code == 200, response.text
    assert response.content == compact({
        "model_name": MODEL,
        "generated_text": ANSWER,
        "generation_metrics": BREAKDOWN.to_payload(),
    })
    assert runtime.breakdown_calls == [PLAIN_CALL]
