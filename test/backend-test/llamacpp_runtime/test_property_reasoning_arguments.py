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
"""Property test for the reasoning arguments of a request and for what an
answer of the engine means.

**Feature: llamacpp-engine-support, Property 22: Reasoning arguments and answer extraction**

**Validates: Requirements 4.5, 4.7, 4.9, 4.12, 4.13, 4.14, 4.15**

* For any level and template capabilities (none, a list of levels with or
  without the level, or unknown), ``reasoning_arguments`` returns
  ``{"enable_thinking": false}`` exactly for ``off``, never returns
  ``enable_thinking: true`` together with ``off`` or ``enable_thinking:
  false`` together with another level, carries ``reasoning_effort`` only
  for a level that is listed or when the capabilities are unknown, and
  refuses a level that the template does not list.
* For any engine response or chunk sequence, the answer equals the
  concatenated ``content`` values and never contains
  ``reasoning_content``, ``reasoning_text`` is present exactly when
  ``reasoning_content`` is a non-empty string, an empty answer with
  ``finish_reason`` ``length`` raises the token-limit error, and only
  chunks with non-empty ``delta.content`` yield tokens.
* For any stream line, ``parse_stream_line`` skips a line that does not
  start with ``data: ``, ends the stream at ``data: [DONE]``, reports the
  engine's error with its message for a JSON object that has the key
  ``error``, and reports a transport failure for a ``data:`` line that is
  not a JSON object.

Runs under ``--noconftest`` and needs only pytest and Hypothesis.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_property_reasoning_arguments.py \
        -q -p no:cacheprovider --noconftest
"""
import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from llamacpp_fakes import chunk, completion, stream_lines
from llamacpp_runtime.chat import (
    STREAM_CHUNK,
    STREAM_DONE,
    STREAM_ERROR,
    STREAM_SKIP,
    STREAM_TRANSPORT_FAILURE,
    ChatAnswer,
    ReasoningEffortUnsupported,
    StreamEvent,
    build_chat_request,
    chunk_token,
    parse_chat_response,
    parse_stream_line,
    reasoning_arguments,
    token_limit_reason,
)
from llamacpp_runtime.engine_process import TemplateCapabilities
from vllm_runtime.manager import GenerationError

LEVELS = ("off", "low", "high", "xhigh")
MODEL = "qwen4-35b-a3b-q4-k-m"

#: Answer text and reasoning text use different characters, so that one
#: is never part of the other.
answer_texts = st.text("abcdefghijklm \n", max_size=30)
reasoning_texts = st.text("nopqrstuvwxyz.,", min_size=1, max_size=30)

json_values = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(-5, 5), st.floats(),
              st.text(max_size=8)),
    lambda children: st.one_of(
        st.lists(children, max_size=3),
        st.dictionaries(st.text(max_size=5), children, max_size=3)),
    max_leaves=8)


# ---------------------------------------------------------------------------
# The arguments of a level
# ---------------------------------------------------------------------------

#: Template capabilities: unknown, none (no effort argument), and a list
#: of levels with or without the level.
template_capabilities = st.one_of(
    st.none(),
    st.builds(TemplateCapabilities, st.just(False),
              st.lists(st.sampled_from(LEVELS), unique=True).map(tuple)),
    st.builds(TemplateCapabilities, st.just(True), st.lists(
        st.sampled_from(LEVELS + ("medium", "minimal")),
        unique=True).map(tuple)))


@settings(deadline=None)
@given(level=st.sampled_from(LEVELS), caps=template_capabilities)
def test_the_arguments_of_a_level_follow_the_templates_capabilities(
        level, caps):
    """**Feature: llamacpp-engine-support, Property 22: Reasoning arguments and answer extraction**

    **Validates: Requirements 4.7, 4.15**

    For any level and template capabilities: ``off`` is exactly
    ``{"enable_thinking": false}``, whatever the template lists. Any other
    level turns thinking on, and carries the level as the effort exactly
    when the template lists it or the capabilities are unknown; a template
    without an effort argument gets ``{"enable_thinking": true}`` alone;
    and a level the template does not list is refused, with the level and
    the listed levels.
    """
    listed = (caps is not None and caps.supports_reasoning_effort
              and level in caps.reasoning_effort_levels)
    refused = (level != "off" and caps is not None
               and caps.supports_reasoning_effort and not listed)

    if refused:
        with pytest.raises(ReasoningEffortUnsupported) as raised:
            reasoning_arguments(level, caps)
        assert raised.value.level == level
        assert raised.value.supported == caps.reasoning_effort_levels
        return
    arguments = reasoning_arguments(level, caps)

    if level == "off":
        assert arguments == {"enable_thinking": False}
    else:
        assert arguments["enable_thinking"] is True
        assert arguments.get("reasoning_effort", level) == level
        assert ("reasoning_effort" in arguments) == (listed or caps is None)
        assert set(arguments) <= {"enable_thinking", "reasoning_effort"}
    # Never off together with thinking on, nor thinking off with a level.
    assert (arguments["enable_thinking"] is False) == (level == "off")
    assert arguments.get("reasoning_effort") != "off"


@pytest.mark.parametrize("level, caps, expected", [
    ("off", None, {"enable_thinking": False}),
    ("off", TemplateCapabilities(True, ("low", "high", "xhigh")),
     {"enable_thinking": False}),
    ("off", TemplateCapabilities(True, ()), {"enable_thinking": False}),
    ("off", TemplateCapabilities(False, ()), {"enable_thinking": False}),
    ("high", TemplateCapabilities(True, ("low", "high", "xhigh")),
     {"enable_thinking": True, "reasoning_effort": "high"}),
    ("xhigh", TemplateCapabilities(True, ("xhigh",)),
     {"enable_thinking": True, "reasoning_effort": "xhigh"}),
    ("low", TemplateCapabilities(False, ()), {"enable_thinking": True}),
    ("low", TemplateCapabilities(False, ("low",)), {"enable_thinking": True}),
    ("low", None, {"enable_thinking": True, "reasoning_effort": "low"}),
    ("xhigh", None, {"enable_thinking": True, "reasoning_effort": "xhigh"}),
])
def test_each_row_of_the_arguments_table(level, caps, expected):
    assert reasoning_arguments(level, caps) == expected


def test_a_level_the_template_does_not_list_is_refused_and_nothing_is_built():
    caps = TemplateCapabilities(True, ("low", "high"))

    with pytest.raises(ReasoningEffortUnsupported) as refused:
        reasoning_arguments("xhigh", caps)
    assert refused.value.reason(MODEL) == (
        "reasoning effort xhigh is not supported by the chat template of "
        "qwen4-35b-a3b-q4-k-m (supported: low, high)")

    with pytest.raises(GenerationError) as raised:
        build_chat_request(MODEL, "What is 17 times 23?", level="xhigh",
                           caps=caps)
    assert raised.value.model_name == MODEL
    assert raised.value.reason == refused.value.reason(MODEL)
    assert not getattr(raised.value, "retryable", False)
    # The listed levels and off are still built.
    for level in ("off", "low", "high"):
        assert build_chat_request(MODEL, "What is 17 times 23?", level=level,
                                  caps=caps)["chat_template_kwargs"]


@pytest.mark.parametrize("level", [
    "medium", "HIGH", "Off", "", " high", "high ", "none", None, 1, True,
    ["high"]])
def test_a_value_that_is_not_one_of_the_four_levels_is_an_error(level):
    for caps in (None, TemplateCapabilities(True, ("low", "high", "xhigh")),
                 TemplateCapabilities(False, ())):
        with pytest.raises(ValueError) as raised:
            reasoning_arguments(level, caps)
        assert not isinstance(raised.value, ReasoningEffortUnsupported)


# ---------------------------------------------------------------------------
# The answer of a response
# ---------------------------------------------------------------------------

reasoning_contents = st.one_of(
    st.just("absent"), st.none(), st.just(""), reasoning_texts,
    st.integers(), st.lists(reasoning_texts, max_size=2))
finish_reasons = st.sampled_from(["stop", "length", None, "tool_calls"])


@settings(deadline=None)
@given(content=answer_texts, reasoning=reasoning_contents,
       finish_reason=finish_reasons, max_tokens=st.integers(1, 4096),
       level=st.sampled_from(LEVELS))
def test_the_answer_is_the_content_and_the_reasoning_is_beside_it(
        content, reasoning, finish_reason, max_tokens, level):
    """**Feature: llamacpp-engine-support, Property 22: Reasoning arguments and answer extraction**

    **Validates: Requirements 4.7, 4.12, 4.14**

    For any engine response with a string ``content``: the answer is that
    content and never contains the reasoning; ``reasoning_text`` is
    present exactly when ``reasoning_content`` is a non-empty string; and
    an empty answer whose ``finish_reason`` is ``length`` raises the
    token-limit error, which names ``max_tokens`` and the level and is not
    retryable. An empty answer with another finish reason is an empty
    answer.
    """
    response = completion(content, finish_reason=finish_reason)
    if not (isinstance(reasoning, str) and reasoning == "absent"):
        response["choices"][0]["message"]["reasoning_content"] = reasoning

    if content == "" and finish_reason == "length":
        with pytest.raises(GenerationError) as raised:
            parse_chat_response(MODEL, response, max_tokens, level)
        assert raised.value.model_name == MODEL
        assert raised.value.reason == (
            "max_tokens {0} was used up before the answer began (reasoning "
            "effort {1}); raise max_tokens or lower the reasoning "
            "effort".format(max_tokens, level))
        assert not getattr(raised.value, "retryable", False)
        return
    answer = parse_chat_response(MODEL, response, max_tokens, level)

    has_reasoning = (isinstance(reasoning, str) and reasoning != ""
                     and reasoning != "absent")
    assert answer == ChatAnswer(
        text=content, reasoning_text=reasoning if has_reasoning else None,
        finish_reason=finish_reason)
    if has_reasoning:
        assert reasoning not in answer.text


@settings(deadline=None)
@given(response=json_values, content=st.one_of(
    st.just("absent"), st.none(), st.integers(), st.booleans(),
    st.lists(st.text(max_size=3), max_size=2),
    st.just({"type": "text", "text": "an answer"})))
def test_a_response_without_a_string_content_is_no_output(response, content):
    """**Feature: llamacpp-engine-support, Property 22: Reasoning arguments and answer extraction**

    **Validates: Requirements 4.9**

    For any response that is not of the engine's shape, and any response
    of that shape whose ``content`` is missing or not a string, even with
    reasoning beside it: the error is "engine produced no output", and it
    is not retryable.
    """
    shaped = completion("x", reasoning="thinking")
    if isinstance(content, str) and content == "absent":
        del shaped["choices"][0]["message"]["content"]
    else:
        shaped["choices"][0]["message"]["content"] = content

    for candidate in (response, shaped):
        with pytest.raises(GenerationError) as raised:
            parse_chat_response(MODEL, candidate, 256, "high")
        assert raised.value.reason == "engine produced no output"
        assert not getattr(raised.value, "retryable", False)


@pytest.mark.parametrize("response", [
    None, [], "text", {}, {"choices": None}, {"choices": []},
    {"choices": [None]}, {"choices": ["stop"]}, {"choices": [{}]},
    {"choices": [{"message": None}]},
    {"choices": [{"message": "an answer"}]},
    {"choices": [{"message": {"reasoning_content": "thinking"}}]},
    {"choices": {"0": {"message": {"content": "an answer"}}}},
    {"error": {"message": "boom", "code": 500}},
])
def test_a_malformed_response_is_no_output(response):
    with pytest.raises(GenerationError) as raised:
        parse_chat_response(MODEL, response, 256, "high")

    assert raised.value.reason == "engine produced no output"


def test_the_token_limit_reason_names_max_tokens_and_the_level():
    assert token_limit_reason(16, "xhigh") == (
        "max_tokens 16 was used up before the answer began (reasoning "
        "effort xhigh); raise max_tokens or lower the reasoning effort")

    # The reasoning used up the tokens: an error, not an empty answer.
    response = completion("", reasoning="Let me think step by step",
                          finish_reason="length")
    with pytest.raises(GenerationError) as raised:
        parse_chat_response(MODEL, response, 16, "xhigh")
    assert raised.value.reason == token_limit_reason(16, "xhigh")
    assert str(raised.value) == (
        "generation failed for model 'qwen4-35b-a3b-q4-k-m': "
        + token_limit_reason(16, "xhigh"))

    # An answer that was cut off is an answer.
    cut_off = completion("The capital of", finish_reason="length")
    assert parse_chat_response(MODEL, cut_off, 3, "off") == ChatAnswer(
        "The capital of", None, "length")
    # An empty answer that was not cut off is an empty answer.
    empty = completion("", finish_reason="stop")
    assert parse_chat_response(MODEL, empty, 256, "off") == ChatAnswer(
        "", None, "stop")


# ---------------------------------------------------------------------------
# The chunks of a stream
# ---------------------------------------------------------------------------

#: The deltas of a stream: the role chunk with a null content, answer
#: text, an empty content, reasoning only, both, and other shapes.
deltas = st.one_of(
    st.just({"role": "assistant", "content": None}),
    answer_texts.map(lambda text: {"content": text}),
    st.just({"content": ""}),
    reasoning_texts.map(lambda text: {"reasoning_content": text}),
    st.builds(lambda text, reasoning: {"content": text,
                                       "reasoning_content": reasoning},
              answer_texts, reasoning_texts),
    st.just({}), st.just({"content": 5}), st.just({"content": ["a"]}),
    st.just({"tool_calls": []}))

stream_items = st.one_of(
    st.builds(lambda delta, finish_reason: chunk(delta, finish_reason),
              deltas, st.sampled_from([None, None, "stop", "length"])),
    # lines that are not chunks with choices
    st.sampled_from([
        ":", "", ": keep-alive", "event: message", "id: 7", "retry: 3000",
        "data: {}", "data: {\"choices\": []}", "data: {\"choices\": null}",
        "data: {\"choices\": [null]}",
        "data: {\"choices\": [{\"delta\": null}]}",
        "data: {\"choices\": [{\"delta\": \"text\"}]}",
        "data: {\"usage\": {\"completion_tokens\": 3}}"]))


def answer_text_of(line):
    """The answer text a line carries, by the rule: the ``delta.content``
    of the first choice when it is a non-empty string."""
    if not line.startswith("data: "):
        return None
    try:
        content = json.loads(line[6:])["choices"][0]["delta"]["content"]
    except (KeyError, IndexError, TypeError):
        return None
    return content if isinstance(content, str) and content else None


@settings(deadline=None)
@given(lines=st.lists(stream_items, max_size=12))
def test_only_chunks_with_answer_text_yield_tokens(lines):
    """**Feature: llamacpp-engine-support, Property 22: Reasoning arguments and answer extraction**

    **Validates: Requirements 4.5, 4.13**

    For any chunk sequence, with role chunks, reasoning-only chunks, empty
    and final deltas, keep-alive lines and chunks without choices between
    the answer chunks: the tokens are exactly the non-empty
    ``delta.content`` values, in order, so the answer equals their
    concatenation and holds no reasoning. No line of such a sequence is an
    error or the end.
    """
    events = [parse_stream_line(line) for line in lines]

    expected = [answer_text_of(line) for line in lines]
    assert [event.token for event in events] == expected
    assert all(event.kind in (STREAM_CHUNK, STREAM_SKIP) for event in events)
    answer = "".join(event.token for event in events if event.token)
    assert answer == "".join(text for text in expected if text)
    assert not set(answer) & set("nopqrstuvwxyz.,")
    for line, event in zip(lines, events):
        if event.kind == STREAM_SKIP:
            assert not line.startswith("data: ")
            assert event == StreamEvent(STREAM_SKIP)
        else:
            assert chunk_token(json.loads(line[6:])) == event.token


def test_the_engines_stream_yields_the_answer_tokens_in_order():
    lines = [":"] + stream_lines(
        ["The", " answer", " is", " 391"],
        reasoning=["17 times 23", " is 17 times 20 plus 17 times 3"])

    events = [parse_stream_line(line) for line in lines]

    assert [event.kind for event in events] == (
        [STREAM_SKIP] + [STREAM_CHUNK] * 8 + [STREAM_DONE])
    assert [event.token for event in events if event.token] == [
        "The", " answer", " is", " 391"]
    assert [event.finish_reason for event in events] == (
        [None] * 8 + ["stop", None])


def test_a_stream_that_ends_at_the_token_limit_says_so_in_its_last_chunk():
    lines = stream_lines([], reasoning=["Let me think"],
                         finish_reason="length")

    events = [parse_stream_line(line) for line in lines]

    # No token, and the finish reason the caller needs for the error.
    assert [event.token for event in events] == [None] * 4
    assert events[-2] == StreamEvent(STREAM_CHUNK, finish_reason="length")
    assert events[-1] == StreamEvent(STREAM_DONE)


# ---------------------------------------------------------------------------
# The lines of a stream
# ---------------------------------------------------------------------------

#: Any text that does not start with the data prefix.
other_lines = st.one_of(
    st.sampled_from([
        ":", "", " ", ": ping", "event: error", "data:", "data",
        "data:[DONE]", "data:{\"error\": {\"message\": \"boom\"}}",
        " data: [DONE]", "DATA: [DONE]", "Data: {}", "[DONE]",
        "{\"choices\": []}"]),
    st.text(max_size=30)).filter(lambda line: not line.startswith("data: "))

error_values = st.one_of(
    st.builds(lambda message, extra: dict(extra, message=message),
              st.text(min_size=1, max_size=40),
              st.dictionaries(st.sampled_from(["code", "type"]),
                              st.integers(400, 599), max_size=2)),
    json_values)

not_objects = st.one_of(
    json_values.filter(lambda value: not isinstance(value, dict)).map(
        json.dumps),
    st.sampled_from(["", "{", "{\"choices\": [", "not json", "[DONE",
                     "DONE", "[done]", "{'choices': []}", "[" * 100000]))


@settings(deadline=None)
@given(line=other_lines)
def test_a_line_that_is_not_a_data_line_is_skipped(line):
    """**Feature: llamacpp-engine-support, Property 22: Reasoning arguments and answer extraction**

    **Validates: Requirements 4.13**

    For any line that does not start with ``data: ``, the engine's
    keep-alive line ``:`` among them, ``parse_stream_line`` says to skip
    it.
    """
    assert parse_stream_line(line) == StreamEvent(STREAM_SKIP)


@settings(deadline=None)
@given(error=error_values, rest=st.dictionaries(
    st.sampled_from(["choices", "created", "object"]), json_values,
    max_size=2), padding=st.sampled_from(["", " ", "\r", " \t"]))
def test_an_object_with_the_key_error_is_the_engines_error(
        error, rest, padding):
    """**Feature: llamacpp-engine-support, Property 22: Reasoning arguments and answer extraction**

    **Validates: Requirements 4.13**

    For any data line whose JSON object has the key ``error``, whatever
    else it holds, ``parse_stream_line`` reports the engine's error, with
    the error's ``message`` when it has one, and with the error itself
    otherwise.
    """
    line = "data: " + json.dumps(dict(rest, error=error)) + padding

    event = parse_stream_line(line)

    assert event.kind == STREAM_ERROR
    assert event.token is None and event.finish_reason is None
    if (isinstance(error, dict) and isinstance(error.get("message"), str)
            and error["message"]):
        assert event.message == error["message"]
    elif isinstance(error, str) and error:
        assert event.message == error
    else:
        assert event.message and len(event.message) <= 300
        assert event.message[:297] == json.dumps(error)[:297]


@settings(deadline=None)
@given(data=not_objects, padding=st.sampled_from(["", " ", "\r"]))
def test_a_data_line_that_is_not_a_json_object_is_a_transport_failure(
        data, padding):
    """**Feature: llamacpp-engine-support, Property 22: Reasoning arguments and answer extraction**

    **Validates: Requirements 4.13**

    For any data line whose data is not a JSON object, be it another JSON
    value or no JSON at all, ``parse_stream_line`` reports a transport
    failure.
    """
    event = parse_stream_line("data: " + data + padding)

    assert event.kind == STREAM_TRANSPORT_FAILURE
    assert event.message
    assert event.token is None and event.finish_reason is None


@pytest.mark.parametrize("line", [
    "data: [DONE]", "data: [DONE] ", "data: [DONE]\r", "data:  [DONE]"])
def test_the_end_marker_ends_the_stream(line):
    assert parse_stream_line(line) == StreamEvent(STREAM_DONE)


def test_the_engines_error_line_carries_its_message():
    line = ("data: {\"error\": {\"code\": 500, \"message\": \"the request "
            "exceeds the available context size\", \"type\": "
            "\"exceed_context_size_error\"}}")

    assert parse_stream_line(line) == StreamEvent(
        STREAM_ERROR,
        message="the request exceeds the available context size")
