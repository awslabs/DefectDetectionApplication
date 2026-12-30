"""The Verdict_Parser of ``workflow_core.anomaly_invocation``
(``parse_verdict``), which reads the verdict of an anomaly-mode answer of
the Bedrock Inference, VLM/LLM Inference and Nibbler Inference nodes and
of the score runs of Workflow Tuning.

The parser reads each candidate (the content of each fenced block, then
the whole answer) first as it always did: the span from the first ``{``
to the last ``}`` as one JSON value. That reading misses a verdict object
when other text with braces follows or precedes it: the object repeated,
a second object, a brace in a formula. When no candidate reads that way,
the first JSON object of a candidate that carries ``is_anomalous`` gives
the verdict.

- ``DEFECT``: answers that the span reading does not read and that hold
  a verdict object. Each gives that object's verdict.
- ``READ``: answers that the span reading reads. Each keeps its verdict.
- ``NO_VERDICT``: answers without a verdict object. Each still raises
  ``ValueError`` with the same text.
- The property test checks, on texts joined from pieces with braces,
  that every answer the span reading reads keeps that verdict.
"""
import json
import re

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from workflow_core import anomaly_invocation as ai

#: The first 160 characters of two Qwen4-35B-A3B answers (thinking
#: ``high``) whose verdict the span reading missed. The rest of their text
#: was not kept; the tails added to them in ``DEFECT`` are made up.
HEAD_S2A = ('{"is_anomalous": false, "confidence": 0.92}\n\nThe image displays a '
            'white square centered on a green background. According to the stated '
            'rule, the part is conside')
HEAD_S2B = ('{\n  "is_anomalous": false,\n  "confidence": 0.95\n}\n\nThe image is '
            'the national flag of Japan: a solid red field with a single centered '
            'white circle (the Hinomaru)')

#: A real Qwen4-35B-A3B answer (thinking ``high``): a verdict object, a
#: paragraph, and the same verdict object again.
REPEATED_VERDICT_ANSWER = (
    '{"is_anomalous": false, "confidence": 0.95}\n\nThe image is a standard red '
    'field with a centered white disc, matching the normal design of the '
    'Japanese flag (Hinomaru). There are no deviations such as an off\u2011center, '
    'misshapen, or discolored circle, so nothing is anomalous.\n\n'
    '{"is_anomalous": false, "confidence": 0.95}')

#: A real Qwen4-35B-A3B answer: a bare verdict object, a paragraph, and the
#: same verdict in a fenced block.
BARE_THEN_FENCED_ANSWER = (
    '{"is_anomalous": false, "confidence": 0.92}\n\nThe image contains a '
    'white square on a green background, not a white circle. Since the '
    'anomaly condition (a white circle) is not met, the image is not '
    'anomalous.\n\n```json\n{"is_anomalous": false, "confidence": 0.92}\n```')


def verdict(is_anomalous, confidence):
    return {"is_anomalous": is_anomalous, "confidence": confidence}


def failure_text(text):
    """The ``ValueError`` text for an answer without a verdict object."""
    return ('Bedrock response did not contain the expected JSON object '
            '{"is_anomalous": ..., "confidence": ...}: ' + repr(text[:200]))


#: Answers whose verdict object other text with braces follows or
#: precedes. The span reading reads none of them.
DEFECT = {
    "A1_repeated_object": (
        '{"is_anomalous": false, "confidence": 0.92}\n\nThe image shows a white '
        'square, not a white circle.\n\n{"is_anomalous": false, "confidence": 0.92}',
        verdict(False, 0.92)),
    # Of two verdict objects that disagree, the first counts, as of two
    # fenced blocks that disagree (B6_two_fenced_blocks_that_disagree).
    "A2_second_different_object": (
        '{"is_anomalous": false, "confidence": 0.95}\n\nOn a second look: '
        '{"is_anomalous": true, "confidence": 0.6}',
        verdict(False, 0.95)),
    "A3_brace_in_a_formula": (
        '{"is_anomalous": true, "confidence": 0.9}\n\nSo the answer is '
        '$\\boxed{\\text{anomalous}}$.',
        verdict(True, 0.9)),
    "A4_recorded_head_s2a_tail_repeats_the_object": (
        HEAD_S2A + 'red not anomalous: {"is_anomalous": false, "confidence": 0.92}',
        verdict(False, 0.92)),
    "A5_recorded_head_s2b_tail_with_a_formula": (
        HEAD_S2B + ', which is not an anomaly: $f(x) = \\{0\\}$.',
        verdict(False, 0.95)),
    "A6_real_answer_object_paragraph_same_object": (
        REPEATED_VERDICT_ANSWER,
        verdict(False, 0.95)),
    "A7_an_object_before_the_verdict_object": (
        '{"note": "the part is a square"}\n{"is_anomalous": false, "confidence": 0.8}',
        verdict(False, 0.8)),
    "A8_a_formula_before_the_verdict_object": (
        'Since $\\frac{a}{b} < 1$: {"is_anomalous": true, "confidence": 0.7}',
        verdict(True, 0.7)),
    "A9_the_instruction_echoed_then_the_verdict": (
        'Respond with JSON: {"is_anomalous": true|false, "confidence": 0..1}.\n'
        '{"is_anomalous": false, "confidence": 0.3}',
        verdict(False, 0.3)),
    "A10_a_verdict_object_inside_another_object": (
        '{"result": {"is_anomalous": true, "confidence": 0.8}}',
        verdict(True, 0.8)),
    "A11_two_verdict_objects_in_a_list": (
        '[{"is_anomalous": true, "confidence": 0.6}, '
        '{"is_anomalous": false, "confidence": 0.4}]',
        verdict(True, 0.6)),
    "A12_a_fenced_block_with_a_brace_after_the_verdict": (
        '```json\n{"is_anomalous": true, "confidence": 0.9}\n{"x": 1}\n```',
        verdict(True, 0.9)),
}

#: Answers that the span reading reads.
READ = {
    "B1_bare_object": (
        '{"is_anomalous": true, "confidence": 0.87}',
        verdict(True, 0.87)),
    "B2_object_then_prose_without_a_brace": (
        '{"is_anomalous": false, "confidence": 0.92}\n\nThe image shows a white square.',
        verdict(False, 0.92)),
    "B3_prose_object_prose": (
        'The input differs from the reference. {"is_anomalous": true, '
        '"confidence": 0.75} is my verdict.',
        verdict(True, 0.75)),
    "B4_fenced_object": (
        '```json\n{"is_anomalous": false, "confidence": 0.42}\n```',
        verdict(False, 0.42)),
    "B5_fenced_object_then_prose_with_a_brace": (
        '```json\n{"is_anomalous": false, "confidence": 0.42}\n```\nBecause $\\boxed{x}$.',
        verdict(False, 0.42)),
    "B6_two_fenced_blocks_that_disagree": (
        '```json\n{"is_anomalous": true, "confidence": 0.9}\n```\n'
        '```json\n{"is_anomalous": false, "confidence": 0.1}\n```',
        verdict(True, 0.9)),
    # Fenced blocks are read before the whole answer.
    "B7_bare_object_then_a_fenced_one_that_disagrees": (
        '{"is_anomalous": true, "confidence": 0.9}\n'
        '```json\n{"is_anomalous": false, "confidence": 0.1}\n```',
        verdict(False, 0.1)),
    "B8_recorded_head_s2a_as_saved": (
        HEAD_S2A,
        verdict(False, 0.92)),
    "B9_recorded_head_s2b_as_saved": (
        HEAD_S2B,
        verdict(False, 0.95)),
    "B10_real_answer_bare_object_paragraph_fenced_object": (
        BARE_THEN_FENCED_ANSWER,
        verdict(False, 0.92)),
    "B11_string_values": (
        '{"is_anomalous": "true", "confidence": "0.5"}',
        verdict(True, 0.5)),
    "B12_confidence_missing": (
        '{"is_anomalous": false}',
        verdict(False, 0.0)),
    "B13_confidence_not_a_number": (
        '{"is_anomalous": true, "confidence": "high"}',
        verdict(True, 0.0)),
    "B14_one_object_in_a_list": (
        '[{"is_anomalous": true, "confidence": 0.9}]',
        verdict(True, 0.9)),
    "B15_object_then_a_cut_off_second_object": (
        '{"is_anomalous": true, "confidence": 0.9} and {"is_anomalous": fa',
        verdict(True, 0.9)),
    "B16_a_verdict_object_that_holds_another": (
        '{"is_anomalous": false, "confidence": 0.7, "detail": {"is_anomalous": true}}',
        verdict(False, 0.7)),
}

#: Answers without a verdict object.
NO_VERDICT = {
    "C1_empty": "",
    "C2_prose": "no json here",
    "C3_an_object_without_the_key": '{"other": 1}',
    "C4_a_fenced_block_without_json": "```\nnot json\n```",
    "C5_key_without_a_value": '{"is_anomalous"}',
    "C6_cut_off_verdict": '{"is_anomalous": tr',
    "C7_empty_object": "{}",
    "C8_two_objects_without_the_key": '{"note": 1} and {"x": 2}',
    "C9_a_formula": "So $\\boxed{x}$.",
    "C10_the_instruction_echoed_alone": (
        'Respond with JSON: {"is_anomalous": true|false, "confidence": 0..1}.'),
    "C11_a_long_answer_without_a_verdict": "The part looks fine. " * 20,
    "C12_20000_opening_braces": "{" * 20000,
    "C13_3000_open_objects_never_closed": '{"a": ' * 3000,
}


@pytest.mark.parametrize("case", list(DEFECT))
def test_a_verdict_object_is_read_when_text_with_braces_follows_or_precedes_it(case):
    text, expected = DEFECT[case]
    assert ai.parse_verdict(text) == expected


@pytest.mark.parametrize("case", list(READ))
def test_an_answer_that_was_read_keeps_its_verdict(case):
    text, expected = READ[case]
    assert ai.parse_verdict(text) == expected


@pytest.mark.parametrize("case", list(NO_VERDICT))
def test_an_answer_without_a_verdict_fails_with_the_same_text(case):
    text = NO_VERDICT[case]
    with pytest.raises(ValueError) as error:
        ai.parse_verdict(text)
    assert str(error.value) == failure_text(text)


_FENCED_BLOCK = re.compile(r"```[A-Za-z0-9_-]*\s*(.*?)```", re.DOTALL)


def span_reading(text):
    """The span reading, restated: the content of each fenced block, then
    the whole answer; for each, the span from its first ``{`` to its last
    ``}`` as one JSON value. The verdict of the first such value that is
    an object with ``is_anomalous``, or ``None``."""
    candidates = [match.group(1) for match in _FENCED_BLOCK.finditer(text)]
    candidates.append(text)
    for candidate in candidates:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start < 0 or end <= start:
            continue
        try:
            parsed = json.loads(candidate[start:end + 1])
        except ValueError:
            continue
        if not isinstance(parsed, dict) or "is_anomalous" not in parsed:
            continue
        confidence = ai.coerce_parameter_value(parsed.get("confidence", 0.0))
        if not isinstance(confidence, (int, float)) or isinstance(confidence, bool):
            confidence = 0.0
        return verdict(bool(ai.coerce_parameter_value(parsed.get("is_anomalous"))),
                       float(confidence))
    return None


#: Pieces with braces, brackets, quotes, fences, verdict objects and
#: cut-off objects.
PIECES = [
    '{"is_anomalous": true, "confidence": 0.9}',
    '{"is_anomalous": false, "confidence": 0.1}',
    '{"note": "a}b"}', '{', '}', '[', ']', '"', '```json\n', '```', '\n', ' prose ',
    '$\\boxed{x}$', '{"is_anomalous": "false"}', ':', ',', '{"a": {"b": 1}}',
    '\\"', 'null', 'true', '0.5', '{"is_anomalous": true', '"}',
]


@settings(max_examples=200, deadline=None)
@given(st.lists(st.sampled_from(PIECES), max_size=9).map("".join))
def test_property_an_answer_the_span_reading_reads_keeps_its_verdict(text):
    expected = span_reading(text)
    if expected is not None:
        assert ai.parse_verdict(text) == expected
        return
    try:
        ai.parse_verdict(text)
    except ValueError as error:
        assert str(error) == failure_text(text)
