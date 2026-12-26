"""Tests of the tuning rule and of the Prompt_Set fingerprint of a
``nibbler_inference`` node (spec nibbler-workflow-tuning, tasks 2.3 and
2.6).

Covered:

- **Property 1: One tunable classification, three node types.** A
  ``nibbler_inference`` node is a Tunable_Node exactly in anomaly mode,
  whatever its ``answer_format``; ``is_tunable_node``, ``is_anomaly_mode``
  and ``is_nibbler_anomaly_mode`` give one answer; and every other node
  type answers what it answered before the feature, by a copy of the old
  rule kept in this file.
- **Property 13: One fingerprint for one request**, for the function
  ``nibbler_prompt_fingerprint``: an absent or unusable ``max_tokens`` or
  ``reasoning_effort`` equals the node's default, a blank system prompt
  equals none, ``prompt`` and ``prompt_template`` are one field, and two
  Prompt_Sets have one fingerprint exactly when the four fields are equal
  as a request carries them.
- **Property 11: Nothing changes for the other node types**, for the
  layer: ``prompt_fingerprint`` returns the digests it returned before
  the feature and ignores a ``reasoning_effort`` key, and
  ``fingerprint_payload`` of its three normalized fields is the same
  digest.

Harness: pure values only. No server, no network, no file.
"""

import hashlib

import pytest
from hypothesis import given
from hypothesis import strategies as st

from workflow_core import anomaly_invocation, nibbler_invocation
from workflow_core.anomaly_invocation import (
    INSPECTION_NODE_TYPES,
    fingerprint_payload,
    is_anomaly_mode,
    is_tunable_node,
    prompt_fingerprint,
)
from workflow_core.nibbler_invocation import (
    NIBBLER_DEFAULT_BASE_URL,
    NIBBLER_DEFAULT_MAX_TOKENS,
    NIBBLER_DEFAULT_REASONING_EFFORT,
    NIBBLER_MODEL_EXAMPLES,
    NIBBLER_REASONING_EFFORTS,
    NODE_TYPE_NIBBLER_INFERENCE,
    build_nibbler_invocation,
    is_nibbler_anomaly_mode,
    nibbler_prompt_fingerprint,
)


BEDROCK = "bedrock_inference"
LLM = "llm_inference"
NIBBLER = "nibbler_inference"


# ---------------------------------------------------------------------------
# The rule as it was before the feature, kept here as a copy
# ---------------------------------------------------------------------------

def old_coerce(value):
    """``coerce_parameter_value``, which the feature does not change."""
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
        try:
            return float(value) if "." in value else int(value)
        except ValueError:
            return value
    return value


def old_is_anomaly_mode(node_type, anomaly_mode):
    """``is_anomaly_mode`` before the feature: two node types."""
    coerced = old_coerce(anomaly_mode)
    if node_type == BEDROCK:
        return True if coerced is None else bool(coerced)
    if node_type == LLM:
        return bool(coerced)
    return False


def old_is_tunable_node(node_type, anomaly_mode, answer_format=None):
    """``is_tunable_node`` before the feature."""
    if node_type == BEDROCK and str(answer_format or "") == "inspection":
        return True
    return old_is_anomaly_mode(node_type, anomaly_mode)


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

#: ``anomaly_mode`` values: the shapes the rule's decisions turn on, and
#: values beyond them.
ANOMALY_MODES = st.one_of(
    st.sampled_from([
        None, True, False, "true", "false", "True", "FALSE", " true ",
        "  false  ", "0", "1", "0.0", "1.5", "", " ", "no", "off", "null",
        0, 1, 0.0, 0.5,
    ]),
    st.booleans(),
    st.integers(min_value=-5, max_value=5),
    st.floats(allow_nan=True, allow_infinity=True),
    st.text(max_size=16),
    st.lists(st.integers(), max_size=2),
    st.dictionaries(st.text(max_size=3), st.integers(), max_size=2),
)

#: ``answer_format`` values: the one that selects the inspection format,
#: near misses and anything else.
ANSWER_FORMATS = st.one_of(
    st.none(),
    st.sampled_from(["inspection", "verdict", "", "Inspection",
                     " inspection ", "inspection\n"]),
    st.text(max_size=12),
    st.booleans(),
    st.integers(min_value=-2, max_value=2),
)

#: Node types other than ``nibbler_inference``: the two older
#: Inspection_Node types, other catalog types, near misses and free text.
OTHER_NODE_TYPES = st.one_of(
    st.sampled_from([
        BEDROCK, LLM, "model_inference", "inference_filter", "conditional",
        "capture", "Nibbler_Inference", "nibbler_inference ",
        " nibbler_inference", "nibbler", "NIBBLER_INFERENCE", "",
    ]),
    st.text(max_size=24),
    st.none(),
).filter(lambda node_type: node_type != NIBBLER)

#: Prompt texts of a Prompt_Set; ``None`` stands for an absent key.
PROMPTS = st.one_of(
    st.none(),
    st.sampled_from(["", "Is the part defective?", "Check part {part_id}."]),
    st.text(max_size=20),
)

#: System prompts: none, blank and real ones.
SYSTEM_PROMPTS = st.one_of(
    st.none(),
    st.sampled_from(["", " ", "\n\t", "You are an inspector.",
                     " You are an inspector. "]),
    st.text(max_size=20),
)

#: ``max_tokens`` values: usable ones (an integral number >= 1), the
#: default, and values the node replaces by its default.
MAX_TOKENS = st.one_of(
    st.none(),
    st.sampled_from([1, 256, 1024, 1024.0, 2048, 0, -1, True, False,
                     "512", "", 1.5, float("nan"), float("inf")]),
    st.integers(min_value=-2, max_value=4096),
)

#: ``reasoning_effort`` values: the four levels, and values the node
#: replaces by its default.
REASONING_EFFORTS = st.one_of(
    st.none(),
    st.sampled_from(list(NIBBLER_REASONING_EFFORTS)),
    st.sampled_from(["medium", "", "HIGH", " high", "none", 5, True]),
)

#: Sentinel of the strategies below: the key is not in the mapping.
ABSENT = object()


@st.composite
def prompt_sets(draw):
    """A Prompt_Set as a caller may hold it: each key present or absent,
    the prompt under ``prompt``, under ``prompt_template`` or under both."""
    prompt_set = {}
    for key in draw(st.sampled_from([
            (), ("prompt",), ("prompt_template",),
            ("prompt", "prompt_template")])):
        prompt_set[key] = draw(PROMPTS)
    for key, values in (("system_prompt", SYSTEM_PROMPTS),
                        ("max_tokens", MAX_TOKENS),
                        ("reasoning_effort", REASONING_EFFORTS)):
        value = draw(st.one_of(st.just(ABSENT), values))
        if value is not ABSENT:
            prompt_set[key] = value
    return prompt_set


def as_a_request_carries_it(prompt_set):
    """The four fields of a Prompt_Set: the prompt as text, and the system
    prompt, the token budget and the thinking level read off the request
    that ``build_nibbler_invocation`` builds from the same settings."""
    prompt = prompt_set.get("prompt")
    if prompt is None:
        prompt = prompt_set.get("prompt_template")
    settings = {key: prompt_set[key]
                for key in ("system_prompt", "max_tokens", "reasoning_effort")
                if key in prompt_set}
    invocation = build_nibbler_invocation(settings, "the rendered prompt")
    return (str(prompt or ""), invocation.system_prompt,
            invocation.generation["max_tokens"], invocation.reasoning_effort)


# ---------------------------------------------------------------------------
# Property 1: One tunable classification, three node types
# ---------------------------------------------------------------------------

@given(anomaly_mode=ANOMALY_MODES, answer_format=ANSWER_FORMATS)
def test_property_1_nibbler_node_is_tunable_exactly_in_anomaly_mode(
        anomaly_mode, answer_format):
    """Feature: nibbler-workflow-tuning, Property 1: One tunable
    classification, three node types.

    For any ``anomaly_mode`` and ``answer_format``, the rule's two names
    and the node's own reader give one answer for ``nibbler_inference``:
    the truth of the coerced ``anomaly_mode``.

    Validates: Requirements 1.1, 1.2, 1.4
    """
    expected = bool(old_coerce(anomaly_mode))

    assert is_nibbler_anomaly_mode(anomaly_mode) is expected
    assert is_anomaly_mode(NIBBLER, anomaly_mode) is expected
    assert is_tunable_node(NIBBLER, anomaly_mode) is expected
    # ``answer_format`` takes no part for this node type.
    assert is_tunable_node(NIBBLER, anomaly_mode, answer_format) is expected
    assert is_tunable_node(NIBBLER, anomaly_mode, "inspection") is expected


@given(node_type=OTHER_NODE_TYPES, anomaly_mode=ANOMALY_MODES,
       answer_format=ANSWER_FORMATS)
def test_property_1_every_other_node_type_answers_as_before(
        node_type, anomaly_mode, answer_format):
    """Feature: nibbler-workflow-tuning, Property 1: One tunable
    classification, three node types.

    For any node type but ``nibbler_inference``, the two older
    Inspection_Node types first, the rule returns what the copy of the
    pre-feature rule returns.

    Validates: Requirements 1.3
    """
    for other in (node_type, BEDROCK, LLM):
        assert is_anomaly_mode(other, anomaly_mode) is (
            old_is_anomaly_mode(other, anomaly_mode))
        assert is_tunable_node(other, anomaly_mode) is (
            old_is_tunable_node(other, anomaly_mode))
        assert is_tunable_node(other, anomaly_mode, answer_format) is (
            old_is_tunable_node(other, anomaly_mode, answer_format))
    # Only the three Inspection_Node types can be tunable.
    if node_type not in (BEDROCK, LLM):
        assert is_tunable_node(node_type, anomaly_mode, answer_format) is False


@pytest.mark.parametrize("anomaly_mode, expected", [
    (None, False),
    (False, False),
    ("false", False),
    (" FALSE ", False),
    (0, False),
    ("0", False),
    ("", False),
    (True, True),
    ("true", True),
    (" True ", True),
    (1, True),
    ("1", True),
    ("yes", True),
])
def test_property_1_the_values_the_requirement_names(anomaly_mode, expected):
    """Feature: nibbler-workflow-tuning, Property 1: One tunable
    classification, three node types.

    Validates: Requirements 1.1, 1.2
    """
    assert is_tunable_node("nibbler_inference", anomaly_mode) is expected
    assert is_tunable_node(
        "nibbler_inference", anomaly_mode, "inspection") is expected
    assert is_anomaly_mode("nibbler_inference", anomaly_mode) is expected


def test_property_1_the_three_inspection_node_types_in_order():
    """Feature: nibbler-workflow-tuning, Property 1: One tunable
    classification, three node types.

    Validates: Requirements 1.5
    """
    assert INSPECTION_NODE_TYPES == (
        "bedrock_inference", "llm_inference", "nibbler_inference")
    assert NODE_TYPE_NIBBLER_INFERENCE == "nibbler_inference"
    # One constant under two names: the rule defines it, and the node's
    # module keeps exporting it for the callers that import it from there.
    assert (nibbler_invocation.NODE_TYPE_NIBBLER_INFERENCE
            is anomaly_invocation.NODE_TYPE_NIBBLER_INFERENCE)


# ---------------------------------------------------------------------------
# Property 13: One fingerprint for one request (the function)
# ---------------------------------------------------------------------------

@given(prompt=PROMPTS, system_prompt=SYSTEM_PROMPTS)
def test_property_13_absent_or_unusable_settings_equal_the_defaults(
        prompt, system_prompt):
    """Feature: nibbler-workflow-tuning, Property 13: One fingerprint for
    one request.

    A Prompt_Set that leaves ``max_tokens`` or ``reasoning_effort`` out,
    or holds a value the node replaces by its default, has the fingerprint
    of the Prompt_Set that names the defaults.

    Validates: Requirements 4.4
    """
    base = {"prompt_template": prompt, "system_prompt": system_prompt}
    explicit = nibbler_prompt_fingerprint(dict(
        base, max_tokens=NIBBLER_DEFAULT_MAX_TOKENS,
        reasoning_effort=NIBBLER_DEFAULT_REASONING_EFFORT))

    assert NIBBLER_DEFAULT_MAX_TOKENS == 1024
    assert NIBBLER_DEFAULT_REASONING_EFFORT == "high"
    assert nibbler_prompt_fingerprint(base) == explicit
    assert nibbler_prompt_fingerprint(dict(
        base, max_tokens=None, reasoning_effort=None)) == explicit
    for unusable in (0, -1, True, "512", "", 1.5, float("nan")):
        assert nibbler_prompt_fingerprint(dict(
            base, max_tokens=unusable)) == explicit
    for unusable in ("medium", "", "HIGH", " high", "none", 5, True):
        assert nibbler_prompt_fingerprint(dict(
            base, reasoning_effort=unusable)) == explicit
    # An integral float is the budget it names.
    assert nibbler_prompt_fingerprint(
        dict(base, max_tokens=1024.0)) == explicit


@given(prompt=PROMPTS, max_tokens=MAX_TOKENS,
       reasoning_effort=REASONING_EFFORTS)
def test_property_13_a_blank_system_prompt_equals_none(
        prompt, max_tokens, reasoning_effort):
    """Feature: nibbler-workflow-tuning, Property 13: One fingerprint for
    one request.

    Validates: Requirements 4.4
    """
    base = {"prompt_template": prompt, "max_tokens": max_tokens,
            "reasoning_effort": reasoning_effort}
    without = nibbler_prompt_fingerprint(base)

    for blank in (None, "", " ", "\n\t", "   \n"):
        assert nibbler_prompt_fingerprint(
            dict(base, system_prompt=blank)) == without
    # A system prompt that is not blank is kept as it is written.
    assert nibbler_prompt_fingerprint(
        dict(base, system_prompt="You are an inspector.")) != without
    assert nibbler_prompt_fingerprint(
        dict(base, system_prompt=" You are an inspector. ")) != (
            nibbler_prompt_fingerprint(
                dict(base, system_prompt="You are an inspector.")))


@given(prompt=PROMPTS, other=PROMPTS, system_prompt=SYSTEM_PROMPTS,
       max_tokens=MAX_TOKENS, reasoning_effort=REASONING_EFFORTS)
def test_property_13_prompt_and_prompt_template_are_one_field(
        prompt, other, system_prompt, max_tokens, reasoning_effort):
    """Feature: nibbler-workflow-tuning, Property 13: One fingerprint for
    one request.

    The Portal holds a Candidate's prompt as ``prompt`` and the node holds
    it as ``prompt_template``: either key gives the same fingerprint, and
    ``prompt`` is read first when both are present.

    Validates: Requirements 4.4
    """
    rest = {"system_prompt": system_prompt, "max_tokens": max_tokens,
            "reasoning_effort": reasoning_effort}
    as_prompt = nibbler_prompt_fingerprint(dict(rest, prompt=prompt))

    assert nibbler_prompt_fingerprint(
        dict(rest, prompt_template=prompt)) == as_prompt
    if prompt is not None:
        assert nibbler_prompt_fingerprint(
            dict(rest, prompt=prompt, prompt_template=other)) == as_prompt
    # A ``prompt`` of ``None`` leaves the field to ``prompt_template``.
    assert nibbler_prompt_fingerprint(
        dict(rest, prompt=None, prompt_template=prompt)) == as_prompt
    # No prompt at all is the empty prompt.
    assert nibbler_prompt_fingerprint(rest) == (
        nibbler_prompt_fingerprint(dict(rest, prompt="")))


@given(first=prompt_sets(), second=prompt_sets())
def test_property_13_one_fingerprint_exactly_when_the_four_fields_are_equal(
        first, second):
    """Feature: nibbler-workflow-tuning, Property 13: One fingerprint for
    one request.

    Two Prompt_Sets have the same fingerprint exactly when their prompt,
    and their system prompt, token budget and thinking level as the
    request carries them, are equal.

    Validates: Requirements 4.4, 6.3
    """
    one = as_a_request_carries_it(first)
    other = as_a_request_carries_it(second)

    assert (nibbler_prompt_fingerprint(first)
            == nibbler_prompt_fingerprint(second)) is (one == other)

    # The Prompt_Set written out with the four fields a request carries
    # has the fingerprint of the Prompt_Set it was read from.
    prompt, system_prompt, max_tokens, reasoning_effort = one
    assert nibbler_prompt_fingerprint({
        "prompt": prompt, "system_prompt": system_prompt,
        "max_tokens": max_tokens, "reasoning_effort": reasoning_effort,
    }) == nibbler_prompt_fingerprint(first)

    # Pure: the caller's mapping is not changed, and the answer is stable.
    frozen = repr(sorted(first.items(), key=repr))
    again = nibbler_prompt_fingerprint(first)
    assert nibbler_prompt_fingerprint(first) == again
    assert repr(sorted(first.items(), key=repr)) == frozen


def test_property_13_a_change_of_one_field_changes_the_fingerprint():
    """Feature: nibbler-workflow-tuning, Property 13: One fingerprint for
    one request.

    Validates: Requirements 4.4
    """
    base = {"prompt_template": "Is the part defective?",
            "system_prompt": "You are an inspector.",
            "max_tokens": 1024, "reasoning_effort": "high"}
    changed = [
        dict(base, prompt_template="Is the part defective ?"),
        dict(base, system_prompt="You are an inspector"),
        dict(base, system_prompt=None),
        dict(base, max_tokens=1023),
        dict(base, max_tokens=256),
        dict(base, reasoning_effort="off"),
        dict(base, reasoning_effort="low"),
        dict(base, reasoning_effort="xhigh"),
    ]
    fingerprints = [
        nibbler_prompt_fingerprint(one) for one in [base] + changed]

    assert len(set(fingerprints)) == len(fingerprints)
    for fingerprint in fingerprints:
        assert fingerprint.startswith("sha256:")
        assert len(fingerprint) == len("sha256:") + 64


def test_property_13_no_other_setting_takes_part():
    """Feature: nibbler-workflow-tuning, Property 13: One fingerprint for
    one request.

    The live export sees a compiled binding's parameters, with every
    setting of the node; the Portal sees the definition's. The settings
    outside the Prompt_Set do not change the fingerprint.

    Validates: Requirements 4.4, 4.5
    """
    prompt_set = {"prompt_template": "Check part {part_id}.",
                  "system_prompt": "You are an inspector.",
                  "max_tokens": 512, "reasoning_effort": "low"}
    whole_node = dict(
        prompt_set,
        base_url=NIBBLER_DEFAULT_BASE_URL,
        model=NIBBLER_MODEL_EXAMPLES[1],
        api_key_file="the/path/of/a/key/file",
        anomaly_mode=True,
        send_images=False,
        max_image_dimension=512,
        temperature=0.2,
        top_p=0.9,
        timeout_s=600,
    )

    assert nibbler_prompt_fingerprint(whole_node) == (
        nibbler_prompt_fingerprint(prompt_set))


def test_property_13_the_digest_is_over_the_canonical_json_of_four_fields():
    """Feature: nibbler-workflow-tuning, Property 13: One fingerprint for
    one request.

    The Portal stores a Candidate's fingerprint and a device stores a
    sample's, so the form of the digest may not drift: sorted keys,
    compact separators, the four fields and nothing else.

    Validates: Requirements 4.4
    """
    canonical = (
        b'{"max_tokens":1024,"prompt":"Is the part defective?",'
        b'"reasoning_effort":"high","system_prompt":null}')

    assert nibbler_prompt_fingerprint(
        {"prompt_template": "Is the part defective?"}) == (
            "sha256:" + hashlib.sha256(canonical).hexdigest())


# ---------------------------------------------------------------------------
# Property 11: Nothing changes for the other node types (the layer)
# ---------------------------------------------------------------------------

#: ``(Prompt_Set, its three fields as prompt_fingerprint normalizes them,
#: the digest)``. The digests were computed with ``prompt_fingerprint`` as
#: it was before the feature; the function is not edited by it.
PINNED_PROMPT_FINGERPRINTS = [
    ({"prompt": "Is the part defective?",
      "system_prompt": "You are an inspector.", "max_tokens": 256},
     {"prompt": "Is the part defective?",
      "system_prompt": "You are an inspector.", "max_tokens": 256},
     "sha256:3299ce3aa1fa03f82d11f64e89ab7946"
     "b8c17029f411ad898ab325fb4a530320"),
    ({"prompt_template": "Check part {part_id}.", "system_prompt": "",
      "max_tokens": None},
     {"prompt": "Check part {part_id}.", "system_prompt": None,
      "max_tokens": None},
     "sha256:b40ccba03148af3aede5730bbc0ce869"
     "8458f13fe511fd84b6be8ff7d4d23fe0"),
    ({"prompt": "p", "prompt_template": "ignored", "system_prompt": "   ",
      "max_tokens": "512"},
     {"prompt": "p", "system_prompt": None, "max_tokens": 512},
     "sha256:e7ee60786d6055e85f58c8420d58ab09"
     "0e09beeb95bbcb1a9322c19092832e4b"),
    ({},
     {"prompt": "", "system_prompt": None, "max_tokens": None},
     "sha256:b32e016d08528f786a8a967dd8635178"
     "50d9524b116311ad229a674e4d56ed33"),
    ({"prompt": "Pr\u00fcfe das Teil \u2713",
      "system_prompt": " keep the spaces ", "max_tokens": 1024.0},
     {"prompt": "Pr\u00fcfe das Teil \u2713",
      "system_prompt": " keep the spaces ", "max_tokens": 1024.0},
     "sha256:92b029a7c450c523895704bd8e4a1b58"
     "39312fc04b0cd0d28813e0db80361e72"),
]


@pytest.mark.parametrize(
    "prompt_set, normalized, digest", PINNED_PROMPT_FINGERPRINTS)
def test_property_11_prompt_fingerprint_returns_the_digests_of_before(
        prompt_set, normalized, digest):
    """Feature: nibbler-workflow-tuning, Property 11: Nothing changes for
    the other node types.

    The fingerprint of a Bedrock or local-node Prompt_Set is what it was:
    samples and Candidates that exist keep matching.

    Validates: Requirements 9.1, 9.3
    """
    assert prompt_fingerprint(prompt_set) == digest
    # The shared hashing over the three normalized fields is that digest.
    assert fingerprint_payload(normalized) == digest


@given(prompt=PROMPTS, system_prompt=SYSTEM_PROMPTS, max_tokens=MAX_TOKENS,
       reasoning_effort=REASONING_EFFORTS)
def test_property_11_prompt_fingerprint_ignores_reasoning_effort(
        prompt, system_prompt, max_tokens, reasoning_effort):
    """Feature: nibbler-workflow-tuning, Property 11: Nothing changes for
    the other node types.

    The fourth candidate field belongs to the Nibbler node alone: the
    fingerprint of the other node types has three fields, whatever else a
    mapping holds, and does not resolve ``max_tokens`` to the Nibbler
    node's default.

    Validates: Requirements 9.1, 9.3
    """
    prompt_set = {"prompt": prompt, "system_prompt": system_prompt,
                  "max_tokens": max_tokens}
    expected = prompt_fingerprint(prompt_set)

    assert prompt_fingerprint(
        dict(prompt_set, reasoning_effort=reasoning_effort)) == expected
    assert prompt_fingerprint(
        dict(prompt_set, reasoningEffort=reasoning_effort)) == expected


def test_property_11_the_two_fingerprints_are_two_functions():
    """Feature: nibbler-workflow-tuning, Property 11: Nothing changes for
    the other node types.

    A Prompt_Set that names no budget hashes ``null`` for the other node
    types and 1024 for the Nibbler node, so the two functions are not
    interchangeable: each node type keeps its own.

    Validates: Requirements 9.1, 9.3
    """
    prompt_set = {"prompt": "Is the part defective?"}

    assert prompt_fingerprint(prompt_set) == fingerprint_payload({
        "prompt": "Is the part defective?", "system_prompt": None,
        "max_tokens": None})
    assert nibbler_prompt_fingerprint(prompt_set) == fingerprint_payload({
        "prompt": "Is the part defective?", "system_prompt": None,
        "max_tokens": 1024, "reasoning_effort": "high"})
    assert prompt_fingerprint(prompt_set) != (
        nibbler_prompt_fingerprint(prompt_set))
