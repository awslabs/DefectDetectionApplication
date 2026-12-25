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

"""``render_template``: a value that holds braces, beside other text.

A text template puts its dotted placeholders
(``{llm.<nodeId>.generated_text}``, ``{trigger.payload}``, ...) into the
template and then formats the result with ``str.format``, which resolves
the flat placeholders and the template's own ``{{`` / ``}}``. That second
pass used to read the braces of the value that had just been put in:

- a JSON object, empty braces or a single brace raised ``ValueError``
  (``Invalid format specifier``, ``Format string contains positional
  fields``, ``Single '}' encountered in format string``), which failed the
  output node and, for a node of the completion phase, the run;
- the name of a run value in braces was replaced by that value;
- doubled braces lost one brace of each pair.

An answer in which the anomaly mode of a VLM/LLM node finds a verdict
holds a JSON object, so ``Verdict: {llm.<nodeId>.generated_text}`` as the
``payload_template`` of an ``mqtt_publish`` node failed on such an answer.

The tests of the first class and the first node test pin the fixed
behaviour: the rendered text carries the value as it is. Every one of
them fails on the code before the fix. The node tests run the output
processor with an injected fake client -- no network.

That fix reached a placeholder that ``str.format`` reads as a field of
its own. In three other template forms the value was still formatted as
part of the template:

- between doubled braces, ``{{llm.<nodeId>.generated_text}}``: the value
  became the body of a placeholder, so a flat JSON answer rendered as it
  is, the word ``confidence`` rendered the run's confidence, and a number
  or a single brace raised;
- inside another placeholder, ``{count:{fmt.width}}`` or
  ``{count:{width}}``: the value became a format specification;
- in a template that is not a valid format string, such as one with a
  stray brace: the value was scanned with the template, and its text
  could complete it.

The second node test and the three classes after it pin what these forms
do now. The text of a value is never read as part of the template: the
first two forms raise a ``ValueError`` that names the placeholder, the
third raises the error of the template's own text, and each does so in
the same way for every value. Every one of these tests fails on the code
before that change. The last class pins what the change leaves as it
was.
"""

import pytest

import workflow_engine_test_utils  # noqa: F401 - sets COMPONENT_WORK_PATH

from workflow_engine.output_bindings import (
    OutputBindingError,
    OutputBindingProcessor,
    render_template,
)


NODE_ID = "llm_1"
ANSWER_PLACEHOLDER = "{llm.llm_1.generated_text}"

#: What a model answers in anomaly mode: the verdict as a JSON object.
VERDICT_ANSWER = '{"is_anomalous": true, "confidence": 0.98}'

#: Answers that hold braces. Before the fix each of them either raised or
#: came out as another text.
ANSWERS_WITH_BRACES = [
    pytest.param(VERDICT_ANSWER, id="json_object"),
    pytest.param(
        '{\n  "is_anomalous": false,\n  "confidence": 0.5\n}',
        id="json_object_pretty_printed"),
    pytest.param(
        'Result: {"is_anomalous": false, "confidence": 0.5} as asked.',
        id="json_object_in_a_sentence"),
    pytest.param(
        '```json\n{"is_anomalous": true, "confidence": 0.9}\n```',
        id="json_object_in_a_code_fence"),
    pytest.param("An empty set {} is shown.", id="empty_braces"),
    pytest.param("a { b", id="single_opening_brace"),
    pytest.param("a } b", id="single_closing_brace"),
    pytest.param("set {{1, 2}} seen", id="doubled_braces"),
    pytest.param(
        "I am {confidence} sure.", id="name_of_a_run_value_in_braces"),
    pytest.param("see {0}", id="number_in_braces"),
]

#: Values for the three forms in which a value used to be formatted as
#: part of the template, by test id. The first seven are texts that
#: ``str.format`` reads as syntax: a placeholder, a positional field, an
#: attribute, an index, empty braces and a single brace. The others are
#: a verdict answer, a sentence, and what those forms rendered from: the
#: name of a run value, a width and a format specification.
VALUES = {
    "name_of_a_run_value_in_braces": "{inference_json}",
    "number_in_braces": "{0}",
    "dotted_name_in_braces": "{x.y}",
    "index_in_braces": "{x[0]}",
    "empty_braces": "{}",
    "single_opening_brace": "{",
    "single_closing_brace": "}",
    "json_object": VERDICT_ANSWER,
    "sentence": "The part is fine.",
    "name_of_a_run_value": "confidence",
    "width_as_text": "8",
    "width_as_number": 8,
    "format_specification": ">6",
}

#: One test for each of them.
EVERY_VALUE = pytest.mark.parametrize(
    "value", list(VALUES.values()), ids=list(VALUES))


def run_metadata(answer):
    """A post-run metadata slice: the flat verdict keys beside the node's
    own record and the trigger context."""
    return {
        "is_anomalous": True,
        "confidence": 0.98,
        "llm": {NODE_ID: {"generated_text": answer}},
        "trigger": {"payload": '{"body": {"part": "A-17"}}'},
    }


def run_metadata_with(value):
    """Run metadata that holds ``value`` wherever a template of the
    three forms reads one: as the answer, as the trigger payload and as
    what a placeholder inside another one names."""
    metadata = run_metadata(value)
    metadata["trigger"]["payload"] = value
    metadata.update({
        "count": 7,
        "items": [1, 2, 3],
        "width": value,
        "fmt": {"width": value},
        "idx": {"i": value},
    })
    return metadata


def refusal(placeholder):
    """The message of the ``ValueError`` for a placeholder that stands
    between doubled braces or inside another placeholder."""
    return (
        "template placeholder {" + placeholder + "} stands between "
        "doubled braces or inside another placeholder; write it in single "
        "braces, outside any other placeholder")


def mqtt_publish_document(payload_template):
    """A compiled document with one ``mqtt_publish`` node."""
    return {
        "schemaVersion": 1,
        "executorBindings": [{
            "nodeId": "mqtt1",
            "binding": "mqtt_publish",
            "parameters": {
                "broker_host": "broker.local",
                "topic": "dda/results/part1",
                "payload_template": payload_template,
            },
            "upstreamNodeIds": [],
            "downstreamNodeIds": [],
        }],
    }


# ---------------------------------------------------------------------------
# The function
# ---------------------------------------------------------------------------

class TestValueWithBracesBesideOtherText:
    @pytest.mark.parametrize("answer", ANSWERS_WITH_BRACES)
    def test_the_value_is_rendered_as_it_is(self, answer):
        rendered = render_template(
            "Verdict: " + ANSWER_PLACEHOLDER + " (local model)",
            run_metadata(answer))
        assert rendered == "Verdict: " + answer + " (local model)"

    def test_a_node_record_is_rendered_as_its_text(self):
        """A placeholder that names a whole record substitutes the text
        of the dict, which holds braces as well."""
        metadata = run_metadata(VERDICT_ANSWER)
        rendered = render_template("node: {llm.llm_1}", metadata)
        assert rendered == "node: " + str(metadata["llm"][NODE_ID])

    def test_the_trigger_payload_is_rendered_as_it_is(self):
        """``{trigger.payload}`` is the raw payload of the trigger
        message, which is JSON text for most senders."""
        rendered = render_template(
            "received {trigger.payload}", run_metadata("fine"))
        assert rendered == 'received {"body": {"part": "A-17"}}'

    def test_the_template_keeps_its_own_braces_and_flat_placeholders(self):
        """The template's doubled braces and its flat placeholders are
        formatted as before, around a value that holds braces."""
        rendered = render_template(
            '{{"score": {confidence}, "answer": ' + ANSWER_PLACEHOLDER + "}}",
            run_metadata(VERDICT_ANSWER))
        assert rendered == \
            '{"score": 0.98, "answer": ' + VERDICT_ANSWER + "}"


# ---------------------------------------------------------------------------
# The node: mqtt_publish with a text payload_template
# ---------------------------------------------------------------------------

class TestMqttPublishTextPayload:
    def test_a_verdict_answer_beside_other_text_is_published(self):
        published = []

        def mqtt(host, port, topic, payload, qos, *args):
            published.append((topic, payload))

        OutputBindingProcessor(mqtt_publisher=mqtt)(
            None,
            mqtt_publish_document("Verdict: " + ANSWER_PLACEHOLDER),
            run_metadata(VERDICT_ANSWER))
        assert published == [
            ("dda/results/part1", "Verdict: " + VERDICT_ANSWER),
        ]

    def test_a_placeholder_between_doubled_braces_fails_the_node(self):
        """The node fails with the same message for every answer, and
        nothing is published. Before, the verdict answer was published
        as it is and the answer ``confidence`` as ``Verdict: 0.98``."""
        published = []

        def mqtt(host, port, topic, payload, qos, *args):
            published.append((topic, payload))

        document = mqtt_publish_document(
            "Verdict: {{llm.llm_1.generated_text}}")
        messages = set()
        for answer in (VERDICT_ANSWER, "confidence", "{"):
            with pytest.raises(OutputBindingError) as raised:
                OutputBindingProcessor(mqtt_publisher=mqtt)(
                    None, document, run_metadata(answer))
            messages.add(str(raised.value))
        assert messages == {
            "Output binding(s) failed: node mqtt1: "
            + refusal("llm.llm_1.generated_text"),
        }
        assert published == []


# ---------------------------------------------------------------------------
# The three forms in which a value used to be formatted with the template
# ---------------------------------------------------------------------------

class TestPlaceholderBetweenDoubledBraces:
    @pytest.mark.parametrize("template, placeholder", [
        ("{{llm.llm_1.generated_text}}", "llm.llm_1.generated_text"),
        ("Verdict: {{llm.llm_1.generated_text}}",
         "llm.llm_1.generated_text"),
        ("{{trigger.payload}} {is_anomalous}", "trigger.payload"),
    ])
    @EVERY_VALUE
    def test_the_template_is_refused_whatever_the_value(
            self, template, placeholder, value):
        """By the template's syntax ``{{`` and ``}}`` are literal braces,
        so the value of a placeholder between them would be formatted as
        the body of a placeholder. No value is put in: the template
        raises, and the message names the placeholder."""
        with pytest.raises(ValueError) as raised:
            render_template(template, run_metadata_with(value))
        assert str(raised.value) == refusal(placeholder)


class TestPlaceholderInsideAnotherOne:
    @pytest.mark.parametrize("template, placeholder", [
        ("{count:{fmt.width}}", "fmt.width"),
        ("{items[{idx.i}]}", "idx.i"),
        ("{count:{width}}", "width"),
    ])
    @EVERY_VALUE
    def test_the_template_is_refused_whatever_the_value(
            self, template, placeholder, value):
        """The value of the inner placeholder would be the format
        specification or the index of the outer one. That holds for a
        flat inner placeholder too, which ``str.format`` resolves
        itself. No value is put in: the template raises, and the message
        names the inner placeholder."""
        with pytest.raises(ValueError) as raised:
            render_template(template, run_metadata_with(value))
        assert str(raised.value) == refusal(placeholder)


class TestTemplateThatIsNotAFormatString:
    @pytest.mark.parametrize("template, error", [
        ("Verdict: {llm.llm_1.generated_text} }",
         "Single '}' encountered in format string"),
        ("{ {llm.llm_1.generated_text}",
         "unexpected '{' in field name"),
    ])
    def test_the_template_fails_for_its_own_text_whatever_the_value(
            self, template, error):
        """A stray brace makes the template fail. The value is not put
        in, so its text cannot complete the template or change the
        error: before, ``{`` as the answer rendered the first template
        as ``Verdict: { }`` and ``}`` the second as ``{ }``. One test
        per template, over all values, because some values already gave
        this error."""
        outcomes = {}
        for name, value in VALUES.items():
            try:
                outcomes[name] = (
                    "renders",
                    render_template(template, run_metadata_with(value)))
            except Exception as raised:  # noqa: BLE001 - kept as outcome
                outcomes[name] = (type(raised).__name__, str(raised))
        assert outcomes == {name: ("ValueError", error) for name in VALUES}


# ---------------------------------------------------------------------------
# Left as it was
# ---------------------------------------------------------------------------

class TestWhatStaysAsItWas:
    @EVERY_VALUE
    def test_single_braces_render_the_value_as_it_is(self, value):
        """What to write in place of the forms above: the placeholder
        in single braces, outside any other placeholder."""
        rendered = render_template(
            "Verdict: {llm.llm_1.generated_text}", run_metadata_with(value))
        assert rendered == "Verdict: " + str(value)

    @EVERY_VALUE
    def test_three_braces_put_braces_around_the_value(self, value):
        """``{{`` and ``}}`` around a placeholder in single braces: the
        placeholder is a field of its own, and its value is rendered as
        it is between the template's braces."""
        rendered = render_template(
            "{{{llm.llm_1.generated_text}}}", run_metadata_with(value))
        assert rendered == "{" + str(value) + "}"

    @pytest.mark.parametrize("template, rendered", [
        ("{count:8}", "       7"),
        ("{confidence:.2f}", "0.98"),
    ])
    def test_a_format_specification_of_the_template_is_applied(
            self, template, rendered):
        """A format specification that the template itself holds is the
        template's own syntax."""
        assert render_template(
            template, run_metadata_with("fine")) == rendered

    def test_doubled_braces_around_a_flat_name_are_literal(self):
        """``{{confidence}}`` is the text ``{confidence}`` by the
        template's syntax, and no placeholder stands between its
        braces."""
        assert render_template(
            "{{confidence}}", run_metadata_with("fine")) == "{confidence}"

    def test_a_placeholder_that_does_not_resolve_is_not_refused(self):
        """A placeholder that names no run value has no value to put
        in, so it is not refused. Between doubled braces ``str.format``
        reads its text as a field and fails on the lookup, as before."""
        with pytest.raises(AttributeError):
            render_template("{{llm.nope.x}}", run_metadata_with("fine"))
