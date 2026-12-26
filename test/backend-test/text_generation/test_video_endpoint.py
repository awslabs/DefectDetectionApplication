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
"""The ``video`` field in the two generate handlers
(llamacpp-engine-support).

Three kinds of fake runtime: one whose ``video_supported`` says that the
model takes a video, one whose ``video_supported`` says that it does not,
and one without the method, which is what the vLLM manager is. Each case
that concerns both handlers runs in the generate handler and in the
generate-stream handler.

* A valid video reaches the runtime's generate call decoded, as the
  keyword ``video``. The non-streaming answer has ``video_used: true`` and
  no ``image_used``. The stream has the events of any stream.
* A value that is no video is refused with 422 and one finding on
  ``video`` that gives the fault, before the runtime is asked anything.
  So is a video beside an ``image`` or a ``reference_image`` field.
* A video for a runtime or a model that takes none is refused with 422
  after the ``READY`` check and before the control-token check. Nothing is
  generated from the text of such a request.
* An engine that cannot decode the video, or whose context the video does
  not fit, fails the generation as every engine error does: 502 with the
  engine's reason, or the error event of the stream.
* A request without the field is validated, invoked and answered as
  before, and the runtime is not asked whether its model takes a video.

Needs the backend application, so it runs in the backend image.

**Validates: Requirements 4.17, 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 9.7, 15.3**
"""
import base64
import contextlib
import json
import logging
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from endpoints import text_generation
from endpoints.text_generation import (
    DEFAULT_MAX_VIDEO_BYTES,
    GENERATION_DEFAULTS,
    get_max_video_bytes,
    normalize_generation_request,
)
from utils.auth import authorize_request
from vllm_runtime.manager import (
    GenerationError,
    ModelState,
    ModelStatus,
    VllmRuntimeManager,
)

MODEL = "model-a"
GENERATE_URL = "/text-generation/{0}/generate".format(MODEL)
STREAM_URL = "/text-generation/{0}/generate-stream".format(MODEL)
PROMPT = "List the colors in the order they appear."
SYSTEM_PROMPT = "Answer with the colors only."
ANSWER = "red, green, blue, yellow"
REASONING = "Four full-screen colors follow each other."

VIDEO = b"\x00\x00\x00\x18ftypmp42 a short video"
VIDEO_B64 = base64.b64encode(VIDEO).decode("ascii")
IMAGE = b"\xff\xd8\xff\xe0 a jpeg image"
IMAGE_B64 = base64.b64encode(IMAGE).decode("ascii")

#: The answers to a request that is generated: without a video, as before
#: the field existed, and with one.
GENERATE_BODY = (
    b'{"model_name":"model-a","generated_text":"red, green, blue, yellow"}')
VIDEO_BODY = (
    b'{"model_name":"model-a","generated_text":"red, green, blue, yellow",'
    b'"video_used":true}')
STREAM_BODY = (
    'data: {"token": "red, green, blue, yellow"}\n\n'
    'data: {"done": true}\n\n')

#: The reasons of the findings on ``video``.
NOT_A_STRING = "video must be a base64-encoded string"
NOT_BASE64 = "video is not valid base64"
ZERO_BYTES = "video decodes to zero bytes"
WITH_AN_IMAGE = "video cannot be sent together with image or reference_image"

#: The finding for each field that a runtime or model cannot take.
UNSUPPORTED = {
    "video": {
        "field": "video",
        "reason": "video input is not supported by this model"},
    "reasoning_effort": {
        "field": "reasoning_effort",
        "reason": "reasoning_effort is not supported by this model"},
}
NO_VIDEO = {"findings": [UNSUPPORTED["video"]]}

#: A runtime without the method.
ABSENT = object()

#: The generate method the non-streaming handler calls for each kind of
#: runtime.
METHODS = {
    "generate": "generate",
    "breakdown": "generate_with_breakdown",
    "details": "generate_with_details",
}


def b64(data):
    return base64.b64encode(data).decode("ascii")


@pytest.fixture(params=["generate", "generate-stream"])
def url(request):
    """Each case runs in both handlers."""
    return GENERATE_URL if request.param == "generate" else STREAM_URL


class _Runtime:
    """A fake runtime.

    ``video`` and ``reasoning`` are the answers of ``video_supported`` and
    ``reasoning_supported``, an error for a method that raises it, or
    ``ABSENT`` for a runtime without the method. ``asked`` holds the calls
    of the two.

    ``shape`` names the generate method that the non-streaming handler
    calls. ``generate``: the runtime has ``generate`` and
    ``generate_stream`` alone. ``breakdown``: it has
    ``generate_with_breakdown`` as well, which are the generate methods
    of the vLLM manager. ``details``: it also has
    ``generate_with_details`` and the control-token check, which are
    those of the llama.cpp runtime manager; ``checks`` holds the calls
    of the check.

    ``calls`` holds every invocation of a generate method. Each takes the
    next of ``errors`` and raises it, while there is one.
    """

    def __init__(self, video=ABSENT, reasoning=ABSENT, shape="generate",
                 status=None, errors=()):
        self.status = status or ModelStatus(ModelState.READY)
        self.errors = list(errors)
        self.calls = []
        self.asked = []
        self.checks = []
        if video is not ABSENT:
            self.video_supported = self._capability("video", video)
        if reasoning is not ABSENT:
            self.reasoning_supported = self._capability(
                "reasoning_effort", reasoning)
        if shape in ("breakdown", "details"):
            self.generate_with_breakdown = self._generate_with_breakdown
        if shape == "details":
            self.generate_with_details = self._generate_with_details
            self.validate_request_text = self._validate_request_text

    def _capability(self, field, answer):
        def supported(model_name):
            self.asked.append((field, model_name))
            if isinstance(answer, BaseException):
                raise answer
            return answer
        return supported

    def _called(self, method, model_name, prompt, sampling_params, kwargs):
        self.calls.append((method, model_name, prompt,
                           dict(sampling_params), dict(kwargs)))
        if self.errors:
            raise self.errors.pop(0)

    def state(self, model_name):
        return self.status

    def engine_args(self, model_name):
        return {"max_model_len": 4096}

    async def generate(self, model_name, prompt, sampling_params, **kwargs):
        self._called("generate", model_name, prompt, sampling_params, kwargs)
        return ANSWER

    async def generate_stream(
        self, model_name, prompt, sampling_params, **kwargs
    ):
        self._called(
            "generate_stream", model_name, prompt, sampling_params, kwargs)
        yield ANSWER

    async def _generate_with_breakdown(
        self, model_name, prompt, sampling_params, **kwargs
    ):
        self._called("generate_with_breakdown", model_name, prompt,
                     sampling_params, kwargs)
        return ANSWER, None

    async def _generate_with_details(
        self, model_name, prompt, sampling_params, **kwargs
    ):
        self._called("generate_with_details", model_name, prompt,
                     sampling_params, kwargs)
        return types.SimpleNamespace(
            text=ANSWER, breakdown=None, reasoning_text=REASONING)

    async def _validate_request_text(self, model_name, fields):
        self.checks.append((model_name, dict(fields)))
        return []


def post(runtime, url, body):
    app = FastAPI()
    app.include_router(text_generation.router)
    app.dependency_overrides[text_generation.get_runtime] = lambda: runtime
    app.dependency_overrides[authorize_request] = lambda: None
    return TestClient(app).post(url, json=body)


def method_of(url, shape="generate"):
    """The generate method the handler behind ``url`` calls."""
    return "generate_stream" if url == STREAM_URL else METHODS[shape]


def call(method, **arguments):
    """The one call a runtime gets for a request with ``PROMPT`` and the
    default sampling parameters."""
    return (method, MODEL, PROMPT, dict(GENERATION_DEFAULTS), arguments)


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


# ---------------------------------------------------------------------------
# A video that the runtime's model takes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("shape", sorted(METHODS))
def test_a_video_reaches_the_runtime_decoded(url, shape):
    runtime = _Runtime(video=True, shape=shape)

    response = post(runtime, url, {"prompt": PROMPT, "video": VIDEO_B64})

    assert response.status_code == 200, response.text
    assert runtime.calls == [call(method_of(url, shape), video=VIDEO)]
    assert runtime.asked == [("video", MODEL)]


def test_the_answer_says_that_the_video_was_used_and_names_no_image():
    runtime = _Runtime(video=True)
    runtime.image_supported = lambda model_name: True

    response = post(
        runtime, GENERATE_URL, {"prompt": PROMPT, "video": VIDEO_B64})

    assert response.status_code == 200, response.text
    assert response.content == VIDEO_BODY


def test_a_system_prompt_beside_a_video_adds_no_image_used():
    runtime = _Runtime(video=True)
    runtime.image_supported = lambda model_name: True

    response = post(runtime, GENERATE_URL, {
        "prompt": PROMPT, "video": VIDEO_B64,
        "system_prompt": SYSTEM_PROMPT})

    assert response.status_code == 200, response.text
    assert response.content == VIDEO_BODY
    assert runtime.calls == [
        call("generate", video=VIDEO, system_prompt=SYSTEM_PROMPT)]


def test_the_answer_keeps_the_reasoning_text_beside_video_used():
    runtime = _Runtime(video=True, shape="details")

    response = post(
        runtime, GENERATE_URL, {"prompt": PROMPT, "video": VIDEO_B64})

    assert response.status_code == 200, response.text
    assert response.json() == {
        "model_name": MODEL, "generated_text": ANSWER, "video_used": True,
        "reasoning_text": REASONING}
    assert runtime.checks == [
        (MODEL, {"prompt": PROMPT, "system_prompt": None})]


def test_the_stream_of_a_video_request_has_the_events_of_any_stream():
    runtime = _Runtime(video=True)

    response = post(
        runtime, STREAM_URL, {"prompt": PROMPT, "video": VIDEO_B64})

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text == STREAM_BODY


@pytest.mark.parametrize("answer", [True, 1, "yes"])
def test_any_true_answer_of_the_method_lets_the_video_through(url, answer):
    runtime = _Runtime(video=answer)

    response = post(runtime, url, {"prompt": PROMPT, "video": VIDEO_B64})

    assert response.status_code == 200, response.text
    assert runtime.calls == [call(method_of(url), video=VIDEO)]


def test_a_generation_that_is_retried_gets_the_video_each_time():
    def transient():
        error = GenerationError(
            MODEL, "the connection to the engine failed: ConnectError")
        error.retryable = True
        return error

    runtime = _Runtime(video=True, errors=[transient(), transient()])

    response = post(
        runtime, GENERATE_URL, {"prompt": PROMPT, "video": VIDEO_B64})

    assert response.status_code == 200, response.text
    assert response.content == VIDEO_BODY
    assert runtime.calls == [call("generate", video=VIDEO)] * 3
    assert runtime.asked == [("video", MODEL)]


# ---------------------------------------------------------------------------
# A value that is no video
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value, reason", [
    (None, NOT_A_STRING),
    (123, NOT_A_STRING),
    (True, NOT_A_STRING),
    ([VIDEO_B64], NOT_A_STRING),
    ({"data": VIDEO_B64}, NOT_A_STRING),
    ("not-valid-base64!!!", NOT_BASE64),
    ("YQ", NOT_BASE64),
    # A whole base64 value with something more: the value is read
    # strictly, and nothing in it is skipped.
    ("YQ==!", NOT_BASE64),
    ("YQ ==", NOT_BASE64),
    ("YQ==\n", NOT_BASE64),
    ("", ZERO_BYTES),
], ids=["null", "number", "boolean", "list", "object", "other characters",
        "no padding", "character after the value", "space in the value",
        "line end after the value", "empty"])
def test_a_value_that_is_no_video_is_refused_before_the_runtime_is_asked(
        url, value, reason):
    runtime = _Runtime(video=True, shape="details")

    response = post(runtime, url, {"prompt": PROMPT, "video": value})

    assert response.status_code == 422, response.text
    assert response.json() == {
        "findings": [{"field": "video", "reason": reason}]}
    assert response.headers["content-type"] == "application/json"
    assert runtime.calls == []
    assert runtime.asked == []
    assert runtime.checks == []


def test_a_video_above_the_limit_is_refused(url, monkeypatch):
    monkeypatch.setenv("TEXT_GEN_MAX_VIDEO_BYTES", "8")
    runtime = _Runtime(video=True)

    at_the_limit = post(
        runtime, url, {"prompt": PROMPT, "video": b64(b"12345678")})
    above = post(
        runtime, url, {"prompt": PROMPT, "video": b64(b"123456789")})

    assert at_the_limit.status_code == 200, at_the_limit.text
    assert above.status_code == 422, above.text
    assert above.json() == {"findings": [{
        "field": "video",
        "reason": "video decodes to 9 bytes, exceeding the maximum of 8 "
                  "bytes"}]}
    assert runtime.calls == [call(method_of(url), video=b"12345678")]


def test_the_limit_is_32_mib_unless_the_environment_gives_another(
        monkeypatch):
    monkeypatch.delenv("TEXT_GEN_MAX_VIDEO_BYTES", raising=False)
    assert DEFAULT_MAX_VIDEO_BYTES == 32 * 1024 * 1024
    assert get_max_video_bytes() == 33554432

    monkeypatch.setenv("TEXT_GEN_MAX_VIDEO_BYTES", "1048576")
    assert get_max_video_bytes() == 1048576


@pytest.mark.parametrize("raw", ["0", "-1", "", "many", "1.5"])
def test_a_limit_that_is_no_positive_integer_is_ignored_with_a_warning(
        raw, monkeypatch):
    monkeypatch.setenv("TEXT_GEN_MAX_VIDEO_BYTES", raw)

    with collected() as records:
        limit = get_max_video_bytes()

    assert limit == DEFAULT_MAX_VIDEO_BYTES
    assert [record.levelno for record in records] == [logging.WARNING]
    assert "TEXT_GEN_MAX_VIDEO_BYTES" in records[0].getMessage()


def test_the_limit_of_an_image_and_the_limit_of_a_video_are_separate(
        monkeypatch):
    nine_bytes = b64(b"123456789")
    runtime = _Runtime(video=True)

    monkeypatch.setenv("TEXT_GEN_MAX_IMAGE_BYTES", "8")
    video = post(
        runtime, GENERATE_URL, {"prompt": PROMPT, "video": nine_bytes})
    monkeypatch.delenv("TEXT_GEN_MAX_IMAGE_BYTES")
    monkeypatch.setenv("TEXT_GEN_MAX_VIDEO_BYTES", "8")
    image = post(
        runtime, GENERATE_URL, {"prompt": PROMPT, "image": nine_bytes})

    assert video.status_code == 200, video.text
    assert image.status_code == 200, image.text
    assert runtime.calls == [
        call("generate", video=b"123456789"),
        call("generate", image=b"123456789")]


# ---------------------------------------------------------------------------
# A video beside an image
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("images", [
    {"image": IMAGE_B64},
    {"image": IMAGE_B64, "reference_image": IMAGE_B64},
], ids=["image", "two images"])
def test_a_video_beside_an_image_is_refused(url, images):
    runtime = _Runtime(video=True, shape="details")

    response = post(
        runtime, url, dict({"prompt": PROMPT, "video": VIDEO_B64}, **images))

    assert response.status_code == 422, response.text
    assert response.json() == {
        "findings": [{"field": "video", "reason": WITH_AN_IMAGE}]}
    assert runtime.calls == []
    assert runtime.asked == []
    assert runtime.checks == []


def test_a_video_beside_a_reference_image_alone_is_refused(url):
    runtime = _Runtime(video=True)

    response = post(runtime, url, {
        "prompt": PROMPT, "video": VIDEO_B64, "reference_image": IMAGE_B64})

    assert response.status_code == 422, response.text
    findings = response.json()["findings"]
    assert [finding["field"] for finding in findings] == [
        "reference_image", "video"]
    assert findings[1]["reason"] == WITH_AN_IMAGE
    assert runtime.calls == []


@pytest.mark.parametrize("image", [None, 7, "", "not-valid-base64!!!"],
                         ids=["null", "number", "empty", "no base64"])
def test_an_image_field_counts_whatever_it_holds(url, image):
    runtime = _Runtime(video=True)

    response = post(runtime, url, {
        "prompt": PROMPT, "video": VIDEO_B64, "image": image})

    assert response.status_code == 422, response.text
    findings = response.json()["findings"]
    assert [finding["field"] for finding in findings] == ["image", "video"]
    assert findings[1]["reason"] == WITH_AN_IMAGE
    assert runtime.calls == []


def test_a_value_that_is_no_video_has_one_finding_beside_an_image(url):
    runtime = _Runtime(video=True)

    response = post(runtime, url, {
        "prompt": PROMPT, "video": "not-valid-base64!!!",
        "image": IMAGE_B64})

    assert response.status_code == 422, response.text
    assert response.json() == {
        "findings": [{"field": "video", "reason": NOT_BASE64}]}
    assert runtime.calls == []


# ---------------------------------------------------------------------------
# A runtime or a model that takes no video
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("shape", sorted(METHODS))
def test_a_runtime_without_the_method_takes_no_video(url, shape):
    runtime = _Runtime(shape=shape)

    response = post(runtime, url, {"prompt": PROMPT, "video": VIDEO_B64})

    assert not hasattr(runtime, "video_supported")
    assert response.status_code == 422, response.text
    assert response.json() == NO_VIDEO
    assert response.headers["content-type"] == "application/json"
    assert runtime.calls == []
    assert runtime.checks == []


def test_the_vllm_manager_has_neither_method():
    assert not hasattr(VllmRuntimeManager, "video_supported")
    assert not hasattr(VllmRuntimeManager, "reasoning_supported")


@pytest.mark.parametrize("answer", [False, None, 0, "", []],
                         ids=["false", "none", "zero", "empty", "list"])
def test_a_model_that_takes_no_video_is_not_given_the_text_alone(
        url, answer):
    runtime = _Runtime(video=answer, shape="details")

    response = post(runtime, url, {"prompt": PROMPT, "video": VIDEO_B64})

    assert response.status_code == 422, response.text
    assert response.json() == NO_VIDEO
    assert runtime.asked == [("video", MODEL)]
    assert runtime.calls == []
    assert runtime.checks == []


@pytest.mark.parametrize("value", [None, True, "video_supported", 7])
def test_an_attribute_that_is_not_callable_is_no_method(url, value):
    runtime = _Runtime()
    runtime.video_supported = value

    response = post(runtime, url, {"prompt": PROMPT, "video": VIDEO_B64})

    assert response.status_code == 422, response.text
    assert response.json() == NO_VIDEO
    assert runtime.calls == []


def test_a_method_that_raises_refuses_the_video(url):
    runtime = _Runtime(video=RuntimeError("the model table is gone"))

    response = post(runtime, url, {"prompt": PROMPT, "video": VIDEO_B64})

    assert response.status_code == 422, response.text
    assert response.json() == NO_VIDEO
    assert runtime.asked == [("video", MODEL)]
    assert runtime.calls == []


@pytest.mark.parametrize("status, category", [
    (ModelStatus(ModelState.LOADING, "starting engine"), "loading"),
    (ModelStatus(ModelState.STAGED), "loading"),
    (ModelStatus(ModelState.FAILED, "engine-exited: exit code 1"), "failed"),
    (ModelStatus(ModelState.UNLOADED), "unloaded"),
    (ModelStatus(ModelState.UNKNOWN), "unknown"),
])
def test_a_model_that_is_not_ready_answers_409_and_is_not_asked(
        url, status, category):
    runtime = _Runtime(video=False, status=status)

    response = post(runtime, url, {"prompt": PROMPT, "video": VIDEO_B64})

    assert response.status_code == 409, response.text
    assert response.json()["state"] == category
    assert runtime.asked == []
    assert runtime.calls == []


def test_a_request_the_api_refuses_is_not_asked_about(url):
    runtime = _Runtime(video=False)

    response = post(runtime, url, {
        "prompt": PROMPT, "video": VIDEO_B64, "max_tokens": 0})

    assert response.status_code == 422, response.text
    assert [finding["field"] for finding in response.json()["findings"]] == [
        "max_tokens"]
    assert runtime.asked == []
    assert runtime.calls == []


# ---------------------------------------------------------------------------
# A video and a reasoning level in one request
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("video, reasoning, fields", [
    (False, False, ["video", "reasoning_effort"]),
    (ABSENT, ABSENT, ["video", "reasoning_effort"]),
    (False, True, ["video"]),
    (ABSENT, True, ["video"]),
    (True, False, ["reasoning_effort"]),
    (True, ABSENT, ["reasoning_effort"]),
], ids=["neither", "neither method", "no video", "no video method",
        "no level", "no level method"])
def test_each_field_the_runtime_cannot_take_has_its_finding_the_video_first(
        url, video, reasoning, fields):
    runtime = _Runtime(video=video, reasoning=reasoning, shape="details")

    response = post(runtime, url, {
        "prompt": PROMPT, "video": VIDEO_B64, "reasoning_effort": "low"})

    assert response.status_code == 422, response.text
    assert response.json() == {
        "findings": [UNSUPPORTED[field] for field in fields]}
    assert runtime.calls == []
    assert runtime.checks == []


def test_a_video_and_a_level_reach_a_runtime_that_takes_both(url):
    runtime = _Runtime(video=True, reasoning=True)

    response = post(runtime, url, {
        "prompt": PROMPT, "video": VIDEO_B64, "reasoning_effort": "low"})

    assert response.status_code == 200, response.text
    assert runtime.calls == [
        call(method_of(url), video=VIDEO, reasoning_effort="low")]
    assert runtime.asked == [("video", MODEL), ("reasoning_effort", MODEL)]


# ---------------------------------------------------------------------------
# An engine that cannot take the video
# ---------------------------------------------------------------------------

#: Reasons as the llama.cpp runtime words an engine's refusal.
ENGINE_REASONS = [
    "the engine answered the chat request with status 400: Failed to load "
    "image or audio file",
    "the engine answered the chat request with status 400: the request "
    "exceeds the available context size",
]


@pytest.mark.parametrize("reason", ENGINE_REASONS,
                         ids=["cannot decode", "does not fit"])
def test_an_engine_that_cannot_take_the_video_answers_502_with_its_reason(
        reason):
    runtime = _Runtime(video=True, errors=[GenerationError(MODEL, reason)])

    response = post(
        runtime, GENERATE_URL, {"prompt": PROMPT, "video": VIDEO_B64})

    assert response.status_code == 502, response.text
    assert response.json() == {"model_name": MODEL, "reason": reason}
    assert runtime.calls == [call("generate", video=VIDEO)]


@pytest.mark.parametrize("reason", ENGINE_REASONS,
                         ids=["cannot decode", "does not fit"])
def test_an_engine_that_cannot_take_the_video_ends_the_stream_with_its_reason(
        reason):
    runtime = _Runtime(video=True, errors=[GenerationError(MODEL, reason)])

    response = post(
        runtime, STREAM_URL, {"prompt": PROMPT, "video": VIDEO_B64})

    assert response.status_code == 200, response.text
    assert response.text == "data: {0}\n\n".format(
        json.dumps({"error": {"reason": reason}}))
    assert runtime.calls == [call("generate_stream", video=VIDEO)]


# ---------------------------------------------------------------------------
# A request without the field
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("shape", sorted(METHODS))
def test_a_request_without_a_video_never_asks_the_runtime(url, shape):
    runtime = _Runtime(
        video=RuntimeError("asked"), reasoning=RuntimeError("asked"),
        shape=shape)

    response = post(runtime, url, {"prompt": PROMPT})

    assert response.status_code == 200, response.text
    assert runtime.calls == [call(method_of(url, shape))]
    assert runtime.asked == []


def test_a_request_without_a_video_is_answered_as_before(url):
    runtime = _Runtime(video=True)
    runtime.image_supported = lambda model_name: True

    response = post(runtime, url, {"prompt": PROMPT})

    assert response.status_code == 200, response.text
    if url == STREAM_URL:
        assert response.text == STREAM_BODY
    else:
        assert response.content == GENERATE_BODY
    assert runtime.calls == [call(method_of(url))]


def test_a_body_without_a_video_normalizes_as_before():
    result = normalize_generation_request(
        MODEL, {"prompt": "hello", "max_tokens": 5}, 4096)

    assert result == {
        "max_tokens": 5, "temperature": 0.7, "top_p": 1.0,
        "model_name": MODEL, "prompt": "hello"}


def test_a_valid_video_is_stored_decoded_beside_the_other_keys():
    result = normalize_generation_request(
        MODEL, {"prompt": "hello", "max_tokens": 5, "video": VIDEO_B64},
        4096)

    assert result == {
        "max_tokens": 5, "temperature": 0.7, "top_p": 1.0,
        "model_name": MODEL, "prompt": "hello", "video_bytes": VIDEO}
