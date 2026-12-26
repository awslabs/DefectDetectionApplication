# Copyright 2025 Amazon Web Services, Inc.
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
"""The Portal's rule for a text template is the device's ``render_template``.

The Portal's Validate reports a text template of an output node that the
device can render for no run values (``TEXT_TEMPLATE_UNRENDERABLE``). The
rule is ``workflow_core.text_template``, which follows
``workflow_engine.output_bindings.render_template`` step by step but
cannot import it: the Portal does not hold the device's module. This
file is what holds the two together. It renders templates with the
device's function and asserts, template by template:

- a template that the rule reports raises with every set of run values
  tried: the fixed sets below and sets built here from the template's
  own text, without the rule;
- a template that the rule does not report renders with the run values
  that the rule gives for it (``rendering_values``). The device's
  function is the judge of those values.

So a change to ``render_template`` that makes a template of the corpus
render or fail, and a change to the rule, both fail here. The corpus is
hand-written templates of every kind, every template of up to four
symbols over a small alphabet, and templates drawn from a fixed seed.

The rule is imported from the vendored copy of ``workflow_core``, which
``test_vendored_catalog_mirror.py`` holds byte for byte to the Portal's.
"""
import itertools
import random
import re

import pytest

from workflow_engine.output_bindings import render_template
from workflow_engine.vendor.workflow_core.serializer import (
    Connection,
    Node,
    PortEndpoint,
    Position,
    WorkflowGraph,
)
from workflow_engine.vendor.workflow_core.text_template import (
    KIND_BETWEEN_DOUBLED_BRACES,
    KIND_INSIDE_ANOTHER_PLACEHOLDER,
    KIND_JSON_OBJECT_IN_SINGLE_BRACES,
    KIND_NO_VALUE_FITS,
    KIND_NOT_A_FORMAT_STRING,
    rendering_values,
    text_template_problem,
)
from workflow_engine.vendor.workflow_core.validator import validate


# ---------------------------------------------------------------------------
# Run values
# ---------------------------------------------------------------------------

def run_values(answer, payload="part A-17", label="scratch", **more):
    """The values of a run, as an output node gets them."""
    values = {
        "is_anomalous": True, "confidence": 0.9312, "count": 7,
        "label": label, "none": None, "items": [1, 2, 3], "width": 9,
        "station": "S-17",
        "llm": {"llm_1": {"generated_text": answer, "is_anomalous": False,
                          "confidence": 0.5}},
        "bedrock": {"bedrock_1": {"text": answer, "verdict": "NOK",
                                  "detections": [{"label": "dent"}]}},
        "trigger": {"payload": payload, "topic": "line/4",
                    "payload_json": {"body": {"image_key": "a/b.jpg"}}},
        "fmt": {"width": 8, "spec": ">6"}, "idx": {"i": 1},
        "a.b": answer,
    }
    values.update(more)
    return values


#: Texts that a value may hold, the ones that ``str.format`` would read
#: as syntax among them.
VALUE_TEXTS = [
    "The part is fine.", '{"is_anomalous": true, "confidence": 0.98}',
    "{}", "{", "}", "{confidence}", "8", 8,
]

FIXED_VALUES = [{}] + [run_values(text) for text in VALUE_TEXTS] + [
    run_values(text, text, text, width=text, fmt={"width": text, "spec": text},
               idx={"i": text})
    for text in VALUE_TEXTS
] + [
    {name: kind for name in ("is_anomalous", "confidence", "count", "label",
                             "none", "items", "width", "llm", "bedrock",
                             "trigger", "fmt", "idx", "x", "w", "a")}
    for kind in ("text", 7, 0.5, True, None, [], {})
]

_NAME_AFTER_A_BRACE = re.compile(r"\{([^{}!:\[\].]*)")
_KEY_IN_BRACKETS = re.compile(r"\[([^\[\]]*)\]")


def values_from_the_text(template):
    """Sets of run values built from the text of ``template``, without
    the rule: every name that follows a brace gets, in turn, a text,
    numbers, a boolean, null, lists and objects whose keys are the keys
    that the template writes in brackets. A key that holds a brace is
    left out: the rule takes it for the key of no run value (see the
    last test of this file)."""
    names = sorted(set(n for n in _NAME_AFTER_A_BRACE.findall(template) if n))
    keys = sorted(set(k for k in _KEY_IN_BRACKETS.findall(template)
                      if k and "{" not in k and "}" not in k))
    text_keys = [key for key in keys if not key.isdecimal()]
    length = min(max([int(k) for k in keys if k.isdecimal()] or [0]) + 1, 50)
    kinds = ["x" * 12, 7, 0.5, True, None, [], {}]
    kinds += [[leaf] * length for leaf in ("x" * 12, 7)]
    kinds += [[[leaf] * length] * length for leaf in ("x" * 12, 7)]
    for leaf in ("x" * 12, 7):
        kinds.append({key: leaf for key in text_keys})
        kinds.append({key: {inner: leaf for inner in text_keys}
                      for key in text_keys})
        kinds.append({key: [leaf] * length for key in text_keys})
    for kind in kinds:
        yield {name: kind for name in names}
    rng = random.Random(template)
    for _ in range(24 if len(names) > 1 else 0):
        yield {name: rng.choice(kinds) for name in names if rng.random() < 0.8}


def renders(template, values):
    try:
        render_template(template, values)
    except Exception:  # noqa: BLE001 - the outcome is the point
        return False
    return True


def assert_the_rule_is_the_device(template):
    """The two assertions of this file, for one template."""
    problem = text_template_problem(template)
    if problem is not None:
        rendering = [values for values in itertools.chain(
            FIXED_VALUES, values_from_the_text(template))
            if renders(template, values)]
        assert not rendering, (
            "the rule reports {0!r} ({1}), but the device renders it with "
            "{2!r}".format(template, problem.kind, rendering[0]))
        return
    values = rendering_values(template)
    assert values is not None, "the rule does not judge {0!r}".format(template)
    assert renders(template, values), (
        "the rule does not report {0!r} and names {1!r}, but the device does "
        "not render it with them".format(template, values))


# ---------------------------------------------------------------------------
# Hand-written templates of every kind
# ---------------------------------------------------------------------------

REPORTED = {
    KIND_BETWEEN_DOUBLED_BRACES: [
        "{{llm.llm_1.generated_text}}", "Verdict: {{llm.llm_1.generated_text}}",
        "{{trigger.payload}} {is_anomalous}", "{{{{bedrock.bedrock_1.text}}}}",
        "{{llm.llm_1.generated_text}} and {llm.llm_1.generated_text}",
        "{{llm.nope.x}}", "{{a.b}}", "{{items.0}}",
        "s3://bucket/{{trigger.payload}}/frame.jpg",
    ],
    KIND_INSIDE_ANOTHER_PLACEHOLDER: [
        "{count:{fmt.width}}", "{label:{fmt.spec}}", "{count:{width}}",
        "{count:>{width}}", "{count:{width}d}", "{items[{idx.i}]}",
        "{items[{width}]}", "{count:{inference_json}}",
        "{count:{inference_json:.0}}", "{count:{nope}}",
        "{count:{}}", "{count:{llm.llm_1.generated_text}}",
        "{count:{width:{count}}}", "{count:{fmt[width]}}",
    ],
    KIND_JSON_OBJECT_IN_SINGLE_BRACES: [
        '{"verdict": "{bedrock.bedrock_1.verdict}", "anomalous": '
        '"{bedrock.bedrock_1.is_anomalous}", "station": "{station}"}',
        '{"verdict": "{bedrock.bedrock_1.verdict}"}',
        '{"verdict": "{verdict}"}',
        '{"station": "S-17", "result": "ok"}',
        '{"a": 1, "b": 2}', '{\n  "a": "{label}",\n  "b": "{count}"\n}',
        '[{"a": "{label}"}]', '{"a": {"b": "{label}"}}',
    ],
    KIND_NOT_A_FORMAT_STRING: [
        "Verdict: {llm.llm_1.generated_text} }", "{ {llm.llm_1.generated_text}",
        "{{llm.llm_1.generated_text}", "{llm.llm_1.generated_text}}",
        "{", "}", "100% {", "a } b", "{count", "{count!r", "{count:{",
        "{items[", "{a{b}}", '{"a": "}"}',
    ],
    KIND_NO_VALUE_FITS: [
        "{}", "Result: {}", "{0} of {1}", "a {0}", "{!r}", "{:>5}",
        "{count!x}", "{a.}", "{a[]}", "{count:.}", "{count:1.2.3}",
        "{count:,_}", "{count:99999999999999999999}",
        "{llm.llm_1.generated_text:>20}", "{llm.llm_1.generated_text!r}",
        "{nope.x:>5}", "{a:d} {a:s}", "{a[0]:d} {a[x]}", "{a.real[0]}",
        "{count:{{width}}}", "{a[}]}", "{count:{d[1]}} {d:d}",
        "{{trigger.keys}} {trigger[keys]}",
    ],
}

RENDERED = [
    "", "plain text", "{inference_json}", "{is_anomalous}", "{confidence}",
    "{llm.llm_1.generated_text}", "Verdict: {llm.llm_1.generated_text}",
    "anomaly={is_anomalous} confidence={confidence}",
    "s3://example-bucket/captures/{trigger.payload_json.body.image_key}",
    "{{{llm.llm_1.generated_text}}}",
    '{{"verdict": "{bedrock.bedrock_1.verdict}", "station": "{station}"}}',
    '{{"anomalous": {is_anomalous}, "confidence": {confidence}}}',
    "{{confidence}}", "{{{confidence}}}", "{not_a_run_value}", "{nope:>12}",
    "{count:8}", "{count:04d}", "{confidence:.2f}", "{confidence:.1%}",
    "{label!r}", "{label!s:.3}", "{label:^10}", "{label:*<10}", "{count:,}",
    "{count:#x}", "{count:+}", "{count: }", "{count:c}", "{label:.2f}",
    "{none:>4}", "{items[0]}", "{items[2]:>3}", "{trigger[payload]}",
    "{llm[llm_1][generated_text]}", "{label[0]}", "{a[x]:d} {a[y]:s}",
    "{a[0]:d} {a[1]:s}", "{a[x][y]:d} {a[x][z]}", "{count.real:d}",
    "{label.upper!r}", "{{label.upper}}", "{{trigger.items}}", "{part-ref:d}",
    "{Verdict: }", "{ b }", '{"a": 1}', "{0}", "{12}", "{a}\n",
    "{count:{d[1]}}", "{count:{w:.0}8}", "{count:{metadata_json:.0}}",
    "{count:1000}", "{inference_json[0]}",
    "100%", "%s $x #y", "a\nb",
]


@pytest.mark.parametrize("kind, template", [
    (kind, template) for kind, templates in REPORTED.items()
    for template in templates])
def test_a_reported_template_never_renders_on_the_device(kind, template):
    problem = text_template_problem(template)
    assert problem is not None and problem.kind == kind
    assert_the_rule_is_the_device(template)


@pytest.mark.parametrize("template", RENDERED)
def test_a_template_that_is_not_reported_renders_on_the_device(template):
    assert text_template_problem(template) is None
    assert_the_rule_is_the_device(template)


# ---------------------------------------------------------------------------
# Every short template, and templates drawn from a fixed seed
# ---------------------------------------------------------------------------

SYMBOLS = ["{", "}", ":", "!", "[", "]", ".", "x", "0", "{a.b}", "{w}"]

PIECES = [
    "", " ", "Verdict: ", "a=", "é ü 漢", "\n", "[0]", "!r", ":>5", ".", ":",
    "x.y", '"k": ', "100%", "a.b", "llm.llm_1.generated_text", ", ", "0", "d",
    "{{", "}}", "{{", "}}", "{", "}", "{}", "{0}", "{!r}", "{count",
    "{count!}", "{count:{}}", "{items[", "{a[}]}",
    "{is_anomalous}", "{confidence}", "{count}", "{label}", "{none}",
    "{items}", "{inference_json}", "{llm}", "{nope}", "{confidence!r}",
    "{count:>12}", "{confidence:.2f}", "{count:04d}", "{count:{width}}",
    "{items[0]}", "{llm[llm_1][generated_text]}", "{trigger[payload]}",
    "{label:.2f}", "{none:>4}",
    "{llm.llm_1.generated_text}", "{llm.llm_1.confidence}", "{llm.llm_1}",
    "{bedrock.bedrock_1.text}", "{bedrock.bedrock_1.detections.0.label}",
    "{trigger.payload}", "{fmt.width}", "{a.b}", "{items.0}", "{llm.nope.x}",
    "{nope.a}", "{confidence.real}",
]


def short_templates():
    """Every template of one to four of ``SYMBOLS``: 16104 templates."""
    for size in range(1, 5):
        for symbols in itertools.product(SYMBOLS, repeat=size):
            yield "".join(symbols)


def drawn_templates(count=3000, seed=20261225):
    rng = random.Random(seed)
    for _ in range(count):
        yield "".join(rng.choice(PIECES) for _ in range(rng.randint(1, 6)))


def test_every_short_template():
    reported = 0
    for template in short_templates():
        assert_the_rule_is_the_device(template)
        reported += text_template_problem(template) is not None
    # Both answers occur often, so neither assertion is idle.
    assert 6000 < reported < 12000


def test_templates_drawn_from_a_fixed_seed():
    reported = 0
    templates = sorted(set(drawn_templates()))
    for template in templates:
        assert_the_rule_is_the_device(template)
        reported += text_template_problem(template) is not None
    assert len(templates) > 2000
    assert len(templates) * 0.25 < reported < len(templates) * 0.75


# ---------------------------------------------------------------------------
# Validate, for the four parameters that the device renders
# ---------------------------------------------------------------------------

_POS = Position(0.0, 0.0)
OUTPUT_NODES = [
    ("mqtt_publish", "payload_template",
     {"topic": "line/4", "greengrass": True}),
    ("s3_upload", "destination", {}),
    ("opcua_write", "value_template",
     {"endpoint": "opc.tcp://plc.local:4840",
      "node_id": "ns=2;s=Machine1.Reject"}),
    ("modbus_write", "value_template", {"host": "plc.local", "address": 12}),
]


def _nodes_that_validate_reports(template):
    nodes = [
        Node(id="src", type="folder_source", position=_POS,
             parameters={"location": "/data/images"}),
        Node(id="inf", type="model_inference", position=_POS,
             parameters={"modelName": "widget-anomaly-v3"}),
    ]
    connections = [Connection(id="c0", source=PortEndpoint("src", "out"),
                              target=PortEndpoint("inf", "in"))]
    for node_type, parameter, parameters in OUTPUT_NODES:
        nodes.append(Node(id=node_type, type=node_type, position=_POS,
                          parameters=dict(parameters, **{parameter: template})))
    return sorted(
        finding.node_id
        for finding in validate(WorkflowGraph(nodes=nodes,
                                              connections=connections))
        if finding.code == "TEXT_TEMPLATE_UNRENDERABLE")


@pytest.mark.parametrize("template", [
    templates[0] for templates in REPORTED.values()])
def test_validate_reports_the_template_on_each_of_the_four_nodes(template):
    assert _nodes_that_validate_reports(template) == sorted(
        node_type for node_type, _, _ in OUTPUT_NODES)


@pytest.mark.parametrize("template", RENDERED[:12])
def test_validate_reports_no_node_for_a_template_that_renders(template):
    assert _nodes_that_validate_reports(template) == []


# ---------------------------------------------------------------------------
# The one limit of the rule
# ---------------------------------------------------------------------------

def test_a_key_that_holds_a_brace_is_taken_for_no_key_of_a_run_value():
    # str.format reads the text in brackets as a key, braces and all, so
    # a run value with such a key renders these templates, and a
    # trigger's JSON payload can carry any key. The rule reports them
    # all the same: what their author meant, the value of one
    # placeholder as the index of another, never renders.
    assert render_template(
        "{items[{width}]}", {"items": {"{width}": "odd"}, "width": 1}) == "odd"
    assert render_template(
        "{items[{idx.i}]}", {"items": {"{{idx.i}}": "odd"}}) == "odd"
    for template in ("{items[{width}]}", "{items[{idx.i}]}", "{a[}]}"):
        assert text_template_problem(template) is not None
