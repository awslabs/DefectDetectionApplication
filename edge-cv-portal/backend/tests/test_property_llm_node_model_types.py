"""Property test: which registered model a workflow node may name
(llamacpp-engine-support).

**Feature: llamacpp-engine-support, Property 20: LLM records and workflow nodes**

**Validates: Requirements 10.14, 14.1, 15.1**

The workflow validator's half of the property, as it stands while the LLM
node runs vLLM records alone:

* _For any_ node type with a model reference and any model type of the
  record that the reference names, the validator reports
  ``MODEL_REF_UNRESOLVED`` exactly when the node is not ``llm_inference``
  and the record is an LLM record (``vllm`` or ``llamacpp``), or the node
  is ``llm_inference`` and the record is not a ``vllm`` record.

The workflow designer's half is the frontend test
``edge-cv-portal/frontend/src/pages/workflows/
modelMatchesNodeType.property.test.ts``: the designer offers a record for a
node exactly when the validator accepts it there. Each of the two tests
states the table below in its own code, so the rule is not checked against
the module that implements it, and neither test reads the other's copy.

The node types are the catalog's node types with a ``model_ref`` parameter
and one made-up type of a use case's own, because a Custom_Node_Type may
declare such a parameter too. The validator is called as the validation
endpoint calls it: with a catalog, and with a registry snapshot that maps
a model's name to its record.
"""
from hypothesis import given, settings
from hypothesis import strategies as st

from workflow_core.catalog import NODE_CATALOG
from workflow_core.catalog.models import (
    CATEGORY_INFERENCE,
    NodeTypeDescriptor,
    ParameterDescriptor,
    PortDescriptor,
    PORT_TYPE_INFERENCE_META,
)
from workflow_core.serializer import Node, Position, WorkflowGraph
from workflow_core.validator import validate

MODEL_REF_UNRESOLVED = 'MODEL_REF_UNRESOLVED'

# The rule, as the design states it. The kinds of node, and the kinds of
# model type a record can carry.
LLM_NODE = 'llm_inference'
OTHER_NODE = 'every other node'
VLLM = 'vllm'
LLAMACPP = 'llamacpp'
OTHER_TYPE = 'any other type'
NO_TYPE = 'none'

#: The table: whether a node accepts a record as its model.
ACCEPTED = {
    (LLM_NODE, VLLM): True,
    (LLM_NODE, LLAMACPP): False,
    (LLM_NODE, OTHER_TYPE): False,
    (LLM_NODE, NO_TYPE): False,
    (OTHER_NODE, VLLM): False,
    (OTHER_NODE, LLAMACPP): False,
    (OTHER_NODE, OTHER_TYPE): True,
    (OTHER_NODE, NO_TYPE): True,
}

#: The model types of the Portal's vision records.
VISION_MODEL_TYPES = (
    'classification',
    'classification-robust',
    'segmentation',
    'segmentation-robust',
    'object_detection',
    'instance_segmentation',
    'anomaly_detection',
)


def node_kind(node_type):
    return LLM_NODE if node_type == 'llm_inference' else OTHER_NODE


def record_kind(model_type):
    if model_type is None:
        return NO_TYPE
    if model_type == 'vllm':
        return VLLM
    if model_type == 'llamacpp':
        return LLAMACPP
    return OTHER_TYPE


# --------------------------------------------------------------------------
# The node types
# --------------------------------------------------------------------------

#: A node type of a use case's own that names a model.
CUSTOM_NODE = NodeTypeDescriptor(
    type_id='custom_scorer',
    category=CATEGORY_INFERENCE,
    display_name='Custom scorer',
    inputs=[PortDescriptor('in', PORT_TYPE_INFERENCE_META)],
    outputs=[PortDescriptor('out', PORT_TYPE_INFERENCE_META)],
    parameters=[
        ParameterDescriptor('model', 'model_ref', required=True,
                            default=None, constraints={'min_length': 1}),
    ],
    mappings=[],
    hardware_dependent=False,
)

CATALOG = list(NODE_CATALOG) + [CUSTOM_NODE]


def model_reference_parameters(descriptor):
    return [parameter.name for parameter in descriptor.parameters
            if parameter.param_type == 'model_ref']


#: Node type -> the names of its ``model_ref`` parameters, for every node
#: type that has one.
MODEL_REFERENCES = {
    descriptor.type_id: model_reference_parameters(descriptor)
    for descriptor in CATALOG if model_reference_parameters(descriptor)
}

#: What a node needs beside its model, so that the graphs are nodes as a
#: user configures them.
OTHER_PARAMETERS = {
    'llm_inference': {'prompt_template': 'Describe: {label}'},
}


def node_of(node_id, node_type, reference):
    parameters = dict(OTHER_PARAMETERS.get(node_type, {}))
    for name in MODEL_REFERENCES[node_type]:
        parameters[name] = reference
    return Node(id=node_id, type=node_type, position=Position(0.0, 0.0),
                parameters=parameters)


# --------------------------------------------------------------------------
# Generators
# --------------------------------------------------------------------------

node_types = st.sampled_from(sorted(MODEL_REFERENCES))

#: Names as the registry holds them: mixed case, dots, underscores.
model_names = st.text(
    alphabet=('abcdefghijklmnopqrstuvwxyz'
              'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
              '0123456789-._'),
    min_size=1, max_size=30)

#: A model type that is not an LLM type: a vision type, or any other text,
#: which holds the near misses of the two LLM types.
other_model_types = st.one_of(
    st.sampled_from(VISION_MODEL_TYPES),
    st.text(max_size=20).filter(
        lambda model_type: model_type not in ('vllm', 'llamacpp')))


@st.composite
def records(draw, name, model_type):
    """A record of the registry snapshot for ``model_type``: the stored
    item, or the bare type, which the validator takes for a record too."""
    item = {
        'training_id': 'training-' + name,
        'model_name': name,
        'model_version': '1.0.0',
        'status': 'Completed',
    }
    if model_type is None:
        # A record from before records had a type: no key, or no value.
        if draw(st.booleans()):
            item['model_type'] = None
        return item
    if draw(st.booleans()):
        return model_type
    item['model_type'] = model_type
    return item


@st.composite
def workflows(draw):
    """A registry that holds a record of every kind, and a graph with one
    node for each record. Returns the snapshot, the nodes, and for each
    node its type, the model it names and that model's type."""
    names = draw(st.lists(model_names, min_size=4, max_size=4, unique=True))
    model_types = draw(st.permutations(
        ['vllm', 'llamacpp', draw(other_model_types), None]))
    snapshot = {}
    nodes = []
    placements = []
    for index, (name, model_type) in enumerate(zip(names, model_types)):
        snapshot[name] = draw(records(name, model_type))
        node_type = draw(node_types)
        nodes.append(node_of('n{0}'.format(index), node_type, name))
        placements.append((node_type, name, model_type))
    return snapshot, nodes, placements


def resolution_findings(nodes, snapshot):
    findings = validate(WorkflowGraph(nodes=list(nodes)), catalog=CATALOG,
                        model_registry=snapshot)
    return [finding for finding in findings
            if finding.code == MODEL_REF_UNRESOLVED]


# --------------------------------------------------------------------------
# Property
# --------------------------------------------------------------------------

@settings(deadline=None)
@given(workflow=workflows())
def test_a_node_is_refused_its_model_exactly_where_the_table_refuses_it(
        workflow):
    """**Feature: llamacpp-engine-support, Property 20: LLM records and
    workflow nodes**

    **Validates: Requirements 10.14, 14.1, 15.1**

    For any node type with a model reference and any model type of the
    record it names, the validator reports ``MODEL_REF_UNRESOLVED`` for the
    node exactly when the table refuses the pair, once, and the finding
    names the node, the reference and what was wrong with the record's
    type. A node's finding does not depend on the other nodes of the graph
    or on the other records of the registry.
    """
    snapshot, nodes, placements = workflow

    findings = resolution_findings(nodes, snapshot)

    refused = {
        node.id: placement for node, placement in zip(nodes, placements)
        if not ACCEPTED[(node_kind(placement[0]), record_kind(placement[2]))]
    }
    assert sorted(finding.node_id for finding in findings) == sorted(refused)
    for finding in findings:
        node_type, name, model_type = refused[finding.node_id]
        assert finding.severity == 'error'
        assert "Node '{0}'".format(finding.node_id) in finding.message
        assert "model reference '{0}'".format(name) in finding.message
        assert "node type '{0}'".format(node_type) in finding.message
        if node_kind(node_type) == LLM_NODE:
            # The LLM node asks for a vLLM record, whatever it was given.
            assert "requires a 'vllm'-typed model" in finding.message
        else:
            # Every other node names the record's own type.
            assert "'{0}'-typed record".format(model_type) in finding.message


# --------------------------------------------------------------------------
# Fixed cases
# --------------------------------------------------------------------------

def test_the_node_types_hold_the_llm_node_and_the_vision_node():
    """Guards the generator: both rows of the table are node types of the
    catalog, so the property is not about the made-up type alone."""
    assert {'llm_inference', 'model_inference'} <= {
        descriptor.type_id for descriptor in NODE_CATALOG
        if model_reference_parameters(descriptor)}
    assert 'custom_scorer' in MODEL_REFERENCES


def test_the_finding_for_a_vllm_record_on_the_vision_node_reads_as_before():
    """**Validates: Requirements 14.1**

    The finding for a vLLM record on ``model_inference`` has the text it
    had before llama.cpp records existed, character for character.
    """
    node = Node(id='inf1', type='model_inference',
                position=Position(0.0, 0.0),
                parameters={'modelName': 'opt-125m'})

    findings = resolution_findings(
        [node], {'opt-125m': {'model_type': 'vllm'}})

    assert [(finding.severity, finding.node_id, finding.connection_id,
             finding.message) for finding in findings] == [(
        'error', 'inf1', None,
        "Node 'inf1': model reference 'opt-125m' (parameter 'modelName') "
        "resolves to a 'vllm'-typed record, but node type "
        "'model_inference' requires a non-'vllm' model")]
