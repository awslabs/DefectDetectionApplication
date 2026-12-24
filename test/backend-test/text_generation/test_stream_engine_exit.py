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
"""The error event of a stream whose engine exits
(llamacpp-engine-support).

The llama.cpp runtime manager raises ``ModelUnavailableError`` in a stream
when its model has left ``READY``, as it does when the engine exits. Two
kinds of fake runtime raise that error after their first token: one with
``validate_request_text``, as the llama.cpp manager is, and one without,
as the vLLM manager and the fakes of the earlier tests are.

* From the runtime with the method, the stream has its ``token`` event and
  then one ``error`` event whose reason names the model's state and its
  reason, as the 409 of the generate route does:
  ``model <name> is <state>: <reason>``. The log has one WARNING and no
  traceback.
* From the runtime without the method, the stream ends as before: the
  ``error`` event has the fixed reason, and the log has an ERROR line and
  a second one with the traceback.
* Every other error ends a stream as before, whichever runtime raised it.

Needs the backend application, so it runs in the backend image.

**Validates: Requirements 4.9, 15.3**
"""
import contextlib
import json
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from endpoints import text_generation
from utils.auth import authorize_request
from vllm_runtime.manager import (
    GenerationError,
    ModelState,
    ModelStatus,
    ModelUnavailableError,
    VllmRuntimeManager,
)

MODEL = "model-a"
GENERATE_URL = "/text-generation/{0}/generate".format(MODEL)
STREAM_URL = "/text-generation/{0}/generate-stream".format(MODEL)
PROMPT = "What is 2 plus 2?"
TOKEN = "4"

#: The reason of a model whose engine has exited, as the llama.cpp runtime
#: words it.
EXITED = "engine-exited: exit code 139"

#: The reason of an error event, and the two log lines, of a failure that
#: the API does not explain to the caller.
FIXED = "internal error; see the LocalServer log"
STREAM_FAILED = "Streaming generation failed for model 'model-a': {0}"
UNEXPECTED = "Unexpected text generation failure"


class _Runtime:
    """A runtime without the control-token check, as the vLLM manager is.
    Its stream gives ``tokens`` and then raises ``error``, and its
    generate call raises ``error``."""

    def __init__(self, error, tokens=(TOKEN,)):
        self.error = error
        self.tokens = list(tokens)

    def state(self, model_name):
        return ModelStatus(ModelState.READY)

    def engine_args(self, model_name):
        return {"max_model_len": 4096}

    async def generate(self, model_name, prompt, sampling_params, **kwargs):
        raise self.error

    async def generate_stream(
        self, model_name, prompt, sampling_params, **kwargs
    ):
        for token in self.tokens:
            yield token
        raise self.error


class _CheckingRuntime(_Runtime):
    """A runtime with the control-token check, as the llama.cpp runtime
    manager is. The check finds nothing."""

    async def validate_request_text(self, model_name, fields):
        return []


class _CollectingHandler(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


@contextlib.contextmanager
def collected():
    """The records that the handlers' module logs."""
    handler = _CollectingHandler()
    logger = text_generation.logger
    earlier = logger.level
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        yield handler.records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(earlier)


def client(runtime):
    app = FastAPI()
    app.include_router(text_generation.router)
    app.dependency_overrides[text_generation.get_runtime] = lambda: runtime
    app.dependency_overrides[authorize_request] = lambda: None
    return TestClient(app)


def stream(runtime):
    """The response to a generate-stream request, and what the handlers'
    module logged for it."""
    with collected() as records:
        response = client(runtime).post(STREAM_URL, json={"prompt": PROMPT})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return response, records


def sse(*events):
    """The body of a stream with these events."""
    return "".join(
        "data: {0}\n\n".format(json.dumps(event)) for event in events)


def unavailable(status=None):
    return ModelUnavailableError(
        MODEL, status or ModelStatus(ModelState.FAILED, EXITED))


# ---------------------------------------------------------------------------
# A runtime with the control-token check
# ---------------------------------------------------------------------------


def test_an_engine_that_exits_ends_the_stream_with_the_models_state():
    response, _records = stream(_CheckingRuntime(unavailable()))

    assert response.text == sse(
        {"token": TOKEN},
        {"error": {
            "reason": "model model-a is failed: engine-exited: exit code "
                      "139"}})


def test_the_exit_is_logged_as_one_warning_without_a_traceback():
    _response, records = stream(_CheckingRuntime(unavailable()))

    assert [record.levelno for record in records] == [logging.WARNING]
    assert records[0].exc_info is None
    assert records[0].stack_info is None
    message = records[0].getMessage()
    assert "model model-a is failed: " + EXITED in message
    assert "Traceback" not in message


@pytest.mark.parametrize("status, reason", [
    (ModelStatus(ModelState.FAILED, EXITED),
     "model model-a is failed: engine-exited: exit code 139"),
    (ModelStatus(ModelState.FAILED), "model model-a is failed"),
    (ModelStatus(ModelState.UNLOADED), "model model-a is unloaded"),
    (ModelStatus(ModelState.LOADING, "starting engine"),
     "model model-a is loading: starting engine"),
    (ModelStatus(ModelState.STAGED), "model model-a is loading"),
    (ModelStatus(ModelState.UNKNOWN), "model model-a is unknown"),
], ids=["failed", "failed without a reason", "unloaded", "loading", "staged",
        "unknown"])
def test_the_event_names_what_the_409_of_the_generate_route_names(
        status, reason):
    runtime = _CheckingRuntime(unavailable(status))

    conflict = client(runtime).post(GENERATE_URL, json={"prompt": PROMPT})
    response, records = stream(runtime)

    assert conflict.status_code == 409, conflict.text
    named = conflict.json()
    assert reason == "model {0} is {1}".format(
        named["model_name"], named["state"]) + (
            ": " + named["reason"] if "reason" in named else "")
    assert response.text == sse(
        {"token": TOKEN}, {"error": {"reason": reason}})
    assert [record.levelno for record in records] == [logging.WARNING]


def test_an_exit_before_the_first_token_gives_the_error_event_alone():
    response, records = stream(_CheckingRuntime(unavailable(), tokens=()))

    assert response.text == sse(
        {"error": {"reason": "model model-a is failed: " + EXITED}})
    assert [record.levelno for record in records] == [logging.WARNING]


# ---------------------------------------------------------------------------
# A runtime without the control-token check
# ---------------------------------------------------------------------------


def test_the_same_stream_of_a_runtime_without_the_check_ends_as_before():
    error = unavailable()

    response, records = stream(_Runtime(error))

    assert response.text == sse(
        {"token": TOKEN}, {"error": {"reason": FIXED}})
    assert [(record.levelno, record.getMessage()) for record in records] == [
        (logging.ERROR, STREAM_FAILED.format(
            "model 'model-a' is not ready (state: FAILED): engine-exited: "
            "exit code 139")),
        (logging.ERROR, UNEXPECTED),
    ]
    assert records[0].exc_info is None
    assert records[1].exc_info[1] is error


def test_the_vllm_manager_has_no_control_token_check():
    assert not hasattr(VllmRuntimeManager, "validate_request_text")


@pytest.mark.parametrize("value", [None, "validate_request_text", 7, []])
def test_a_check_attribute_that_is_not_callable_is_no_check(value):
    error = unavailable()
    runtime = _Runtime(error)
    runtime.validate_request_text = value

    response, records = stream(runtime)

    assert response.text == sse(
        {"token": TOKEN}, {"error": {"reason": FIXED}})
    assert [record.levelno for record in records] == [
        logging.ERROR, logging.ERROR]
    assert records[1].exc_info[1] is error


# ---------------------------------------------------------------------------
# Every other error
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", [_Runtime, _CheckingRuntime],
                         ids=["without the check", "with the check"])
@pytest.mark.parametrize("error, reason, traceback", [
    (GenerationError(MODEL, "the engine closed the connection"),
     "the engine closed the connection", False),
    (GenerationError(MODEL, ""), FIXED, True),
    (RuntimeError("boom"), FIXED, True),
    (ConnectionResetError("reset by the engine"), FIXED, True),
], ids=["generation error", "generation error without a reason",
        "runtime error", "connection error"])
def test_every_other_error_ends_the_stream_as_before(
        kind, error, reason, traceback):
    response, records = stream(kind(error))

    assert response.text == sse(
        {"token": TOKEN}, {"error": {"reason": reason}})
    lines = [(logging.ERROR, STREAM_FAILED.format(error))]
    if traceback:
        lines.append((logging.ERROR, UNEXPECTED))
    assert [(record.levelno, record.getMessage())
            for record in records] == lines
    assert records[0].exc_info is None
    if traceback:
        assert records[1].exc_info[1] is error
