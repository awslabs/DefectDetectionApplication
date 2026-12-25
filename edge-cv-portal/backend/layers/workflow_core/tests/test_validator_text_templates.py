"""Validate reports a text template of an output node that the device
can render for no run values (``TEXT_TEMPLATE_UNRENDERABLE``).

Four output nodes render a text template on the device with
``render_template``: ``mqtt_publish`` (``payload_template`` with
``payload_format`` text), ``s3_upload`` (``destination``),
``opcua_write`` and ``modbus_write`` (``value_template``). A template
that fails there whatever the run's values are makes a node that can
never send. The validator reports it as an error, so the version does
not pass Validate and the compiler, which runs the validator again,
does not package it.

What is asserted, for each of the four parameters:

- each kind of such a template is reported once, as an error, with the
  node and the parameter, and with what to write instead: a dotted
  placeholder between doubled braces, a placeholder inside another one,
  a JSON object written with single braces, a template that
  ``str.format`` cannot read, and a placeholder that no value fills;
- a template that the device renders is not reported.

The finding code is spelled out here and not imported, so that the
tests of the reported kinds fail on a validator without the check and
the others pass on it.

That the validator's answer is the device's, template by template, is
shown by ``test/backend-test/workflow_engine/
test_text_template_rule_matches_device.py``, which runs the device's
``render_template``.
"""

import pytest

from workflow_core.compiler import CODE_VALIDATION_ERROR, CompileError, compile
from workflow_core.serializer import (
    Connection,
    Node,
    PortEndpoint,
    Position,
    WorkflowGraph,
)
from workflow_core.validator import SEVERITY_ERROR, validate

CODE = "TEXT_TEMPLATE_UNRENDERABLE"

_POS = Position(0.0, 0.0)

#: Node type -> its text template parameter and the other parameters
#: that a valid node of the type needs.
OUTPUT_NODES = {
    "mqtt_publish": ("payload_template", {"topic": "factory/line1/inspection",
                                          "greengrass": True}),
    "s3_upload": ("destination", {}),
    "opcua_write": ("value_template", {
        "endpoint": "opc.tcp://plc.local:4840",
        "node_id": "ns=2;s=Machine1.Reject"}),
    "modbus_write": ("value_template", {"host": "plc.local", "address": 12}),
}
NODE_TYPES = sorted(OUTPUT_NODES)

#: Templates that the device renders for no run values: the template,
#: its kind, and what the message has to hold.
REPORTED = [
    pytest.param(
        "Verdict: {{llm.llm_1.generated_text}}",
        ("placeholder {llm.llm_1.generated_text} stands between doubled "
         "braces",
         "write it in single braces, {llm.llm_1.generated_text}, or in "
         "three braces, {{{llm.llm_1.generated_text}}}"),
        id="between doubled braces"),
    pytest.param(
        "{count:{fmt.width}}",
        ("placeholder {fmt.width} stands inside another placeholder, "
         "{count:{fmt.width}}",
         "write it outside any other placeholder"),
        id="a dotted placeholder in a format specification"),
    pytest.param(
        "{count:{width}}",
        ("placeholder {width} stands inside another placeholder, "
         "{count:{width}}",
         "write it outside any other placeholder"),
        id="a placeholder in a format specification"),
    pytest.param(
        "{items[{idx.i}]}",
        ("placeholder {idx.i} stands inside another placeholder, "
         "{items[{idx.i}]}",
         "write it outside any other placeholder"),
        id="a placeholder in an index"),
    pytest.param(
        '{"verdict": "{bedrock.bedrock_1.verdict}", "station": "{station}"}',
        ("a JSON object written with single braces",
         "write the object's braces doubled, {{ and }}, and its "
         "placeholders in single braces"),
        id="a JSON object in single braces with placeholders"),
    pytest.param(
        '{"station": "S-17", "result": "ok"}',
        ("a JSON object written with single braces",
         "write the object's braces doubled, {{ and }}, and its "
         "placeholders in single braces"),
        id="a JSON object in single braces without a placeholder"),
    pytest.param(
        "Verdict: {llm.llm_1.generated_text} }",
        ("the device cannot read the template (Single '}' encountered in "
         "format string)",
         "a brace that is meant as text is written doubled, {{ or }}"),
        id="a placeholder beside a stray closing brace"),
    pytest.param(
        "{ {llm.llm_1.generated_text}",
        ("the device cannot read the template (unexpected '{' in field "
         "name)",
         "a brace that is meant as text is written doubled, {{ or }}"),
        id="a placeholder beside a stray opening brace"),
    pytest.param(
        "100% {",
        ("the device cannot read the template (Single '{' encountered in "
         "format string)",
         "a brace that is meant as text is written doubled, {{ or }}"),
        id="a stray brace and no placeholder"),
    pytest.param(
        "Result: {}",
        ("placeholder {} fails the node for every value",
         "a placeholder holds the name of a run value"),
        id="a placeholder without a name"),
    pytest.param(
        "{0} of {1}",
        ("placeholder {0} fails the node for every value",
         "a placeholder holds the name of a run value"),
        id="numbered placeholders"),
    pytest.param(
        "{confidence!x}",
        ("placeholder {confidence!x} fails the node for every value",
         "Unknown conversion specifier x"),
        id="an unknown conversion"),
    pytest.param(
        "{llm.llm_1.generated_text:>20}",
        ("placeholder {llm.llm_1.generated_text:>20} fails the node for "
         "every value",
         "a placeholder whose name has a dot takes no conversion and no "
         "format specification: write {llm.llm_1.generated_text}"),
        id="a dotted placeholder with a format specification"),
]

#: Templates that the device renders for some run values.
RENDERED = [
    "{inference_json}",
    "{is_anomalous}",
    "{llm.llm_1.generated_text}",
    "Verdict: {llm.llm_1.generated_text}",
    "anomaly={is_anomalous} confidence={confidence}",
    "{confidence:.2f} at {trigger.payload_json.body.station}",
    "{count:8} {count:04d} {label!r:>12}",
    "s3://example-bucket/captures/{trigger.payload_json.body.image_key}",
    "{{{llm.llm_1.generated_text}}}",
    '{{"verdict": "{bedrock.bedrock_1.verdict}", "station": "{station}"}}',
    '{{"anomalous": {is_anomalous}, "confidence": {confidence}}}',
    "{{confidence}} is written {confidence}",
    "{not_a_run_value} stays as it is",
    "{trigger[payload]} and {items[0]}",
    "true",
    "1",
    "plain text, 100%",
]


def _node(node_id, node_type, parameters):
    return Node(id=node_id, type=node_type, position=_POS,
                parameters=dict(parameters))


def _conn(conn_id, source_node, target_node):
    return Connection(
        id=conn_id,
        source=PortEndpoint(source_node, "out"),
        target=PortEndpoint(target_node, "in"),
    )


def _output_node(node_type, node_id="out1", **overrides):
    _, parameters = OUTPUT_NODES[node_type]
    return _node(node_id, node_type, dict(parameters, **overrides))


def _graph(*output_nodes):
    """A folder source and a model, with every output node fed: by the
    model, or by the source for the node that takes frames."""
    nodes = [_node("src", "folder_source", {"location": "/data/images"}),
             _node("inf", "model_inference",
                   {"modelName": "widget-anomaly-v3"})]
    connections = [_conn("c0", "src", "inf")]
    for index, node in enumerate(output_nodes):
        feeder = "src" if node.type == "s3_upload" else "inf"
        connections.append(_conn("c{0}".format(index + 1), feeder, node.id))
    return WorkflowGraph(nodes=nodes + list(output_nodes),
                         connections=connections)


def _with_template(node_type, template, node_id="out1"):
    parameter, _ = OUTPUT_NODES[node_type]
    return _graph(_output_node(node_type, node_id, **{parameter: template}))


def _reported(graph):
    return [finding for finding in validate(graph) if finding.code == CODE]


def _errors(graph):
    return [finding for finding in validate(graph)
            if finding.severity == SEVERITY_ERROR]


# --------------------------------------------------------------------------
# A template that the device renders for no run values
# --------------------------------------------------------------------------

@pytest.mark.parametrize("node_type", NODE_TYPES)
@pytest.mark.parametrize("template, message_parts", REPORTED)
class TestATemplateTheDeviceCannotRender:
    def test_is_reported_once_with_the_node_and_the_parameter(
            self, node_type, template, message_parts):
        parameter, _ = OUTPUT_NODES[node_type]
        (finding,) = _reported(_with_template(node_type, template, "out-7"))
        assert finding.severity == SEVERITY_ERROR
        assert finding.node_id == "out-7"
        assert finding.connection_id is None
        assert finding.message.startswith(
            "Node 'out-7': parameter '{0}': ".format(parameter))

    def test_the_message_says_what_is_wrong_and_what_to_write(
            self, node_type, template, message_parts):
        (finding,) = _reported(_with_template(node_type, template))
        for part in message_parts:
            assert part in finding.message

    def test_it_is_the_only_error_of_the_graph(
            self, node_type, template, message_parts):
        errors = _errors(_with_template(node_type, template))
        assert [error.code for error in errors] == [CODE]

    def test_the_compiler_does_not_compile_the_version(
            self, node_type, template, message_parts):
        (finding,) = _reported(_with_template(node_type, template))
        result = compile(_with_template(node_type, template), "x86_64")
        assert isinstance(result, list)
        (error,) = result
        assert isinstance(error, CompileError)
        assert error.code == CODE_VALIDATION_ERROR
        assert error.node_id == "out1"
        assert error.message == finding.message


# --------------------------------------------------------------------------
# A template that the device renders
# --------------------------------------------------------------------------

@pytest.mark.parametrize("node_type", NODE_TYPES)
class TestATemplateTheDeviceRenders:
    @pytest.mark.parametrize("template", RENDERED)
    def test_is_not_reported(self, node_type, template):
        graph = _with_template(node_type, template)
        assert _reported(graph) == []
        assert _errors(graph) == []

    def test_the_default_template_is_not_reported(self, node_type):
        graph = _graph(_output_node(node_type))
        assert _reported(graph) == []

    @pytest.mark.parametrize("value", [None, ""])
    def test_a_cleared_template_is_not_reported(self, node_type, value):
        # The device renders its default template then. A parameter that
        # must have a value is V4's finding.
        assert _reported(_with_template(node_type, value)) == []

    @pytest.mark.parametrize("value", [7, True, ["{"], {"a": "{"}])
    def test_a_value_that_is_not_text_is_left_to_the_type_check(
            self, node_type, value):
        assert _reported(_with_template(node_type, value)) == []


# --------------------------------------------------------------------------
# One finding per node; JSON mode; the advice for a JSON object
# --------------------------------------------------------------------------

class TestWhichNodesAreJudged:
    def test_each_node_with_such_a_template_is_reported(self):
        graph = _graph(
            _output_node("mqtt_publish", "mqtt_a",
                         payload_template="{count:{width}}"),
            _output_node("mqtt_publish", "mqtt_b",
                         payload_template="{inference_json}"),
            _output_node("opcua_write", "opcua_a",
                         value_template="{{llm.llm_1.is_anomalous}}"),
            _output_node("modbus_write", "modbus_a",
                         value_template="{is_anomalous}"),
            _output_node("s3_upload", "s3_a",
                         destination="s3://bucket/{trigger.payload} }"),
        )
        assert sorted(finding.node_id for finding in _reported(graph)) == [
            "mqtt_a", "opcua_a", "s3_a"]

    @pytest.mark.parametrize("template", [
        '{"verdict": "{bedrock.bedrock_1.verdict}"}',
        '["{bedrock.bedrock_1.verdict}", {"id": "{ulid}"}]',
    ])
    def test_a_json_mode_template_is_not_a_text_template(self, template):
        graph = _graph(_output_node(
            "mqtt_publish", payload_format="json", payload_template=template))
        assert _reported(graph) == []
        assert _errors(graph) == []

    def test_the_same_template_in_text_mode_is_reported(self):
        graph = _graph(_output_node(
            "mqtt_publish", payload_format="text",
            payload_template='{"verdict": "{bedrock.bedrock_1.verdict}"}'))
        (finding,) = _reported(graph)
        assert finding.node_id == "out1"

    def test_mqtt_publish_is_told_of_json_mode_for_a_json_object(self):
        template = '{"verdict": "{bedrock.bedrock_1.verdict}"}'
        (finding,) = _reported(_with_template("mqtt_publish", template))
        assert finding.message.endswith(
            ", or keep them single and set 'payload_format' to json")

    @pytest.mark.parametrize(
        "node_type", ["s3_upload", "opcua_write", "modbus_write"])
    def test_the_other_nodes_have_no_json_mode_to_be_told_of(self, node_type):
        template = '{"verdict": "{bedrock.bedrock_1.verdict}"}'
        (finding,) = _reported(_with_template(node_type, template))
        assert "payload_format" not in finding.message

    def test_a_node_of_another_type_is_not_judged(self):
        # digital_output has a condition and no text template.
        graph = _graph(_node("dio", "digital_output", {
            "pin": 17, "signal_type": "pulse",
            "condition": "is_anomalous == true"}))
        assert _reported(graph) == []
