"""``bedrock_inference`` ``send_images`` (feature: bedrock-text-only-requests).

Unchecked, the request carries the prompt and the system prompt only, for
a model that accepts no image content block: Amazon Ergo-1.0 refuses one
with a ValidationException before generating anything.

Pinned here:

- catalog: ``send_images`` appended last, a ``bool`` defaulting to
  checked; the ``model`` examples offer ``us.amazon.ergo-1.0``;
- ``sends_images``: absent, blank and true values attach the images,
  false values (``False``, ``"false"``, ``0``) make a text-only request;
- the Invocation_Builder: absent or checked keeps the pre-feature
  request; unchecked sends one text block (the prompt with its format's
  instruction) and keeps the system prompt, the token limit and the
  request fields, whatever images or reference files were passed;
- ``text_only_conflicts`` and the validator: BEDROCK_TEXT_ONLY_INPUTS
  fires once per text-only node that sets an option needing an image,
  naming each, and never for a node that sends its images;
- the compiler: the binding carries the value, checked by default.
"""

import pytest

from workflow_core.anomaly_invocation import (
    ADDITIONAL_MODEL_REQUEST_FIELDS_PARAMETER,
    ANSWER_FORMAT_INSPECTION,
    BEDROCK_JSON_INSTRUCTION,
    KIND_DOCUMENT,
    KIND_IMAGE,
    SEND_IMAGES_PARAMETER,
    ReferenceFile,
    build_bedrock_invocation,
    sends_images,
    text_only_conflicts,
)
from workflow_core.catalog import get_node_type
from workflow_core.compiler import CompiledPipelineDocument, compile
from workflow_core.serializer import (
    Connection,
    Node,
    PortEndpoint,
    Position,
    WorkflowGraph,
)
from workflow_core.validator import (
    CODE_BEDROCK_TEXT_ONLY_INPUTS,
    SEVERITY_ERROR,
    is_parameter_value_valid,
    validate,
)

ERGO = "us.amazon.ergo-1.0"
_IMAGE = b"\xff\xd8\xffinput"
_REFERENCE = b"\xff\xd8\xffreference"


def _parameter(name):
    (param,) = [p for p in get_node_type("bedrock_inference").parameters
                if p.name == name]
    return param


class TestCatalog:
    def test_appended_last_as_a_bool_checked_by_default(self):
        names = [p.name for p in get_node_type("bedrock_inference").parameters]
        assert names[-1] == SEND_IMAGES_PARAMETER
        assert names.count(SEND_IMAGES_PARAMETER) == 1
        param = _parameter(SEND_IMAGES_PARAMETER)
        assert param.param_type == "bool"
        assert param.default is True
        assert param.required is False
        assert param.constraints == {}
        assert param.depends_on is None
        assert param.multiline is False
        assert param.examples == [True, False]
        for value in (True, False):
            assert is_parameter_value_valid(param, value)

    def test_the_model_examples_offer_ergo(self):
        model = _parameter("model")
        assert model.examples[-1] == ERGO
        assert is_parameter_value_valid(model, ERGO)
        assert model.default == "us.amazon.nova-lite-v1:0"
        assert SEND_IMAGES_PARAMETER in model.description


class TestSendsImages:
    @pytest.mark.parametrize("raw", [None, "", "  ", True, "true", " True ",
                                     1, "1"])
    def test_absent_blank_or_true_attaches_the_images(self, raw):
        parameters = {} if raw is None else {SEND_IMAGES_PARAMETER: raw}
        assert sends_images(parameters) is True

    @pytest.mark.parametrize("raw", [False, "false", " FALSE ", 0, "0"])
    def test_false_values_make_a_text_only_request(self, raw):
        assert sends_images({SEND_IMAGES_PARAMETER: raw}) is False


class TestInvocation:
    @pytest.mark.parametrize("value", [None, True, "true", ""])
    def test_absent_or_checked_keeps_the_pre_feature_request(self, value):
        parameters = {"prompt": "Compare.", "model": "us.amazon.nova-pro-v1:0"}
        if value is not None:
            parameters[SEND_IMAGES_PARAMETER] = value
        kwargs = build_bedrock_invocation(
            parameters, _IMAGE, _REFERENCE).converse_kwargs()
        assert kwargs == {
            "modelId": "us.amazon.nova-pro-v1:0",
            "messages": [{"role": "user", "content": [
                {"text": "Compare.\n\n" + BEDROCK_JSON_INSTRUCTION},
                {"text": "Input image:"},
                {"image": {"format": "jpeg", "source": {"bytes": _IMAGE}}},
                {"text": "Reference image:"},
                {"image": {"format": "jpeg", "source": {"bytes": _REFERENCE}}},
            ]}],
            "inferenceConfig": {"maxTokens": 256},
        }

    def test_unchecked_sends_the_prompt_alone(self):
        invocation = build_bedrock_invocation(
            {"prompt": "Three bolts found; the spec requires four.",
             "model": ERGO, SEND_IMAGES_PARAMETER: False},
            _IMAGE, _REFERENCE)
        assert invocation.images == ()
        assert invocation.attachments == ()
        assert invocation.image_count == 0
        assert invocation.anomaly_mode is True
        assert invocation.converse_kwargs() == {
            "modelId": ERGO,
            "messages": [{"role": "user", "content": [
                {"text": "Three bolts found; the spec requires four.\n\n"
                         + BEDROCK_JSON_INSTRUCTION},
            ]}],
            "inferenceConfig": {"maxTokens": 256},
        }

    def test_unchecked_freeform_sends_the_prompt_verbatim(self):
        invocation = build_bedrock_invocation(
            {"prompt": "Summarize the shift.", "anomaly_mode": False,
             SEND_IMAGES_PARAMETER: "false"}, None)
        assert invocation.anomaly_mode is False
        assert invocation.converse_kwargs()["messages"] == [
            {"role": "user", "content": [{"text": "Summarize the shift."}]}]

    def test_unchecked_keeps_the_system_prompt_limit_and_request_fields(self):
        kwargs = build_bedrock_invocation(
            {"prompt": "p", "model": ERGO, "system_prompt": "Be terse.",
             "max_tokens": 2048,
             ADDITIONAL_MODEL_REQUEST_FIELDS_PARAMETER:
                 '{"inferenceConfig": {"topK": 20}}',
             SEND_IMAGES_PARAMETER: False}, None).converse_kwargs()
        assert kwargs["system"] == [{"text": "Be terse."}]
        assert kwargs["inferenceConfig"] == {"maxTokens": 2048}
        assert kwargs["additionalModelRequestFields"] == {
            "inferenceConfig": {"topK": 20}}
        assert [list(block) for block in kwargs["messages"][0]["content"]] \
            == [["text"]]

    def test_unchecked_attaches_no_reference_file(self):
        references = [ReferenceFile(KIND_IMAGE, "jpeg", _REFERENCE),
                      ReferenceFile(KIND_DOCUMENT, "pdf", b"%PDF-1.7")]
        invocation = build_bedrock_invocation(
            {"prompt": "p", SEND_IMAGES_PARAMETER: False}, None,
            references=references)
        assert invocation.images == ()
        assert invocation.attachments == ()
        assert invocation.document_count == 0
        assert len(invocation.converse_kwargs()["messages"][0]["content"]) == 1


class TestConflicts:
    _ALL = {"answer_format": ANSWER_FORMAT_INSPECTION,
            "crop_detection_index": 0,
            "reference_payload_path": "refs.0.image",
            "annotate": "true"}

    def test_a_request_with_images_has_none(self):
        assert text_only_conflicts(self._ALL, reference_connected=True) == []
        assert text_only_conflicts(
            dict(self._ALL, **{SEND_IMAGES_PARAMETER: True}),
            reference_connected=True) == []

    def test_text_only_with_the_defaults_has_none(self):
        assert text_only_conflicts(
            {SEND_IMAGES_PARAMETER: False, "answer_format": "legacy",
             "crop_detection_index": None, "reference_payload_path": "",
             "annotate": False},
            reference_connected=False) == []

    def test_each_image_option_is_named_in_order(self):
        assert text_only_conflicts(
            dict(self._ALL, **{SEND_IMAGES_PARAMETER: False}),
            reference_connected=True) == [
                "'answer_format' is inspection",
                "'crop_detection_index' is set",
                "the 'reference' input port is connected",
                "'reference_payload_path' is set",
                "'annotate' is checked",
            ]


# ---------------------------------------------------------------------------
# Validator and compiler
# ---------------------------------------------------------------------------

_POS = Position(0.0, 0.0)


def _node(node_id, node_type, **parameters):
    return Node(id=node_id, type=node_type, position=_POS, parameters=parameters)


def _conn(cid, source, target, target_port="in"):
    return Connection(id=cid, source=PortEndpoint(source, "out"),
                      target=PortEndpoint(target, target_port))


def _graph(reference=False, **bedrock_parameters):
    """cam -> bedrock.in, bedrock -> mqtt; with ``reference``, also a
    folder source -> bedrock.reference."""
    nodes = [_node("cam", "icam_source"),
             _node("bedrock", "bedrock_inference", **bedrock_parameters),
             _node("mqtt", "mqtt_publish", broker_host="10.0.0.12",
                   topic="factory/line1")]
    connections = [_conn("c1", "cam", "bedrock"),
                   _conn("c3", "bedrock", "mqtt")]
    if reference:
        nodes.append(_node("ref", "folder_source",
                           location="/aws_dda/ref/golden.jpg"))
        connections.append(
            _conn("c2", "ref", "bedrock", target_port="reference"))
    return WorkflowGraph(nodes=nodes, connections=connections)


def _text_only_findings(graph):
    return [f for f in validate(graph)
            if f.code == CODE_BEDROCK_TEXT_ONLY_INPUTS]


class TestValidator:
    def test_a_text_only_node_makes_a_valid_graph(self):
        graph = _graph(model=ERGO, send_images=False)
        assert [f for f in validate(graph) if f.severity == SEVERITY_ERROR] == []

    @pytest.mark.parametrize("reference", [False, True])
    def test_a_node_sending_its_images_raises_no_finding(self, reference):
        assert _text_only_findings(_graph(reference=reference)) == []
        assert _text_only_findings(
            _graph(reference=reference, send_images=True, annotate=True)) == []

    @pytest.mark.parametrize("parameters, reference, phrase", [
        ({"answer_format": "inspection"}, False,
         "'answer_format' is inspection"),
        ({"crop_detection_index": 0}, False, "'crop_detection_index' is set"),
        ({}, True, "the 'reference' input port is connected"),
        ({"reference_payload_path": "refs.0.image"}, False,
         "'reference_payload_path' is set"),
        ({"annotate": True}, False, "'annotate' is checked"),
    ])
    def test_each_image_option_is_one_error_on_the_node(
            self, parameters, reference, phrase):
        (finding,) = _text_only_findings(
            _graph(reference=reference, send_images=False, **parameters))
        assert finding.severity == SEVERITY_ERROR
        assert finding.node_id == "bedrock"
        assert phrase in finding.message
        assert "'send_images' is unchecked" in finding.message

    def test_several_options_are_one_finding_naming_each(self):
        (finding,) = _text_only_findings(_graph(
            reference=True, send_images=False, annotate=True,
            reference_payload_path="refs.0.image"))
        assert ("the 'reference' input port is connected and "
                "'reference_payload_path' is set and 'annotate' is checked"
                in finding.message)


class TestCompiler:
    def _binding(self, graph):
        document = compile(graph, "arm64_jp6")
        assert isinstance(document, CompiledPipelineDocument), document
        (binding,) = [b for b in document.executor_bindings
                      if b["binding"] == "bedrock_inference"]
        return binding

    def test_default_is_carried_as_checked(self):
        assert self._binding(_graph())["parameters"][SEND_IMAGES_PARAMETER] \
            is True

    def test_unchecked_is_carried_with_the_model(self):
        parameters = self._binding(
            _graph(model=ERGO, send_images=False))["parameters"]
        assert parameters[SEND_IMAGES_PARAMETER] is False
        assert parameters["model"] == ERGO

    def test_a_conflict_does_not_compile(self):
        result = compile(_graph(reference=True, send_images=False),
                         "arm64_jp6")
        assert not isinstance(result, CompiledPipelineDocument)
        assert any(SEND_IMAGES_PARAMETER in e.message for e in result)
