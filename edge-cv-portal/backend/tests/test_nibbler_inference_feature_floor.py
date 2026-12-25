"""
Nibbler Inference feature floor.

A workflow with a ``nibbler_inference`` node needs a LocalServer build whose
workflow engine runs the node's executor binding: an older LocalServer skips
the node and still shows it as successful. The packager resolves such a
workflow's floors as the MAXIMUM of the lineage, stream, Seg, Layout_Check
and Nibbler Inference FEATURE floors (``WORKFLOW_NIBBLER_INFERENCE_MIN_LOCAL_
SERVER_VERSIONS``), rejects any requested architecture missing from that map
with ``NIBBLER_INFERENCE_UNSUPPORTED_ARCH`` before anything is registered,
and records ``has_nibbler_inference`` on the version item unconditionally;
the pre-submit deployment gate reads the same map and the discriminator.

The floor is per-deployment configuration and the tree holds no value for
it, so every case sets the map it needs. The empty map is what a Portal
without the configuration has, and it refuses every architecture.

The teeth half of the mechanism (the shape half is
``test_nibbler_inference_feature_floor_coverage.py``), modelled case by case
on ``test_layout_check_feature_floor.py``:

1. the pure helpers: ``_has_node_type``,
   ``nibbler_inference_arch_gate_findings`` (exactly the map's archs
   accepted, the rest rejected by name with each mapped arch's floor
   listed), the widened floor resolvers (``max(lineage, stream, seg,
   layout_check, nibbler_inference)``, numeric order, the
   ``PackagingError('nibbler-inference-feature-floor/<arch>')`` backstop),
   the LocalServer dependency requirement;
2. the manifest scalar AND map raised; manifests of workflows without the
   node byte-identical whatever the Nibbler Inference floor holds;
3. every widened signature defaults ``nibbler_inference`` to ``False``;
4. the handler: 409 with the complete findings and nothing registered on an
   uncovered arch; raised floors and ``has_nibbler_inference = True`` on a
   covered one; ``False`` for a workflow without the node;
5. the deployments gate, function and route level: a device below the floor
   is refused with the installed and required versions named;
6. ``arm64_nvidia`` reads its own key, in the packager and in the gate.

The workflow is ``nibbler_definition()`` of
``test_workflow_packaging_nibbler.py`` (folder source, Nibbler node, MQTT
publish), which references no model, so no Model_Registry record is seeded.

Runs from edge-cv-portal/backend WITH conftest (the moto ``aws_stack``
fixture backs the module imports):

    python3 -m pytest tests/test_nibbler_inference_feature_floor.py \
        -q -p no:cacheprovider
"""
import io
import json
import os
import sys
import zipfile
from inspect import Parameter, signature
from types import SimpleNamespace

import boto3
import pytest

from conftest import REGION
from test_camera_binding_context import BindingEnv, camera_node
from test_workflow_packaging_binding_points import (
    BindingPointsEnv,
    COMPONENTS_ROOT,
    cameraless_definition,
)
from test_workflow_packaging_deployment_integration import FakeGreengrass
from test_workflow_packaging_nibbler import nibbler_definition

#: Own camera-registry table, so this module can share one moto session
#: with the other packaging and deployment suites.
NIBBLER_REGISTRY_TABLE = 'test-camera-registry-nibbler-inference-floor'
#: The LocalServer variant the route-level fake (BindingEnv's FakeGreengrass)
#: installs.
FLEET_ARCH = 'x86_64'

GATE_CODE = 'NIBBLER_INFERENCE_UNSUPPORTED_ARCH'
#: The id of the Nibbler node in ``nibbler_definition()``.
NIBBLER_NODE_ID = 'nib'
JP6_VARIANT = 'aws.edgeml.dda.LocalServer.arm64JP6'
ARM64_NVIDIA = 'arm64_nvidia'
ARM64_NVIDIA_VARIANT = 'aws.edgeml.dda.LocalServer.arm64Nvidia'
LOCAL_SERVER_PREFIX = 'aws.edgeml.dda.LocalServer.'

#: How the pre-submit gate refuses a device whose architecture has no entry
#: in the Nibbler Inference floor map, up to the architecture it names.
NO_FLOOR_REASON = (
    'This workflow uses a nibbler_inference node, which requires a '
    'LocalServer build that supports it; no supported LocalServer version '
    'is configured for this device')


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def packaging_env(aws_stack):
    """A freshly imported workflow_packaging (the
    test_layout_check_feature_floor.py setup without its Model_Registry
    table: the workflows of this module reference no model)."""
    sys.modules.pop("workflow_packaging", None)
    import workflow_packaging
    yield SimpleNamespace(packaging=workflow_packaging)
    sys.modules.pop("workflow_packaging", None)


@pytest.fixture(scope="module")
def packaging(packaging_env):
    return packaging_env.packaging


@pytest.fixture(scope="module")
def nibbler_stack(aws_stack):
    """The deployments module bound to its own camera-registry table."""
    client = boto3.client("dynamodb", region_name=REGION)
    client.create_table(
        TableName=NIBBLER_REGISTRY_TABLE,
        KeySchema=[
            {"AttributeName": "device_id", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "device_id", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    os.environ["CAMERA_REGISTRY_TABLE"] = NIBBLER_REGISTRY_TABLE
    for module_name in ("deployments", "workflow_guards"):
        sys.modules.pop(module_name, None)
    import deployments
    resource = boto3.resource("dynamodb", region_name=REGION)
    yield {
        "deployments": deployments,
        "registry": resource.Table(NIBBLER_REGISTRY_TABLE),
    }


@pytest.fixture(scope="module")
def deployments(nibbler_stack):
    return nibbler_stack["deployments"]


@pytest.fixture
def fleet(env, nibbler_stack, monkeypatch):
    return BindingEnv(env, nibbler_stack, monkeypatch)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def set_nibbler_floor(packaging, monkeypatch, floor_map):
    monkeypatch.setattr(packaging, "NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS",
                        dict(floor_map))


def packager_architectures(packaging):
    """Every architecture the packager knows a LocalServer for, sorted."""
    return sorted(packaging.ARCH_TO_LOCAL_SERVER_COMPONENT)


def other_architectures(packaging):
    """Every architecture of the packager but ``arm64_nvidia``."""
    architectures = packager_architectures(packaging)
    assert ARM64_NVIDIA in architectures
    return [arch for arch in architectures if arch != ARM64_NVIDIA]


def packaged_manifest(harness, arch):
    key = (f"{COMPONENTS_ROOT}/{harness.workflow_id}/1/1.0.0/"
           f"{arch}/workflow-{arch}.zip")
    body = harness.env.s3.get_object(
        Bucket=harness.usecase_bucket, Key=key)["Body"].read()
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        return json.loads(zf.read("manifest.json").decode("utf-8"))


def registered_recipe(harness):
    raw = harness.greengrass.create_component_version.call_args.kwargs[
        "inlineRecipe"]
    return json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)


def local_server_dependencies(recipe):
    return {name: entry
            for name, entry in recipe["ComponentDependencies"].items()
            if name.startswith(LOCAL_SERVER_PREFIX)}


# --------------------------------------------------------------------------
# 1. Pure helpers
# --------------------------------------------------------------------------
class TestVocabulary:
    def test_gate_code_and_node_type_are_the_spelled_contract(self, packaging):
        assert packaging.GATE_NIBBLER_INFERENCE_ARCH_UNSUPPORTED == \
            'NIBBLER_INFERENCE_UNSUPPORTED_ARCH'
        assert packaging.NIBBLER_INFERENCE_TYPE_ID == 'nibbler_inference'

    def test_node_type_is_the_one_workflow_core_defines(self, packaging):
        from workflow_core.catalog import get_node_type
        from workflow_core.nibbler_invocation import NODE_TYPE_NIBBLER_INFERENCE

        assert packaging.NIBBLER_INFERENCE_TYPE_ID == NODE_TYPE_NIBBLER_INFERENCE
        assert get_node_type(packaging.NIBBLER_INFERENCE_TYPE_ID).type_id == \
            'nibbler_inference'

    def test_nibbler_inference_is_not_a_stream_feature_type(self, packaging):
        # It has its own floor; joining STREAM_FEATURE_TYPE_IDS would put
        # every Nibbler workflow under the stream floor as well.
        assert 'nibbler_inference' not in packaging.STREAM_FEATURE_TYPE_IDS

    def test_has_node_type_reads_the_definition_nodes(self, packaging):
        assert packaging._has_node_type(nibbler_definition(), 'nibbler_inference')
        assert not packaging._has_node_type(
            cameraless_definition(), 'nibbler_inference')
        assert not packaging._has_node_type({}, 'nibbler_inference')
        assert not packaging._has_node_type(None, 'nibbler_inference')
        assert not packaging._has_node_type(
            {"nodes": ["nibbler_inference", {"type": "nibbler_inference"}]},
            'nibbler_inference')


class TestNibblerArchGateFindings:
    def test_gate_accepts_exactly_the_mapped_architectures(
            self, packaging, monkeypatch):
        archs = packager_architectures(packaging)
        set_nibbler_floor(packaging, monkeypatch, {arch: "1.2.0" for arch in archs})
        assert packaging.nibbler_inference_arch_gate_findings(
            nibbler_definition(), archs) == []

    def test_unmapped_architecture_is_rejected_naming_arch_node_and_floors(
            self, packaging, monkeypatch):
        set_nibbler_floor(packaging, monkeypatch,
                          {"arm64_jp5": "1.0.4", "x86_64": "1.0.60"})
        findings = packaging.nibbler_inference_arch_gate_findings(
            nibbler_definition(), ["arm64_jp5", "arm64_jp6"])
        assert [f['arch'] for f in findings] == ["arm64_jp6"]
        [finding] = findings
        assert finding['code'] == GATE_CODE
        assert finding['nodeIds'] == [NIBBLER_NODE_ID]
        # Each mapped arch is listed with its floor version.
        assert finding['message'] == (
            "Architecture 'arm64_jp6' has no LocalServer version known to "
            "support nibbler_inference nodes, so node(s) nib cannot be "
            "packaged for it. Architectures with a supporting LocalServer "
            "version: arm64_jp5 >= 1.0.4, x86_64 >= 1.0.60")

    def test_every_nibbler_node_of_the_workflow_is_named(
            self, packaging, monkeypatch):
        set_nibbler_floor(packaging, monkeypatch, {"arm64_jp5": "1.0.4"})
        workflow = nibbler_definition()
        workflow["nodes"].append(
            {"id": "second", "type": "nibbler_inference",
             "position": {"x": 600, "y": 0},
             "parameters": {"prompt_template": "Is the part clean?"}})
        [finding] = packaging.nibbler_inference_arch_gate_findings(
            workflow, ["arm64_jp6"])
        assert finding['nodeIds'] == [NIBBLER_NODE_ID, "second"]
        assert "node(s) nib, second cannot be packaged" in finding['message']

    def test_empty_map_rejects_every_architecture(self, packaging, monkeypatch):
        # No floor configured for this deployment: fail closed everywhere.
        archs = packager_architectures(packaging)
        set_nibbler_floor(packaging, monkeypatch, {})
        findings = packaging.nibbler_inference_arch_gate_findings(
            nibbler_definition(), archs)
        assert sorted(f['arch'] for f in findings) == archs
        assert all(f['code'] == GATE_CODE for f in findings)
        assert all(f['message'].endswith("version: none") for f in findings)

    def test_workflow_without_the_node_is_never_gated(
            self, packaging, monkeypatch):
        set_nibbler_floor(packaging, monkeypatch, {})
        archs = packager_architectures(packaging)
        assert packaging.nibbler_inference_arch_gate_findings(
            cameraless_definition(), archs) == []
        # The other inference nodes and the other floors' node types are
        # not the Nibbler node.
        other_nodes = {"nodes": [
            {"id": "llm", "type": "llm_inference"},
            {"id": "bedrock", "type": "bedrock_inference"},
            {"id": "layout", "type": "layout_check"},
            {"id": "cam", "type": "rtsp_camera_source"},
        ]}
        assert packaging.nibbler_inference_arch_gate_findings(
            other_nodes, archs) == []


class TestFloorIsTheMaximumOfFive:
    def test_nibbler_floor_raises_the_architecture_floor(
            self, packaging, monkeypatch):
        monkeypatch.setattr(
            packaging, "MIN_LOCAL_SERVER_VERSIONS", {"arm64_jp5": "1.0.0"})
        set_nibbler_floor(packaging, monkeypatch, {"arm64_jp5": "1.0.4"})
        assert packaging.min_local_server_version_for("arm64_jp5") == "1.0.0"
        assert packaging.min_local_server_version_for(
            "arm64_jp5", nibbler_inference=True) == "1.0.4"

    def test_higher_other_floor_wins(self, packaging, monkeypatch):
        monkeypatch.setattr(
            packaging, "MIN_LOCAL_SERVER_VERSIONS", {"arm64_jp5": "1.1.0"})
        set_nibbler_floor(packaging, monkeypatch, {"arm64_jp5": "1.0.4"})
        assert packaging.min_local_server_version_for(
            "arm64_jp5", nibbler_inference=True) == "1.1.0"

    def test_comparison_is_numeric_not_lexicographic(
            self, packaging, monkeypatch):
        monkeypatch.setattr(
            packaging, "MIN_LOCAL_SERVER_VERSIONS", {"arm64_jp5": "1.0.9"})
        set_nibbler_floor(packaging, monkeypatch, {"arm64_jp5": "1.0.10"})
        assert packaging.min_local_server_version_for(
            "arm64_jp5", nibbler_inference=True) == "1.0.10"

    def test_five_floors_combine_as_their_maximum(self, packaging, monkeypatch):
        monkeypatch.setattr(
            packaging, "MIN_LOCAL_SERVER_VERSIONS", {"arm64_jp6": "1.0.0"})
        monkeypatch.setattr(
            packaging, "STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS",
            {"arm64_jp6": "1.3.0"})
        monkeypatch.setattr(
            packaging, "RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS",
            {"arm64_jp6": "1.4.0"})
        monkeypatch.setattr(
            packaging, "LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS",
            {"arm64_jp6": "1.5.0"})
        every_feature = dict(stream_features=True, rfdetr_seg=True,
                             layout_check=True, nibbler_inference=True)
        set_nibbler_floor(packaging, monkeypatch, {"arm64_jp6": "1.2.0"})
        assert packaging.min_local_server_version_for(
            "arm64_jp6", **every_feature) == "1.5.0"
        # The Nibbler flag alone pulls no other feature floor in.
        assert packaging.min_local_server_version_for(
            "arm64_jp6", nibbler_inference=True) == "1.2.0"
        # Numeric order across the five: 1.10.0 is above 1.5.0.
        set_nibbler_floor(packaging, monkeypatch, {"arm64_jp6": "1.10.0"})
        assert packaging.min_local_server_version_for(
            "arm64_jp6", **every_feature) == "1.10.0"
        # Each other flag alone does not pull the Nibbler floor in.
        assert packaging.min_local_server_version_for(
            "arm64_jp6", layout_check=True) == "1.5.0"
        assert packaging.min_local_server_version_for(
            "arm64_jp6", rfdetr_seg=True) == "1.4.0"
        assert packaging.min_local_server_version_for(
            "arm64_jp6", stream_features=True) == "1.3.0"
        assert packaging.min_local_server_version_for("arm64_jp6") == "1.0.0"

    def test_unmapped_architecture_fails_closed(self, packaging, monkeypatch):
        set_nibbler_floor(packaging, monkeypatch, {"arm64_jp5": "1.0.4"})
        with pytest.raises(packaging.PackagingError) as excinfo:
            packaging.min_local_server_version_for(
                "arm64_jp6", nibbler_inference=True)
        assert excinfo.value.artifact == \
            "nibbler-inference-feature-floor/arm64_jp6"
        message = excinfo.value.message
        assert "arm64_jp6" in message
        assert "NIBBLER_INFERENCE_UNSUPPORTED_ARCH" in message
        assert "nibbler_inference" in message
        assert "WORKFLOW_NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS" in message
        assert message.endswith("Supported architectures: arm64_jp5")

    def test_empty_map_fails_closed_naming_no_architecture(
            self, packaging, monkeypatch):
        set_nibbler_floor(packaging, monkeypatch, {})
        with pytest.raises(packaging.PackagingError) as excinfo:
            packaging.min_local_server_version_for(
                "arm64_jp6", nibbler_inference=True)
        assert excinfo.value.artifact == \
            "nibbler-inference-feature-floor/arm64_jp6"
        assert excinfo.value.message.endswith("Supported architectures: none")

    def test_map_is_raised_only_for_the_nibbler_floor_archs(
            self, packaging, monkeypatch):
        monkeypatch.setattr(
            packaging, "MIN_LOCAL_SERVER_VERSIONS",
            {"arm64_jp6": "1.0.0", "arm64_jp5": "1.0.0", "x86_64": "1.0.0"})
        monkeypatch.setattr(
            packaging, "LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS",
            {"arm64_jp6": "1.3.0", "x86_64": "1.0.56"})
        set_nibbler_floor(packaging, monkeypatch,
                          {"arm64_jp5": "1.0.4", "x86_64": "1.0.60"})
        assert packaging.min_local_server_versions_map() == {
            "arm64_jp6": "1.0.0", "arm64_jp5": "1.0.0", "x86_64": "1.0.0"}
        assert packaging.min_local_server_versions_map(
            nibbler_inference=True) == {
            "arm64_jp6": "1.0.0", "arm64_jp5": "1.0.4", "x86_64": "1.0.60"}
        assert packaging.min_local_server_versions_map(
            layout_check=True, nibbler_inference=True) == {
            "arm64_jp6": "1.3.0", "arm64_jp5": "1.0.4", "x86_64": "1.0.60"}
        # A Nibbler-floor arch absent from the lineage map joins raised.
        monkeypatch.setattr(
            packaging, "MIN_LOCAL_SERVER_VERSIONS", {"arm64_jp6": "1.0.0"})
        assert packaging.min_local_server_versions_map(
            nibbler_inference=True) == {
            "arm64_jp6": "1.0.0", "arm64_jp5": "1.0.4", "x86_64": "1.0.60"}

    def test_local_server_dependency_requirement_is_raised(
            self, packaging, monkeypatch):
        monkeypatch.setattr(
            packaging, "MIN_LOCAL_SERVER_VERSIONS", {"arm64_jp6": "1.0.0"})
        set_nibbler_floor(packaging, monkeypatch, {"arm64_jp6": "1.2.0"})
        plain = packaging.local_server_component_dependencies(["arm64_jp6"])
        raised = packaging.local_server_component_dependencies(
            ["arm64_jp6"], nibbler_inference=True)
        assert plain[JP6_VARIANT]["VersionRequirement"] == ">=1.0.0"
        assert raised[JP6_VARIANT]["VersionRequirement"] == ">=1.2.0"
        assert raised[JP6_VARIANT]["DependencyType"] == "HARD"
        with pytest.raises(packaging.PackagingError) as excinfo:
            packaging.local_server_component_dependencies(
                ["arm64_jp5"], nibbler_inference=True)
        assert excinfo.value.artifact == \
            "nibbler-inference-feature-floor/arm64_jp5"


# --------------------------------------------------------------------------
# 2. The manifest
# --------------------------------------------------------------------------
class TestManifestFloors:
    KWARGS = dict(gst_plugins=[], python_packages=[], custom_python_nodes=[],
                  user={"user_id": "u1"})

    def test_manifest_scalar_and_map_are_both_raised(self, packaging, monkeypatch):
        monkeypatch.setattr(
            packaging, "MIN_LOCAL_SERVER_VERSIONS",
            {"arm64_jp5": "1.0.0", "arm64_jp6": "1.0.0"})
        set_nibbler_floor(packaging, monkeypatch, {"arm64_jp5": "1.0.4"})
        plain = packaging.build_manifest("wf-1", 1, "arm64_jp5", **self.KWARGS)
        assert plain["minLocalServerVersion"] == "1.0.0"
        assert plain["minLocalServerVersions"] == {
            "arm64_jp5": "1.0.0", "arm64_jp6": "1.0.0"}
        raised = packaging.build_manifest(
            "wf-1", 1, "arm64_jp5", nibbler_inference=True, **self.KWARGS)
        assert raised["minLocalServerVersion"] == "1.0.4"
        assert raised["minLocalServerVersions"] == {
            "arm64_jp5": "1.0.4", "arm64_jp6": "1.0.0"}
        assert raised["minLocalServerVersions"]["arm64_jp5"] == \
            raised["minLocalServerVersion"]
        volatile = {"packagedAt", "minLocalServerVersion", "minLocalServerVersions"}
        assert {k: v for k, v in plain.items() if k not in volatile} == \
            {k: v for k, v in raised.items() if k not in volatile}

    def test_nibbler_map_missing_the_target_arch_raises(
            self, packaging, monkeypatch):
        set_nibbler_floor(packaging, monkeypatch, {"arm64_jp5": "1.0.4"})
        with pytest.raises(packaging.PackagingError) as excinfo:
            packaging.build_manifest(
                "wf-1", 1, "arm64_jp6", nibbler_inference=True, **self.KWARGS)
        assert excinfo.value.artifact == \
            "nibbler-inference-feature-floor/arm64_jp6"

    @pytest.mark.parametrize("flags", [
        {},
        {"stream_features": True},
        {"rfdetr_seg": True},
        {"layout_check": True},
        {"stream_features": True, "rfdetr_seg": True, "layout_check": True},
    ], ids=["no-feature", "stream-only", "seg-only", "layout-only",
            "every-other-feature"])
    def test_manifests_without_the_node_are_byte_identical(
            self, packaging, monkeypatch, flags):
        # A workflow without a nibbler_inference node stamps the same bytes
        # whatever the Nibbler Inference floor holds.
        monkeypatch.setattr(packaging, "now_ms", lambda: 1_700_000_000_000)
        monkeypatch.setattr(
            packaging, "MIN_LOCAL_SERVER_VERSIONS", {"arm64_jp6": "1.0.0"})
        monkeypatch.setattr(
            packaging, "STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS",
            {"arm64_jp6": "1.0.74"})
        monkeypatch.setattr(
            packaging, "RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS",
            {"arm64_jp6": "1.0.85"})
        monkeypatch.setattr(
            packaging, "LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS",
            {"arm64_jp6": "1.0.90"})
        texts = []
        for nibbler_floor in ({}, {"arm64_jp6": "9.9.9"}):
            set_nibbler_floor(packaging, monkeypatch, nibbler_floor)
            texts.append(json.dumps(packaging.build_manifest(
                "wf-1", 1, "arm64_jp6", **flags, **self.KWARGS), sort_keys=True))
            texts.append(json.dumps(packaging.build_manifest(
                "wf-1", 1, "arm64_jp6", nibbler_inference=False, **flags,
                **self.KWARGS), sort_keys=True))
        assert len(set(texts)) == 1


# --------------------------------------------------------------------------
# 3. Defaults
# --------------------------------------------------------------------------
class TestWidenedSignaturesDefaultOff:
    def test_nibbler_inference_defaults_to_false_on_every_widened_signature(
            self, packaging):
        for name in ("min_local_server_version_for",
                     "min_local_server_versions_map",
                     "local_server_component_dependencies",
                     "build_manifest"):
            parameters = signature(getattr(packaging, name)).parameters
            parameter = parameters["nibbler_inference"]
            assert parameter.default is False, name
            assert parameter.kind is Parameter.POSITIONAL_OR_KEYWORD, name
            names = list(parameters)
            assert names.index("nibbler_inference") == \
                names.index("layout_check") + 1, name
        build_manifest = signature(packaging.build_manifest).parameters
        assert build_manifest["reference_files"].kind is Parameter.KEYWORD_ONLY

    def test_deployments_gate_defaults_nibbler_inference_to_false(
            self, deployments):
        parameters = signature(
            deployments.check_local_server_compatibility).parameters
        assert parameters["nibbler_inference"].default is False
        names = list(parameters)
        assert names.index("nibbler_inference") == \
            names.index("layout_check") + 1


# --------------------------------------------------------------------------
# 4. The gate is wired into the packaging handler
# --------------------------------------------------------------------------
class TestHandlerAppliesTheNibblerFloor:
    def harness(self, env, packaging_env, monkeypatch, workflow):
        return BindingPointsEnv(env, packaging_env.packaging, monkeypatch,
                                workflow)

    def test_unconfigured_floor_refuses_every_requested_architecture(
            self, env, packaging_env, monkeypatch):
        # The state of a Portal on which the floor is not configured.
        packaging = packaging_env.packaging
        set_nibbler_floor(packaging, monkeypatch, {})
        architectures = packager_architectures(packaging)
        harness = self.harness(env, packaging_env, monkeypatch,
                               nibbler_definition())
        status, payload = harness.package(architectures)
        assert status == 409, payload
        error = payload["error"]
        assert error["code"] == GATE_CODE
        findings = error["details"]["findings"]
        assert sorted(f["arch"] for f in findings) == architectures
        for finding in findings:
            assert finding["code"] == GATE_CODE
            assert finding["nodeIds"] == [NIBBLER_NODE_ID]
            assert finding["message"].endswith("version: none")
        assert error["message"] == findings[0]["message"]
        harness.greengrass.create_component_version.assert_not_called()
        item = harness.version_item()
        assert "has_nibbler_inference" not in item
        assert "packaged_at" not in item

    def test_uncovered_architectures_are_rejected_and_nothing_is_registered(
            self, env, packaging_env, monkeypatch):
        packaging = packaging_env.packaging
        set_nibbler_floor(packaging, monkeypatch, {"arm64_jp5": "1.0.4"})
        harness = self.harness(env, packaging_env, monkeypatch,
                               nibbler_definition())
        requested = ["arm64_jp5", "arm64_jp6", "x86_64"]
        status, payload = harness.package(requested)
        assert status == 409, payload
        error = payload["error"]
        assert error["code"] == GATE_CODE
        assert "arm64_jp6" in error["message"]
        assert "arm64_jp5 >= 1.0.4" in error["message"]
        assert error["details"]["version"] == 1
        assert error["details"]["architectures"] == requested
        # The complete list: one finding per uncovered architecture, and
        # none for the covered one.
        findings = error["details"]["findings"]
        assert [f["arch"] for f in findings] == ["arm64_jp6", "x86_64"]
        assert findings[0] == {
            "code": GATE_CODE, "arch": "arm64_jp6",
            "nodeIds": [NIBBLER_NODE_ID], "message": error["message"]}
        assert findings[1]["code"] == GATE_CODE
        assert findings[1]["nodeIds"] == [NIBBLER_NODE_ID]
        assert "'x86_64'" in findings[1]["message"]
        # Nothing is registered, also not for the covered architecture.
        harness.greengrass.create_component_version.assert_not_called()
        item = harness.version_item()
        assert "has_nibbler_inference" not in item
        assert "packaged_at" not in item

    def test_covered_architecture_packages_with_the_raised_floor(
            self, env, packaging_env, monkeypatch):
        packaging = packaging_env.packaging
        monkeypatch.setattr(
            packaging, "MIN_LOCAL_SERVER_VERSIONS", {"arm64_jp6": "1.0.0"})
        set_nibbler_floor(packaging, monkeypatch, {"arm64_jp6": "1.3.0"})
        harness = self.harness(env, packaging_env, monkeypatch,
                               nibbler_definition())
        status, payload = harness.package(["arm64_jp6"])
        assert status == 201, payload
        manifest = packaged_manifest(harness, "arm64_jp6")
        assert manifest["minLocalServerVersion"] == "1.3.0"
        assert manifest["minLocalServerVersions"] == {"arm64_jp6": "1.3.0"}
        dependencies = registered_recipe(harness)["ComponentDependencies"]
        assert dependencies[JP6_VARIANT] == {
            "VersionRequirement": ">=1.3.0", "DependencyType": "HARD"}
        item = harness.version_item()
        assert item["has_nibbler_inference"] is True
        assert item["has_layout_check"] is False
        assert item["has_rfdetr_seg_model"] is False
        assert item["has_stream_features"] is False
        assert item["has_llm_inference"] is False

    def test_a_higher_lineage_floor_wins_over_the_nibbler_floor(
            self, env, packaging_env, monkeypatch):
        packaging = packaging_env.packaging
        monkeypatch.setattr(
            packaging, "MIN_LOCAL_SERVER_VERSIONS", {"arm64_jp6": "1.0.10"})
        set_nibbler_floor(packaging, monkeypatch, {"arm64_jp6": "1.0.9"})
        harness = self.harness(env, packaging_env, monkeypatch,
                               nibbler_definition())
        status, payload = harness.package(["arm64_jp6"])
        assert status == 201, payload
        manifest = packaged_manifest(harness, "arm64_jp6")
        assert manifest["minLocalServerVersion"] == "1.0.10"
        assert manifest["minLocalServerVersions"] == {"arm64_jp6": "1.0.10"}
        dependencies = registered_recipe(harness)["ComponentDependencies"]
        assert dependencies[JP6_VARIANT]["VersionRequirement"] == ">=1.0.10"
        assert harness.version_item()["has_nibbler_inference"] is True

    @pytest.mark.parametrize("nibbler_floor", [
        {},                       # not configured: fail-closed for Nibbler only
        {"arm64_jp6": "9.9.9"},   # configured high
    ], ids=["unconfigured", "configured-high"])
    def test_workflow_without_the_node_is_not_gated_and_writes_false(
            self, env, packaging_env, monkeypatch, nibbler_floor):
        packaging = packaging_env.packaging
        monkeypatch.setattr(
            packaging, "MIN_LOCAL_SERVER_VERSIONS", {"arm64_jp6": "1.0.0"})
        set_nibbler_floor(packaging, monkeypatch, nibbler_floor)
        harness = self.harness(env, packaging_env, monkeypatch,
                               cameraless_definition())
        status, payload = harness.package(["arm64_jp6"])
        assert status == 201, payload
        manifest = packaged_manifest(harness, "arm64_jp6")
        assert manifest["minLocalServerVersion"] == "1.0.0"
        assert manifest["minLocalServerVersions"] == {"arm64_jp6": "1.0.0"}
        dependencies = registered_recipe(harness)["ComponentDependencies"]
        assert dependencies[JP6_VARIANT]["VersionRequirement"] == ">=1.0.0"
        assert harness.version_item()["has_nibbler_inference"] is False


# --------------------------------------------------------------------------
# 5. The deployments gate
# --------------------------------------------------------------------------
class _Greengrass:
    def __init__(self, installed, component=JP6_VARIANT):
        self.installed = installed
        self.component = component

    def get_paginator(self, operation):
        assert operation == "list_installed_components"
        installed, component = self.installed, self.component

        class _Paginator:
            def paginate(self, coreDeviceThingName=None, **_):
                version = installed.get(coreDeviceThingName)
                components = ([] if version is None else [{
                    "componentName": component,
                    "componentVersion": version}])
                return iter([{"installedComponents": components}])
        return _Paginator()


def set_deployed_nibbler_floor(deployments, monkeypatch, floor_map):
    monkeypatch.setattr(deployments,
                        "WORKFLOW_NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS",
                        dict(floor_map))


class TestDeploymentGateFunctionLevel:
    def test_floor_helper_mirrors_the_map(self, deployments, monkeypatch):
        set_deployed_nibbler_floor(deployments, monkeypatch, {"arm64_jp6": "1.2.3"})
        assert deployments.nibbler_inference_feature_floor_for("arm64_jp6") == "1.2.3"
        assert deployments.nibbler_inference_feature_floor_for("arm64_jp5") is None
        assert deployments.nibbler_inference_feature_floor_for(None) is None

    def test_below_floor_device_is_rejected_with_both_versions_named(
            self, deployments, monkeypatch):
        set_deployed_nibbler_floor(deployments, monkeypatch, {"arm64_jp6": "1.2.3"})
        [device] = deployments.check_local_server_compatibility(
            _Greengrass({"jp6-a": "1.0.40"}), ["jp6-a"], "1.0.0", {},
            nibbler_inference=True)
        assert device["device"] == "jp6-a"
        assert device["local_server_version"] == "1.0.40"
        assert device["min_local_server_version"] == "1.2.3"
        assert "1.2.3" in device["reason"] and "1.0.40" in device["reason"]

    def test_at_floor_accepted_and_numeric_order(self, deployments, monkeypatch):
        set_deployed_nibbler_floor(deployments, monkeypatch, {"arm64_jp6": "1.0.9"})
        assert deployments.check_local_server_compatibility(
            _Greengrass({"a": "1.0.9", "b": "1.0.10"}), ["a", "b"], "1.0.0", {},
            nibbler_inference=True) == []

    def test_max_with_the_other_feature_floors(self, deployments, monkeypatch):
        monkeypatch.setattr(
            deployments, "WORKFLOW_RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS",
            {"arm64_jp6": "1.0.85"})
        monkeypatch.setattr(
            deployments, "WORKFLOW_LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS",
            {"arm64_jp6": "1.0.88"})
        every_feature = dict(rfdetr_seg=True, layout_check=True,
                             nibbler_inference=True)
        # The Nibbler floor is the highest: it is the one required.
        set_deployed_nibbler_floor(deployments, monkeypatch, {"arm64_jp6": "1.0.90"})
        [device] = deployments.check_local_server_compatibility(
            _Greengrass({"jp6-a": "1.0.89"}), ["jp6-a"], "1.0.0", {},
            **every_feature)
        assert device["min_local_server_version"] == "1.0.90"
        # Another floor is higher: the Nibbler floor does not lower it.
        set_deployed_nibbler_floor(deployments, monkeypatch, {"arm64_jp6": "1.0.80"})
        [device] = deployments.check_local_server_compatibility(
            _Greengrass({"jp6-a": "1.0.86"}), ["jp6-a"], "1.0.0", {},
            **every_feature)
        assert device["min_local_server_version"] == "1.0.88"

    def test_no_entry_and_empty_map_reject_naming_the_architecture(
            self, deployments, monkeypatch):
        for floor_map in ({"arm64_jp5": "1.0.4"}, {}):
            set_deployed_nibbler_floor(deployments, monkeypatch, floor_map)
            [device] = deployments.check_local_server_compatibility(
                _Greengrass({"jp6-a": "99.0.0"}), ["jp6-a"], "1.0.0", {},
                nibbler_inference=True)
            assert device["local_server_version"] == "99.0.0"
            assert device["min_local_server_version"] is None
            assert device["reason"] == \
                NO_FLOOR_REASON + " (architecture 'arm64_jp6')"

    def test_undetermined_architecture_is_rejected_with_the_existing_ending(
            self, deployments, packaging, monkeypatch):
        # The retired JetPack 4 component has no architecture id, so no
        # entry of the map is its own.
        set_deployed_nibbler_floor(
            deployments, monkeypatch,
            {arch: "1.0.0" for arch in packager_architectures(packaging)})
        [device] = deployments.check_local_server_compatibility(
            _Greengrass({"jp4-a": "99.0.0"},
                        component="aws.edgeml.dda.LocalServer.arm64JP4"),
            ["jp4-a"], "1.0.0", {}, nibbler_inference=True)
        assert device["min_local_server_version"] is None
        assert device["reason"] == NO_FLOOR_REASON + \
            " (its LocalServer architecture could not be determined)"

    def test_default_off_ignores_a_configured_nibbler_floor(
            self, deployments, monkeypatch):
        set_deployed_nibbler_floor(deployments, monkeypatch, {"arm64_jp6": "9.9.9"})
        assert deployments.check_local_server_compatibility(
            _Greengrass({"jp6-a": "1.0.40"}), ["jp6-a"], "1.0.0",
            {"arm64_jp6": "1.0.0"}) == []


def mark_nibbler_inference(fleet):
    fleet.env.stack.tables.versions.update_item(
        Key={"workflow_id": fleet.workflow_id, "version": 1},
        UpdateExpression="SET has_nibbler_inference = :v",
        ExpressionAttributeValues={":v": True})


class TestDeploymentRouteAppliesTheNibblerFloor:
    def deploy(self, fleet, monkeypatch, floor_map, installed, nibbler=True,
               override=None):
        fleet.seed_workflow([camera_node("n1")])
        if nibbler:
            mark_nibbler_inference(fleet)
        if override:
            fleet.env.stack.tables.versions.update_item(
                Key={"workflow_id": fleet.workflow_id, "version": 1},
                UpdateExpression="SET min_local_server_version = :v",
                ExpressionAttributeValues={":v": override})
        set_deployed_nibbler_floor(fleet.deployments, monkeypatch, floor_map)
        fleet.seed_registry("line-a", {"cfg-1": {}})
        fleet.gg.register_device("line-a", local_server_version=installed)
        return fleet.deploy(
            ["line-a"],
            camera_bindings={"line-a": {"n1": {"cameraSourceId": "cfg-1"}}})

    def test_below_floor_device_gets_409_naming_installed_and_required(
            self, fleet, monkeypatch):
        status, payload = self.deploy(
            fleet, monkeypatch, {FLEET_ARCH: "1.0.60"}, installed="1.0.5")
        assert status == 409, payload
        error = payload["error"]
        assert error["code"] == "INCOMPATIBLE_LOCAL_SERVER"
        [device] = error["details"]["incompatible_devices"]
        assert device["device"] == "line-a"
        assert device["local_server_version"] == "1.0.5"
        assert device["min_local_server_version"] == "1.0.60"
        assert "1.0.5" in device["reason"] and "1.0.60" in device["reason"]
        assert error["details"]["nibbler_inference"] is True
        assert error["details"]["nibbler_inference_min_local_server_versions"] == \
            {FLEET_ARCH: "1.0.60"}
        assert "layout_check" not in error["details"]
        assert "rfdetr_seg_model" not in error["details"]
        assert fleet.gg.create_deployment_calls == []

    def test_device_at_the_floor_is_accepted(self, fleet, monkeypatch):
        status, payload = self.deploy(
            fleet, monkeypatch, {FLEET_ARCH: "1.0.60"}, installed="1.0.60")
        assert status == 201, payload
        assert len(fleet.gg.create_deployment_calls) == 1

    def test_per_version_pin_does_not_lower_the_floor(self, fleet, monkeypatch):
        status, payload = self.deploy(
            fleet, monkeypatch, {FLEET_ARCH: "1.0.60"}, installed="1.0.5",
            override="1.0.0")
        assert status == 409, payload
        [device] = payload["error"]["details"]["incompatible_devices"]
        assert device["min_local_server_version"] == "1.0.60"
        assert fleet.gg.create_deployment_calls == []

    def test_unconfigured_floor_refuses_the_device(self, fleet, monkeypatch):
        # No entry for the device's architecture, whatever it runs.
        status, payload = self.deploy(
            fleet, monkeypatch, {}, installed="99.0.0")
        assert status == 409, payload
        error = payload["error"]
        assert error["code"] == "INCOMPATIBLE_LOCAL_SERVER"
        [device] = error["details"]["incompatible_devices"]
        assert device["min_local_server_version"] is None
        assert device["reason"] == \
            NO_FLOOR_REASON + f" (architecture '{FLEET_ARCH}')"
        assert error["details"]["nibbler_inference"] is True
        assert error["details"]["nibbler_inference_min_local_server_versions"] == {}
        assert fleet.gg.create_deployment_calls == []

    def test_workflow_without_the_discriminator_is_unaffected(
            self, fleet, monkeypatch):
        status, payload = self.deploy(
            fleet, monkeypatch, {FLEET_ARCH: "9.9.9"}, installed="1.0.5",
            nibbler=False)
        assert status == 201, payload
        assert len(fleet.gg.create_deployment_calls) == 1

    def test_refusal_of_a_workflow_without_the_discriminator_is_unchanged(
            self, fleet, monkeypatch):
        # Below the lineage floor, so refused as before: the payload gains
        # neither of the two Nibbler keys.
        monkeypatch.setattr(
            fleet.deployments, "WORKFLOW_MIN_LOCAL_SERVER_VERSION", "1.0.0")
        monkeypatch.setattr(
            fleet.deployments, "WORKFLOW_MIN_LOCAL_SERVER_VERSIONS", {})
        status, payload = self.deploy(
            fleet, monkeypatch, {FLEET_ARCH: "9.9.9"}, installed="0.9.0",
            nibbler=False)
        assert status == 409, payload
        error = payload["error"]
        assert error["code"] == "INCOMPATIBLE_LOCAL_SERVER"
        [device] = error["details"]["incompatible_devices"]
        assert device["min_local_server_version"] == "1.0.0"
        assert "nibbler_inference" not in error["details"]
        assert "nibbler_inference_min_local_server_versions" not in \
            error["details"]


# --------------------------------------------------------------------------
# 6. arm64_nvidia reads its own key
# --------------------------------------------------------------------------
def arm64_nvidia_device(version, name="thor-wsl2"):
    """A Greengrass fake with one core device that runs arm64Nvidia (the
    helper of test_arm64_nvidia_vocabulary.py)."""
    greengrass = FakeGreengrass()
    greengrass.register_device(name, local_server_version=version,
                               arch="arm64Nvidia")
    return greengrass


class TestArm64Nvidia:
    def test_gate_refuses_it_while_every_other_architecture_has_an_entry(
            self, packaging, monkeypatch):
        others = other_architectures(packaging)
        set_nibbler_floor(packaging, monkeypatch,
                          {arch: "1.0.0" for arch in others})
        findings = packaging.nibbler_inference_arch_gate_findings(
            nibbler_definition(), packager_architectures(packaging))
        assert [f["arch"] for f in findings] == [ARM64_NVIDIA]
        with pytest.raises(packaging.PackagingError) as excinfo:
            packaging.min_local_server_version_for(
                ARM64_NVIDIA, nibbler_inference=True)
        assert excinfo.value.artifact == \
            "nibbler-inference-feature-floor/arm64_nvidia"

    def test_packaging_is_refused_while_every_other_architecture_has_an_entry(
            self, env, packaging_env, monkeypatch):
        packaging = packaging_env.packaging
        others = other_architectures(packaging)
        set_nibbler_floor(packaging, monkeypatch,
                          {arch: "1.0.0" for arch in others})
        harness = BindingPointsEnv(env, packaging, monkeypatch,
                                   nibbler_definition())
        status, payload = harness.package([ARM64_NVIDIA])
        assert status == 409, payload
        error = payload["error"]
        assert error["code"] == GATE_CODE
        assert error["details"]["findings"] == [{
            "code": GATE_CODE, "arch": ARM64_NVIDIA,
            "nodeIds": [NIBBLER_NODE_ID], "message": error["message"]}]
        assert "'arm64_nvidia'" in error["message"]
        for arch in others:
            assert f"{arch} >= 1.0.0" in error["message"], arch
        harness.greengrass.create_component_version.assert_not_called()
        assert "has_nibbler_inference" not in harness.version_item()

    def test_packaged_with_its_entry_and_the_recipe_depends_on_arm64nvidia(
            self, env, packaging_env, monkeypatch):
        packaging = packaging_env.packaging
        monkeypatch.setattr(
            packaging, "MIN_LOCAL_SERVER_VERSIONS", {ARM64_NVIDIA: "1.0.0"})
        set_nibbler_floor(packaging, monkeypatch, {ARM64_NVIDIA: "1.0.3"})
        harness = BindingPointsEnv(env, packaging, monkeypatch,
                                   nibbler_definition())
        status, payload = harness.package([ARM64_NVIDIA])
        assert status == 201, payload
        # The recipe's only LocalServer dependency is the arm64Nvidia one,
        # at the floor.
        assert local_server_dependencies(registered_recipe(harness)) == {
            ARM64_NVIDIA_VARIANT: {
                "VersionRequirement": ">=1.0.3", "DependencyType": "HARD"}}
        manifest = packaged_manifest(harness, ARM64_NVIDIA)
        assert manifest["targetArch"] == ARM64_NVIDIA
        assert manifest["minLocalServerVersion"] == "1.0.3"
        assert manifest["minLocalServerVersions"] == {ARM64_NVIDIA: "1.0.3"}
        item = harness.version_item()
        assert item["has_nibbler_inference"] is True
        assert item["packaged_architectures"] == [ARM64_NVIDIA]

    @pytest.mark.parametrize("installed,accepted", [
        ("1.0.4", False), ("1.0.5", True), ("1.0.10", True),
    ])
    def test_device_on_arm64nvidia_is_gated_by_the_arm64_nvidia_key(
            self, deployments, packaging, monkeypatch, installed, accepted):
        # Every other key is out of reach (9.9.9), so the verdict can only
        # come from the arm64_nvidia key.
        floor = {arch: "9.9.9" for arch in other_architectures(packaging)}
        floor[ARM64_NVIDIA] = "1.0.5"
        set_deployed_nibbler_floor(deployments, monkeypatch, floor)
        incompatible = deployments.check_local_server_compatibility(
            arm64_nvidia_device(installed), ["thor-wsl2"], "1.0.0",
            {ARM64_NVIDIA: "1.0.0"}, nibbler_inference=True)
        if accepted:
            assert incompatible == []
        else:
            (entry,) = incompatible
            assert entry["device"] == "thor-wsl2"
            assert entry["local_server_version"] == installed
            assert entry["min_local_server_version"] == "1.0.5"

    def test_device_on_arm64nvidia_reads_no_other_architectures_key(
            self, deployments, packaging, monkeypatch):
        # Entries for every other architecture do not admit the device.
        others = other_architectures(packaging)
        set_deployed_nibbler_floor(deployments, monkeypatch,
                                   {arch: "1.0.0" for arch in others})
        (entry,) = deployments.check_local_server_compatibility(
            arm64_nvidia_device("9.9.9"), ["thor-wsl2"], "1.0.0",
            {ARM64_NVIDIA: "1.0.0"}, nibbler_inference=True)
        assert entry["local_server_version"] == "9.9.9"
        assert entry["min_local_server_version"] is None
        assert entry["reason"] == \
            NO_FLOOR_REASON + " (architecture 'arm64_nvidia')"
        # One other key at a time is satisfiable: the device is still held
        # to its own entry.
        for other in others:
            floor = {arch: "9.9.9" for arch in others}
            floor[other] = "1.0.0"
            floor[ARM64_NVIDIA] = "9.9.9"
            set_deployed_nibbler_floor(deployments, monkeypatch, floor)
            (entry,) = deployments.check_local_server_compatibility(
                arm64_nvidia_device("1.0.5"), ["thor-wsl2"], "1.0.0",
                {ARM64_NVIDIA: "1.0.0"}, nibbler_inference=True)
            assert entry["min_local_server_version"] == "9.9.9", other
