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
"""A failed connection to a llama.cpp engine and the API's retry rule
(llamacpp-engine-support).

The real ``LlamaCppRuntimeManager`` on the fake ``Popen`` and the fake
engine of ``llamacpp_fakes``, with one ``READY`` model, behind the real
handlers of the text-generation API.

* With the engine's port closed, the error the manager's generation calls
  raise is one the API's retry rule takes for transient.
* A request through the handler whose generation meets that error is
  retried up to the retry limit and then answers 502 with the reason. The
  model stays ``READY``.
* The handler makes the control-token check before it generates, and a
  check that cannot be made is not retried. So a request that finds the
  port closed already answers 502 from the check, and the retried request
  of these tests loses the engine after its check: the port closes then,
  or the engine closes each generation's connection without an answer.

Needs the backend application, so it runs in the backend image.

**Validates: Requirements 4.1, 4.6, 4.9**
"""
import asyncio
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from endpoints import text_generation
from llamacpp_fakes import Close, Json, RuntimeHarness, completion
from llamacpp_runtime import manager as manager_module
from utils.auth import authorize_request
from vllm_runtime.manager import GenerationError, ModelState

MODEL = "model-a"
URL = "/text-generation/{0}/generate".format(MODEL)
PROMPT = "What is 2 plus 2?"
SAMPLING = {"max_tokens": 16, "temperature": 0.0, "top_p": 1.0}
CHAT_PATH = "/v1/chat/completions"
TOKENIZE_PATH = "/tokenize"
CONNECTION_FAILED = "the connection to the engine failed: "

API_LOGGER = "endpoints.text_generation"
MANAGER_LOGGER = "llamacpp_runtime.manager"


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    """A manager with one ``READY`` model on the fakes."""
    # The moment a failed connection gives the engine process to be seen
    # as exited. The process of these tests keeps running.
    monkeypatch.setattr(manager_module, "EXIT_NOTICE_S", 0.05)
    runtime = RuntimeHarness(tmp_path)
    runtime.stage(MODEL)
    assert runtime.load(MODEL).state is ModelState.READY
    yield runtime
    runtime.close()


@pytest.fixture
def client(runtime):
    app = FastAPI()
    app.include_router(text_generation.router)
    app.dependency_overrides[text_generation.get_runtime] = (
        lambda: runtime.manager)
    app.dependency_overrides[authorize_request] = lambda: None
    return TestClient(app)


@pytest.fixture(params=["0", "1", None, "3"])
def retry_limit(request, monkeypatch):
    """The API's retry limit: three settings and the default."""
    if request.param is None:
        monkeypatch.delenv("TEXT_GEN_RETRY_LIMIT", raising=False)
        return text_generation.DEFAULT_TEXT_GEN_RETRY_LIMIT
    monkeypatch.setenv("TEXT_GEN_RETRY_LIMIT", request.param)
    return int(request.param)


def messages(caplog, logger_name, text):
    return [record.getMessage() for record in caplog.records
            if record.name == logger_name and text in record.getMessage()]


def close_the_port_after_the_check(runtime, monkeypatch):
    """Let the next request's control-token check reach the engine, and
    close the engine's port when the check has answered."""
    check = runtime.manager.validate_request_text
    engine = runtime.engine(MODEL)

    async def check_and_close(model_name, fields):
        findings = await check(model_name, fields)
        await asyncio.get_running_loop().run_in_executor(None, engine.stop)
        return findings

    monkeypatch.setattr(
        runtime.manager, "validate_request_text", check_and_close)


# ---------------------------------------------------------------------------
# The error
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("call", [
    "generate", "generate_with_breakdown", "generate_with_details"])
def test_the_error_of_a_closed_engine_port_is_transient(runtime, call):
    runtime.engine(MODEL).stop()

    with pytest.raises(GenerationError) as raised:
        asyncio.run(getattr(runtime.manager, call)(MODEL, PROMPT, SAMPLING))

    error = raised.value
    assert error.retryable is True
    assert text_generation.is_transient_error(error)
    assert error.model_name == MODEL
    assert error.reason.startswith(CONNECTION_FAILED)
    assert runtime.state(MODEL) == "READY"


def test_the_error_of_a_closed_engine_port_ends_a_stream_as_transient(
        runtime):
    runtime.engine(MODEL).stop()

    async def consume():
        return [token async for token in runtime.manager.generate_stream(
            MODEL, PROMPT, SAMPLING)]

    with pytest.raises(GenerationError) as raised:
        asyncio.run(consume())

    assert text_generation.is_transient_error(raised.value)
    assert raised.value.reason.startswith(CONNECTION_FAILED)


# ---------------------------------------------------------------------------
# A request through the handler
# ---------------------------------------------------------------------------


def test_a_request_is_retried_up_to_the_retry_limit_and_then_answers_502(
        runtime, client, retry_limit, monkeypatch, caplog):
    close_the_port_after_the_check(runtime, monkeypatch)

    with caplog.at_level(logging.WARNING):
        response = client.post(URL, json={"prompt": PROMPT})

    assert response.status_code == 502, response.text
    body = response.json()
    assert set(body) == {"model_name", "reason"}
    assert body["model_name"] == MODEL
    assert body["reason"].startswith(CONNECTION_FAILED)
    # One attempt, and one more for each retry the limit allows.
    assert len(messages(caplog, MANAGER_LOGGER, CONNECTION_FAILED)) == (
        1 + retry_limit)
    retries = messages(caplog, API_LOGGER, "Transient error generating")
    assert len(retries) == retry_limit
    assert all("(retry {0}/{1})".format(number, retry_limit) in line
               for number, line in enumerate(retries, start=1))
    # No attempt reached the engine, and the model is not failed by it.
    assert runtime.engine(MODEL).requests_to(CHAT_PATH) == []
    assert runtime.state(MODEL) == "READY"


def test_a_connection_the_engine_closes_early_is_retried_likewise(
        runtime, client, retry_limit):
    engine = runtime.engine(MODEL)
    engine.chat = lambda body: Close()

    response = client.post(URL, json={"prompt": PROMPT})

    assert response.status_code == 502, response.text
    body = response.json()
    assert body["model_name"] == MODEL
    assert body["reason"].startswith(CONNECTION_FAILED)
    # The engine saw every attempt, and the check of the one request.
    assert len(engine.requests_to(CHAT_PATH)) == 1 + retry_limit
    assert len(engine.requests_to(TOKENIZE_PATH)) == 2
    assert runtime.state(MODEL) == "READY"


def test_a_request_that_succeeds_on_a_retry_answers_200(runtime, client):
    engine = runtime.engine(MODEL)
    engine.chat = [Close(), Close(), Json(completion("4"))]

    response = client.post(URL, json={"prompt": PROMPT})

    assert response.status_code == 200, response.text
    assert response.json()["generated_text"] == "4"
    assert len(engine.requests_to(CHAT_PATH)) == 3


def test_a_request_that_finds_the_port_closed_answers_502_from_the_check(
        runtime, client, caplog):
    runtime.engine(MODEL).stop()

    with caplog.at_level(logging.WARNING):
        response = client.post(URL, json={"prompt": PROMPT})

    assert response.status_code == 502, response.text
    body = response.json()
    assert body["model_name"] == MODEL
    assert body["reason"].startswith(CONNECTION_FAILED)
    # The check could not be made, so nothing was generated or retried.
    assert len(messages(caplog, MANAGER_LOGGER, CONNECTION_FAILED)) == 1
    assert messages(caplog, API_LOGGER, "Transient error generating") == []
    assert runtime.state(MODEL) == "READY"
