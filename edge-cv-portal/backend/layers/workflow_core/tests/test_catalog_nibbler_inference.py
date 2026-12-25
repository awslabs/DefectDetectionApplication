"""Unit tests for the ``nibbler_inference`` catalog descriptor.

Asserts the descriptor's identity and ports (those of ``llm_inference``),
its 13 parameters in order with the type, required flag, default,
constraints, examples and ``multiline`` hint of each, that the defaults are
the constants of ``workflow_core.nibbler_invocation``, the tokens the field
help has to carry, what the address pattern accepts and refuses (and that
it is a pattern JavaScript reads the same way), the mappings (executor
binding ``nibbler_inference`` with no GStreamer element and no plugin
dependency on every device architecture, ``sim_nibbler_inference`` for
``sim``), ``hardware_dependent``, the appended catalog position, and the
baseline delta scope (the recorded ``catalog_baseline.json`` covers exactly
the live catalog and its ``nibbler_inference`` entry equals the live
descriptor).
"""

import dataclasses
import json
import os
import re

import pytest

from workflow_core import nibbler_invocation
from workflow_core.catalog import (
    ARCH_SIM,
    CATEGORY_INFERENCE,
    DEVICE_ARCHITECTURES,
    NODE_CATALOG,
    PORT_TYPE_INFERENCE_META,
    PORT_TYPE_VIDEO_FRAMES,
    get_node_type,
    nodes_by_category,
)
from workflow_core.catalog.nodes import BEDROCK_DEFAULT_PROMPT
from workflow_core.validator import check_parameter_value

_HERE = os.path.dirname(os.path.abspath(__file__))

PARAMETER_NAMES = [
    "base_url", "model", "api_key_file", "prompt_template", "system_prompt",
    "anomaly_mode", "send_images", "max_image_dimension", "reasoning_effort",
    "max_tokens", "temperature", "top_p", "timeout_s",
]


def _descriptor():
    descriptor = get_node_type("nibbler_inference")
    assert descriptor is not None
    return descriptor


def _params_by_name(descriptor=None):
    descriptor = descriptor or _descriptor()
    return {param.name: param for param in descriptor.parameters}


class TestNibblerInferenceIdentityAndPorts:
    def test_identity_and_category(self):
        descriptor = _descriptor()
        assert descriptor.type_id == "nibbler_inference"
        assert descriptor.type_id == \
            nibbler_invocation.NODE_TYPE_NIBBLER_INFERENCE
        assert descriptor.category == CATEGORY_INFERENCE
        assert descriptor.display_name == "Nibbler Inference"

    def test_two_frame_inputs_and_one_inference_meta_output(self):
        descriptor = _descriptor()
        assert [(p.name, p.port_type) for p in descriptor.inputs] == [
            ("in", PORT_TYPE_VIDEO_FRAMES),
            ("reference", PORT_TYPE_VIDEO_FRAMES),
        ]
        assert [(p.name, p.port_type) for p in descriptor.outputs] == \
            [("out", PORT_TYPE_INFERENCE_META)]

    def test_the_ports_are_those_of_the_local_node(self):
        local = get_node_type("llm_inference")
        assert _descriptor().inputs == local.inputs
        assert _descriptor().outputs == local.outputs

    def test_listed_last_in_the_inference_section_of_the_palette(self):
        inference = [d.type_id for d in nodes_by_category()[CATEGORY_INFERENCE]]
        assert inference == ["model_inference", "bedrock_inference",
                             "llm_inference", "nibbler_inference"]


class TestNibblerInferenceParameters:
    def test_parameter_names_in_order(self):
        assert [p.name for p in _descriptor().parameters] == PARAMETER_NAMES
        assert len(PARAMETER_NAMES) == 13

    def test_base_url(self):
        param = _params_by_name()["base_url"]
        assert param.param_type == "string"
        assert param.required is True
        assert param.default == "http://127.0.0.1:8085/v1"
        assert param.constraints == {
            "regex": r"^https?://[^\s/?#@]+(/[^\s?#]*)?$", "max_length": 2048}
        assert param.examples == [
            "http://127.0.0.1:8085/v1",
            "http://127.0.0.1:8086/v1",
            "http://192.168.1.50:8085/v1",
        ]
        assert param.multiline is False
        for token in ("8085", "8086", "/v1", "LocalServer", "127.0.0.1",
                      "Qwen4-35B-A3B", "Mistral 5 Nano", "mirrored networking",
                      "local network access", "IP address or localhost",
                      'CHANGELOG entry "Nibbler Inference workflow node"',
                      "an older one skips the node",
                      "LocalServer floor for the node"):
            assert token in param.description, token

    def test_model(self):
        param = _params_by_name()["model"]
        assert param.param_type == "string"
        assert param.required is True
        assert param.default == "qwen4-35b-a3b-nibbler"
        assert param.constraints == {"min_length": 1, "regex": r"\S"}
        assert param.examples == ["qwen4-35b-a3b-nibbler", "mistral-5-nano"]
        assert param.multiline is False
        for token in ("qwen4-35b-a3b-nibbler", "mistral-5-nano",
                      "records an error when they differ", "base_url"):
            assert token in param.description, token

    def test_model_is_plain_text_and_not_a_registry_reference(self):
        descriptor = _descriptor()
        assert "modelName" not in _params_by_name(descriptor)
        assert not [p.name for p in descriptor.parameters
                    if p.param_type == "model_ref"]

    def test_api_key_file(self):
        param = _params_by_name()["api_key_file"]
        assert param.param_type == "string"
        assert param.required is False
        assert param.default == ""
        assert param.constraints == {"max_length": 1024}
        assert param.examples == ["/aws_dda/nibbler/api_key"]
        assert param.multiline is False
        for token in ("/aws_dda/nibbler/api_key", "Only the path is stored",
                      "Bearer token", "readable by root only",
                      "Empty sends no key"):
            assert token in param.description, token

    def test_prompt_template(self):
        param = _params_by_name()["prompt_template"]
        assert param.param_type == "string"
        assert param.required is True
        assert param.default is None
        assert param.constraints == {"min_length": 1}
        assert param.examples == [
            "Describe any visible defect on the part in one sentence.",
            BEDROCK_DEFAULT_PROMPT,
        ]
        assert param.multiline is True
        for token in ("{field}", "{confidence}",
                      "fails the node before any request",
                      '{"is_anomalous": true|false, "confidence": 0..1}',
                      "send_images", "reference port"):
            assert token in param.description, token

    def test_system_prompt(self):
        param = _params_by_name()["system_prompt"]
        assert param.param_type == "string"
        assert param.required is False
        assert param.default == ""
        assert param.constraints == {}
        assert param.examples == [
            "You are a meticulous visual quality inspector.\nAnswer concisely."]
        assert param.examples == \
            _params_by_name(get_node_type("llm_inference"))[
                "system_prompt"].examples
        assert param.multiline is True
        for token in ("verbatim", "no {placeholder} rendering",
                      "Empty sends no system message"):
            assert token in param.description, token

    def test_anomaly_mode(self):
        param = _params_by_name()["anomaly_mode"]
        assert param.param_type == "bool"
        assert param.required is False
        assert param.default is False
        assert param.constraints == {}
        assert param.examples == [True, False]
        assert param.multiline is False
        for token in ("is_anomalous, confidence",
                      "without failing the run",
                      "nibbler.{nodeId}.generated_text"):
            assert token in param.description, token

    def test_send_images(self):
        param = _params_by_name()["send_images"]
        assert param.param_type == "bool"
        assert param.required is False
        assert param.default is True
        assert param.constraints == {}
        assert param.examples == [True, False]
        assert param.multiline is False
        for token in ("Checked (default)", "text only",
                      "the captured frames are not read"):
            assert token in param.description, token

    def test_max_image_dimension(self):
        param = _params_by_name()["max_image_dimension"]
        assert param.param_type == "int"
        assert param.required is False
        assert param.default is None
        assert param.constraints == {"min": 1}
        assert param.examples == [1024, 640]
        assert param.multiline is False

    def test_reasoning_effort(self):
        param = _params_by_name()["reasoning_effort"]
        assert param.param_type == "enum"
        assert param.required is False
        assert param.default == "high"
        assert param.constraints == {"values": ["off", "low", "high", "xhigh"]}
        assert param.examples == ["high", "off"]
        assert param.multiline is False
        for token in ("off, low, high (default) or xhigh",
                      "Each node has its own level",
                      "off is the fast setting",
                      "Thinking counts toward max_tokens",
                      "Mistral 5 Nano has no off"):
            assert token in param.description, token

    def test_max_tokens(self):
        param = _params_by_name()["max_tokens"]
        assert param.param_type == "int"
        assert param.required is False
        assert param.default == 1024 == \
            nibbler_invocation.NIBBLER_DEFAULT_MAX_TOKENS
        assert param.constraints == {"min": 1}
        assert param.examples == [1024, 256]
        assert param.multiline is False
        for token in ("thinking included", "20-30 tokens",
                      "thinking adds a few hundred",
                      "used up before the answer begins"):
            assert token in param.description, token

    def test_temperature(self):
        param = _params_by_name()["temperature"]
        assert param.param_type == "float"
        assert param.required is False
        assert param.default == 0.7
        assert param.constraints == {"min": 0.0, "max": 2.0}
        assert param.examples == [0.7, 0.2]
        assert param.multiline is False

    def test_top_p(self):
        param = _params_by_name()["top_p"]
        assert param.param_type == "float"
        assert param.required is False
        assert param.default == 1.0
        assert param.constraints == {"min_exclusive": 0.0, "max": 1.0}
        assert param.examples == [1.0, 0.9]
        assert param.multiline is False

    def test_timeout_s(self):
        param = _params_by_name()["timeout_s"]
        assert param.param_type == "int"
        assert param.required is False
        assert param.default == 60
        assert param.constraints == {"min": 1, "max": 600}
        assert param.examples == [60, 20]
        assert param.multiline is False
        for token in ("(1-600)", "after 5 seconds"):
            assert token in param.description, token

    @pytest.mark.parametrize(
        "name", ["max_image_dimension", "temperature", "top_p"])
    def test_field_help_shared_with_the_local_node(self, name):
        local = _params_by_name(get_node_type("llm_inference"))[name]
        param = _params_by_name()[name]
        assert param.description == local.description
        assert (param.param_type, param.default, param.constraints,
                param.examples) == (local.param_type, local.default,
                                    local.constraints, local.examples)

    def test_only_the_two_prompts_are_multiline(self):
        assert [p.name for p in _descriptor().parameters if p.multiline] == \
            ["prompt_template", "system_prompt"]

    def test_only_the_address_the_model_and_the_prompt_are_required(self):
        assert [p.name for p in _descriptor().parameters if p.required] == \
            ["base_url", "model", "prompt_template"]

    def test_no_parameter_is_gated(self):
        for param in _descriptor().parameters:
            assert param.depends_on is None, param.name

    def test_every_default_and_example_is_a_valid_value(self):
        for param in _descriptor().parameters:
            for value in [param.default] + list(param.examples):
                if value is None:
                    continue
                assert check_parameter_value(param, value) is None, \
                    (param.name, value)


class TestDefaultsComeFromNibblerInvocation:
    def test_defaults_equal_the_published_constants(self):
        params = _params_by_name()
        assert params["base_url"].default == \
            nibbler_invocation.NIBBLER_DEFAULT_BASE_URL
        assert params["base_url"].constraints["regex"] == \
            nibbler_invocation.NIBBLER_BASE_URL_REGEX
        assert params["model"].default == \
            nibbler_invocation.NIBBLER_DEFAULT_MODEL
        assert params["model"].examples == \
            list(nibbler_invocation.NIBBLER_MODEL_EXAMPLES)
        assert params["reasoning_effort"].default == \
            nibbler_invocation.NIBBLER_DEFAULT_REASONING_EFFORT
        assert params["reasoning_effort"].constraints["values"] == \
            list(nibbler_invocation.NIBBLER_REASONING_EFFORTS)
        assert params["max_tokens"].default == \
            nibbler_invocation.NIBBLER_DEFAULT_MAX_TOKENS
        assert params["timeout_s"].default == \
            nibbler_invocation.NIBBLER_DEFAULT_TIMEOUT_SEC
        assert params["timeout_s"].constraints == {
            "min": nibbler_invocation.NIBBLER_MIN_TIMEOUT_SEC,
            "max": nibbler_invocation.NIBBLER_MAX_TIMEOUT_SEC,
        }

    def test_the_defaults_build_the_default_request(self):
        # The effective parameters of a node that sets only its prompt are
        # the catalog defaults; the request builder reads them as they are.
        effective = {p.name: p.default for p in _descriptor().parameters}
        effective["prompt_template"] = "Describe the part."
        notices = []
        built = nibbler_invocation.build_nibbler_invocation(
            effective, "Describe the part.", notice_sink=notices.append)
        assert notices == []
        assert built.url() == "http://127.0.0.1:8085/v1/chat/completions"
        assert built.request_body() == {
            "model": "qwen4-35b-a3b-nibbler",
            "messages": [{"role": "user", "content": "Describe the part."}],
            "max_tokens": 1024,
            "temperature": 0.7,
            "top_p": 1.0,
            "stream": False,
            "reasoning_effort": "high",
        }
        assert nibbler_invocation.resolve_nibbler_timeout(
            effective["timeout_s"]) == 60
        assert nibbler_invocation.normalize_api_key_file(
            effective["api_key_file"]) is None

    def test_every_thinking_level_has_a_wire_word(self):
        for level in _params_by_name()["reasoning_effort"].constraints["values"]:
            assert level in nibbler_invocation.NIBBLER_REASONING_EFFORT_WIRE


class TestBaseUrlPattern:
    PATTERN = nibbler_invocation.NIBBLER_BASE_URL_REGEX

    @pytest.mark.parametrize("value", [
        "http://127.0.0.1:8085/v1",
        "http://127.0.0.1:8086/v1",
        "http://192.168.1.50:8085/v1",
        "https://nibbler.example/v1",
        "http://[::1]:8085/v1",
        "http://localhost:8085/v1/",
        "http://127.0.0.1:8085",
    ])
    def test_accepts(self, value):
        assert re.search(self.PATTERN, value) is not None
        assert check_parameter_value(
            _params_by_name()["base_url"], value) is None

    @pytest.mark.parametrize("value", [
        "127.0.0.1:8085/v1",
        "ftp://host/v1",
        "http://user:pw@host/v1",
        "http://host/v1?x=1",
        "http://host/v1#f",
        "http:// host/v1",
        "http://host/v 1",
        "HTTP://host/v1",
        "http://",
        "",
    ])
    def test_refuses(self, value):
        assert re.search(self.PATTERN, value) is None
        violation = check_parameter_value(_params_by_name()["base_url"], value)
        assert violation is not None and violation.code == "PARAM_REGEX"

    def test_an_address_longer_than_2048_characters_is_refused(self):
        param = _params_by_name()["base_url"]
        longest = "http://host/" + "v" * (2048 - len("http://host/"))
        assert check_parameter_value(param, longest) is None
        violation = check_parameter_value(param, longest + "1")
        assert violation is not None and violation.code == "PARAM_MAX_LENGTH"

    def test_the_pattern_uses_nothing_only_python_reads(self):
        # The Portal checks the same pattern with ``new RegExp(pattern)``.
        for construct in ("(?P", "(?<", "(?i)", "\\Z", "\\A", "(?#", "(?x"):
            assert construct not in self.PATTERN, construct
        assert self.PATTERN.startswith("^") and self.PATTERN.endswith("$")


class TestModelPattern:
    @pytest.mark.parametrize("value", [
        "qwen4-35b-a3b-nibbler", "mistral-5-nano", "a server alias"])
    def test_any_name_with_a_visible_character_is_accepted(self, value):
        assert check_parameter_value(_params_by_name()["model"], value) is None

    @pytest.mark.parametrize("value, code", [
        ("", "PARAM_MIN_LENGTH"), (" ", "PARAM_REGEX"),
        ("\t \n", "PARAM_REGEX")])
    def test_a_blank_name_is_refused(self, value, code):
        violation = check_parameter_value(_params_by_name()["model"], value)
        assert violation is not None and violation.code == code


class TestNibblerInferenceMappings:
    def test_one_executor_binding_per_device_architecture(self):
        descriptor = _descriptor()
        assert [m.arch for m in descriptor.mappings] == \
            list(DEVICE_ARCHITECTURES) + [ARCH_SIM]
        for arch in DEVICE_ARCHITECTURES:
            mapping = descriptor.mapping_for(arch)
            assert mapping.executor_binding == "nibbler_inference", arch
            assert mapping.element_chain == [], arch
            assert mapping.plugin_dependencies == [], arch
        # arm64_nvidia by name: it runs the JetPack 7 image and has the
        # binding of the other device architectures.
        assert "arm64_nvidia" in DEVICE_ARCHITECTURES
        assert descriptor.mapping_for("arm64_nvidia").executor_binding == \
            "nibbler_inference"

    def test_the_binding_is_named_after_the_node_type(self):
        assert _descriptor().mapping_for("arm64_jp7").executor_binding == \
            nibbler_invocation.NODE_TYPE_NIBBLER_INFERENCE

    def test_simulation_stub(self):
        mapping = _descriptor().mapping_for(ARCH_SIM)
        assert mapping.executor_binding == "sim_nibbler_inference"
        assert mapping.element_chain == []
        assert mapping.plugin_dependencies == []

    def test_offered_on_architectures_the_local_node_is_not(self):
        local = {m.arch for m in get_node_type("llm_inference").mappings}
        ours = {m.arch for m in _descriptor().mappings}
        assert local < ours
        assert {"x86_64", "x86_64_nvidia", "arm64_cpu"} <= ours - local

    def test_hardware_dependent(self):
        assert _descriptor().hardware_dependent is True


class TestNibblerInferenceCatalogPositionAndBaseline:
    def test_appended_after_layout_check(self):
        order = [d.type_id for d in NODE_CATALOG]
        assert order.index("nibbler_inference") == 33
        assert order.count("nibbler_inference") == 1
        assert order[32] == "layout_check"

    def test_baseline_delta_scoped_to_the_new_descriptor(self):
        with open(os.path.join(_HERE, "catalog_baseline.json"),
                  encoding="utf-8") as fh:
            baseline = json.load(fh)
        assert set(baseline) == {d.type_id for d in NODE_CATALOG}
        assert baseline["nibbler_inference"] == \
            dataclasses.asdict(get_node_type("nibbler_inference"))
