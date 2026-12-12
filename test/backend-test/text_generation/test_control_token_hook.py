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
"""The control-token check in the two generate handlers
(llamacpp-engine-support).

Three fake runtimes: one whose ``validate_request_text`` answers with the
findings a test gives it, one whose check raises, and one without the
method, which is what the vLLM manager and the fakes of the existing tests
are. Every case runs in the generate handler and in the generate-stream
handler.

* Findings answer 422 in the form of the API's own validation, and the
  runtime is not asked to generate.
* Without findings the request is generated as before.
* A check that raises ``GenerationError`` answers 502 with the reason, and
  one that raises ``ModelUnavailableError`` answers 409 with the model's
  state. Neither generates.
* The check comes after the API's validation and the ``READY`` check, gets
  the request's ``prompt`` and ``system_prompt``, and is made once.
* A runtime without the method is invoked and answered as before.

Needs the backend application, so it runs in the backend image.

**Validates: Requirements 4.6, 15.3**
"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from endpoints import text_generation
from endpoints.text_generation import GENERATION_DEFAULTS
from llamacpp_runtime.manager import CONTROL_TOKEN_REASON
from utils.auth import authorize_request
from vllm_runtime.manager import (
    GenerationError,
    ModelState,
    ModelStatus,
    ModelUnavailableError,
)

MODEL = "model-a"
GENERATE_URL = "/text-generation/{0}/generate".format(MODEL)
STREAM_URL = "/text-generation/{0}/generate-stream".format(MODEL)
PROMPT = "What is 2 plus 2?"
SYSTEM_PROMPT = "Answer with the number only."
ANSWER = "4"

#: Today's answers to a request that is generated.
GENERATE_BODY = b'{"model_name":"model-a","generated_text":"4"}'
STREAM_BODY = 'data: {"token": "4"}\n\ndata: {"done": true}\n\n'

PROMPT_FINDING = {"field": "prompt", "reason": CONTROL_TOKEN_REASON}
SYSTEM_PROMPT_FINDING = {
    "field": "system_prompt", "reason": CONTROL_TOKEN_REASON}

TOKENIZE_FAILED = (
    "the engine answered the tokenize request with status 500: out of "
    "memory")


@pytest.fixture(params=["generate", "generate-stream"])
def url(request):
    """Each case runs in both handlers."""
    return GENERATE_URL if request.param == "generate" else STREAM_URL


class _Runtime:
    """A runtime without the control-token check. ``calls`` holds every
    generate and generate-stream invocation."""

    def __init__(self, status=None):
        self.status = status or ModelStatus(ModelState.READY)
        self.calls = []

    def state(self, model_name):
        return self.status

    def engine_args(self, model_name):
        return {"max_model_len": 4096}

    async def generate(self, model_name, prompt, sampling_params, **kwargs):
        self.calls.append(("generate", model_name, prompt,
                           dict(sampling_params), dict(kwargs)))
        return ANSWER

    async def generate_stream(
        self, model_name, prompt, sampling_params, **kwargs
    ):
        self.calls.append(("generate_stream", model_name, prompt,
                           dict(sampling_params), dict(kwargs)))
        yield ANSWER


class _CheckingRuntime(_Runtime):
    """A runtime whose check answers with ``findings``. ``checks`` holds
    the arguments of every check."""

    def __init__(self, findings=(), status=None):
        super().__init__(status)
        self.findings = list(findings)
        self.checks = []

    async def validate_request_text(self, model_name, fields):
        self.checks.append((model_name, dict(fields)))
        return list(self.findings)


class _FailingCheckRuntime(_Runtime):
    """A runtime whose check cannot be made: it raises ``error``."""

    def __init__(self, error):
        super().__init__()
        self.error = error
        self.checks = []

    async def validate_request_text(self, model_name, fields):
        self.checks.append((model_name, dict(fields)))
        raise self.error


def post(runtime, url, body=None):
    app = FastAPI()
    app.include_router(text_generation.router)
    app.dependency_overrides[text_generation.get_runtime] = lambda: runtime
    app.dependency_overrides[authorize_request] = lambda: None
    return TestClient(app).post(
        url, json={"prompt": PROMPT} if body is None else body)


def assert_generated_as_today(url, response, runtime, body=None):
    """The request was generated: its response and its one runtime call
    are those of a runtime without the check."""
    unchecked = _Runtime()
    earlier = post(unchecked, url, body)
    assert response.status_code == 200, response.text
    assert response.content == earlier.content
    assert response.headers["content-type"] == earlier.headers["content-type"]
    assert runtime.calls == unchecked.calls
    assert len(runtime.calls) == 1


# ---------------------------------------------------------------------------
# Findings
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("findings", [
    [PROMPT_FINDING],
    [SYSTEM_PROMPT_FINDING],
    [PROMPT_FINDING, SYSTEM_PROMPT_FINDING],
], ids=["prompt", "system_prompt", "both"])
def test_findings_answer_422_and_nothing_is_generated(url, findings):
    runtime = _CheckingRuntime(findings)

    response = post(runtime, url, {
        "prompt": PROMPT, "system_prompt": SYSTEM_PROMPT})

    assert response.status_code == 422, response.text
    assert response.json() == {"findings": findings}
    assert response.headers["content-type"] == "application/json"
    assert runtime.calls == []
    assert len(runtime.checks) == 1


def test_a_request_without_findings_is_generated(url):
    runtime = _CheckingRuntime([])

    response = post(runtime, url)

    assert_generated_as_today(url, response, runtime)
    assert len(runtime.checks) == 1


# ---------------------------------------------------------------------------
# What the check is asked
# ---------------------------------------------------------------------------


def test_the_check_gets_the_prompt_and_the_system_prompt(url):
    runtime = _CheckingRuntime([])
    body = {"prompt": PROMPT, "system_prompt": SYSTEM_PROMPT}

    response = post(runtime, url, body)

    assert runtime.checks == [
        (MODEL, {"prompt": PROMPT, "system_prompt": SYSTEM_PROMPT})]
    assert_generated_as_today(url, response, runtime, body)
    assert runtime.calls[0][4] == {"system_prompt": SYSTEM_PROMPT}


@pytest.mark.parametrize("body", [
    {"prompt": PROMPT},
    {"prompt": PROMPT, "system_prompt": None},
    {"prompt": PROMPT, "system_prompt": ""},
], ids=["absent", "null", "empty"])
def test_a_request_without_a_system_prompt_has_none_to_check(url, body):
    runtime = _CheckingRuntime([])

    response = post(runtime, url, body)

    assert runtime.checks == [
        (MODEL, {"prompt": PROMPT, "system_prompt": None})]
    assert_generated_as_today(url, response, runtime, body)


@pytest.mark.parametrize("body", [
    {},
    {"prompt": ""},
    {"prompt": PROMPT, "max_tokens": 0},
    {"prompt": PROMPT, "system_prompt": 7},
    {"prompt": PROMPT, "image": "not base64"},
], ids=["no-prompt", "empty-prompt", "max_tokens", "system_prompt", "image"])
def test_a_request_the_api_refuses_is_not_checked(url, body):
    runtime = _CheckingRuntime([PROMPT_FINDING])

    response = post(runtime, url, body)

    assert response.status_code == 422, response.text
    findings = response.json()["findings"]
    assert findings and PROMPT_FINDING not in findings
    assert runtime.checks == []
    assert runtime.calls == []


@pytest.mark.parametrize("status, category", [
    (ModelStatus(ModelState.LOADING, "starting engine"), "loading"),
    (ModelStatus(ModelState.STAGED), "loading"),
    (ModelStatus(ModelState.FAILED, "engine-exited: exit code 1"), "failed"),
    (ModelStatus(ModelState.UNLOADED), "unloaded"),
    (ModelStatus(ModelState.UNKNOWN), "unknown"),
])
def test_a_model_that_is_not_ready_is_not_checked(url, status, category):
    runtime = _CheckingRuntime([PROMPT_FINDING], status=status)

    response = post(runtime, url)

    assert response.status_code == 409, response.text
    assert response.json()["state"] == category
    assert runtime.checks == []
    assert runtime.calls == []


def test_the_check_is_made_once_for_a_generation_that_is_retried():
    class _Flaky(_CheckingRuntime):
        failures = 2

        async def generate(self, model_name, prompt, sampling_params,
                           **kwargs):
            if self.failures:
                self.failures -= 1
                error = GenerationError(model_name, "connection reset")
                error.retryable = True
                self.calls.append(("failed",))
                raise error
            return await super().generate(
                model_name, prompt, sampling_params, **kwargs)

    runtime = _Flaky([])

    response = post(runtime, GENERATE_URL)

    assert response.status_code == 200, response.text
    assert len(runtime.calls) == 3
    assert len(runtime.checks) == 1


# ---------------------------------------------------------------------------
# A check that cannot be made
# ---------------------------------------------------------------------------


def test_a_check_that_raises_a_generation_error_answers_502(url):
    runtime = _FailingCheckRuntime(GenerationError(MODEL, TOKENIZE_FAILED))

    response = post(runtime, url)

    assert response.status_code == 502, response.text
    assert response.json() == {"model_name": MODEL, "reason": TOKENIZE_FAILED}
    assert runtime.calls == []
    assert len(runtime.checks) == 1


def test_a_transient_error_of_the_check_is_not_retried(url):
    error = GenerationError(
        MODEL, "the connection to the engine failed: ConnectError")
    error.retryable = True
    runtime = _FailingCheckRuntime(error)

    response = post(runtime, url)

    assert text_generation.is_transient_error(error)
    assert response.status_code == 502, response.text
    assert response.json() == {
        "model_name": MODEL,
        "reason": "the connection to the engine failed: ConnectError"}
    assert runtime.calls == []
    assert len(runtime.checks) == 1


@pytest.mark.parametrize("status, expected", [
    (ModelStatus(ModelState.FAILED, "engine-exited: exit code 139"),
     {"model_name": MODEL, "state": "failed",
      "reason": "engine-exited: exit code 139"}),
    (ModelStatus(ModelState.UNLOADED),
     {"model_name": MODEL, "state": "unloaded"}),
    (ModelStatus(ModelState.LOADING, "starting engine"),
     {"model_name": MODEL, "state": "loading", "reason": "starting engine"}),
    (ModelStatus(ModelState.UNKNOWN),
     {"model_name": MODEL, "state": "unknown"}),
], ids=["failed", "unloaded", "loading", "unknown"])
def test_a_check_on_a_model_that_left_ready_answers_409_with_the_state(
        url, status, expected):
    runtime = _FailingCheckRuntime(ModelUnavailableError(MODEL, status))

    response = post(runtime, url)

    assert response.status_code == 409, response.text
    assert response.json() == expected
    assert runtime.calls == []
    assert len(runtime.checks) == 1


def test_a_check_that_raises_anything_else_answers_502(url):
    runtime = _FailingCheckRuntime(RuntimeError("the tokenizer is gone"))

    response = post(runtime, url)

    assert response.status_code == 502, response.text
    assert response.json() == {
        "model_name": MODEL,
        "reason": "internal error; see the LocalServer log"}
    assert runtime.calls == []


# ---------------------------------------------------------------------------
# A runtime without the check
# ---------------------------------------------------------------------------


def test_a_runtime_without_the_check_is_called_and_answered_as_today(url):
    runtime = _Runtime()

    response = post(runtime, url)

    call = (MODEL, PROMPT, dict(GENERATION_DEFAULTS), {})
    assert response.status_code == 200, response.text
    if url == STREAM_URL:
        assert response.text == STREAM_BODY
        assert runtime.calls == [("generate_stream",) + call]
    else:
        assert response.content == GENERATE_BODY
        assert runtime.calls == [("generate",) + call]
    assert not hasattr(runtime, "validate_request_text")


@pytest.mark.parametrize("value", [None, "validate_request_text", 7, []])
def test_a_check_attribute_that_is_not_callable_is_no_check(url, value):
    runtime = _Runtime()
    runtime.validate_request_text = value

    response = post(runtime, url)

    assert_generated_as_today(url, response, runtime)
