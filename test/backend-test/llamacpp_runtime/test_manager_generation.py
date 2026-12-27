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
"""Generation through the llama.cpp runtime manager
(llamacpp-engine-support).

The real manager with one ``READY`` model on
``llamacpp_fakes.RuntimeHarness``. Every request goes over loopback HTTP to
the fake engine of the model's fake child, which enforces the engine's key,
records each request and records when each connection closes.

* The three non-streaming calls and what each returns; the request they
  share; the reasoning text; images, and a model without a projector.
* The reasoning effort of a request: the device's level when the call
  starts, ``high`` without a setting, and a level the template does not
  list. The level a request names, which takes the place of the device's.
* A video: after the prompt's text, to any model, with the engine's answer
  for a file that it cannot decode.
* The stream: the order of the tokens, the chunks that yield nothing, the
  engine's error line, and a stream that ends early.
* The token limit, an answer without content, and an error status.
* The engine connection: its limits, a client per call, a cancelled
  request, the event loop while a stream is open, a refused connection,
  a time-out, and an engine that has exited.

Runs under ``--noconftest`` and needs pytest, Requests and httpx.

**Validates: Requirements 4.1, 4.2, 4.3, 4.4, 4.5, 4.7, 4.8, 4.9, 4.10,
4.11, 4.12, 4.13, 4.14, 4.15, 9.5, 9.6, 17.1, 17.5**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_manager_generation.py \
        -q -p no:cacheprovider --noconftest
"""
import asyncio
import base64
import json
import logging
import threading
import time

import httpx
import pytest

from llamacpp_fakes import (
    ChildScript,
    Close,
    FakePopen,
    Hold,
    Json,
    Raw,
    RuntimeHarness,
    Stream,
    chunk,
    completion,
    repository_document,
    stream_lines,
)
from llamacpp_runtime import chat, constants
from llamacpp_runtime import manager as manager_module
from llamacpp_runtime.manager import GenerationDetails
from vllm_runtime.generation_metrics import GenerationPhaseBreakdown
from vllm_runtime.manager import (
    GenerationError,
    ModelState,
    ModelStatus,
    ModelUnavailableError,
)

LOGGER = "llamacpp_runtime.manager"
MODEL = "model-a"
PROMPT = "What is 17 times 23?"
SAMPLING = {"max_tokens": 16, "temperature": 0.0, "top_p": 1.0}
CHAT_PATH = "/v1/chat/completions"
READY = ModelStatus(ModelState.READY)

JPEG = b"\xff\xd8\xff\xe0" + b"a jpeg image"
PNG = b"\x89PNG\r\n\x1a\n" + b"a png image"
VIDEO = b"\x00\x00\x00\x18ftypmp42" + b"a video"

LEVELS = ("off", "low", "high", "xhigh")

TOKEN_LIMIT_REASON = (
    "max_tokens 16 was used up before the answer began (reasoning effort "
    "high); raise max_tokens or lower the reasoning effort")

CONTEXT_ERROR = Json({"error": {
    "code": 400, "type": "exceed_context_size_error",
    "message": "the request exceeds the available context size"}}, 400)


class Setting:
    """Stands in for the device's reasoning setting: any object with
    ``current()``."""

    def __init__(self, level):
        self.level = level
        self.reads = 0

    def current(self):
        self.reads += 1
        return self.level


@pytest.fixture
def start(tmp_path):
    """Starts a manager with one ``READY`` model; ends them all."""
    started = []

    def start(projector=True, props=None, reasoning_setting=None,
              **settings):
        runtime = RuntimeHarness(
            tmp_path / str(len(started)),
            popen=FakePopen(default=ChildScript(props=props)),
            reasoning_setting=reasoning_setting)
        started.append(runtime)
        runtime.stage(MODEL, document=repository_document(
            MODEL, projector, **settings))
        assert runtime.load(MODEL) == READY
        return runtime

    yield start
    for runtime in started:
        runtime.close()


@pytest.fixture
def runtime(start):
    return start()


@pytest.fixture
def short_notice(monkeypatch):
    """Shorten the moment a failed connection gives the engine process
    to be seen as exited. In the tests that use it the process runs."""
    monkeypatch.setattr(manager_module, "EXIT_NOTICE_S", 0.05)


def run(coroutine):
    return asyncio.run(coroutine)


async def tokens_of(stream):
    return [token async for token in stream]


async def tokens_and_error(stream):
    """The tokens a stream yields, and the error that ends it."""
    tokens = []
    try:
        async for token in stream:
            tokens.append(token)
    except (GenerationError, ModelUnavailableError) as error:
        return tokens, error
    return tokens, None


async def reached(hold, timeout=5.0):
    """Wait, on the event loop, until the fake engine waits at ``hold``."""
    deadline = time.monotonic() + timeout
    while not hold.entered.is_set():
        assert time.monotonic() < deadline, "the engine never got there"
        await asyncio.sleep(0.002)


def chat_requests(runtime):
    return runtime.engine(MODEL).requests_to(CHAT_PATH)


def messages(caplog, level):
    return [record.getMessage() for record in caplog.records
            if record.name == LOGGER and record.levelno == level]


def calls(manager):
    """The four generation calls, each as a function of the model name
    that returns a coroutine."""
    return {
        "generate": lambda name: manager.generate(name, PROMPT, SAMPLING),
        "generate_with_breakdown": lambda name: (
            manager.generate_with_breakdown(name, PROMPT, SAMPLING)),
        "generate_with_details": lambda name: (
            manager.generate_with_details(name, PROMPT, SAMPLING)),
        "generate_stream": lambda name: tokens_of(
            manager.generate_stream(name, PROMPT, SAMPLING)),
    }


CALLS = ("generate", "generate_with_breakdown", "generate_with_details",
         "generate_stream")


def calls_with(manager, **arguments):
    """The four generation calls of :func:`calls`, each with ``arguments``
    beside the prompt and the sampling parameters."""
    return {
        "generate": lambda name: manager.generate(
            name, PROMPT, SAMPLING, **arguments),
        "generate_with_breakdown": lambda name: (
            manager.generate_with_breakdown(
                name, PROMPT, SAMPLING, **arguments)),
        "generate_with_details": lambda name: (
            manager.generate_with_details(
                name, PROMPT, SAMPLING, **arguments)),
        "generate_stream": lambda name: tokens_of(
            manager.generate_stream(name, PROMPT, SAMPLING, **arguments)),
    }


# ---------------------------------------------------------------------------
# The non-streaming calls
# ---------------------------------------------------------------------------


def test_the_three_calls_return_the_answer_in_their_shapes(runtime):
    manager = runtime.manager
    runtime.engine(MODEL).chat = lambda body: Json(completion(
        "391", prompt_tokens=21, completion_tokens=4, prompt_ms=41.6,
        predicted_ms=120.4))
    breakdown = GenerationPhaseBreakdown(
        queueing_ms=None, prefill_ms=42, decode_ms=120, prompt_tokens=21,
        output_tokens=4, image_tokens=None, image_tokens_applicable=False,
        truncated=False, prefill_includes_queueing=False)

    assert run(manager.generate(MODEL, PROMPT, SAMPLING)) == "391"
    assert run(manager.generate_with_breakdown(MODEL, PROMPT, SAMPLING)) == (
        "391", breakdown)
    details = run(manager.generate_with_details(MODEL, PROMPT, SAMPLING))

    assert isinstance(details, GenerationDetails)
    assert (details.text, details.breakdown, details.reasoning_text) == (
        "391", breakdown, None)
    assert details.breakdown.to_payload()["image_tokens"] == "n/a"
    # Each call is one request, and the model keeps serving.
    assert len(chat_requests(runtime)) == 3
    assert manager.state(MODEL) == READY


def test_the_request_is_one_chat_completion_with_the_engines_key(runtime):
    process = runtime.processes[0]

    run(runtime.manager.generate(MODEL, PROMPT, SAMPLING))

    request, = chat_requests(runtime)
    assert request.method == "POST"
    assert request.headers["authorization"] == "Bearer " + process.api_key
    assert request.json() == chat.build_chat_request(
        MODEL, PROMPT, SAMPLING, level="high", caps=process.capabilities)
    assert request.json() == {
        "model": MODEL,
        "messages": [{"role": "user", "content": PROMPT}],
        "max_tokens": 16, "temperature": 0.0, "top_p": 1.0, "stream": False,
        "chat_template_kwargs": {"enable_thinking": True,
                                 "reasoning_effort": "high"}}


def test_the_engines_key_is_in_no_log_line(runtime, caplog):
    caplog.set_level(logging.DEBUG)
    key = runtime.processes[0].api_key
    engine = runtime.engine(MODEL)
    engine.chat = [Json(completion("4")), CONTEXT_ERROR, Close()]

    run(runtime.manager.generate(MODEL, PROMPT, SAMPLING))
    for _ in range(2):
        with pytest.raises(GenerationError):
            run(runtime.manager.generate(MODEL, PROMPT, SAMPLING))
    run(runtime.manager.validate_request_text(MODEL, {"prompt": PROMPT}))

    assert len(caplog.records) > 4
    for record in caplog.records:
        assert key not in record.getMessage()


@pytest.mark.parametrize("reasoning, expected", [
    ("17 times 23 is 17 times 20 plus 17 times 3.",
     "17 times 23 is 17 times 20 plus 17 times 3."),
    (None, None),
    ("", None),
])
def test_the_details_hold_the_reasoning_text_the_engine_returned(
        runtime, reasoning, expected):
    runtime.engine(MODEL).chat = [Json(completion("391", reasoning=reasoning))]

    details = run(runtime.manager.generate_with_details(
        MODEL, PROMPT, SAMPLING))

    # The answer never holds the reasoning.
    assert details.text == "391"
    assert details.reasoning_text == expected


def test_the_answer_is_the_content_and_never_the_reasoning(runtime):
    runtime.engine(MODEL).chat = lambda body: Json(completion(
        "391", reasoning="Let me think."))

    assert run(runtime.manager.generate(MODEL, PROMPT)) == "391"
    text, _ = run(runtime.manager.generate_with_breakdown(MODEL, PROMPT))
    assert text == "391"


def test_an_image_is_sent_before_the_prompt(runtime):
    details = run(runtime.manager.generate_with_details(
        MODEL, PROMPT, SAMPLING, image=PNG))

    request, = chat_requests(runtime)
    assert request.json()["messages"] == [{"role": "user", "content": [
        chat.image_part(PNG), chat.text_part(PROMPT)]}]
    assert chat.image_part(PNG)["image_url"]["url"].startswith(
        "data:image/png;base64,")
    assert runtime.manager.image_supported(MODEL) is True
    assert details.breakdown.image_tokens_applicable is True


def test_an_image_and_a_reference_image_keep_the_order_of_the_vllm_runtime(
        runtime):
    run(runtime.manager.generate(
        MODEL, PROMPT, SAMPLING, image=JPEG, reference_image=PNG,
        system_prompt="You inspect parts."))

    request, = chat_requests(runtime)
    assert request.json()["messages"] == [
        {"role": "system", "content": "You inspect parts."},
        {"role": "user", "content": [
            chat.text_part("Input image:"), chat.image_part(JPEG),
            chat.text_part("Reference image:"), chat.image_part(PNG),
            chat.text_part(PROMPT)]}]


def test_a_model_without_a_projector_generates_from_the_text_alone(
        start, caplog):
    runtime = start(projector=False)
    assert runtime.manager.image_supported(MODEL) is False
    assert "--mmproj" not in runtime.child(MODEL).argv

    details = run(runtime.manager.generate_with_details(
        MODEL, PROMPT, SAMPLING, image=JPEG, reference_image=PNG))

    assert details.text == "ok"
    request, = chat_requests(runtime)
    assert request.json()["messages"] == [
        {"role": "user", "content": PROMPT}]
    # The omission is logged, in one line.
    omitted = [message for message in messages(caplog, logging.WARNING)
               if "no vision projector" in message]
    assert omitted == [
        "llama.cpp model model-a has no vision projector; the image of the "
        "request is left out and the answer is generated from the text "
        "alone"]
    # The request carried an image, so its token count is not "n/a".
    assert details.breakdown.image_tokens_applicable is True


def test_engine_args_carry_the_settings_and_max_model_len(start):
    runtime = start(ctx_size=8192, cache_ram_mib=2048,
                    target_gpu_memory_mib=32768)

    assert runtime.manager.engine_args(MODEL) == {
        "ctx_size": 8192, "image_min_tokens": 1024, "image_max_tokens": None,
        "cache_ram_mib": 2048, "target_gpu_memory_mib": 32768,
        "max_model_len": 8192}
    assert runtime.manager.engine_args("never-staged") == {}


def test_two_requests_at_once_are_answered_on_their_own_connections(runtime):
    engine = runtime.engine(MODEL)
    engine.chat = lambda body: Json(completion(
        body["messages"][0]["content"].upper()))
    before = len(engine.connections)

    async def scenario():
        return await asyncio.gather(
            runtime.manager.generate(MODEL, "first"),
            runtime.manager.generate(MODEL, "second"))

    assert run(scenario()) == ["FIRST", "SECOND"]
    assert len(engine.connections) == before + 2


# ---------------------------------------------------------------------------
# The reasoning effort
# ---------------------------------------------------------------------------


def test_a_request_carries_the_level_the_setting_returns_when_it_starts(
        start):
    setting = Setting("low")
    runtime = start(reasoning_setting=setting)
    engine = runtime.engine(MODEL)

    run(runtime.manager.generate(MODEL, PROMPT))
    # A change applies to the next request, with no restart.
    setting.level = "off"
    run(runtime.manager.generate_with_details(MODEL, PROMPT))
    setting.level = "xhigh"
    run(tokens_of(runtime.manager.generate_stream(MODEL, PROMPT)))

    assert [request.json()["chat_template_kwargs"]
            for request in engine.requests_to(CHAT_PATH)] == [
        {"enable_thinking": True, "reasoning_effort": "low"},
        {"enable_thinking": False},
        {"enable_thinking": True, "reasoning_effort": "xhigh"}]
    # The level is read once for each call, from memory.
    assert setting.reads == 3
    assert len(runtime.popen.children) == 1


def test_a_request_is_sent_at_high_without_a_setting(runtime):
    run(runtime.manager.generate(MODEL, PROMPT))
    run(tokens_of(runtime.manager.generate_stream(MODEL, PROMPT)))

    assert constants.DEFAULT_REASONING_EFFORT == "high"
    assert [request.json()["chat_template_kwargs"]
            for request in chat_requests(runtime)] == [
        {"enable_thinking": True, "reasoning_effort": "high"}] * 2


def test_a_request_follows_the_capabilities_the_engine_reported(start):
    runtime = start(
        props={"chat_template_caps": {"supports_reasoning_effort": False,
                                      "reasoning_effort_levels": []}})

    run(runtime.manager.generate(MODEL, PROMPT))

    # The template takes no effort argument.
    request, = chat_requests(runtime)
    assert request.json()["chat_template_kwargs"] == {"enable_thinking": True}


@pytest.mark.parametrize("call", CALLS)
def test_a_level_the_template_does_not_list_is_refused_before_a_request(
        start, caplog, call):
    runtime = start(
        reasoning_setting=Setting("xhigh"),
        props={"chat_template_caps": {
            "supports_reasoning_effort": True,
            "reasoning_effort_levels": ["low", "high"]}})

    with pytest.raises(GenerationError) as raised:
        run(calls(runtime.manager)[call](MODEL))

    assert raised.value.reason == (
        "reasoning effort xhigh is not supported by the chat template of "
        "model-a (supported: low, high)")
    assert not hasattr(raised.value, "retryable")
    # Nothing was sent to the engine.
    assert chat_requests(runtime) == []
    assert runtime.manager.state(MODEL) == READY
    assert any("nothing was sent to the engine" in message
               for message in messages(caplog, logging.WARNING))


@pytest.mark.parametrize("call", CALLS)
def test_the_level_a_request_names_wins_over_every_device_setting(
        start, call):
    """Each of the four levels as the request's, under each of the four
    as the device's. The device's level is not read for such a request."""
    setting = Setting("high")
    runtime = start(reasoning_setting=setting)
    caps = runtime.processes[0].capabilities
    named = []
    for device_level in LEVELS:
        setting.level = device_level
        for level in LEVELS:
            run(calls_with(
                runtime.manager, reasoning_effort=level)[call](MODEL))
            named.append(level)

    sent = [request.json() for request in chat_requests(runtime)]
    assert [body["chat_template_kwargs"] for body in sent] == [
        {"enable_thinking": False},
        {"enable_thinking": True, "reasoning_effort": "low"},
        {"enable_thinking": True, "reasoning_effort": "high"},
        {"enable_thinking": True, "reasoning_effort": "xhigh"}] * 4
    # Nothing but the level differs from a request that names none.
    assert sent == [
        chat.build_chat_request(
            MODEL, PROMPT, SAMPLING, level=level, caps=caps,
            stream=call == "generate_stream")
        for level in named]
    assert setting.reads == 0

    # A request that names none is sent at the device's level, as before.
    setting.level = "low"
    run(calls(runtime.manager)[call](MODEL))
    assert chat_requests(runtime)[-1].json()["chat_template_kwargs"] == {
        "enable_thinking": True, "reasoning_effort": "low"}
    assert setting.reads == 1


def test_the_level_a_request_names_is_used_without_a_setting_as_well(
        runtime):
    run(runtime.manager.generate(MODEL, PROMPT, reasoning_effort="off"))
    run(tokens_of(runtime.manager.generate_stream(
        MODEL, PROMPT, reasoning_effort="low")))

    assert [request.json()["chat_template_kwargs"]
            for request in chat_requests(runtime)] == [
        {"enable_thinking": False},
        {"enable_thinking": True, "reasoning_effort": "low"}]


@pytest.mark.parametrize("call", CALLS)
def test_the_template_is_asked_about_the_level_the_request_names(
        start, call):
    """The device's level is one that the template does not list. A
    request that names a listed one is sent, and one that names an
    unlisted one is refused when the device's level is listed."""
    setting = Setting("xhigh")
    runtime = start(
        reasoning_setting=setting,
        props={"chat_template_caps": {
            "supports_reasoning_effort": True,
            "reasoning_effort_levels": ["low", "high"]}})

    run(calls_with(runtime.manager, reasoning_effort="low")[call](MODEL))

    request, = chat_requests(runtime)
    assert request.json()["chat_template_kwargs"] == {
        "enable_thinking": True, "reasoning_effort": "low"}

    setting.level = "low"
    with pytest.raises(GenerationError) as raised:
        run(calls_with(
            runtime.manager, reasoning_effort="xhigh")[call](MODEL))

    assert raised.value.reason == (
        "reasoning effort xhigh is not supported by the chat template of "
        "model-a (supported: low, high)")
    # Nothing more was sent to the engine.
    assert len(chat_requests(runtime)) == 1
    assert setting.reads == 0
    assert runtime.manager.state(MODEL) == READY


@pytest.mark.parametrize("call", CALLS)
def test_the_token_limit_reason_names_the_level_of_the_request(start, call):
    runtime = start(reasoning_setting=Setting("xhigh"))
    runtime.engine(MODEL).chat = [
        Stream(stream_lines(
            (), reasoning=["17 times 23", " is"], finish_reason="length"))
        if call == "generate_stream" else
        Json(completion(
            "", reasoning="17 times 23 is", finish_reason="length"))]

    with pytest.raises(GenerationError) as raised:
        run(calls_with(runtime.manager, reasoning_effort="low")[call](MODEL))

    assert raised.value.reason == (
        "max_tokens 16 was used up before the answer began (reasoning "
        "effort low); raise max_tokens or lower the reasoning effort")


@pytest.mark.parametrize("value", ["medium", "HIGH", ""])
def test_a_value_that_is_no_level_is_refused_before_a_request(runtime, value):
    """The device API passes one of the four levels on. Another caller
    gets the refusal of ``chat.reasoning_arguments``."""
    for call in CALLS:
        with pytest.raises(ValueError) as raised:
            run(calls_with(
                runtime.manager, reasoning_effort=value)[call](MODEL))
        assert str(raised.value) == (
            "{0!r} is not a reasoning effort (off, low, high, "
            "xhigh)".format(value))

    assert chat_requests(runtime) == []
    assert runtime.manager.state(MODEL) == READY


# ---------------------------------------------------------------------------
# A video
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("call", CALLS)
def test_a_video_is_sent_after_the_prompts_text(runtime, call):
    run(calls_with(runtime.manager, video=VIDEO)[call](MODEL))

    request, = chat_requests(runtime)
    assert request.json()["messages"] == [{"role": "user", "content": [
        {"type": "text", "text": PROMPT},
        {"type": "input_video", "input_video": {
            "data": base64.b64encode(VIDEO).decode("ascii")}}]}]
    # Nothing but the content differs from a request without a video.
    assert request.json() == chat.build_chat_request(
        MODEL, PROMPT, SAMPLING, level="high",
        caps=runtime.processes[0].capabilities,
        stream=call == "generate_stream", video=VIDEO)
    assert runtime.manager.state(MODEL) == READY


def test_a_video_goes_with_the_system_prompt_and_the_level_of_its_request(
        start):
    setting = Setting("xhigh")
    runtime = start(reasoning_setting=setting)

    details = run(runtime.manager.generate_with_details(
        MODEL, PROMPT, SAMPLING, system_prompt="Be brief.", video=VIDEO,
        reasoning_effort="off"))

    request, = chat_requests(runtime)
    assert request.json()["messages"] == [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": [
            chat.text_part(PROMPT), chat.video_part(VIDEO)]}]
    assert request.json()["chat_template_kwargs"] == {
        "enable_thinking": False}
    assert setting.reads == 0
    # A video is no image: the request has no image token count.
    assert details.breakdown.image_tokens_applicable is False
    assert details.breakdown.to_payload()["image_tokens"] == "n/a"


@pytest.mark.parametrize("call", CALLS)
def test_a_video_the_engine_cannot_decode_is_the_engines_error(
        start, caplog, call):
    """A video is passed on to any model, one without a projector
    included: the device API refuses such a request before it gets here,
    and for any other caller the engine's answer decides."""
    runtime = start(projector=False)
    runtime.engine(MODEL).chat = [Json({"error": {
        "code": 400, "type": "invalid_request_error",
        "message": "Failed to load image or audio file"}}, 400)]

    with pytest.raises(GenerationError) as raised:
        run(calls_with(runtime.manager, video=VIDEO)[call](MODEL))

    assert raised.value.reason == (
        "the engine answered the chat request with status 400: Failed to "
        "load image or audio file")
    assert not hasattr(raised.value, "retryable")
    # The video was sent, and nothing of the request was left out.
    request, = chat_requests(runtime)
    assert request.json()["messages"] == [{"role": "user", "content": [
        chat.text_part(PROMPT), chat.video_part(VIDEO)]}]
    assert not any("left out" in message
                   for message in messages(caplog, logging.WARNING))
    assert runtime.manager.state(MODEL) == READY


# ---------------------------------------------------------------------------
# The stream
# ---------------------------------------------------------------------------


def test_a_stream_yields_the_answer_tokens_in_order(runtime):
    engine = runtime.engine(MODEL)
    engine.chat = [Stream(stream_lines(["3", "9", "1", " is", " it"]))]

    stream = runtime.manager.generate_stream(
        MODEL, PROMPT, SAMPLING, image=JPEG, system_prompt="Be brief.")
    assert hasattr(stream, "__aiter__") and hasattr(stream, "aclose")
    tokens = run(tokens_of(stream))

    assert tokens == ["3", "9", "1", " is", " it"]
    # The same body as the non-streaming request, with stream true.
    request, = chat_requests(runtime)
    assert request.json() == chat.build_chat_request(
        MODEL, PROMPT, SAMPLING, image=JPEG, system_prompt="Be brief.",
        level="high", caps=runtime.processes[0].capabilities, stream=True)
    assert request.json()["stream"] is True
    assert request.headers["authorization"] == (
        "Bearer " + runtime.processes[0].api_key)


def test_only_a_chunk_with_answer_text_yields_a_token(runtime):
    runtime.engine(MODEL).chat = [Stream([
        chunk({"role": "assistant", "content": None}),   # the role chunk
        ":",                                             # a keep-alive line
        chunk({"reasoning_content": "17 times 20 is 340."}),
        chunk({"reasoning_content": "Plus 51."}),
        "event: ping",
        chunk({"content": ""}),
        'data: {"object": "chat.completion.chunk"}',     # no choices
        chunk({"content": "391"}),
        chunk({"reasoning_content": "Done.", "content": "."}),
        chunk({}, "stop"),                               # the final chunk
        "data: [DONE]",
        chunk({"content": "after the end"}),
    ])]

    assert run(tokens_of(runtime.manager.generate_stream(MODEL, PROMPT))) == [
        "391", "."]


def test_a_stream_at_a_reasoning_level_carries_no_reasoning(runtime):
    runtime.engine(MODEL).chat = [Stream(stream_lines(
        ["391"], reasoning=["17 times 23", " is 391."]))]

    assert run(tokens_of(runtime.manager.generate_stream(MODEL, PROMPT))) == [
        "391"]


@pytest.mark.parametrize("end", ["abort", "clean"])
def test_a_stream_that_ends_before_its_end_marker_is_one_transport_error(
        runtime, short_notice, end):
    """After two tokens the engine closes the connection in the middle of
    the response, or ends the response without ``[DONE]``."""
    runtime.engine(MODEL).chat = [Stream(
        stream_lines(["a", "b"], done=False), end=end)]

    async def scenario():
        stream = runtime.manager.generate_stream(MODEL, PROMPT)
        tokens, error = await tokens_and_error(stream)
        # One error, and nothing after it.
        with pytest.raises(StopAsyncIteration):
            await stream.__anext__()
        return tokens, error

    tokens, error = run(scenario())

    assert tokens == ["a", "b"]
    assert isinstance(error, GenerationError)
    assert error.retryable is True
    assert error.reason.startswith("the connection to the engine failed: ")
    assert runtime.manager.state(MODEL) == READY


def test_an_error_line_ends_a_stream_with_the_engines_message(
        runtime, caplog):
    runtime.engine(MODEL).chat = [Stream([
        chunk({"role": "assistant", "content": None}),
        chunk({"content": "a"}),
        "data: " + json.dumps({"error": {
            "code": 500, "type": "server_error",
            "message": "the slot failed to decode the batch"}}),
    ], end="abort")]

    tokens, error = run(tokens_and_error(
        runtime.manager.generate_stream(MODEL, PROMPT)))

    assert tokens == ["a"]
    assert isinstance(error, GenerationError)
    assert error.reason == "the slot failed to decode the batch"
    assert not hasattr(error, "retryable")
    assert runtime.manager.state(MODEL) == READY
    assert ("llama.cpp model model-a: the slot failed to decode the batch"
            in messages(caplog, logging.ERROR))


def test_a_data_line_that_is_not_json_is_a_transport_error(
        runtime, short_notice):
    runtime.engine(MODEL).chat = [Stream([
        chunk({"content": "a"}), 'data: {"choices": [{"delta"',
        chunk({"content": "never"}), "data: [DONE]"])]

    tokens, error = run(tokens_and_error(
        runtime.manager.generate_stream(MODEL, PROMPT)))

    assert tokens == ["a"]
    assert error.retryable is True
    assert error.reason == (
        "the connection to the engine failed: the engine sent a data line "
        "that is not a JSON object")


# ---------------------------------------------------------------------------
# The token limit, an answer without content, an error status
# ---------------------------------------------------------------------------


def test_an_empty_answer_at_the_token_limit_is_an_error(runtime, caplog):
    runtime.engine(MODEL).chat = lambda body: Json(completion(
        "", reasoning="17 times 23 is", finish_reason="length"))

    for call in CALLS[:3]:
        with pytest.raises(GenerationError) as raised:
            run(calls(runtime.manager)[call](MODEL))
        assert raised.value.reason == TOKEN_LIMIT_REASON
        assert not hasattr(raised.value, "retryable")

    assert runtime.manager.state(MODEL) == READY
    assert messages(caplog, logging.WARNING) == [
        "llama.cpp model model-a: " + TOKEN_LIMIT_REASON] * 3


def test_a_stream_that_reaches_the_token_limit_without_a_token_is_an_error(
        runtime):
    runtime.engine(MODEL).chat = [Stream(stream_lines(
        (), reasoning=["17 times 23", " is"], finish_reason="length"))]

    tokens, error = run(tokens_and_error(
        runtime.manager.generate_stream(MODEL, PROMPT, SAMPLING)))

    assert tokens == []
    assert isinstance(error, GenerationError)
    assert error.reason == TOKEN_LIMIT_REASON
    assert not hasattr(error, "retryable")


def test_an_answer_that_is_cut_off_at_the_token_limit_is_returned(runtime):
    engine = runtime.engine(MODEL)
    engine.chat = [
        Json(completion("17 times 23 is", finish_reason="length")),
        Stream(stream_lines(["17 times", " 23 is"], finish_reason="length"))]

    text, breakdown = run(runtime.manager.generate_with_breakdown(
        MODEL, PROMPT, SAMPLING))
    tokens = run(tokens_of(
        runtime.manager.generate_stream(MODEL, PROMPT, SAMPLING)))

    assert text == "17 times 23 is" and breakdown.truncated is True
    assert tokens == ["17 times", " 23 is"]


def test_an_empty_answer_that_did_not_reach_the_token_limit_is_returned(
        runtime):
    runtime.engine(MODEL).chat = [Json(completion("", finish_reason="stop"))]

    assert run(runtime.manager.generate(MODEL, PROMPT, SAMPLING)) == ""


@pytest.mark.parametrize("answer", [
    Json({"choices": []}),
    Json({"choices": [{"finish_reason": "stop", "message": {
        "role": "assistant", "content": None}}]}),
    Json(["not", "an", "object"]),
    Raw(b"<html>not json</html>"),
])
def test_an_answer_without_content_is_an_error(runtime, answer):
    runtime.engine(MODEL).chat = lambda body: answer

    for call in CALLS[:3]:
        with pytest.raises(GenerationError) as raised:
            run(calls(runtime.manager)[call](MODEL))
        assert raised.value.reason == "engine produced no output"
        assert not hasattr(raised.value, "retryable")
    assert runtime.manager.state(MODEL) == READY


@pytest.mark.parametrize("answer, reason", [
    (CONTEXT_ERROR,
     "the engine answered the chat request with status 400: the request "
     "exceeds the available context size"),
    (Raw(b"upstream exploded\n", 500, "text/plain"),
     "the engine answered the chat request with status 500: upstream "
     "exploded"),
    (Raw(b"", 503), "the engine answered the chat request with status 503"),
    (Json({"error": "Invalid API Key"}, 401),
     "the engine answered the chat request with status 401: Invalid API "
     "Key"),
])
@pytest.mark.parametrize("call", CALLS)
def test_an_error_status_is_an_error_with_the_status_and_the_message(
        runtime, caplog, call, answer, reason):
    runtime.engine(MODEL).chat = [answer]

    with pytest.raises(GenerationError) as raised:
        run(calls(runtime.manager)[call](MODEL))

    assert raised.value.reason == reason
    assert raised.value.model_name == MODEL
    assert not hasattr(raised.value, "retryable")
    assert runtime.manager.state(MODEL) == READY
    assert messages(caplog, logging.ERROR) == [
        "llama.cpp model model-a: " + reason]


# ---------------------------------------------------------------------------
# The engine connection
# ---------------------------------------------------------------------------


class RecordingClient(httpx.AsyncClient):
    """``httpx.AsyncClient`` that records each client and its options."""

    created = []

    def __init__(self, **options):
        type(self).created.append((self, options))
        super().__init__(**options)


@pytest.fixture
def clients(monkeypatch):
    monkeypatch.setattr(RecordingClient, "created", [])
    monkeypatch.setattr(manager_module.httpx, "AsyncClient", RecordingClient)
    return RecordingClient.created


@pytest.mark.parametrize("call, read_limit", [
    ("generate", 600.0), ("generate_with_breakdown", 600.0),
    ("generate_with_details", 600.0), ("generate_stream", 120.0),
    ("validate_request_text", 10.0),
])
def test_each_call_opens_its_own_client_with_the_limits_and_the_key(
        runtime, clients, call, read_limit):
    process = runtime.processes[0]
    every_call = dict(
        calls(runtime.manager),
        validate_request_text=lambda name: (
            runtime.manager.validate_request_text(
                name, {"prompt": PROMPT, "system_prompt": "Be brief."})))

    run(every_call[call](MODEL))
    run(every_call[call](MODEL))

    assert len(clients) == 2
    for client, options in clients:
        limits = options["timeout"]
        assert isinstance(limits, httpx.Timeout)
        assert (limits.connect, limits.read, limits.write, limits.pool) == (
            5.0, read_limit, 30.0, 5.0)
        assert options["headers"] == {
            "Authorization": "Bearer " + process.api_key}
        assert options["base_url"] == "http://127.0.0.1:{0}".format(
            process.port)
        # The backend's proxy settings do not apply to a loopback request.
        assert options["trust_env"] is False
        # No connection outlives the call.
        assert client.is_closed


def test_a_cancelled_generation_closes_its_connection_within_a_second(
        runtime, caplog):
    engine = runtime.engine(MODEL)
    hold = Hold()
    engine.chat = [Json(completion("abandoned"), hold=hold)]

    async def scenario():
        task = asyncio.ensure_future(
            runtime.manager.generate(MODEL, PROMPT, SAMPLING))
        await reached(hold)
        cancelled_at = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return cancelled_at

    cancelled_at = run(scenario())

    connection = engine.connections[-1]
    assert connection.wait_closed(1.0)
    assert connection.closed_by_client
    assert connection.closed_at - cancelled_at < 1.0
    assert any("the generation was cancelled" in message
               for message in messages(caplog, logging.WARNING))
    # The next request is answered without waiting for the abandoned one.
    engine.chat = [Json(completion("next"))]
    assert run(runtime.manager.generate(MODEL, PROMPT)) == "next"
    assert runtime.manager.state(MODEL) == READY


def test_a_generation_cut_off_by_the_callers_time_limit_closes_its_connection(
        runtime):
    """The device API cuts a generation off with ``asyncio.wait_for``."""
    engine = runtime.engine(MODEL)
    hold = Hold()
    engine.chat = [Json(completion("abandoned"), hold=hold)]

    async def scenario():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(
                runtime.manager.generate_with_details(MODEL, PROMPT), 0.25)
        return time.monotonic()

    cut_off_at = run(scenario())

    connection = engine.connections[-1]
    assert hold.entered.is_set()
    assert connection.wait_closed(1.0)
    assert connection.closed_by_client
    assert connection.closed_at - cut_off_at < 1.0


@pytest.mark.parametrize("leave", ["cancel", "close"])
def test_a_stream_the_caller_leaves_closes_its_connection_within_a_second(
        runtime, caplog, leave):
    """The task that reads the stream is cancelled while it waits for the
    next token, or the caller closes the iterator after a token."""
    caplog.set_level(logging.INFO, logger=LOGGER)
    engine = runtime.engine(MODEL)
    hold = Hold()
    engine.chat = [Stream([chunk({"content": "a"}), hold,
                           chunk({"content": "b"}), "data: [DONE]"])]

    async def scenario():
        stream = runtime.manager.generate_stream(MODEL, PROMPT)
        assert await stream.__anext__() == "a"
        await reached(hold)
        left_at = time.monotonic()
        if leave == "cancel":
            waiting = asyncio.ensure_future(stream.__anext__())
            await asyncio.sleep(0.01)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
        else:
            await stream.aclose()
        return left_at

    left_at = run(scenario())

    connection = engine.connections[-1]
    assert connection.wait_closed(1.0)
    assert connection.closed_by_client
    assert connection.closed_at - left_at < 1.0
    assert any("the caller left the stream" in message
               for message in messages(caplog, logging.INFO))
    engine.chat = [Json(completion("next"))]
    assert run(runtime.manager.generate(MODEL, PROMPT)) == "next"


def test_the_event_loop_stays_free_while_a_stream_is_open(runtime):
    hold = Hold()
    runtime.engine(MODEL).chat = [Stream([
        chunk({"content": "a"}), hold, chunk({"content": "b"}),
        chunk({}, "stop"), "data: [DONE]"])]

    async def scenario():
        ticks = []

        async def ticker():
            while True:
                ticks.append(time.monotonic())
                await asyncio.sleep(0.001)

        other = asyncio.ensure_future(ticker())
        stream = runtime.manager.generate_stream(MODEL, PROMPT)
        tokens = [await stream.__anext__()]
        waiting = asyncio.ensure_future(stream.__anext__())
        await reached(hold)
        # The stream is open and waits for the engine's next chunk.
        before = len(ticks)
        await asyncio.sleep(0.1)
        ran = len(ticks) - before
        assert not waiting.done()
        hold.release()
        tokens.append(await waiting)
        tokens += [token async for token in stream]
        other.cancel()
        # The calls ran on this loop: its thread pool was never used.
        workers = [thread.name for thread in threading.enumerate()
                   if thread.name.startswith("asyncio_")]
        return tokens, ran, workers

    tokens, ran, workers = run(scenario())

    assert tokens == ["a", "b"]
    assert ran >= 10
    assert workers == []


@pytest.mark.parametrize("call", CALLS)
def test_a_refused_connection_is_transient_and_leaves_the_model_ready(
        runtime, short_notice, caplog, call):
    """The engine process runs and its port refuses the connection."""
    runtime.engine(MODEL).stop()
    assert runtime.child(MODEL).returncode is None

    with pytest.raises(GenerationError) as raised:
        run(calls(runtime.manager)[call](MODEL))

    # What the device API's retry rule reads first.
    assert getattr(raised.value, "retryable", False) is True
    assert raised.value.reason.startswith(
        "the connection to the engine failed: ConnectError")
    assert runtime.manager.state(MODEL) == READY
    assert runtime.child(MODEL).signals == []
    assert any("the connection to the engine failed" in message
               for message in messages(caplog, logging.WARNING))


@pytest.mark.parametrize("call", CALLS)
def test_a_connection_closed_before_the_answer_is_transient(
        runtime, short_notice, call):
    runtime.engine(MODEL).chat = [Close()]

    with pytest.raises(GenerationError) as raised:
        run(calls(runtime.manager)[call](MODEL))

    assert raised.value.retryable is True
    assert runtime.manager.state(MODEL) == READY


@pytest.mark.parametrize("call, limit", [
    ("generate", "ENGINE_GENERATE_READ_TIMEOUT_S"),
    ("generate_stream", "ENGINE_STREAM_READ_TIMEOUT_S"),
])
def test_a_read_time_out_is_not_transient(runtime, monkeypatch, call, limit):
    monkeypatch.setattr(constants, limit, 0.1)
    engine = runtime.engine(MODEL)
    engine.chat = [Json(completion("late"), hold=Hold())]

    with pytest.raises(GenerationError) as raised:
        run(calls(runtime.manager)[call](MODEL))

    assert not hasattr(raised.value, "retryable")
    assert raised.value.reason == (
        "the request to the engine timed out (ReadTimeout; the read limit "
        "is 0.1 s)")
    assert runtime.manager.state(MODEL) == READY
    # The connection is closed, so the engine abandons the generation.
    assert engine.connections[-1].wait_closed(1.0)


def test_a_time_out_between_two_chunks_ends_a_stream(runtime, monkeypatch):
    monkeypatch.setattr(constants, "ENGINE_STREAM_READ_TIMEOUT_S", 0.1)
    runtime.engine(MODEL).chat = [Stream([
        chunk({"content": "a"}), Hold(), chunk({"content": "b"})])]

    tokens, error = run(tokens_and_error(
        runtime.manager.generate_stream(MODEL, PROMPT)))

    assert tokens == ["a"]
    assert isinstance(error, GenerationError)
    assert not hasattr(error, "retryable")
    assert "timed out (ReadTimeout" in error.reason


def test_an_engine_that_exits_during_a_request_fails_its_model(runtime):
    hold = Hold()
    runtime.engine(MODEL).chat = [Json(completion("late"), hold=hold)]

    async def scenario():
        task = asyncio.ensure_future(
            runtime.manager.generate(MODEL, PROMPT))
        await reached(hold)
        runtime.child(MODEL).exit(-9)
        with pytest.raises(ModelUnavailableError) as raised:
            await task
        return raised.value

    error = run(scenario())

    # The caller gets the model's state, not a transient error.
    assert error.status.state is ModelState.FAILED
    assert error.status.reason.startswith(
        "engine-exited: the engine exited with exit code -9 (SIGKILL)")
    assert error.model_name == MODEL
    assert runtime.manager.state(MODEL) == error.status


def test_an_engine_that_exits_during_a_stream_fails_its_model(runtime):
    hold = Hold()
    runtime.engine(MODEL).chat = [Stream([chunk({"content": "a"}), hold])]

    async def scenario():
        stream = runtime.manager.generate_stream(MODEL, PROMPT)
        tokens = [await stream.__anext__()]
        await reached(hold)
        runtime.child(MODEL).exit(1)
        with pytest.raises(ModelUnavailableError) as raised:
            await stream.__anext__()
        return tokens, raised.value

    tokens, error = run(scenario())

    assert tokens == ["a"]
    assert error.status.state is ModelState.FAILED
    assert error.status.reason.startswith("engine-exited: ")
    assert runtime.manager.state(MODEL) == error.status


@pytest.mark.parametrize("call", CALLS)
def test_a_model_that_is_not_ready_gets_its_state_and_no_request(
        runtime, call):
    """A model that failed, one that is staged and not loaded, one that
    was unloaded, and a name the device does not know."""
    engine = runtime.engine(MODEL)
    runtime.stage("model-b")
    runtime.child(MODEL).exit(1)
    assert runtime.wait_for_state(MODEL, "FAILED")
    failed = runtime.manager.state(MODEL)

    for name, status in [
            (MODEL, failed),
            ("model-b", ModelStatus(ModelState.STAGED)),
            ("never-staged", ModelStatus(ModelState.UNKNOWN)),
            ("../model-b", ModelStatus(ModelState.UNKNOWN))]:
        with pytest.raises(ModelUnavailableError) as raised:
            run(calls(runtime.manager)[call](name))
        assert raised.value.status == status
        assert raised.value.model_name == name

    assert engine.requests_to(CHAT_PATH) == []


def test_a_model_that_is_loading_gets_its_state(tmp_path):
    runtime = RuntimeHarness(
        tmp_path, popen=FakePopen(default=ChildScript(health=503)))
    try:
        runtime.stage(MODEL)
        runtime.manager.request_load(MODEL)

        with pytest.raises(ModelUnavailableError) as raised:
            run(runtime.manager.generate(MODEL, PROMPT))

        assert raised.value.status.state is ModelState.LOADING
    finally:
        runtime.close()
