"""``bedrock_inference`` max tokens for a model that always thinks.

Claude Opus 5.5 thinks before every answer, cannot be told not to (it
refuses ``thinking`` type ``disabled``), and its thinking counts toward
``maxTokens``. With the node default of 256, or the 600 a workflow carried,
the response ended inside the thinking or inside the JSON answer: the device
received an empty answer or cut-off JSON ("Unterminated string ...") and the
anomaly-mode run failed. The Invocation_Builder therefore sends such a
model at least :data:`THINKING_MODEL_MIN_MAX_TOKENS`.

Pinned here:
- ``request_max_tokens``: the floor for the model id, its inference profiles
  (``us.``, ``global.`` ...) and their ARNs; a configured value above the
  floor unchanged; every other model, an application inference profile ARN
  and a non-string model unchanged;
- the Invocation_Builder: an Opus 5.5 node's request carries the floor in
  every format (anomaly, freeform, inspection); any other model's request is
  byte for byte what it was.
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


def test_the_floor_is_the_node_parameters_largest_value():
    assert FLOOR == 4096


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


@pytest.mark.parametrize("configured", [FLOOR, FLOOR + 1, 128000])
def test_a_larger_configured_value_is_kept(configured):
    assert request_max_tokens("global.anthropic.claude-opus-5-5", configured) == configured


@pytest.mark.parametrize("model", [
    "us.amazon.nova-lite-v1:0",
    "us.amazon.nova-pro-v1:0",
    "us.anthropic.claude-sonnet-5-5",
    "anthropic.claude-opus-5-5-preview",
    "us.anthropic.claude-opus-5",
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
    for model in ("us.anthropic.claude-opus-5-5", "us.amazon.nova-lite-v1:0"):
        assert request_max_tokens(model, configured) >= configured


@pytest.mark.parametrize("parameters", [
    {"anomaly_mode": True},
    {"anomaly_mode": False},
    {"answer_format": ANSWER_FORMAT_INSPECTION},
    {"anomaly_mode": True, "max_tokens": 600},
])
def test_the_builder_sends_an_opus_5_5_node_the_floor(parameters):
    invocation = build_bedrock_invocation(
        {"model": "us.anthropic.claude-opus-5-5", "prompt": "Inspect the part.", **parameters},
        IMAGE)
    assert invocation.max_tokens == FLOOR
    assert invocation.converse_kwargs()["inferenceConfig"] == {"maxTokens": FLOOR}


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
