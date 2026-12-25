"""Unit tests for compiling the ``nibbler_inference`` node.

On device architectures the node is executor-level and joins the
frame-capture plan on the terms of ``llm_inference``: the GStreamer branch
feeding each fed VideoFrames input port gains the synthetic frame-capture
sink chain (``videoconvert ! capsfilter I420 ! jpegenc ! multifilesink
location={work_dir}/bedrock_frame_<feeder>.jpg``), and the compiler emits a
``nibbler_inference`` executor binding carrying the node's 13 effective
parameters plus the per-port ``capturePaths`` (``None`` for an unfed port).
The node is not opaque: a pipeline element wired behind it still gets the
frames, through a tee beside the capture branch. A feeder shared with an
``llm_inference`` node has one capture file. The node compiles for every
device architecture. In simulation it resolves to its stub
(``sim_nibbler_inference``): no capture sink and no ``capturePaths``.

Workflows without the node compile exactly as before; that is pinned by
the goldens of ``test_compiler_s3_upload.py`` and
``test_property_zero_trigger_preservation.py``.
"""

from __future__ import annotations

import pytest

from workflow_core.catalog import DEVICE_ARCHITECTURES
from workflow_core.compiler import CompiledPipelineDocument, compile
from workflow_core.compiler.compiler import (
    BINDING_LLM_INFERENCE,
    BINDING_NIBBLER_INFERENCE,
)
from workflow_core.nibbler_invocation import NODE_TYPE_NIBBLER_INFERENCE
from workflow_core.serializer import (
    Connection,
    Node,
    PortEndpoint,
    Position,
    WorkflowGraph,
)
from workflow_core.validator import validate

ARCH = "arm64_jp7"

_CAPTURE_CHAIN = ["videoconvert", "capsfilter", "jpegenc", "multifilesink"]

PROMPT = "Describe any visible defect on the part in one sentence."

#: The effective parameters of a node that sets only its prompt: the
#: catalog defaults.
DEFAULT_PARAMETERS = {
    "base_url": "http://127.0.0.1:8085/v1",
    "model": "qwen4-35b-a3b-nibbler",
    "api_key_file": "",
    "prompt_template": PROMPT,
    "system_prompt": "",
    "anomaly_mode": False,
    "send_images": True,
    "max_image_dimension": None,
    "reasoning_effort": "high",
    "max_tokens": 1024,
    "temperature": 0.7,
    "top_p": 1.0,
    "timeout_s": 60,
}


def _node(node_id, type_id, **parameters):
    return Node(id=node_id, type=type_id, position=Position(0.0, 0.0),
                parameters=parameters)


def _connect(cid, source, target):
    return Connection(
        id=cid,
        source=PortEndpoint(node=source[0], port=source[1]),
        target=PortEndpoint(node=target[0], port=target[1]),
    )


def _graph(nodes, connections):
    return WorkflowGraph(nodes=nodes, connections=connections)


def _compile_ok(graph, arch=ARCH, simulation=False):
    document = compile(graph, arch, simulation=simulation)
    assert isinstance(document, CompiledPipelineDocument), document
    return document


def _all_elements(document):
    return [e for s in document.segments for e in s["elements"]]


def _bindings(document, kind="nibbler_inference"):
    return [b for b in document.executor_bindings if b["binding"] == kind]


def _capture_sinks(document):
    return [e for e in _all_elements(document) if e["factory"] == "multifilesink"]


def _nibbler(node_id="nibbler", **extra):
    parameters = {"prompt_template": PROMPT}
    parameters.update(extra)
    return _node(node_id, "nibbler_inference", **parameters)


def _publish(node_id="publish"):
    return _node(node_id, "mqtt_publish", broker_host="broker.local",
                 topic="plant/line1/result")


def basic_graph(**nibbler_parameters):
    """folder_source -> nibbler_inference -> mqtt_publish."""
    return _graph(
        nodes=[
            _node("source", "folder_source", location="/data/images"),
            _nibbler(**nibbler_parameters),
            _publish(),
        ],
        connections=[
            _connect("c1", ("source", "out"), ("nibbler", "in")),
            _connect("c2", ("nibbler", "out"), ("publish", "in")),
        ],
    )


def reference_graph():
    """A camera on ``in`` and a second source on ``reference``."""
    return _graph(
        nodes=[
            _node("camera", "icam_source"),
            _node("golden", "folder_source", location="/aws_dda/ref/golden.jpg"),
            _nibbler(),
            _publish(),
        ],
        connections=[
            _connect("c1", ("camera", "out"), ("nibbler", "in")),
            _connect("c2", ("golden", "out"), ("nibbler", "reference")),
            _connect("c3", ("nibbler", "out"), ("publish", "in")),
        ],
    )


def capture_behind_graph():
    """folder_source -> nibbler_inference -> capture: a pipeline element
    behind the node."""
    return _graph(
        nodes=[
            _node("source", "folder_source", location="/data/images"),
            _nibbler(),
            _node("keep", "capture", output_path="/out"),
        ],
        connections=[
            _connect("c1", ("source", "out"), ("nibbler", "in")),
            _connect("c2", ("nibbler", "out"), ("keep", "in")),
        ],
    )


def shared_feeder_graph():
    """One source feeding an llm_inference and a nibbler_inference node."""
    return _graph(
        nodes=[
            _node("source", "folder_source", location="/data/images"),
            _node("local", "llm_inference", modelName="opt-125m",
                  prompt_template=PROMPT),
            _nibbler(),
            _publish(),
        ],
        connections=[
            _connect("c1", ("source", "out"), ("local", "in")),
            _connect("c2", ("source", "out"), ("nibbler", "in")),
            _connect("c3", ("local", "out"), ("publish", "in")),
            _connect("c4", ("nibbler", "out"), ("publish", "in")),
        ],
    )


class TestBindingName:
    def test_the_binding_is_named_after_the_node_type(self):
        assert BINDING_NIBBLER_INFERENCE == "nibbler_inference"
        assert BINDING_NIBBLER_INFERENCE == NODE_TYPE_NIBBLER_INFERENCE
        assert BINDING_NIBBLER_INFERENCE != BINDING_LLM_INFERENCE


class TestDeviceCompilation:
    def test_the_graph_validates_with_zero_errors(self):
        for graph in (basic_graph(), reference_graph(), capture_behind_graph()):
            errors = [f for f in validate(graph) if f.severity == "error"]
            assert errors == [], errors

    @pytest.mark.parametrize("arch", DEVICE_ARCHITECTURES)
    def test_compiles_on_every_device_architecture(self, arch):
        document = _compile_ok(basic_graph(), arch=arch)
        (binding,) = _bindings(document)
        assert binding["nodeId"] == "nibbler"
        assert binding["parameters"] == DEFAULT_PARAMETERS
        assert binding["capturePaths"] == {
            "in": "{work_dir}/bedrock_frame_source.jpg", "reference": None}
        assert [s["args"]["location"] for s in _capture_sinks(document)] == \
            ["{work_dir}/bedrock_frame_source.jpg"]

    def test_compiles_for_arm64_nvidia_as_for_arm64_jp7(self):
        # arm64_nvidia runs the JetPack 7 image: the node compiles for it
        # to the binding it gets on arm64_jp7.
        assert "arm64_nvidia" in DEVICE_ARCHITECTURES
        document = _compile_ok(basic_graph(), arch="arm64_nvidia")
        assert document.target_arch == "arm64_nvidia"
        (binding,) = _bindings(document)
        assert binding["binding"] == "nibbler_inference"
        (jp7_binding,) = _bindings(_compile_ok(basic_graph(), arch="arm64_jp7"))
        assert binding == jp7_binding

    def test_binding_carries_the_13_effective_parameters(self):
        document = _compile_ok(basic_graph())
        (binding,) = _bindings(document)
        assert binding == {
            "nodeId": "nibbler",
            "binding": "nibbler_inference",
            "parameters": DEFAULT_PARAMETERS,
            "upstreamNodeIds": ["source"],
            "downstreamNodeIds": ["publish"],
            "capturePaths": {
                "in": "{work_dir}/bedrock_frame_source.jpg",
                "reference": None,
            },
        }
        assert list(binding["parameters"]) == [
            "base_url", "model", "api_key_file", "prompt_template",
            "system_prompt", "anomaly_mode", "send_images",
            "max_image_dimension", "reasoning_effort", "max_tokens",
            "temperature", "top_p", "timeout_s",
        ]

    def test_the_nodes_own_values_overlay_the_defaults(self):
        configured = {
            "base_url": "http://192.168.1.50:8086/v1",
            "model": "mistral-5-nano",
            "api_key_file": "/aws_dda/nibbler/api_key",
            "system_prompt": "You are a meticulous visual quality inspector.",
            "anomaly_mode": True,
            "send_images": False,
            "max_image_dimension": 640,
            "reasoning_effort": "high",
            "max_tokens": 512,
            "temperature": 0.2,
            "top_p": 0.9,
            "timeout_s": 20,
        }
        document = _compile_ok(basic_graph(**configured))
        (binding,) = _bindings(document)
        expected = dict(DEFAULT_PARAMETERS)
        expected.update(configured)
        assert binding["parameters"] == expected
        # The capture plan follows the wiring, not send_images: the device
        # decides at run time whether it reads the captured frame.
        assert binding["capturePaths"]["in"] == \
            "{work_dir}/bedrock_frame_source.jpg"

    def test_feeder_branch_ends_in_the_capture_chain(self):
        document = _compile_ok(basic_graph())
        (segment,) = [
            s for s in document.segments
            if any(e["nodeId"] == "source" for e in s["elements"])
        ]
        tail = segment["elements"][-4:]
        assert [e["factory"] for e in tail] == _CAPTURE_CHAIN
        assert all(e["nodeId"] is None for e in tail)
        assert tail[1]["args"] == {"caps": "video/x-raw,format=I420"}
        assert tail[3]["args"] == {
            "location": "{work_dir}/bedrock_frame_source.jpg"}

    def test_no_element_is_tagged_with_the_node(self):
        # Executor-level: the node has no GStreamer element of its own.
        document = _compile_ok(basic_graph())
        assert not [e for e in _all_elements(document)
                    if e["nodeId"] == "nibbler"]

    def test_the_node_adds_no_plugin_dependency(self):
        with_node = _compile_ok(basic_graph())
        without_node = _compile_ok(_graph(
            nodes=[
                _node("source", "folder_source", location="/data/images"),
                _node("model", "model_inference", modelName="widget-anomaly-v3"),
                _publish(),
            ],
            connections=[
                _connect("c1", ("source", "out"), ("model", "in")),
                _connect("c2", ("model", "out"), ("publish", "in")),
            ],
        ))
        assert set(with_node.plugin_dependencies) <= \
            set(without_node.plugin_dependencies)

    def test_a_second_source_on_reference_gives_a_second_path(self):
        document = _compile_ok(reference_graph())
        (binding,) = _bindings(document)
        assert binding["capturePaths"] == {
            "in": "{work_dir}/bedrock_frame_camera.jpg",
            "reference": "{work_dir}/bedrock_frame_golden.jpg",
        }
        assert binding["upstreamNodeIds"] == ["camera", "golden"]
        assert sorted(s["args"]["location"] for s in _capture_sinks(document)) == [
            "{work_dir}/bedrock_frame_camera.jpg",
            "{work_dir}/bedrock_frame_golden.jpg",
        ]
        # Each feeder's own branch ends in its capture chain.
        for feeder in ("camera", "golden"):
            (segment,) = [
                s for s in document.segments
                if any(e["nodeId"] == feeder for e in s["elements"])
            ]
            assert [e["factory"] for e in segment["elements"]][-4:] == \
                _CAPTURE_CHAIN

    def test_reference_graph_compiles_on_every_device_architecture(self):
        for arch in DEVICE_ARCHITECTURES:
            document = _compile_ok(reference_graph(), arch=arch)
            (binding,) = _bindings(document)
            assert binding["capturePaths"]["reference"] == \
                "{work_dir}/bedrock_frame_golden.jpg", arch
            assert len(_capture_sinks(document)) == 2, arch


class TestTheNodeIsNotOpaque:
    def test_a_capture_node_behind_the_node_still_gets_frames(self):
        document = _compile_ok(capture_behind_graph())
        factories = [e["factory"] for e in _all_elements(document)]
        assert factories.count("tee") == 1
        (tee,) = [e for e in _all_elements(document) if e["factory"] == "tee"]
        tee_name = tee["args"]["name"]

        # The feeder ends in the tee; two branches hang off it.
        (feeder_segment,) = [
            s for s in document.segments
            if any(e["nodeId"] == "source" for e in s["elements"])
        ]
        assert feeder_segment["elements"][-1]["factory"] == "tee"
        branches = [s for s in document.segments if s["from"] == tee_name]
        assert len(branches) == 2

        # The continuation: the capture node's own elements.
        (continuation,) = [
            s for s in branches
            if any(e["nodeId"] == "keep" for e in s["elements"])
        ]
        assert continuation["elements"][0]["factory"] == "queue"
        assert "emlcapture" in [e["factory"] for e in continuation["elements"]]

        # The capture branch: the frame the Nibbler node reads.
        (capture_branch,) = [s for s in branches if s is not continuation]
        assert [e["factory"] for e in capture_branch["elements"]] == \
            ["queue"] + _CAPTURE_CHAIN
        assert capture_branch["elements"][-1]["args"] == {
            "location": "{work_dir}/bedrock_frame_source.jpg"}

        (binding,) = _bindings(document)
        assert binding["capturePaths"] == {
            "in": "{work_dir}/bedrock_frame_source.jpg", "reference": None}
        assert binding["downstreamNodeIds"] == ["keep"]

    def test_the_capture_node_is_fed_on_every_device_architecture(self):
        for arch in DEVICE_ARCHITECTURES:
            document = _compile_ok(capture_behind_graph(), arch=arch)
            factories = [e["factory"] for e in _all_elements(document)]
            assert "tee" in factories and "emlcapture" in factories, arch
            assert len(_capture_sinks(document)) == 1, arch


class TestSharedFeeder:
    def test_one_capture_file_for_an_llm_and_a_nibbler_node(self):
        document = _compile_ok(shared_feeder_graph(), arch="arm64_jp7")
        assert [s["args"]["location"] for s in _capture_sinks(document)] == \
            ["{work_dir}/bedrock_frame_source.jpg"]
        (local,) = _bindings(document, "llm_inference")
        (nibbler,) = _bindings(document)
        expected = {"in": "{work_dir}/bedrock_frame_source.jpg",
                    "reference": None}
        assert local["capturePaths"] == expected
        assert nibbler["capturePaths"] == expected
        # Bindings stay in graph order: the local node, then the Nibbler
        # node, then the publish node fed by both.
        assert [b["nodeId"] for b in document.executor_bindings] == \
            ["local", "nibbler", "publish"]
        (publish,) = _bindings(document, "mqtt_publish")
        assert publish["upstreamNodeIds"] == ["local", "nibbler"]

    def test_two_nibbler_nodes_on_one_feeder_share_its_file(self):
        graph = _graph(
            nodes=[
                _node("source", "folder_source", location="/data/images"),
                _nibbler("first"),
                _nibbler("second",
                         prompt_template="{nibbler.first.generated_text}"),
                _publish(),
            ],
            connections=[
                _connect("c1", ("source", "out"), ("first", "in")),
                _connect("c2", ("source", "out"), ("second", "in")),
                _connect("c3", ("first", "out"), ("publish", "in")),
                _connect("c4", ("second", "out"), ("publish", "in")),
            ],
        )
        document = _compile_ok(graph)
        assert len(_capture_sinks(document)) == 1
        assert [b["nodeId"] for b in _bindings(document)] == ["first", "second"]
        for binding in _bindings(document):
            assert binding["capturePaths"]["in"] == \
                "{work_dir}/bedrock_frame_source.jpg"


class TestSimulationCompilation:
    def test_simulation_resolves_the_stub_without_captures(self):
        document = _compile_ok(basic_graph(), arch="x86_64", simulation=True)
        assert _bindings(document) == []
        (stub,) = _bindings(document, "sim_nibbler_inference")
        assert stub["nodeId"] == "nibbler"
        assert stub["parameters"] == DEFAULT_PARAMETERS
        assert "capturePaths" not in stub
        assert _capture_sinks(document) == []

    @pytest.mark.parametrize("arch", DEVICE_ARCHITECTURES)
    def test_simulation_on_every_device_architecture(self, arch):
        document = _compile_ok(reference_graph(), arch=arch, simulation=True)
        assert [b["binding"] for b in document.executor_bindings
                if b["nodeId"] == "nibbler"] == ["sim_nibbler_inference"]
        assert _capture_sinks(document) == []
        assert all("capturePaths" not in b for b in document.executor_bindings)
