"""
A ``nibbler_inference`` workflow needs none of the local VLM/LLM node's
packaging rules (functions/workflow_packaging.py), and the node catalog
route serves the node (functions/workflow_validation.py).

The Nibbler node is a client of a server that already runs. Unlike
``llm_inference`` it has no vLLM architecture gate, no ``has_llm_inference``
discriminator, no model registry reference (so no model component
dependency) and no model-name rewrite. The one packaging rule of its own is
the Nibbler Inference feature floor: the packager refuses the workflow for
an architecture without a floor entry and records ``has_nibbler_inference``
(``test_nibbler_inference_feature_floor.py`` holds the floor's cases). The
floor is per-deployment configuration with no value in the tree, so every
packaging case here sets it for the architectures it packages. Covered
here:

1. One packaging request for every device architecture returns 201, and
   so does a request for ``arm64_nvidia`` alone, whose recipe depends on
   the ``aws.edgeml.dda.LocalServer.arm64Nvidia`` component, at the
   floor's version, and on no other LocalServer.
2. The version item records ``has_llm_inference`` false,
   ``has_nibbler_inference`` true and the packaged architecture list of
   the request.
3. Each architecture's stored compiled document carries one
   ``nibbler_inference`` executor binding with ``base_url`` and ``model`` at
   their defaults and a ``{work_dir}``-rooted ``capturePaths["in"]``.
4. ``llm_arch_gate_findings`` and ``gather_model_references`` are empty for
   the workflow.
5. ``GET /workflows/node-catalog`` serves ``nibbler_inference`` in category
   ``inference`` with its 13 parameters in order, the address pattern as
   ``constraints.regex`` and the Multiline_Hint on the two prompts.

The harness (the ``packaging`` fixture, ``make_deployable_greengrass`` and
the packaging environment) is the one of
``test_workflow_packaging_llm_gate.py``; the catalog call is the one of
``test_node_catalog_wire.py``.
"""
import json
import sys
import uuid
from unittest.mock import MagicMock

import pytest


PROMPT = "Describe any visible defect on the part in one sentence."

PARAMETER_NAMES = [
    "base_url", "model", "api_key_file", "prompt_template", "system_prompt",
    "anomaly_mode", "send_images", "max_image_dimension", "reasoning_effort",
    "max_tokens", "temperature", "top_p", "timeout_s",
]

#: The version the packaging cases enter as the Nibbler Inference floor. It
#: stands for the first LocalServer build that has the node.
NIBBLER_FLOOR_VERSION = "1.0.3"


# --------------------------------------------------------------------------
# Fixtures / helpers
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def packaging(aws_stack):
    """Import workflow_packaging inside the moto mock so its module-level
    boto3 clients (portal DynamoDB / S3) are intercepted."""
    sys.modules.pop("workflow_packaging", None)
    import workflow_packaging

    return workflow_packaging


@pytest.fixture(scope="module")
def validation_module(aws_stack):
    """functions/workflow_validation.py imported inside the moto stack."""
    sys.modules.pop("workflow_validation", None)
    import workflow_validation

    return workflow_validation


def make_deployable_greengrass():
    gg = MagicMock(name="greengrassv2")
    gg.create_component_version.return_value = {
        "arn": f"arn:aws:greengrass:us-east-1:123456789012:components:test:versions:{uuid.uuid4()}"
    }
    gg.describe_component.return_value = {
        "status": {"componentState": "DEPLOYABLE", "message": "simulated"}
    }
    return gg


def device_architectures():
    from workflow_core.catalog import DEVICE_ARCHITECTURES

    return list(DEVICE_ARCHITECTURES)


def set_nibbler_floor(packaging, monkeypatch, architectures):
    """Enter the Nibbler Inference floor for ``architectures``. Without an
    entry the packager refuses a workflow with the node for that
    architecture, and the tree holds no entry."""
    monkeypatch.setattr(
        packaging, "NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS",
        {arch: NIBBLER_FLOOR_VERSION for arch in architectures})


def nibbler_definition(**nibbler_parameters):
    """folder_source -> nibbler_inference -> mqtt_publish. Only
    ``prompt_template`` is set on the Nibbler node, so every other setting
    is its catalog default."""
    parameters = {"prompt_template": PROMPT}
    parameters.update(nibbler_parameters)
    return {
        "schemaVersion": 1,
        "nodes": [
            {"id": "src", "type": "folder_source", "position": {"x": 0, "y": 0},
             "parameters": {"location": "/data/images"}},
            {"id": "nib", "type": "nibbler_inference", "position": {"x": 200, "y": 0},
             "parameters": parameters},
            {"id": "pub", "type": "mqtt_publish", "position": {"x": 400, "y": 0},
             "parameters": {"topic": "results", "broker_host": "localhost"}},
        ],
        "connections": [
            {"id": "c1", "from": {"node": "src", "port": "out"},
             "to": {"node": "nib", "port": "in"}},
            {"id": "c2", "from": {"node": "nib", "port": "out"},
             "to": {"node": "pub", "port": "in"}},
        ],
    }


class NibblerPackagingEnv:
    """Packaging harness: a validated workflow version, a Use_Case with an
    S3 bucket, and patched Use_Case-account clients."""

    def __init__(self, env, packaging, monkeypatch, definition):
        self.env = env
        self.packaging = packaging
        monkeypatch.setattr(packaging, "COMPONENT_STATUS_POLL_SECONDS", 0)

        self.user = env.make_user(role="UseCaseAdmin")
        self.usecase_bucket = f"usecase-bucket-{uuid.uuid4()}"
        env.s3.create_bucket(Bucket=self.usecase_bucket)
        self.usecase_id = f"uc-{uuid.uuid4()}"
        env.stack.tables.usecases.put_item(Item={
            "usecase_id": self.usecase_id,
            "name": "Nibbler Packaging Test",
            "account_id": "123456789012",
            "s3_bucket": self.usecase_bucket,
        })

        status, payload = env.invoke("POST", "/workflows", self.user, body={
            "usecase_id": self.usecase_id,
            "name": "nibbler workflow",
            "definition": definition,
        })
        assert status == 201, payload
        self.workflow_id = payload["workflow"]["workflow_id"]

        env.stack.tables.versions.update_item(
            Key={"workflow_id": self.workflow_id, "version": 1},
            UpdateExpression="SET validation_status = :v",
            ExpressionAttributeValues={
                ":v": {"status": "passed", "validated_at": 1,
                       "findings_key": "findings/none.json"},
            },
        )

        self.greengrass = make_deployable_greengrass()

        def fake_get_usecase_client(service_name, usecase, session_name=None,
                                    region=None):
            if service_name == "s3":
                return env.s3
            if service_name == "greengrassv2":
                return self.greengrass
            raise AssertionError(f"unexpected usecase client: {service_name}")

        monkeypatch.setattr(packaging, "get_usecase_client",
                            fake_get_usecase_client)

    def package(self, architectures):
        event = self.env.event(
            "POST", "/workflows/{id}/package", self.user,
            workflow_id=self.workflow_id,
            body={"architectures": architectures},
        )
        response = self.packaging.handler(event, None)
        return response["statusCode"], json.loads(response["body"])

    def version_item(self):
        return self.env.stack.tables.versions.get_item(
            Key={"workflow_id": self.workflow_id, "version": 1})["Item"]

    def compiled_document(self, arch):
        """The compiled document the packager stored for ``arch``: the
        portal-bucket object the version item's ``compiled_arch_keys``
        names."""
        key = self.version_item()["compiled_arch_keys"][arch]
        response = self.env.s3.get_object(Bucket="test-portal-artifacts", Key=key)
        return json.loads(response["Body"].read().decode("utf-8"))


def catalog_response(module):
    event = {
        "httpMethod": "GET",
        "resource": "/workflows/node-catalog",
        "path": "/workflows/node-catalog",
        "requestContext": {
            "authorizer": {
                "claims": {
                    "sub": "user-1",
                    "email": "user-1@example.com",
                    "cognito:username": "user-1",
                    "custom:role": "DataScientist",
                }
            }
        },
    }
    response = module.handler(event, None)
    assert response["statusCode"] == 200
    return json.loads(response["body"])


# --------------------------------------------------------------------------
# Packaging for every device architecture
# --------------------------------------------------------------------------

class TestPackagingForEveryDeviceArchitecture:
    @pytest.fixture
    def packaged(self, env, packaging, monkeypatch):
        """The workflow packaged for every device architecture in one
        request."""
        set_nibbler_floor(packaging, monkeypatch, device_architectures())
        harness = NibblerPackagingEnv(env, packaging, monkeypatch,
                                      nibbler_definition())
        status, payload = harness.package(device_architectures())
        assert status == 201, payload
        return harness

    def test_one_request_for_every_device_architecture_returns_201(
            self, env, packaging, monkeypatch):
        architectures = device_architectures()
        assert "arm64_nvidia" in architectures
        set_nibbler_floor(packaging, monkeypatch, architectures)
        harness = NibblerPackagingEnv(env, packaging, monkeypatch,
                                      nibbler_definition())
        status, payload = harness.package(architectures)
        assert status == 201, payload
        assert payload["architectures"] == architectures
        # One component version, and its recipe depends on no model
        # component: DDA does not host the model.
        harness.greengrass.create_component_version.assert_called_once()
        recipe = json.loads(harness.greengrass.create_component_version
                            .call_args.kwargs["inlineRecipe"])
        assert not [name for name in recipe.get("ComponentDependencies") or {}
                    if name.startswith("model-")]

    def test_packages_for_arm64_nvidia_alone(self, env, packaging, monkeypatch):
        set_nibbler_floor(packaging, monkeypatch, ["arm64_nvidia"])
        harness = NibblerPackagingEnv(env, packaging, monkeypatch,
                                      nibbler_definition())
        status, payload = harness.package(["arm64_nvidia"])
        assert status == 201, payload
        assert payload["architectures"] == ["arm64_nvidia"]
        # A single-architecture component depends on that architecture's
        # LocalServer: here the arm64Nvidia one, and no other, from the
        # floor's version on.
        recipe = json.loads(harness.greengrass.create_component_version
                            .call_args.kwargs["inlineRecipe"])
        local_servers = {
            name: entry
            for name, entry in recipe["ComponentDependencies"].items()
            if name.startswith("aws.edgeml.dda.LocalServer.")}
        assert list(local_servers) == ["aws.edgeml.dda.LocalServer.arm64Nvidia"]
        assert local_servers["aws.edgeml.dda.LocalServer.arm64Nvidia"][
            "DependencyType"] == "HARD"
        assert local_servers["aws.edgeml.dda.LocalServer.arm64Nvidia"][
            "VersionRequirement"] == ">=" + NIBBLER_FLOOR_VERSION
        document = harness.compiled_document("arm64_nvidia")
        assert document["targetArch"] == "arm64_nvidia"
        assert len([b for b in document["executorBindings"]
                    if b["binding"] == "nibbler_inference"]) == 1
        assert harness.version_item()["packaged_architectures"] == \
            ["arm64_nvidia"]

    def test_version_item_records_no_llm_node_and_the_requested_architectures(
            self, packaged):
        item = packaged.version_item()
        assert item["has_llm_inference"] is False
        assert item["has_nibbler_inference"] is True
        assert item["packaged_architectures"] == device_architectures()
        assert sorted(item["compiled_arch_keys"]) == \
            sorted(device_architectures())
        assert item["component_arn"]

    def test_each_stored_compiled_document_has_the_nibbler_binding(
            self, packaged):
        for arch in device_architectures():
            document = packaged.compiled_document(arch)
            assert document["targetArch"] == arch
            bindings = [b for b in document["executorBindings"]
                        if b["binding"] == "nibbler_inference"]
            assert len(bindings) == 1, arch
            binding = bindings[0]
            assert binding["nodeId"] == "nib", arch
            parameters = binding["parameters"]
            assert sorted(parameters) == sorted(PARAMETER_NAMES), arch
            # The address and the model are the catalog defaults, exactly
            # as the compiler emitted them: nothing rewrites the model name.
            assert parameters["base_url"] == "http://127.0.0.1:8085/v1", arch
            assert parameters["model"] == "qwen4-35b-a3b-nibbler", arch
            assert parameters["prompt_template"] == PROMPT, arch
            assert parameters["api_key_file"] == "", arch
            assert binding["capturePaths"] == {
                "in": "{work_dir}/bedrock_frame_src.jpg",
                "reference": None,
            }, arch
            assert binding["capturePaths"]["in"].startswith("{work_dir}/"), arch
            # No binding of the local node's kind and no model reference.
            assert not [b for b in document["executorBindings"]
                        if b["binding"] == "llm_inference"], arch
            assert "modelName" not in parameters, arch

    def test_a_configured_model_name_is_stored_as_it_was_entered(
            self, env, packaging, monkeypatch):
        set_nibbler_floor(packaging, monkeypatch, ["x86_64", "arm64_jp6"])
        harness = NibblerPackagingEnv(
            env, packaging, monkeypatch,
            nibbler_definition(base_url="http://192.168.1.50:8086/v1",
                               model="mistral-5-nano"))
        status, payload = harness.package(["x86_64", "arm64_jp6"])
        assert status == 201, payload
        for arch in ("x86_64", "arm64_jp6"):
            (binding,) = [b for b in harness.compiled_document(arch)["executorBindings"]
                          if b["binding"] == "nibbler_inference"]
            assert binding["parameters"]["base_url"] == \
                "http://192.168.1.50:8086/v1"
            assert binding["parameters"]["model"] == "mistral-5-nano"


# --------------------------------------------------------------------------
# The local node's packaging rules do not apply
# --------------------------------------------------------------------------

class TestLocalNodeRulesDoNotApply:
    def test_llm_arch_gate_has_no_finding_for_any_architecture(self, packaging):
        definition = nibbler_definition()
        assert packaging.gather_llm_inference_node_ids(definition) == []
        assert packaging.llm_arch_gate_findings(
            definition, device_architectures()) == []

    def test_the_workflow_references_no_model(self, packaging):
        from workflow_core.catalog import NODE_CATALOG

        descriptors_by_id = {d.type_id: d for d in NODE_CATALOG}
        assert packaging.gather_model_references(
            nibbler_definition(), descriptors_by_id) == []
        # A configured model name is plain text, not a registry reference.
        assert packaging.gather_model_references(
            nibbler_definition(model="mistral-5-nano"), descriptors_by_id) == []


# --------------------------------------------------------------------------
# The node catalog route
# --------------------------------------------------------------------------

class TestNodeCatalogRoute:
    def _nibbler(self, validation_module):
        body = catalog_response(validation_module)
        by_id = {n["typeId"]: n for n in body["nodeTypes"]}
        assert "nibbler_inference" in by_id, sorted(by_id)
        return by_id["nibbler_inference"]

    def test_served_in_the_inference_category(self, validation_module):
        node_type = self._nibbler(validation_module)
        assert node_type["category"] == "inference"
        assert node_type["displayName"] == "Nibbler Inference"
        assert node_type["hardwareDependent"] is True
        assert node_type["inputs"] == [
            {"name": "in", "portType": "VideoFrames"},
            {"name": "reference", "portType": "VideoFrames"},
        ]
        assert node_type["outputs"] == [
            {"name": "out", "portType": "InferenceMeta"}]

    def test_the_13_parameters_are_served_in_order(self, validation_module):
        node_type = self._nibbler(validation_module)
        assert [p["name"] for p in node_type["parameters"]] == PARAMETER_NAMES
        for parameter in node_type["parameters"]:
            assert parameter["description"].strip(), parameter["name"]
            assert parameter["examples"], parameter["name"]
            assert parameter["dependsOn"] is None, parameter["name"]

    def test_base_url_carries_the_address_pattern(self, validation_module):
        from workflow_core.nibbler_invocation import NIBBLER_BASE_URL_REGEX

        parameters = {p["name"]: p
                      for p in self._nibbler(validation_module)["parameters"]}
        base_url = parameters["base_url"]
        assert base_url["paramType"] == "string"
        assert base_url["required"] is True
        assert base_url["default"] == "http://127.0.0.1:8085/v1"
        assert base_url["constraints"] == {
            "regex": r"^https?://[^\s/?#@]+(/[^\s?#]*)?$",
            "maxLength": 2048,
        }
        assert base_url["constraints"]["regex"] == NIBBLER_BASE_URL_REGEX
        assert parameters["model"]["constraints"] == {
            "minLength": 1, "regex": r"\S"}
        assert parameters["reasoning_effort"]["paramType"] == "enum"
        assert parameters["reasoning_effort"]["constraints"] == {
            "values": ["off", "low", "high", "xhigh"]}

    def test_the_two_prompts_carry_the_multiline_hint(self, validation_module):
        node_type = self._nibbler(validation_module)
        assert [p["name"] for p in node_type["parameters"]
                if p.get("multiline")] == ["prompt_template", "system_prompt"]
        for parameter in node_type["parameters"]:
            if parameter["name"] in ("prompt_template", "system_prompt"):
                assert parameter["multiline"] is True
            else:
                assert "multiline" not in parameter, parameter["name"]

    def test_mappings_are_served_for_every_device_architecture(
            self, validation_module):
        node_type = self._nibbler(validation_module)
        by_arch = {m["arch"]: m for m in node_type["mappings"]}
        assert sorted(by_arch) == sorted(device_architectures() + ["sim"])
        for arch in device_architectures():
            assert by_arch[arch] == {
                "arch": arch,
                "elementChain": [],
                "executorBinding": "nibbler_inference",
                "pluginDependencies": [],
            }
        assert by_arch["sim"]["executorBinding"] == "sim_nibbler_inference"
