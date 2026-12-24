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

The tests of the first two classes pin the fixed behaviour: the rendered
text carries the value as it is. Every one of them fails on the code
before the fix. The node test runs the output processor with an injected
fake client -- no network.

The last class pins a form that the fix leaves exactly as it was: a
placeholder between doubled braces, which ``str.format`` does not read as
a field of its own.
"""

import pytest

import workflow_engine_test_utils  # noqa: F401 - sets COMPONENT_WORK_PATH

from workflow_engine.output_bindings import (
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


def run_metadata(answer):
    """A post-run metadata slice: the flat verdict keys beside the node's
    own record and the trigger context."""
    return {
        "is_anomalous": True,
        "confidence": 0.98,
        "llm": {NODE_ID: {"generated_text": answer}},
        "trigger": {"payload": '{"body": {"part": "A-17"}}'},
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

        document = {
            "schemaVersion": 1,
            "executorBindings": [{
                "nodeId": "mqtt1",
                "binding": "mqtt_publish",
                "parameters": {
                    "broker_host": "broker.local",
                    "topic": "dda/results/part1",
                    "payload_template": "Verdict: " + ANSWER_PLACEHOLDER,
                },
                "upstreamNodeIds": [],
                "downstreamNodeIds": [],
            }],
        }
        OutputBindingProcessor(mqtt_publisher=mqtt)(
            None, document, run_metadata(VERDICT_ANSWER))
        assert published == [
            ("dda/results/part1", "Verdict: " + VERDICT_ANSWER),
        ]


# ---------------------------------------------------------------------------
# Left as it was: a placeholder that is no field of its own
# ---------------------------------------------------------------------------

class TestPlaceholderBetweenDoubledBraces:
    @pytest.mark.parametrize("template, rendered", [
        ("{{llm.llm_1.generated_text}}", VERDICT_ANSWER),
        ("Verdict: {{llm.llm_1.generated_text}}",
         "Verdict: " + VERDICT_ANSWER),
    ])
    def test_a_flat_json_answer_renders_as_before(self, template, rendered):
        """By the template's syntax ``{{`` and ``}}`` are literal braces,
        yet the placeholder between them has always been replaced. With
        a flat JSON answer its braces pair up with the template's, and
        the answer comes out as it is. A deployed workflow may rely on
        that, so the value is put in here as it always was."""
        assert render_template(
            template, run_metadata(VERDICT_ANSWER)) == rendered
