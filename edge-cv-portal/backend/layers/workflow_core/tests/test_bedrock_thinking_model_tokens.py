"""``bedrock_inference`` max tokens for a model that thinks by default.

Claude Opus 5.5 thinks before every answer, cannot be told not to (it
refuses ``thinking`` type ``disabled``), and its thinking counts toward
``maxTokens``. With the node default of 256, or the 600 a workflow carried,
the response ended inside the thinking or inside the JSON answer: the device
received an empty answer or cut-off JSON ("Unterminated string ...") and the
anomaly-mode run failed. Claude Opus 5 thinks by default too, and at 256 its
response ended the same way. The Invocation_Builder therefore sends such a
model at least :data:`THINKING_MODEL_MIN_MAX_TOKENS`.

Pinned here:
- ``request_max_tokens``: the floor for each model id, its inference
  profiles (``us.``, ``global.`` ...) and their ARNs; a configured value
  above the floor unchanged; every other model, an application inference
  profile ARN and a non-string model unchanged;
- the Invocation_Builder: an Opus 5 or Opus 5.5 node's request carries the
  floor in every format (anomaly, freeform, inspection), and on Opus 5 with
  thinking turned off as well; any other model's request is byte for byte
  what it was.
"""
import pytest
from hypothesis import given
from hypothesis import strategies as st

from workflow_core.anomaly_invocation import (
    ANSWER_FORMAT_INSPECTION,
    DEFAULT_MAX_TOKENS,
    THINKING_MODEL_MIN_MAX_TOKENS,
    build_bedrock_invocation,
    request_max_tokens,
)

FLOOR = THINKING_MODEL_MIN_MAX_TOKENS["anthropic.claude-opus-5-5"]
IMAGE = b"\xff\xd8\xff\xe0frame"
ACCOUNT = "123456789012"
PROFILES = f"arn:aws:bedrock:us-west-2:{ACCOUNT}"
THINKING_OFF = '{"thinking": {"type": "disabled"}}'


def test_the_floor_is_the_node_parameters_largest_value():
    assert FLOOR == 4096


def test_the_models_that_have_a_floor():
    assert THINKING_MODEL_MIN_MAX_TOKENS == {
        "anthropic.claude-opus-5": FLOOR,
        "anthropic.claude-opus-5-5": FLOOR,
    }


@pytest.mark.parametrize("model", [
    "anthropic.claude-opus-5-5",
    "us.anthropic.claude-opus-5-5",
    "global.anthropic.claude-opus-5-5",
    "eu.anthropic.claude-opus-5-5",
    " us.anthropic.claude-opus-5-5 ",
    f"{PROFILES}:inference-profile/us.anthropic.claude-opus-5-5",
    "arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-opus-5-5",
])
@pytest.mark.parametrize("configured", [1, 256, 600, FLOOR - 1])
def test_an_opus_5_5_request_gets_the_floor(model, configured):
    assert request_max_tokens(model, configured) == FLOOR


@pytest.mark.parametrize("model", [
    "anthropic.claude-opus-5",
    "us.anthropic.claude-opus-5",
    "global.anthropic.claude-opus-5",
    "eu.anthropic.claude-opus-5",
    " us.anthropic.claude-opus-5 ",
    f"{PROFILES}:inference-profile/us.anthropic.claude-opus-5",
    "arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-opus-5",
])
@pytest.mark.parametrize("configured", [1, 256, 600, FLOOR - 1])
def test_an_opus_5_request_gets_the_floor(model, configured):
    assert request_max_tokens(model, configured) == FLOOR


@pytest.mark.parametrize("model", [
    "global.anthropic.claude-opus-5",
    "global.anthropic.claude-opus-5-5",
])
@pytest.mark.parametrize("configured", [FLOOR, FLOOR + 1, 128000])
def test_a_larger_configured_value_is_kept(model, configured):
    assert request_max_tokens(model, configured) == configured


@pytest.mark.parametrize("model", [
    "us.amazon.nova-lite-v1:0",
    "us.amazon.nova-pro-v1:0",
    "us.anthropic.claude-sonnet-5-5",
    "us.anthropic.claude-opus-4-8",
    # A model id is matched whole: an id that only begins like one is another model.
    "anthropic.claude-opus-5-5-preview",
    "anthropic.claude-opus-5-preview",
    "us.anthropic.claude-opus-5-1",
    "qwen.qwen3-vl-235b-a22b",
    f"{PROFILES}:application-inference-profile/a1b2c3d4e5f6",
    "",
    None,
    42,
])
def test_other_models_keep_the_configured_value(model):
    assert request_max_tokens(model, 256) == 256


@given(configured=st.integers(min_value=1, max_value=200000))
def test_the_result_is_never_below_the_configured_value(configured):
    for model in ("us.anthropic.claude-opus-5-5", "us.anthropic.claude-opus-5",
                  "us.amazon.nova-lite-v1:0"):
        assert request_max_tokens(model, configured) >= configured


@pytest.mark.parametrize("model", [
    "us.anthropic.claude-opus-5",
    "us.anthropic.claude-opus-5-5",
])
@pytest.mark.parametrize("parameters", [
    {"anomaly_mode": True},
    {"anomaly_mode": False},
    {"answer_format": ANSWER_FORMAT_INSPECTION},
    {"anomaly_mode": True, "max_tokens": 600},
])
def test_the_builder_sends_a_thinking_model_node_the_floor(model, parameters):
    invocation = build_bedrock_invocation(
        {"model": model, "prompt": "Inspect the part.", **parameters},
        IMAGE)
    assert invocation.max_tokens == FLOOR
    assert invocation.converse_kwargs()["inferenceConfig"] == {"maxTokens": FLOOR}


def test_an_opus_5_request_with_thinking_turned_off_carries_the_floor_too():
    # maxTokens is a limit: with thinking off the model writes its answer and
    # ends its turn, so the floor changes nothing in what it answers.
    invocation = build_bedrock_invocation(
        {"model": "us.anthropic.claude-opus-5", "prompt": "Inspect the part.",
         "anomaly_mode": True, "additional_model_request_fields": THINKING_OFF},
        IMAGE)
    kwargs = invocation.converse_kwargs()
    assert kwargs["inferenceConfig"] == {"maxTokens": FLOOR}
    assert kwargs["additionalModelRequestFields"] == {"thinking": {"type": "disabled"}}


@pytest.mark.parametrize("parameters, expected", [
    ({}, DEFAULT_MAX_TOKENS),
    ({"max_tokens": 600}, 600),
    ({"max_tokens": "512"}, 512),
])
def test_the_builder_leaves_other_models_unchanged(parameters, expected):
    invocation = build_bedrock_invocation(
        {"model": "us.amazon.nova-pro-v1:0", "prompt": "Inspect the part.", **parameters},
        IMAGE)
    assert invocation.max_tokens == expected
    assert invocation.converse_kwargs()["inferenceConfig"] == {"maxTokens": expected}


def test_the_default_model_is_unchanged():
    invocation = build_bedrock_invocation({"prompt": "Inspect the part."}, IMAGE)
    assert invocation.max_tokens == DEFAULT_MAX_TOKENS
