"""Unit tests of ``workflow_core.text_template``: whether the device can
render a text template of an output node.

``text_template_problem`` names the problem of a template that the
device's ``render_template`` renders for no run values, and
``rendering_values`` gives run values for a template that has none.
These tests pin what the two functions answer and that they are safe to
call on any text. That the answers are the device's is not shown here:
this suite does not hold the device's module. The device suite compares
them (``test/backend-test/workflow_engine/
test_text_template_rule_matches_device.py``).
"""

import time

import pytest
from hypothesis import given, strategies as st

from workflow_core.text_template import (
    KIND_BETWEEN_DOUBLED_BRACES,
    KIND_INSIDE_ANOTHER_PLACEHOLDER,
    KIND_JSON_OBJECT_IN_SINGLE_BRACES,
    KIND_NO_VALUE_FITS,
    KIND_NOT_A_FORMAT_STRING,
    TextTemplateProblem,
    rendering_values,
    text_template_problem,
)


def _kind(template):
    problem = text_template_problem(template)
    return None if problem is None else problem.kind


# --------------------------------------------------------------------------
# The kinds of problem
# --------------------------------------------------------------------------

class TestKinds:
    @pytest.mark.parametrize("template, placeholder", [
        ("{{llm.n1.generated_text}}", "{llm.n1.generated_text}"),
        ("Verdict: {{llm.n1.generated_text}}", "{llm.n1.generated_text}"),
        ("{{trigger.payload}} {is_anomalous}", "{trigger.payload}"),
        ("{{{{bedrock.b1.text}}}}", "{bedrock.b1.text}"),
    ])
    def test_a_dotted_placeholder_between_doubled_braces(
            self, template, placeholder):
        problem = text_template_problem(template)
        assert problem.kind == KIND_BETWEEN_DOUBLED_BRACES
        assert problem.placeholder == placeholder

    @pytest.mark.parametrize("template, inner", [
        ("{count:{fmt.width}}", "{fmt.width}"),
        ("{count:{width}}", "{width}"),
        ("{count:>{width}}", "{width}"),
        ("{items[{idx.i}]}", "{idx.i}"),
        ("{items[{width}]}", "{width}"),
        ("{count:{inference_json}}", "{inference_json}"),
        # Its own text cut to nothing would be a valid specification, but
        # every run has the value, so the device refuses the template.
        ("{count:{inference_json:.0}}", "{inference_json}"),
        ("{count:{}}", "{}"),
    ])
    def test_a_placeholder_inside_another_one(self, template, inner):
        problem = text_template_problem(template)
        assert problem.kind == KIND_INSIDE_ANOTHER_PLACEHOLDER
        assert problem.placeholder == inner
        assert problem.detail == template

    @pytest.mark.parametrize("template", [
        '{"verdict": "{bedrock.b1.verdict}"}',
        '{"station": "{station}", "verdict": "{bedrock.b1.verdict}"}',
        '{"station": "S-17", "result": "ok"}',
        '{"a": 1, "b": 2}',
        '{ "a": "b" }',
        '{\n  "a": "{label}",\n  "b": "{count}"\n}',
        '[{"a": "{label}"}]',
        'result: {"a": {"b": "{label}"}}',
    ])
    def test_a_json_object_written_with_single_braces(self, template):
        problem = text_template_problem(template)
        assert problem.kind == KIND_JSON_OBJECT_IN_SINGLE_BRACES
        assert problem.placeholder == template[template.index("{"):
                                               template.rindex("}") + 1]

    @pytest.mark.parametrize("template, error", [
        ("Verdict: {llm.n1.generated_text} }",
         "Single '}' encountered in format string"),
        ("{ {llm.n1.generated_text}", "unexpected '{' in field name"),
        ("{", "Single '{' encountered in format string"),
        ("}", "Single '}' encountered in format string"),
        ("{count", "expected '}' before end of string"),
        ("{count:{", "unmatched '{' in format spec"),
        ("{count!rx}", "expected ':' after conversion specifier"),
        ('{"a": "}"}', "Single '}' encountered in format string"),
    ])
    def test_a_template_that_is_not_a_format_string(self, template, error):
        problem = text_template_problem(template)
        assert problem.kind == KIND_NOT_A_FORMAT_STRING
        assert problem.placeholder == ""
        assert problem.detail == error

    @pytest.mark.parametrize("template, placeholder, detail", [
        ("{}", "{}", "Format string contains positional fields"),
        ("a {0} b", "{0}", "Format string contains positional fields"),
        ("{count!x}", "{count!x}", "Unknown conversion specifier x"),
        ("{a.}", "{a.}", "Empty attribute in format string"),
        ("{count:.}", "{count:.}", "Format specifier missing precision"),
        ("{count:99999999999999999999}", "{count:99999999999999999999}",
         "Too many decimal digits in format string"),
        ("{llm.n1.generated_text!r}", "{llm.n1.generated_text!r}",
         "'str' object has no attribute 'n1'"),
        ("{a[}]}", "{a[}]}",
         "a key that holds a brace is taken for the key of no run value"),
    ])
    def test_a_placeholder_that_no_value_fills(
            self, template, placeholder, detail):
        problem = text_template_problem(template)
        assert problem.kind == KIND_NO_VALUE_FITS
        assert problem.placeholder == placeholder
        assert problem.detail == detail

    @pytest.mark.parametrize("template", [
        "{a:d} {a:s}",            # a number and a text at once
        "{a[0]:d} {a[x]}",        # a list and an object at once
        "{count:{d[1]}} {d:d}",   # no run value, and a number
        "{{a.keys}} {a[keys]}",   # the key resolves, so the device refuses
    ])
    def test_placeholders_that_no_one_value_fills_together(self, template):
        problem = text_template_problem(template)
        assert problem.kind == KIND_NO_VALUE_FITS

    def test_the_first_failing_placeholder_of_the_template_is_named(self):
        problem = text_template_problem("{ok} {b!x} {{c.d}} {}")
        assert problem.placeholder == "{b!x}"

    def test_a_problem_carries_a_message_for_the_author(self):
        problem = text_template_problem("{count:{width}}")
        assert isinstance(problem, TextTemplateProblem)
        assert problem.message == (
            "placeholder {width} stands inside another placeholder, "
            "{count:{width}}, where the device fails the node instead of "
            "putting the value in; write it outside any other placeholder")

    def test_a_long_placeholder_is_cut_in_the_message(self):
        template = '{"a": "' + "x" * 200 + '"}'
        problem = text_template_problem(template)
        assert problem.placeholder == template
        assert len(problem.message) < 300
        assert "\u2026" in problem.message


# --------------------------------------------------------------------------
# Templates without a problem
# --------------------------------------------------------------------------

RENDERED = [
    ("", {}),
    ("plain text", {}),
    ("{inference_json}", {"inference_json": "x"}),
    ("{is_anomalous}", {"is_anomalous": "x"}),
    ("{0}", {"0": "x"}),
    ("{llm.n1.generated_text}", {}),
    ("Verdict: {llm.n1.generated_text}", {}),
    ("{{{llm.n1.generated_text}}}", {}),
    ('{{"verdict": "{bedrock.b1.verdict}"}}', {}),
    ("{{confidence}}", {}),
    ("{not_a_run_value}", {"not_a_run_value": "x"}),
    ("{not_a_run_value} stays as it is", {}),
    ("{count:8}", {}),
    ("{count:04d}", {"count": 7}),
    ("{confidence:.2f}", {"confidence": 7}),
    ("{label!r:>12}", {}),
    ("{items[2]}", {}),
    ("{a[3]}", {"a": "xxxx"}),
    ("{trigger[payload]}", {"trigger": {"payload": "x"}}),
    ("{llm[n1][generated_text]:d}",
     {"llm": {"n1": {"generated_text": 7}}}),
    ("{a[x]:d} {a[y]:s}", {"a": {"x": 7, "y": "x"}}),
    ("{a[0]:d} {a[1]:s}", {"a": [7, "x"]}),
    ("{inference_json[5]}", {"inference_json": "xxxxxx"}),
    # A name in a format specification that is no run value stands for
    # its own text, here cut to nothing.
    ("{count:{w:.0}}", {}),
    ("{count:{metadata_json:.0}8}", {}),
    ('{"a": 1}', {'"a"': 7}),
    ("{part-ref:d}", {"part-ref": 7}),
]


class TestTemplatesWithoutAProblem:
    @pytest.mark.parametrize("template, values", RENDERED)
    def test_no_problem_and_the_values_that_render_it(self, template, values):
        assert text_template_problem(template) is None
        assert rendering_values(template) == values

    @pytest.mark.parametrize("value", [None, 7, 0.5, True, ["{"], {"a": "}"}])
    def test_a_value_that_is_not_text_has_no_problem(self, value):
        # render_template returns it as it is.
        assert text_template_problem(value) is None
        assert rendering_values(value) == {}

    def test_a_template_with_a_problem_has_no_rendering_values(self):
        assert rendering_values("{count:{width}}") is None

    def test_one_value_serves_every_placeholder_of_its_name(self):
        values = rendering_values("{a[x][y]:d} {a[x][z]} {a[w]:.1f} {b:>5}")
        assert values == {"a": {"x": {"y": 7, "z": "x"}, "w": 7}}


# --------------------------------------------------------------------------
# Safe on any text
# --------------------------------------------------------------------------

class TestSafeOnAnyText:
    @pytest.mark.parametrize("template", [
        "{count:9999999999999}",         # a width of ten terabytes
        "{count:.999999999}",            # a precision of a gigabyte
        "{count:0>9999999999999}",
        "{label:{w:>9999999999999}}",    # the same in a nested field
        "{label:{d5[2]:0>9999999999999}}",
        "{count:9999999999999} " * 2000,
    ])
    def test_a_large_width_or_precision_builds_no_large_text(self, template):
        started = time.perf_counter()
        text_template_problem(template)
        rendering_values(template)
        assert time.perf_counter() - started < 5.0

    @pytest.mark.parametrize("template", [
        "{a[9999999999999]}",            # a list of ten terabytes
        "{a[2000]}",
        "{a" + "[0]" * 40 + "}",         # 40 lists, one in the other
        "{a" + ".real" * 40 + "!r}",
    ])
    def test_a_field_that_is_not_judged_is_not_reported(self, template):
        started = time.perf_counter()
        assert text_template_problem(template) is None
        assert rendering_values(template) is None
        assert time.perf_counter() - started < 5.0

    def test_many_placeholders_take_time_in_proportion(self):
        # 20000 dotted placeholders inside one field: each is looked at once.
        template = '{"a": "' + "{b.c} " * 20000 + '"}'
        started = time.perf_counter()
        assert _kind(template) == KIND_JSON_OBJECT_IN_SINGLE_BRACES
        assert time.perf_counter() - started < 5.0

    @given(st.text(alphabet=st.sampled_from(
        list("{}[]!:.<>=^+-#0123456789,_%dsfxrcab \"'\n\u00e9")),
        max_size=40))
    def test_never_raises_and_answers_one_of_two_things(self, template):
        problem = text_template_problem(template)
        values = rendering_values(template)
        if problem is not None:
            assert problem.kind in (
                KIND_NOT_A_FORMAT_STRING, KIND_BETWEEN_DOUBLED_BRACES,
                KIND_INSIDE_ANOTHER_PLACEHOLDER,
                KIND_JSON_OBJECT_IN_SINGLE_BRACES, KIND_NO_VALUE_FITS)
            assert problem.message
            assert values is None
        else:
            assert values is None or isinstance(values, dict)

    @given(st.text(max_size=40))
    def test_never_raises_on_any_text(self, template):
        text_template_problem(template)
        rendering_values(template)
