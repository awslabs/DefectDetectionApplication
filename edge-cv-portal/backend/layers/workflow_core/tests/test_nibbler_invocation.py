"""Unit tests for ``workflow_core.nibbler_invocation``: the shared request
construction and answer reading of a ``nibbler_inference`` node.

Covered:

- the published defaults and limits of the node's settings;
- the resolvers: the address (accepted, refused, never more permissive
  than the catalog pattern, and never showing a credential), the token
  budget, the thinking level, the timeout, the key file path and the key
  (whose reasons never repeat the key);
- the exact ``request_body()`` for text only, one picture, a picture and
  a reference, a system prompt, each thinking level, anomaly mode, PNG
  bytes, ``send_images`` off and a reference without an input frame, and
  the downscaler being called per port;
- the answer: the text, the reported model, the metrics from the answer
  shape measured against the Qwen4-35B-A3B server, and each reason of an
  answer that cannot be used;
- that in anomaly mode the node is a Tunable_Node under the tuning rules
  of ``anomaly_invocation`` and that the module stays pure (standard
  library and ``.anomaly_invocation`` only).

Harness: pure values only. No server, no network, no file other than the
module's own source.
"""

import ast
import base64
import dataclasses
import json
import os
import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

from workflow_core import nibbler_invocation
from workflow_core.anomaly_invocation import (
    ANOMALY_INSTRUCTION_SEPARATOR,
    BEDROCK_JSON_INSTRUCTION,
    INSPECTION_NODE_TYPES,
    is_anomaly_mode,
    is_tunable_node,
    parse_verdict,
)
from workflow_core.nibbler_invocation import (
    NIBBLER_BASE_URL_REGEX,
    NIBBLER_CHAT_COMPLETIONS_PATH,
    NIBBLER_CONNECT_TIMEOUT_SEC,
    NIBBLER_DEFAULT_BASE_URL,
    NIBBLER_DEFAULT_MODEL,
    NIBBLER_DEFAULT_REASONING_EFFORT,
    NIBBLER_DEFAULT_TIMEOUT_SEC,
    NIBBLER_GENERATION_PARAMETERS,
    NIBBLER_INPUT_IMAGE_LABEL,
    NIBBLER_MAX_API_KEY_CHARS,
    NIBBLER_MAX_ERROR_MESSAGE_CHARS,
    NIBBLER_MAX_TIMEOUT_SEC,
    NIBBLER_MIN_TIMEOUT_SEC,
    NIBBLER_MODEL_EXAMPLES,
    NIBBLER_REASONING_EFFORT_WIRE,
    NIBBLER_REASONING_EFFORTS,
    NIBBLER_REFERENCE_IMAGE_LABEL,
    NODE_TYPE_NIBBLER_INFERENCE,
    NibblerAnswer,
    NibblerInvocation,
    NibblerRequestError,
    NibblerResponseError,
    build_nibbler_invocation,
    is_nibbler_anomaly_mode,
    nibbler_http_error,
    normalize_api_key_file,
    parse_nibbler_response,
    resolve_nibbler_base_url,
    resolve_nibbler_reasoning_effort,
    resolve_nibbler_timeout,
    validate_api_key,
)


QWEN = "qwen4-35b-a3b-nibbler"
MISTRAL = "mistral-5-nano"
PROMPT = "Describe any visible defect on the part in one sentence."

#: Encoded frames: the media type of a picture is read from its first
#: bytes, so a JPEG and a PNG header are enough.
JPEG = b"\xff\xd8\xff\xe0" + b"input-frame"
OTHER_JPEG = b"\xff\xd8\xff\xe0" + b"reference-frame"
PNG = b"\x89PNG\r\n\x1a\n" + b"png-frame"

#: An obvious dummy value: no test may find it in a reason.
DUMMY_KEY = "dummy-nibbler-key-0123456789"

BODY_KEYS = ["model", "messages", "max_tokens", "temperature", "top_p",
             "stream", "reasoning_effort"]


def b64(data):
    return base64.b64encode(data).decode("ascii")


def picture(media_type, data):
    return {"type": "image_url", "image_url": {
        "url": "data:{0};base64,{1}".format(media_type, b64(data))}}


def text(value):
    return {"type": "text", "text": value}


def parameters(**overrides):
    """The 13 effective parameters of a ``nibbler_inference`` binding as
    the compiler emits them: the catalog defaults, with a prompt."""
    values = {
        "base_url": "http://127.0.0.1:8085/v1",
        "model": QWEN,
        "api_key_file": "",
        "prompt_template": PROMPT,
        "system_prompt": "",
        "anomaly_mode": False,
        "send_images": True,
        "max_image_dimension": None,
        "reasoning_effort": "high",
        "max_tokens": 1024,
        "temperature": 0.7,
        "top_p": 1.0,
        "timeout_s": 60,
    }
    values.update(overrides)
    return values


def invocation(**overrides):
    return build_nibbler_invocation(parameters(**overrides), PROMPT)


class RecordingDownscaler:
    """Records every call and returns a marker per port, so a test can
    tell the downscaled bytes from the frame it was given."""

    def __init__(self, result=None):
        self.calls = []
        self.result = result

    def __call__(self, data, max_dim, port):
        self.calls.append((data, max_dim, port))
        if self.result is not None:
            return self.result
        return b"\xff\xd8\xff\xe0" + ("small-" + port).encode("ascii")


def completion(content="ready", finish_reason="stop", model=QWEN,
               reasoning=None, usage=None, timings=None):
    """A chat completion in the shape the Qwen4-35B-A3B server returned
    on the laptop (probe 01 of the planning step): top-level keys
    ``choices``, ``created``, ``id``, ``model``, ``object``, ``timings``,
    ``usage``; message keys ``content``, ``role`` and, with thinking on,
    ``reasoning_content``."""
    message = {"role": "assistant", "content": content}
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    return {
        "id": "chatcmpl-stand-in",
        "object": "chat.completion",
        "created": 1766468801,
        "model": model,
        "choices": [{"index": 0, "message": message,
                     "finish_reason": finish_reason}],
        "usage": usage if usage is not None else {
            "prompt_tokens": 29, "completion_tokens": 34, "total_tokens": 63,
            "prompt_tokens_details": {"cached_tokens": 0}},
        "timings": timings if timings is not None else {
            "cache_n": 0, "draft_n": 27, "draft_n_accepted": 10,
            "predicted_ms": 135.3, "predicted_n": 34,
            "predicted_per_second": 251.2, "predicted_per_token_ms": 3.981,
            "prompt_ms": 44.3, "prompt_n": 29, "prompt_per_second": 655.1},
    }


# ---------------------------------------------------------------------------
# Defaults and limits
# ---------------------------------------------------------------------------

class TestPublishedConstants:
    def test_node_type_and_defaults(self):
        assert NODE_TYPE_NIBBLER_INFERENCE == "nibbler_inference"
        assert NIBBLER_DEFAULT_BASE_URL == "http://127.0.0.1:8085/v1"
        assert NIBBLER_DEFAULT_MODEL == QWEN
        assert NIBBLER_MODEL_EXAMPLES == (QWEN, MISTRAL)
        assert NIBBLER_BASE_URL_REGEX == r"^https?://[^\s/?#@]+(/[^\s?#]*)?$"
        assert NIBBLER_CHAT_COMPLETIONS_PATH == "/chat/completions"
        assert NIBBLER_GENERATION_PARAMETERS == (
            "max_tokens", "temperature", "top_p")

    def test_thinking_levels_and_their_wire_words(self):
        assert NIBBLER_REASONING_EFFORTS == ("off", "low", "high", "xhigh")
        assert NIBBLER_DEFAULT_REASONING_EFFORT == "high"
        assert NIBBLER_REASONING_EFFORT_WIRE == {
            "off": "none", "low": "low", "high": "high", "xhigh": "xhigh"}
        assert set(NIBBLER_REASONING_EFFORT_WIRE) == \
            set(NIBBLER_REASONING_EFFORTS)

    def test_picture_labels(self):
        assert NIBBLER_INPUT_IMAGE_LABEL == "Input image:"
        assert NIBBLER_REFERENCE_IMAGE_LABEL == "Reference image:"

    def test_timeouts_and_limits(self):
        assert (NIBBLER_DEFAULT_TIMEOUT_SEC, NIBBLER_MIN_TIMEOUT_SEC,
                NIBBLER_MAX_TIMEOUT_SEC, NIBBLER_CONNECT_TIMEOUT_SEC) == \
            (60, 1, 600, 5)
        assert NIBBLER_MAX_API_KEY_CHARS == 4096
        assert NIBBLER_MAX_ERROR_MESSAGE_CHARS == 300

    def test_the_default_address_is_one_the_resolver_and_pattern_accept(self):
        assert resolve_nibbler_base_url(NIBBLER_DEFAULT_BASE_URL) == \
            NIBBLER_DEFAULT_BASE_URL
        assert re.search(NIBBLER_BASE_URL_REGEX, NIBBLER_DEFAULT_BASE_URL)

    def test_errors_are_value_errors(self):
        assert issubclass(NibblerRequestError, ValueError)
        assert issubclass(NibblerResponseError, ValueError)


# ---------------------------------------------------------------------------
# Anomaly mode, and the node under the tuning rules
# ---------------------------------------------------------------------------

class TestAnomalyMode:
    @pytest.mark.parametrize("raw", [None, False, "false", " FALSE ", 0, ""])
    def test_off_when_absent_or_false(self, raw):
        assert is_nibbler_anomaly_mode(raw) is False

    @pytest.mark.parametrize("raw", [True, "true", " True ", 1])
    def test_on_when_truthy(self, raw):
        assert is_nibbler_anomaly_mode(raw) is True


class TestNotATunableNode:
    """The node under the tuning rules of ``anomaly_invocation``.

    Before Workflow Tuning covered the node, these three tests pinned
    that the rules did not know its type. They now pin the new answers:
    in anomaly mode the node is a Tunable_Node. The class and the tests
    keep their names, so that a run of this file can be compared case by
    case with a run of an earlier commit. The property tests of the rule
    are in ``test_nibbler_tunable_rule.py``.
    """

    def test_is_tunable_node_does_not_know_the_type(self):
        # Tunable in anomaly mode, and only then.
        assert is_tunable_node("nibbler_inference", True) is True
        assert is_tunable_node(NODE_TYPE_NIBBLER_INFERENCE, "true") is True
        assert is_tunable_node("nibbler_inference", False) is False
        assert is_tunable_node("nibbler_inference", None) is False
        # ``answer_format`` is ignored for this node type.
        assert is_tunable_node("nibbler_inference", True, "inspection") is True
        assert is_tunable_node(
            "nibbler_inference", None, "inspection") is False

    def test_is_anomaly_mode_does_not_know_the_type(self):
        assert is_anomaly_mode("nibbler_inference", True) is True
        assert is_anomaly_mode("nibbler_inference", None) is False

    def test_not_an_inspection_node_type(self):
        assert INSPECTION_NODE_TYPES == (
            "bedrock_inference", "llm_inference", "nibbler_inference")
        assert NODE_TYPE_NIBBLER_INFERENCE in INSPECTION_NODE_TYPES


# ---------------------------------------------------------------------------
# The address
# ---------------------------------------------------------------------------

INVALID_BASE_URL = ("invalid base_url {0!r}: expected http(s)://host[:port]/v1 "
                    "with no user name, query or fragment")


class TestResolveBaseUrl:
    @pytest.mark.parametrize("raw", [None, "", "   ", "\n\t"])
    def test_absent_or_blank_is_the_default(self, raw):
        assert resolve_nibbler_base_url(raw) == "http://127.0.0.1:8085/v1"

    @pytest.mark.parametrize("raw, expected", [
        ("http://127.0.0.1:8085/v1", "http://127.0.0.1:8085/v1"),
        ("http://127.0.0.1:8086/v1", "http://127.0.0.1:8086/v1"),
        ("http://192.0.2.50:8085/v1", "http://192.0.2.50:8085/v1"),
        ("https://nibbler.example/v1", "https://nibbler.example/v1"),
        ("http://[::1]:8085/v1", "http://[::1]:8085/v1"),
        ("http://localhost:8085/v1", "http://localhost:8085/v1"),
        # Surrounding white space and trailing slashes are removed.
        ("  http://127.0.0.1:8086/v1/ \n", "http://127.0.0.1:8086/v1"),
        ("http://127.0.0.1:8085/v1///", "http://127.0.0.1:8085/v1"),
        # No path: the request then gets the server's own 404.
        ("http://127.0.0.1:8085", "http://127.0.0.1:8085"),
        ("http://127.0.0.1:8085/", "http://127.0.0.1:8085"),
    ])
    def test_accepted(self, raw, expected):
        assert resolve_nibbler_base_url(raw) == expected

    @pytest.mark.parametrize("raw", [
        "127.0.0.1:8085/v1",            # no scheme
        "ftp://host/v1",                # another scheme
        "HTTP://127.0.0.1:8085/v1",     # the catalog pattern is lower case
        "http:///v1",                   # no host
        "http://:8085/v1",              # no host
        "http://",                      # no host
        "http://host:port/v1",          # a port that is not a number
        "http://host:99999/v1",         # a port out of range
        "http://[::1/v1",               # an unclosed IPv6 host
        "http:// host/v1",              # white space inside
        "http://host/v 1",
        "http://ho\tst/v1",
        "http://host/v1\x00",           # a control character
        "http://host/v1\x7f",
        8085,
        True,
    ])
    def test_refused(self, raw):
        with pytest.raises(NibblerRequestError) as caught:
            resolve_nibbler_base_url(raw)
        assert str(caught.value) == INVALID_BASE_URL.format(str(raw).strip())

    @pytest.mark.parametrize("raw, shown", [
        ("http://user:dummy-password@host/v1", "http://***@host/v1"),
        ("http://dummy-user@host/v1", "http://***@host/v1"),
        ("http://@host/v1", "http://***@host/v1"),
        ("http://host/v1?api_key=dummy-key", "http://host/v1?***"),
        ("http://host/v1?", "http://host/v1?***"),
        ("http://host/v1#dummy-fragment", "http://host/v1#***"),
        ("http://u:dummy-password@host:bad/v1?k=dummy-key#dummy",
         "http://***@host:bad/v1?***"),
        ("dummy-user:dummy-password@host/v1", "***@host/v1"),
        ("dummy-password@http://host/v1", "***@http://host/v1"),
    ])
    def test_refused_without_showing_user_info_query_or_fragment(
            self, raw, shown):
        with pytest.raises(NibblerRequestError) as caught:
            resolve_nibbler_base_url(raw)
        assert str(caught.value) == INVALID_BASE_URL.format(shown)
        assert "dummy" not in str(caught.value)
        # Nor does the parser's own message travel with the error.
        assert caught.value.__cause__ is None
        assert (caught.value.__context__ is None
                or caught.value.__suppress_context__)

    def test_an_at_sign_in_the_path_is_not_a_user_name(self):
        assert resolve_nibbler_base_url("http://host/v1/a@b") == \
            "http://host/v1/a@b"

    @given(st.one_of(st.text(max_size=60),
                     st.from_regex(NIBBLER_BASE_URL_REGEX)))
    def test_never_more_permissive_than_the_catalog_pattern(self, raw):
        """Every address the resolver accepts matches the catalog pattern,
        and the only way it fails is ``NibblerRequestError``."""
        try:
            resolved = resolve_nibbler_base_url(raw)
        except NibblerRequestError as error:
            assert str(error).startswith("invalid base_url ")
            return
        stripped = raw.strip()
        if not stripped:
            assert resolved == NIBBLER_DEFAULT_BASE_URL
            return
        assert resolved == stripped.rstrip("/")
        assert re.search(NIBBLER_BASE_URL_REGEX, stripped) is not None
        assert re.search(NIBBLER_BASE_URL_REGEX, resolved) is not None


# ---------------------------------------------------------------------------
# The token budget, the thinking level and the timeout
# ---------------------------------------------------------------------------

class TestThinkingAndBudgetDefaults:
    def test_the_node_thinks_high_with_a_budget_of_1024(self):
        assert NIBBLER_DEFAULT_REASONING_EFFORT == "high"
        assert nibbler_invocation.NIBBLER_DEFAULT_MAX_TOKENS == 1024


class TestResolveMaxTokens:
    def test_absent_is_the_default_without_a_notice(self):
        assert nibbler_invocation.resolve_nibbler_max_tokens(None) == \
            (1024, None)

    @pytest.mark.parametrize("raw, expected", [
        (1, 1), (256, 256), (1024, 1024), (4096, 4096), (512.0, 512)])
    def test_a_valid_value_is_kept(self, raw, expected):
        budget, notice = nibbler_invocation.resolve_nibbler_max_tokens(raw)
        assert (budget, notice) == (expected, None)
        assert type(budget) is int

    @pytest.mark.parametrize("raw", [
        0, -1, "256", "", 1.5, True, False, float("inf"), float("nan"),
        [512]])
    def test_anything_else_is_the_default_with_a_notice(self, raw):
        budget, notice = nibbler_invocation.resolve_nibbler_max_tokens(raw)
        assert budget == 1024
        assert notice == (
            "invalid max_tokens value {0!r} (expected an integral number "
            ">= 1); substituting the default of 1024 tokens".format(raw))


class TestResolveReasoningEffort:
    def test_absent_is_the_default_without_a_notice(self):
        assert resolve_nibbler_reasoning_effort(None) == ("high", None)

    @pytest.mark.parametrize("level", ["off", "low", "high", "xhigh"])
    def test_each_level_is_accepted(self, level):
        assert resolve_nibbler_reasoning_effort(level) == (level, None)

    @pytest.mark.parametrize("raw", [
        "", "none", "medium", "HIGH", " high ", 3, True, ["high"]])
    def test_anything_else_is_the_default_with_a_notice(self, raw):
        level, notice = resolve_nibbler_reasoning_effort(raw)
        assert level == "high"
        assert notice == (
            "invalid reasoning_effort value {0!r} (expected one of off, "
            "low, high, xhigh); substituting the default 'high'".format(raw))


class TestResolveTimeout:
    @pytest.mark.parametrize("raw", [
        None, "", "   ", "abc", "2.5", [], {}, True, False,
        float("inf"), float("-inf"), float("nan")])
    def test_absent_blank_or_invalid_is_the_default(self, raw):
        assert resolve_nibbler_timeout(raw) == 60

    @pytest.mark.parametrize("raw, expected", [
        (60, 60), (20, 20), ("30", 30), (" 45 ", 45), (2.7, 2),
        (1, 1), (600, 600)])
    def test_numbers_and_numeric_text(self, raw, expected):
        assert resolve_nibbler_timeout(raw) == expected

    @pytest.mark.parametrize("raw", [0, -4, "0", "-10"])
    def test_never_below_the_minimum(self, raw):
        assert resolve_nibbler_timeout(raw) == NIBBLER_MIN_TIMEOUT_SEC == 1

    @pytest.mark.parametrize("raw", [601, 10 ** 9, "86400"])
    def test_capped_at_the_maximum(self, raw):
        assert resolve_nibbler_timeout(raw) == NIBBLER_MAX_TIMEOUT_SEC == 600

    def test_the_result_is_always_an_int_within_the_bounds(self):
        for raw in (None, "x", 0, 1, 2.9, 59.99, "600", 601, True):
            seconds = resolve_nibbler_timeout(raw)
            assert type(seconds) is int
            assert 1 <= seconds <= 600

    @pytest.mark.parametrize("raw", [
        "abc", "2.5", [], {}, True, False,
        float("inf"), float("-inf"), float("nan")])
    def test_a_value_that_cannot_be_used_gives_one_notice(self, raw):
        notices = []

        assert resolve_nibbler_timeout(raw, notices.append) == 60

        assert notices == [
            "invalid timeout_s value {0!r} (expected a whole number of "
            "seconds from 1 to 600); substituting the default of "
            "60 s".format(raw)]

    @pytest.mark.parametrize("raw, expected", [
        (None, 60), ("", 60), ("   ", 60),
        (60, 60), ("30", 30), (" 45 ", 45), (2.7, 2),
        (0, 1), ("-10", 1), (601, 600), ("86400", 600)])
    def test_an_absent_blank_usable_or_clamped_value_gives_no_notice(
        self, raw, expected
    ):
        notices = []

        assert resolve_nibbler_timeout(
            raw, notice_sink=notices.append) == expected

        assert notices == []


# ---------------------------------------------------------------------------
# The key file and the key
# ---------------------------------------------------------------------------

class TestNormalizeApiKeyFile:
    @pytest.mark.parametrize("raw", [None, "", "   ", "\n"])
    def test_absent_or_blank_is_no_key_file(self, raw):
        assert normalize_api_key_file(raw) is None

    def test_a_path_is_kept_without_surrounding_white_space(self):
        assert normalize_api_key_file("/aws_dda/nibbler/api_key") == \
            "/aws_dda/nibbler/api_key"
        assert normalize_api_key_file("  /aws_dda/nibbler/api_key\n") == \
            "/aws_dda/nibbler/api_key"
        assert normalize_api_key_file("/aws_dda/my keys/api key") == \
            "/aws_dda/my keys/api key"


class TestValidateApiKey:
    def test_a_key_is_returned(self):
        assert validate_api_key(DUMMY_KEY) == DUMMY_KEY

    @pytest.mark.parametrize("content", [
        DUMMY_KEY + "\n", DUMMY_KEY + "\r\n", "  " + DUMMY_KEY + " \t\n",
        "\n" + DUMMY_KEY])
    def test_surrounding_white_space_is_stripped(self, content):
        assert validate_api_key(content) == DUMMY_KEY

    def test_printable_ascii_is_accepted_up_to_the_limit(self):
        every_printable = "".join(chr(code) for code in range(0x21, 0x7F))
        assert validate_api_key(every_printable) == every_printable
        assert validate_api_key("dummy key with spaces") == \
            "dummy key with spaces"
        longest = "k" * NIBBLER_MAX_API_KEY_CHARS
        assert validate_api_key(longest + "\n") == longest

    @pytest.mark.parametrize("content, rule", [
        ("", "the key is empty"),
        ("  \n\t ", "the key is empty"),
        (DUMMY_KEY + "x" * 4096, "the key is longer than 4096 characters"),
        (DUMMY_KEY + "\n" + DUMMY_KEY, "not printable ASCII"),
        (DUMMY_KEY + "\x00tail", "not printable ASCII"),
        ("dummy\tkey " + DUMMY_KEY, "not printable ASCII"),
        (DUMMY_KEY + "\x7f", "not printable ASCII"),
        ("\ufeff" + DUMMY_KEY, "not printable ASCII"),
        (DUMMY_KEY + "-cl\u00e9", "not printable ASCII"),
        (DUMMY_KEY.encode("ascii"), "the key is not text"),
        (None, "the key is not text"),
        (12345, "the key is not text"),
    ])
    def test_refused_with_the_rule_and_never_the_content(self, content, rule):
        with pytest.raises(NibblerRequestError) as caught:
            validate_api_key(content)
        message = str(caught.value)
        assert rule in message
        # The reason names the rule only: no part of the content.
        assert "dummy" not in message
        assert "0123456789" not in message
        assert "12345" not in message
        assert "dummy" not in repr(caught.value)

    def test_the_reasons_are_fixed_texts(self):
        reasons = set()
        for content in ("", "a\nb", "c\nd", "x" * 5000, "y" * 6000, b"z"):
            with pytest.raises(NibblerRequestError) as caught:
                validate_api_key(content)
            reasons.add(str(caught.value))
        assert reasons == {
            "the key is empty",
            "the key is longer than 4096 characters",
            "the key holds a character that is not printable ASCII, for "
            "example a control character, a line break or a byte order mark",
            "the key is not text",
        }


# ---------------------------------------------------------------------------
# The request
# ---------------------------------------------------------------------------

class TestRequestBody:
    def test_text_only(self):
        built = build_nibbler_invocation(parameters(), PROMPT)
        assert built.request_body() == {
            "model": QWEN,
            "messages": [{"role": "user", "content": PROMPT}],
            "max_tokens": 1024,
            "temperature": 0.7,
            "top_p": 1.0,
            "stream": False,
            "reasoning_effort": "high",
        }
        assert list(built.request_body()) == BODY_KEYS

    def test_one_picture_then_the_prompt(self):
        built = build_nibbler_invocation(parameters(), PROMPT, JPEG)
        assert built.request_body() == {
            "model": QWEN,
            "messages": [{"role": "user", "content": [
                picture("image/jpeg", JPEG),
                text(PROMPT),
            ]}],
            "max_tokens": 1024,
            "temperature": 0.7,
            "top_p": 1.0,
            "stream": False,
            "reasoning_effort": "high",
        }
        assert built.request_body()["messages"][0]["content"][0] == {
            "type": "image_url",
            "image_url": {"url": "data:image/jpeg;base64," + b64(JPEG)}}

    def test_picture_and_reference_are_labelled(self):
        built = build_nibbler_invocation(
            parameters(), PROMPT, JPEG, OTHER_JPEG)
        assert built.request_body() == {
            "model": QWEN,
            "messages": [{"role": "user", "content": [
                text("Input image:"),
                picture("image/jpeg", JPEG),
                text("Reference image:"),
                picture("image/jpeg", OTHER_JPEG),
                text(PROMPT),
            ]}],
            "max_tokens": 1024,
            "temperature": 0.7,
            "top_p": 1.0,
            "stream": False,
            "reasoning_effort": "high",
        }
        assert list(built.request_body()) == BODY_KEYS

    def test_a_system_prompt_is_the_first_message_verbatim(self):
        system = "  You are a meticulous visual quality inspector.\nAnswer {x}. "
        built = build_nibbler_invocation(
            parameters(system_prompt=system), PROMPT, JPEG)
        assert built.system_prompt == system
        assert built.request_body()["messages"] == [
            {"role": "system", "content": system},
            {"role": "user", "content": [
                picture("image/jpeg", JPEG), text(PROMPT)]},
        ]

    @pytest.mark.parametrize("system", [None, "", "   ", "\n\t"])
    def test_a_blank_system_prompt_sends_no_system_message(self, system):
        built = build_nibbler_invocation(
            parameters(system_prompt=system), PROMPT)
        assert built.system_prompt is None
        assert built.request_body()["messages"] == [
            {"role": "user", "content": PROMPT}]

    @pytest.mark.parametrize("level, wire", [
        ("off", "none"), ("low", "low"), ("high", "high"), ("xhigh", "xhigh")])
    def test_each_thinking_level_sends_its_wire_word(self, level, wire):
        built = build_nibbler_invocation(
            parameters(reasoning_effort=level), PROMPT)
        assert built.reasoning_effort == level
        assert built.request_body()["reasoning_effort"] == wire

    def test_a_binding_without_level_and_budget_thinks_high_with_1024(self):
        values = parameters()
        del values["reasoning_effort"]
        del values["max_tokens"]
        notices = []
        built = build_nibbler_invocation(
            values, PROMPT, notice_sink=notices.append)
        assert notices == []
        assert built.reasoning_effort == "high"
        assert built.generation["max_tokens"] == 1024
        body = built.request_body()
        assert body["reasoning_effort"] == "high"
        assert body["max_tokens"] == 1024

    def test_a_binding_with_thinking_off_still_sends_none(self):
        built = build_nibbler_invocation(
            parameters(reasoning_effort="off"), PROMPT)
        assert built.reasoning_effort == "off"
        body = built.request_body()
        assert body["reasoning_effort"] == "none"
        assert body["max_tokens"] == 1024

    @pytest.mark.parametrize("anomaly_mode", [True, "true", 1])
    def test_anomaly_mode_appends_the_verdict_instruction(self, anomaly_mode):
        system = "Inspect the part."
        built = build_nibbler_invocation(
            parameters(anomaly_mode=anomaly_mode, system_prompt=system),
            PROMPT, JPEG)
        expected = (PROMPT + "\n\n" + 'Respond with JSON: {"is_anomalous": '
                    'true|false, "confidence": 0..1}.')
        assert expected == (PROMPT + ANOMALY_INSTRUCTION_SEPARATOR
                            + BEDROCK_JSON_INSTRUCTION)
        assert built.anomaly_mode is True
        assert built.prompt == expected
        body = built.request_body()
        assert body["messages"] == [
            {"role": "system", "content": system},
            {"role": "user", "content": [
                picture("image/jpeg", JPEG), text(expected)]},
        ]
        # The verdict rides on the prompt: no response_format is sent.
        assert "response_format" not in body
        assert list(body) == BODY_KEYS

    @pytest.mark.parametrize("anomaly_mode", [None, False, "false", 0])
    def test_freeform_sends_the_rendered_prompt_unchanged(self, anomaly_mode):
        built = build_nibbler_invocation(
            parameters(anomaly_mode=anomaly_mode), PROMPT)
        assert built.anomaly_mode is False
        assert built.prompt == PROMPT
        assert built.request_body()["messages"][0]["content"] == PROMPT

    def test_png_bytes_are_sent_as_png(self):
        built = build_nibbler_invocation(parameters(), PROMPT, PNG, JPEG)
        assert (built.image_media_type, built.reference_media_type) == \
            ("image/png", "image/jpeg")
        assert built.request_body()["messages"][0]["content"] == [
            text("Input image:"),
            picture("image/png", PNG),
            text("Reference image:"),
            picture("image/jpeg", JPEG),
            text(PROMPT),
        ]
        swapped = build_nibbler_invocation(parameters(), PROMPT, JPEG, PNG)
        assert (swapped.image_media_type, swapped.reference_media_type) == \
            ("image/jpeg", "image/png")

    def test_anything_that_is_not_png_is_sent_as_jpeg(self):
        built = build_nibbler_invocation(parameters(), PROMPT, b"GIF89a-frame")
        assert built.image_media_type == "image/jpeg"

    @pytest.mark.parametrize("send_images", [False, "false", 0])
    def test_send_images_off_carries_no_picture(self, send_images):
        downscaler = RecordingDownscaler()
        built = build_nibbler_invocation(
            parameters(send_images=send_images, max_image_dimension=640),
            PROMPT, JPEG, OTHER_JPEG, downscaler=downscaler)
        assert built.image_b64 is None and built.reference_b64 is None
        assert built.image_media_type is None
        assert built.reference_media_type is None
        assert downscaler.calls == []
        assert built.request_body() == {
            "model": QWEN,
            "messages": [{"role": "user", "content": PROMPT}],
            "max_tokens": 1024,
            "temperature": 0.7,
            "top_p": 1.0,
            "stream": False,
            "reasoning_effort": "high",
        }

    @pytest.mark.parametrize("send_images", [None, "", True, "true"])
    def test_send_images_is_on_by_default(self, send_images):
        built = build_nibbler_invocation(
            parameters(send_images=send_images), PROMPT, JPEG)
        assert built.image_b64 == b64(JPEG)

    def test_a_reference_without_an_input_frame_is_not_sent(self):
        downscaler = RecordingDownscaler()
        built = build_nibbler_invocation(
            parameters(max_image_dimension=640), PROMPT, None, OTHER_JPEG,
            downscaler=downscaler)
        assert built.image_b64 is None and built.reference_b64 is None
        assert built.reference_media_type is None
        assert downscaler.calls == []
        assert built.request_body()["messages"] == [
            {"role": "user", "content": PROMPT}]

    def test_a_directly_built_invocation_sends_no_lone_reference(self):
        lone = NibblerInvocation(
            base_url="http://127.0.0.1:8085/v1", model=QWEN, prompt=PROMPT,
            reference_b64=b64(OTHER_JPEG), reference_media_type="image/jpeg")
        assert lone.request_body() == {
            "model": QWEN,
            "messages": [{"role": "user", "content": PROMPT}],
            "stream": False,
            "reasoning_effort": "high",
        }

    def test_generation_settings_of_the_node_reach_the_body(self):
        body = build_nibbler_invocation(
            parameters(max_tokens=512, temperature=0.2, top_p=0.9),
            PROMPT).request_body()
        assert (body["max_tokens"], body["temperature"], body["top_p"]) == \
            (512, 0.2, 0.9)

    def test_absent_temperature_and_top_p_are_left_out(self):
        built = build_nibbler_invocation(
            {"prompt_template": PROMPT, "temperature": None}, PROMPT)
        assert built.generation == {"max_tokens": 1024}
        assert built.request_body() == {
            "model": QWEN,
            "messages": [{"role": "user", "content": PROMPT}],
            "max_tokens": 1024,
            "stream": False,
            "reasoning_effort": "high",
        }

    @pytest.mark.parametrize("raw", [0, -1, "256", 1.5, True])
    def test_an_invalid_max_tokens_generates_with_the_default(self, raw):
        notices = []
        built = build_nibbler_invocation(
            parameters(max_tokens=raw), PROMPT, notice_sink=notices.append)
        assert built.request_body()["max_tokens"] == 1024
        assert len(notices) == 1 and "invalid max_tokens value" in notices[0]

    def test_the_body_is_json_and_freshly_built_each_call(self):
        built = build_nibbler_invocation(
            parameters(system_prompt="s"), PROMPT, JPEG, PNG)
        first, second = built.request_body(), built.request_body()
        assert first == second and first is not second
        assert first["messages"] is not second["messages"]
        assert json.loads(json.dumps(first)) == first

    def test_the_builder_never_mutates_the_parameters(self):
        values = parameters(anomaly_mode=True, max_tokens=0,
                            reasoning_effort="loud", max_image_dimension=640)
        before = dict(values)
        build_nibbler_invocation(values, PROMPT, JPEG, PNG,
                                 downscaler=RecordingDownscaler())
        assert values == before

    def test_an_empty_prompt_is_an_empty_string(self):
        assert build_nibbler_invocation(parameters(), None).prompt == ""
        assert build_nibbler_invocation(
            parameters(anomaly_mode=True), "").prompt == \
            ANOMALY_INSTRUCTION_SEPARATOR + BEDROCK_JSON_INSTRUCTION


class TestAddressAndModelOfTheInvocation:
    def test_url_is_the_chat_completions_endpoint(self):
        assert invocation().url() == \
            "http://127.0.0.1:8085/v1/chat/completions"
        assert invocation(base_url=" http://192.0.2.50:8086/v1/ ").url() == \
            "http://192.0.2.50:8086/v1/chat/completions"

    @pytest.mark.parametrize("raw", [None, "", "  "])
    def test_absent_or_blank_address_and_model_are_the_defaults(self, raw):
        built = invocation(base_url=raw, model=raw)
        assert built.base_url == NIBBLER_DEFAULT_BASE_URL
        assert built.model == NIBBLER_DEFAULT_MODEL
        assert built.request_body()["model"] == QWEN

    def test_the_model_name_is_sent_without_surrounding_white_space(self):
        built = invocation(model="  mistral-5-nano\n")
        assert built.model == MISTRAL
        assert built.request_body()["model"] == MISTRAL

    def test_an_unusable_address_fails_before_anything_else(self):
        downscaler = RecordingDownscaler()
        notices = []
        with pytest.raises(NibblerRequestError) as caught:
            build_nibbler_invocation(
                parameters(base_url="127.0.0.1:8085/v1", max_tokens=0,
                           max_image_dimension=640),
                PROMPT, JPEG, downscaler=downscaler,
                notice_sink=notices.append)
        assert "invalid base_url '127.0.0.1:8085/v1'" in str(caught.value)
        assert downscaler.calls == [] and notices == []

    def test_defaults_of_a_directly_built_invocation(self):
        bare = NibblerInvocation(
            base_url="http://127.0.0.1:8085/v1", model=QWEN, prompt=PROMPT)
        assert bare.generation == {}
        assert bare.image_b64 is None and bare.reference_b64 is None
        assert bare.system_prompt is None
        assert bare.reasoning_effort == "high"
        assert bare.anomaly_mode is False
        with pytest.raises(dataclasses.FrozenInstanceError):
            bare.model = MISTRAL


class TestDownscaling:
    def test_the_downscaler_is_called_once_per_port_before_encoding(self):
        downscaler = RecordingDownscaler()
        built = build_nibbler_invocation(
            parameters(max_image_dimension=640), PROMPT, JPEG, OTHER_JPEG,
            downscaler=downscaler)
        assert downscaler.calls == [
            (JPEG, 640, "in"), (OTHER_JPEG, 640, "reference")]
        assert built.image_b64 == b64(b"\xff\xd8\xff\xe0small-in")
        assert built.reference_b64 == b64(b"\xff\xd8\xff\xe0small-reference")

    def test_the_media_type_is_read_from_the_bytes_that_are_sent(self):
        # A PNG frame re-encoded by the downscaler leaves as what it became.
        built = build_nibbler_invocation(
            parameters(max_image_dimension=640), PROMPT, PNG,
            downscaler=RecordingDownscaler())
        assert built.image_media_type == "image/jpeg"
        to_png = build_nibbler_invocation(
            parameters(max_image_dimension=640), PROMPT, JPEG,
            downscaler=RecordingDownscaler(result=PNG))
        assert to_png.image_media_type == "image/png"
        assert to_png.image_b64 == b64(PNG)

    def test_only_the_input_port_when_no_reference_is_fed(self):
        downscaler = RecordingDownscaler()
        build_nibbler_invocation(
            parameters(max_image_dimension=1024), PROMPT, JPEG,
            downscaler=downscaler)
        assert downscaler.calls == [(JPEG, 1024, "in")]

    def test_unconfigured_dimension_sends_the_frames_unmodified(self):
        downscaler = RecordingDownscaler()
        built = build_nibbler_invocation(
            parameters(), PROMPT, JPEG, OTHER_JPEG, downscaler=downscaler)
        assert downscaler.calls == []
        assert (built.image_b64, built.reference_b64) == \
            (b64(JPEG), b64(OTHER_JPEG))

    def test_without_a_downscaler_the_frames_are_sent_unmodified(self):
        built = build_nibbler_invocation(
            parameters(max_image_dimension=640), PROMPT, JPEG, OTHER_JPEG)
        assert (built.image_b64, built.reference_b64) == \
            (b64(JPEG), b64(OTHER_JPEG))

    @pytest.mark.parametrize("raw", [0, -5, "640", 1.5, True])
    def test_an_invalid_dimension_means_no_downscaling(self, raw):
        downscaler = RecordingDownscaler()
        notices = []
        built = build_nibbler_invocation(
            parameters(max_image_dimension=raw), PROMPT, JPEG,
            downscaler=downscaler, notice_sink=notices.append)
        assert downscaler.calls == []
        assert built.image_b64 == b64(JPEG)
        assert len(notices) == 1
        assert "invalid max_image_dimension value" in notices[0]


class TestNotices:
    def test_order_is_dimension_then_budget_then_thinking_level(self):
        notices = []
        built = build_nibbler_invocation(
            parameters(max_image_dimension=0, max_tokens=0,
                       reasoning_effort="loud"),
            PROMPT, JPEG, notice_sink=notices.append)
        assert len(notices) == 3
        assert "invalid max_image_dimension value 0" in notices[0]
        assert "invalid max_tokens value 0" in notices[1]
        assert "invalid reasoning_effort value 'loud'" in notices[2]
        assert built.generation["max_tokens"] == 1024
        assert built.reasoning_effort == "high"

    def test_valid_settings_report_nothing(self):
        notices = []
        build_nibbler_invocation(
            parameters(max_image_dimension=640, reasoning_effort="high"),
            PROMPT, JPEG, notice_sink=notices.append)
        assert notices == []

    def test_the_sink_is_optional(self):
        built = build_nibbler_invocation(
            parameters(max_image_dimension=0, max_tokens=0,
                       reasoning_effort="loud"), PROMPT)
        assert built.request_body()["max_tokens"] == 1024


# ---------------------------------------------------------------------------
# The answer
# ---------------------------------------------------------------------------

class TestParseResponse:
    def test_the_measured_answer_shape(self):
        answer = parse_nibbler_response(
            completion("ready", reasoning="The user wants one word."),
            invocation(reasoning_effort="high"))
        assert isinstance(answer, NibblerAnswer)
        assert answer == NibblerAnswer(
            text="ready",
            model=QWEN,
            finish_reason="stop",
            generation_metrics={
                "prompt_tokens": 29,
                "output_tokens": 34,
                "prefill_ms": 44.3,
                "decode_ms": 135.3,
                "truncated": False,
            },
        )
        assert list(answer.generation_metrics) == [
            "prompt_tokens", "output_tokens", "prefill_ms", "decode_ms",
            "truncated"]

    def test_the_reasoning_is_never_part_of_the_answer(self):
        answer = parse_nibbler_response(
            completion("391", reasoning="17 times 23 is 391."), invocation())
        assert answer.text == "391"
        assert "17 times 23" not in repr(answer)

    def test_a_verdict_answer_is_returned_as_text(self):
        # Probe 09: anomaly-style prompt with a picture, thinking off.
        verdict = '{"is_anomalous": true, "confidence": 0.98}'
        answer = parse_nibbler_response(
            completion(verdict,
                       usage={"prompt_tokens": 131, "completion_tokens": 18,
                              "total_tokens": 149},
                       timings={"predicted_ms": 107.2, "prompt_ms": 86.0}),
            invocation(anomaly_mode=True))
        assert answer.text == verdict
        assert parse_verdict(answer.text) == {
            "is_anomalous": True, "confidence": 0.98}
        assert answer.generation_metrics == {
            "prompt_tokens": 131, "output_tokens": 18,
            "prefill_ms": 86.0, "decode_ms": 107.2, "truncated": False}

    def test_an_answer_without_a_verdict_is_still_an_answer(self):
        # Anomaly mode and no verdict: the caller's verdict parser gives
        # the reason, and the text stays available to be kept with it.
        answer = parse_nibbler_response(
            completion("The part looks fine."), invocation(anomaly_mode=True))
        assert answer.text == "The part looks fine."
        with pytest.raises(ValueError):
            parse_verdict(answer.text)

    @pytest.mark.parametrize("finish_reason", ["stop", "tool_calls", None])
    def test_a_null_content_is_an_empty_answer(self, finish_reason):
        answer = parse_nibbler_response(
            completion(None, finish_reason=finish_reason), invocation())
        assert answer.text == ""
        assert answer.finish_reason == finish_reason

    def test_an_empty_string_content_is_an_empty_answer(self):
        assert parse_nibbler_response(completion(""), invocation()).text == ""

    def test_a_truncated_answer_is_an_answer_marked_truncated(self):
        answer = parse_nibbler_response(
            completion("The part shows a", finish_reason="length"),
            invocation())
        assert answer.text == "The part shows a"
        assert answer.finish_reason == "length"
        assert answer.generation_metrics["truncated"] is True

    @pytest.mark.parametrize("content", [None, ""])
    def test_tokens_used_up_before_the_answer_began(self, content):
        # Probe 12: max_tokens 8 with thinking on, content null, length.
        payload = completion(
            content, finish_reason="length", reasoning="Let me think about",
            usage={"prompt_tokens": 33, "completion_tokens": 8,
                   "total_tokens": 41})
        with pytest.raises(NibblerResponseError) as caught:
            parse_nibbler_response(
                payload, invocation(max_tokens=8, reasoning_effort="high"))
        assert str(caught.value) == (
            "max_tokens 8 was used up before the answer began "
            "(reasoning_effort high); raise max_tokens or lower "
            "reasoning_effort")

    def test_another_served_model(self):
        with pytest.raises(NibblerResponseError) as caught:
            parse_nibbler_response(
                completion("ready", model=MISTRAL),
                invocation(base_url="http://127.0.0.1:8086/v1"))
        assert str(caught.value) == (
            "the server at http://127.0.0.1:8086/v1 answered for model "
            "'mistral-5-nano', not the configured 'qwen4-35b-a3b-nibbler'")

    @pytest.mark.parametrize("payload", [
        # Another model and no usable answer: the model is the reason.
        {"model": MISTRAL},
        {"model": MISTRAL, "choices": []},
        completion(None, finish_reason="length", model=MISTRAL),
    ])
    def test_the_model_check_comes_first(self, payload):
        with pytest.raises(NibblerResponseError) as caught:
            parse_nibbler_response(payload, invocation())
        assert "answered for model 'mistral-5-nano'" in str(caught.value)

    def test_the_configured_model_is_compared_as_it_is_sent(self):
        answer = parse_nibbler_response(
            completion("ok", model=MISTRAL),
            invocation(model=" mistral-5-nano "))
        assert answer.model == MISTRAL

    @pytest.mark.parametrize("served", [None, "", "  ", 7, ["x"]])
    def test_an_answer_that_names_no_model_is_not_checked(self, served):
        payload = completion("ok")
        payload["model"] = served
        assert parse_nibbler_response(payload, invocation()).model is None
        del payload["model"]
        assert parse_nibbler_response(payload, invocation()).model is None

    def test_a_long_reported_model_name_is_cut_in_the_reason(self):
        with pytest.raises(NibblerResponseError) as caught:
            parse_nibbler_response(
                completion("ok", model="m" * 5000), invocation())
        assert len(str(caught.value)) < 500

    @pytest.mark.parametrize("payload", [
        None, [], "ready", 5, True, {},
        {"choices": []},
        {"choices": "ready"},
        {"choices": [5]},
        {"choices": [{}]},
        {"choices": [{"message": "ready"}]},
        {"choices": [{"message": None}]},
        {"choices": [{"message": {"content": 5}}]},
        {"choices": [{"message": {"content": [{"type": "text"}]}}]},
        {"error": {"message": "not found"}},
        {"model": QWEN, "object": "list", "data": []},
    ])
    def test_not_a_chat_completion(self, payload):
        with pytest.raises(NibblerResponseError) as caught:
            parse_nibbler_response(payload, invocation())
        assert str(caught.value) == \
            "the Nibbler server's answer is not a chat completion"

    def test_the_smallest_chat_completion(self):
        answer = parse_nibbler_response(
            {"choices": [{"message": {"content": "ok"}}]}, invocation())
        assert answer == NibblerAnswer("ok", None, None, None)


class TestGenerationMetrics:
    def metrics(self, **changes):
        payload = completion("ok")
        payload.update(changes)
        return parse_nibbler_response(payload, invocation()).generation_metrics

    def test_a_missing_field_is_left_out(self):
        assert self.metrics(usage={"completion_tokens": 2}) == {
            "output_tokens": 2, "prefill_ms": 44.3, "decode_ms": 135.3,
            "truncated": False}
        assert self.metrics(timings={"prompt_ms": 47.0}) == {
            "prompt_tokens": 29, "output_tokens": 34, "prefill_ms": 47.0,
            "truncated": False}

    def test_whole_sections_may_be_missing(self):
        payload = completion("ok")
        del payload["usage"]
        del payload["timings"]
        assert parse_nibbler_response(
            payload, invocation()).generation_metrics == {"truncated": False}
        payload["choices"][0].pop("finish_reason")
        assert parse_nibbler_response(
            payload, invocation()).generation_metrics is None

    @pytest.mark.parametrize("usage, timings", [
        ("29 tokens", "fast"),
        ([29, 34], [44.3]),
        (29, 44.3),
        (None, None),
        ({"prompt_tokens": "29", "completion_tokens": None},
         {"prompt_ms": "44.3", "predicted_ms": None}),
        ({"prompt_tokens": True, "completion_tokens": -1},
         {"prompt_ms": False, "predicted_ms": -0.5}),
        ({"prompt_tokens": 29.5, "completion_tokens": [34]},
         {"prompt_ms": float("nan"), "predicted_ms": float("inf")}),
    ])
    def test_nothing_unusable_is_recorded_and_nothing_fails(
            self, usage, timings):
        assert self.metrics(usage=usage, timings=timings) == {
            "truncated": False}

    def test_whole_number_timings_are_kept_as_reported(self):
        assert self.metrics(timings={"prompt_ms": 49, "predicted_ms": 0}) == {
            "prompt_tokens": 29, "output_tokens": 34, "prefill_ms": 49,
            "decode_ms": 0, "truncated": False}


class TestHttpError:
    def reason(self, status, body, **overrides):
        return nibbler_http_error(status, body, invocation(**overrides))

    def test_the_servers_message_is_the_detail(self):
        # Probe 13: the path without /v1.
        assert self.reason(404, b'{"error": {"message": "not found"}}',
                           base_url="http://127.0.0.1:8085") == (
            "Nibbler server at http://127.0.0.1:8085 returned HTTP 404 for "
            "model 'qwen4-35b-a3b-nibbler': not found")

    @pytest.mark.parametrize("status, body, message", [
        # Probe 14: response_format json_object.
        (400, {"error": {"type": "invalid_request_error", "message":
               "response_format: only {\"type\": \"text\"} is served; this "
               "server has no grammar for JSON output"}},
         "response_format: only {\"type\": \"text\"} is served; this server "
         "has no grammar for JSON output"),
        # Probe 11: a blank model name.
        (404, {"error": {"type": "invalid_request_error", "param": None,
                         "code": "model_not_found", "message":
                         "model: send the name of a served model "
                         "(qwen4-35b-a3b-nibbler)"}},
         "model: send the name of a served model (qwen4-35b-a3b-nibbler)"),
        # A server with a key and a request without one.
        (401, {"error": {"type": "authentication_error",
                         "message": "missing or wrong API key"}},
         "missing or wrong API key"),
        (500, {"error": "the model crashed"}, "the model crashed"),
    ])
    def test_measured_error_bodies(self, status, body, message):
        assert self.reason(status, json.dumps(body).encode("utf-8")) == (
            "Nibbler server at http://127.0.0.1:8085/v1 returned HTTP {0} "
            "for model 'qwen4-35b-a3b-nibbler': {1}".format(status, message))

    @pytest.mark.parametrize("body, detail", [
        (b"<html>\n  <body>Bad   Gateway</body>\n</html>\n",
         "<html> <body>Bad Gateway</body> </html>"),
        ("upstream timed out", "upstream timed out"),
        (b'{"detail": "no error key"}', '{"detail": "no error key"}'),
        (b'{"error": {"code": 7}}', '{"error": {"code": 7}}'),
        (b'{"error": {"message": "  "}}', '{"error": {"message": " "}}'),
        (b'["not", "an", "object"]', '["not", "an", "object"]'),
        (bytearray(b"plain bytes"), "plain bytes"),
    ])
    def test_otherwise_the_body_is_the_detail(self, body, detail):
        assert self.reason(502, body) == (
            "Nibbler server at http://127.0.0.1:8085/v1 returned HTTP 502 "
            "for model 'qwen4-35b-a3b-nibbler': " + detail)

    @pytest.mark.parametrize("body", [None, b"", "", b"  \n"])
    def test_an_empty_body(self, body):
        assert self.reason(503, body).endswith(
            "returned HTTP 503 for model 'qwen4-35b-a3b-nibbler': "
            "(empty body)")

    def test_the_detail_is_at_most_300_characters(self):
        prefix = ("Nibbler server at http://127.0.0.1:8085/v1 returned HTTP "
                  "500 for model 'qwen4-35b-a3b-nibbler': ")
        long_message = json.dumps({"error": {"message": "x" * 5000}})
        for body in (long_message, b"y" * 5000):
            reason = self.reason(500, body)
            assert reason.startswith(prefix)
            detail = reason[len(prefix):]
            assert len(detail) == NIBBLER_MAX_ERROR_MESSAGE_CHARS == 300
            assert detail.endswith("...")
        exact = self.reason(500, "z" * 300)
        assert exact == prefix + "z" * 300

    @pytest.mark.parametrize("body", [
        b"\xff\xfe\x00 not utf-8 \x80",
        "[" * 100000,
        b'{"error": {"message": ["a", "list"]}}',
        12345,
    ])
    def test_it_never_raises(self, body):
        reason = self.reason(500, body)
        assert "returned HTTP 500" in reason

    def test_the_model_is_the_one_that_was_sent(self):
        assert "for model 'mistral-5-nano': not found" in self.reason(
            404, b'{"error": {"message": "not found"}}', model=MISTRAL)


# ---------------------------------------------------------------------------
# The module itself
# ---------------------------------------------------------------------------

class TestPureModule:
    """The module imports the standard library and ``.anomaly_invocation``
    only: the device ships it without the rest of the engine."""

    ALLOWED_TOP_LEVEL = {"base64", "json", "math", "dataclasses", "typing",
                         "urllib"}

    def _tree(self):
        path = nibbler_invocation.__file__
        assert os.path.basename(path) == "nibbler_invocation.py"
        with open(path, encoding="utf-8") as handle:
            source = handle.read()
        # Python 3.9 is the oldest interpreter that runs the module.
        return ast.parse(source, feature_version=(3, 9))

    def test_imports(self):
        relative = []
        for node in ast.walk(self._tree()):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] in self.ALLOWED_TOP_LEVEL, \
                        alias.name
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    relative.append((node.level, node.module))
                else:
                    assert node.module.split(".")[0] in \
                        self.ALLOWED_TOP_LEVEL, node.module
        assert relative == [(1, "anomaly_invocation")]

    def test_no_io_and_no_logging(self):
        names = {node.id for node in ast.walk(self._tree())
                 if isinstance(node, ast.Name)}
        assert not names & {"open", "print", "logging", "logger", "os",
                            "socket", "input", "exec", "eval"}
