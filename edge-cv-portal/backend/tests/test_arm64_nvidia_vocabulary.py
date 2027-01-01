"""
The Portal backend's vocabulary for ``arm64_nvidia`` (spec
arm64-nvidia-support, tasks 10.4 and 12, and the map half of 9.3).

``arm64_nvidia`` is the Target_Architecture of an arm64 host with an NVIDIA
GPU on stock Ubuntu 24.04, without Jetson Linux. Such a device runs the
LocalServer component ``aws.edgeml.dda.LocalServer.arm64Nvidia``, which is
built from the JetPack 7 image inputs, and its models are published for the
Publish_Targets ``arm64-cuda`` and ``onnx-arm64-cuda``. This suite pins how
the backend's fixed sets, maps and gates treat the value. Every expected
value is spelled here and not read back from the module under test.

1. Classification (Requirements 7.6, 9.3): ``local_server_component_arch``
   maps each of the seven LocalServer component names to its id, and
   ``arm64Nvidia``, alone, to ``arm64_nvidia``.
2. Recording (Requirements 7.1, 7.5): the fixed set holds the seven
   architectures, and a user can set a device's architecture to
   ``arm64_nvidia`` and to no value that only resembles it.
3. Floors (Requirements 9.1, 9.3): the deployed floor map carries
   ``arm64_nvidia: 1.0.0``, and the pre-submit gate reads that key, and no
   other key, for a device that runs ``arm64Nvidia``.
4. **Property 7: Unverified features are refused** (Requirement 9.2): a
   feature floor map without an ``arm64_nvidia`` entry makes the packager's
   gate return that feature's unsupported-architecture finding for
   ``arm64_nvidia``, and the pre-submit gate refuse a device that runs
   ``arm64Nvidia`` with a reason that names the architecture. This holds
   for the deployed RF-DETR-Seg floor, and for the Layout Check floor,
   which is per-deployment configuration. The deployed stream camera floor
   carries ``arm64_nvidia: 1.0.0`` since task 17 (Requirement 9.5): a
   stream camera workflow passes the packager's gate for ``arm64_nvidia``,
   and the pre-submit gate holds a device that runs ``arm64Nvidia`` to
   that version, which it reads from the ``arm64_nvidia`` key of that
   floor.
5. Publish targets (Requirements 7.1, 8.1, 8.2): the platform, LocalServer
   and publish-target maps of the workflow packager and of the model
   publisher.
6. vLLM (Requirement 9.4): a vLLM model is packaged for ``arm64_nvidia``
   with the Publish_Target ``arm64-cuda``, and the name of the component
   published for that target resolves back to ``arm64_nvidia``.
7. Sharing and notices (Requirements 11.1, 11.2): the ``arm64Nvidia``
   LocalServer is copied into use case accounts, and the two notices about
   the ``amd64Nvidia`` recipe stay silent for ``arm64_nvidia``.

Property 4 (compatibility is exact-name matching) is in
``test_arm64_nvidia_compatibility.py``, and the handler-level cases (a
workflow and its models packaged and published for ``arm64_nvidia``) are in
``test_arm64_nvidia_packaging.py``.

Runs from edge-cv-portal/backend WITH conftest (the moto ``aws_stack``
fixture backs the module imports):

    python3 -m pytest tests/test_arm64_nvidia_vocabulary.py \
        -q -p no:cacheprovider
"""
import importlib.util
import itertools
import json
import os
import sys
from types import SimpleNamespace

import pytest

from test_jp7_localserver_floor_exploration import (
    extract_floor_map_literal,
    extract_scalar_default,
    read_compute_stack_source,
)
from test_stream_camera_feature_floor_coverage import (
    extract_env_json_map,
    graph_of,
    stream_definition,
)
from test_workflow_packaging_deployment_integration import FakeGreengrass
from test_x86_gpu_localserver_dependency import (
    FakePortalGreengrass,
    FakeUsecaseGreengrass,
)

_FUNCTIONS = os.path.abspath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "functions"))

REGION = "us-east-1"

#: The new value and what it maps to (design: data models).
ARCH = "arm64_nvidia"
LOCAL_SERVER = "aws.edgeml.dda.LocalServer.arm64Nvidia"
PUBLISH_TARGET = "arm64-cuda"
ONNX_PUBLISH_TARGET = "onnx-arm64-cuda"

#: The Target_Architecture set after the change (design: data models).
TARGET_ARCHITECTURES = (
    "x86_64", "x86_64_nvidia",
    "arm64_cpu", "arm64_jp5", "arm64_jp6", "arm64_jp7", "arm64_nvidia",
)

LOCAL_SERVER_PREFIX = "aws.edgeml.dda.LocalServer."

#: Every LocalServer component the build produces, and the arch id the
#: deployment gate classifies it as: the id whose workflows depend on the
#: component (ARCH_TO_LOCAL_SERVER below, read the other way round).
COMPONENT_SUFFIX_TO_ARCH = {
    "arm64": "arm64_cpu",
    "arm64JP5": "arm64_jp5",
    "arm64JP6": "arm64_jp6",
    "arm64JP7": "arm64_jp7",
    "arm64Nvidia": "arm64_nvidia",
    "amd64": "x86_64",
    "amd64Nvidia": "x86_64_nvidia",
}

#: The LocalServer component each architecture's workflows depend on.
ARCH_TO_LOCAL_SERVER = {
    "arm64_cpu": LOCAL_SERVER_PREFIX + "arm64",
    "arm64_jp5": LOCAL_SERVER_PREFIX + "arm64JP5",
    "arm64_jp6": LOCAL_SERVER_PREFIX + "arm64JP6",
    "arm64_jp7": LOCAL_SERVER_PREFIX + "arm64JP7",
    "arm64_nvidia": LOCAL_SERVER,
    "x86_64": LOCAL_SERVER_PREFIX + "amd64",
    "x86_64_nvidia": LOCAL_SERVER_PREFIX + "amd64Nvidia",
}

STREAM_FLOOR_ENV = "WORKFLOW_STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS"
SEG_FLOOR_ENV = "WORKFLOW_RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS"

STREAM_CODE = "STREAM_CAMERAS_UNSUPPORTED_ARCH"
SEG_CODE = "RFDETR_SEG_UNSUPPORTED_ARCH"
LAYOUT_CODE = "LAYOUT_CHECK_UNSUPPORTED_ARCH"

#: How the pre-submit gate ends its refusal for a device whose architecture
#: has no entry in a feature floor map.
NO_FLOOR_REASON = ("no supported LocalServer version is configured for this "
                   "device (architecture 'arm64_nvidia')")

LAYOUT_DEFINITION = {"nodes": [{"id": "layout", "type": "layout_check"}]}
SEG_MODELS = ["parts-seg"]

#: Every floor map that names any of the other six architectures and not
#: arm64_nvidia: the maps Property 7 quantifies over.
OTHER_ARCHITECTURES = tuple(a for a in TARGET_ARCHITECTURES if a != ARCH)
FLOOR_MAPS_WITHOUT_ARM64_NVIDIA = [
    {arch: "1.0.0" for arch in subset}
    for size in range(len(OTHER_ARCHITECTURES) + 1)
    for subset in itertools.combinations(OTHER_ARCHITECTURES, size)
]


def _load_module(filename, name):
    """Load a functions/*.py module under a distinct module name (inside the
    moto mock, so module-level boto3 clients bind to the fake AWS)."""
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(_FUNCTIONS, filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def deployments(aws_stack):
    for module_name in ("deployments", "workflow_guards"):
        sys.modules.pop(module_name, None)
    import deployments
    return deployments


@pytest.fixture(scope="module")
def workflow(aws_stack):
    """workflow_packaging.py, the Component_Packager."""
    sys.modules.pop("workflow_packaging", None)
    import workflow_packaging
    return workflow_packaging


@pytest.fixture(scope="module")
def devices_module(aws_stack):
    sys.modules.pop("devices", None)
    import devices
    return devices


@pytest.fixture(scope="module")
def models(aws_stack):
    """packaging.py (model packaging) and greengrass_publish.py (model
    publishing). Only their maps and pure helpers are used here."""
    return SimpleNamespace(
        packaging=_load_module(
            "packaging.py", "portal_packaging_arm64_nvidia_vocabulary"),
        publish=_load_module(
            "greengrass_publish.py", "portal_gg_publish_arm64_nvidia_vocabulary"),
    )


@pytest.fixture(scope="module")
def deployed():
    """The configuration compute-stack.ts deploys: the floor literals and the
    scalar, parsed out of the source."""
    source = read_compute_stack_source()
    return SimpleNamespace(
        floors=extract_floor_map_literal(source),
        scalar=extract_scalar_default(source),
        stream=extract_env_json_map(STREAM_FLOOR_ENV, source),
        seg=extract_env_json_map(SEG_FLOOR_ENV, source),
    )


def arm64_nvidia_device(version="1.0.0", name="thor-wsl2"):
    """A Greengrass fake with one core device that runs arm64Nvidia."""
    greengrass = FakeGreengrass()
    greengrass.register_device(name, local_server_version=version,
                               arch="arm64Nvidia")
    return greengrass


# --------------------------------------------------------------------------
# 1. Classification of LocalServer component names
# --------------------------------------------------------------------------

class TestLocalServerClassification:

    @pytest.mark.parametrize(
        "suffix,arch", sorted(COMPONENT_SUFFIX_TO_ARCH.items()))
    def test_each_component_name_maps_to_its_id(self, deployments, suffix,
                                                arch):
        # Validates: Requirements 7.6, 9.3
        assert deployments.local_server_component_arch(
            LOCAL_SERVER_PREFIX + suffix) == arch

    def test_arm64_nvidia_is_the_id_of_arm64nvidia_alone(self, deployments):
        # Validates: Requirements 7.6, 9.3
        resolved = {
            suffix: deployments.local_server_component_arch(
                LOCAL_SERVER_PREFIX + suffix)
            for suffix in COMPONENT_SUFFIX_TO_ARCH}
        assert [suffix for suffix, arch in resolved.items()
                if arch == ARCH] == ["arm64Nvidia"]

    def test_arm64nvidia_is_not_read_as_another_arm64_build(self, deployments):
        """The name starts with ``arm64``, the bare name of the CPU build,
        and is matched before it; it carries no JetPack token."""
        # Validates: Requirements 9.3
        arch = deployments.local_server_component_arch(LOCAL_SERVER)
        assert arch == "arm64_nvidia"
        assert arch not in ("arm64_cpu", "arm64_jp5", "arm64_jp6",
                            "arm64_jp7")

    def test_classification_ignores_the_case_of_the_suffix(self, deployments):
        # Validates: Requirements 9.3
        for suffix in ("arm64nvidia", "ARM64NVIDIA", "Arm64Nvidia"):
            assert deployments.local_server_component_arch(
                LOCAL_SERVER_PREFIX + suffix) == ARCH

    def test_other_components_are_not_local_server_variants(self, deployments):
        # Validates: Requirements 9.3
        for name in ("model-parts-arm64-cuda", "dda.plugin.arm64Nvidia",
                     "aws.greengrass.Nucleus", "arm64Nvidia", "", None):
            assert deployments.local_server_component_arch(name) is None

    def test_arm64_nvidia_is_a_floor_architecture_of_the_gate(self,
                                                              deployments):
        # Validates: Requirements 9.1
        assert ARCH in deployments.LOCAL_SERVER_ARCH_IDS

    def test_classified_ids_are_floor_architectures(self, deployments):
        """Every id the classification returns is one the gate fills a floor
        for, so no classified device falls back to the scalar."""
        # Validates: Requirements 9.3
        assert set(COMPONENT_SUFFIX_TO_ARCH.values()) <= set(
            deployments.LOCAL_SERVER_ARCH_IDS)


# --------------------------------------------------------------------------
# 2. A user sets the device's architecture
# --------------------------------------------------------------------------

class TestUserSetsTheDeviceArchitecture:
    """``PUT /devices/{id}`` (Requirement 7.5)."""

    @staticmethod
    def _put(env, devices_module, device_id, value):
        usecase_id = env.create_usecase()
        env.put_device_in_account(usecase_id, device_id)
        admin = env.make_user(role="UseCaseAdmin")
        event = env.event("PUT", "/devices/{id}", admin,
                          workflow_id=device_id,
                          body={"usecase_id": usecase_id,
                                "target_architecture": value})
        response = devices_module.handler(event, None)
        return response["statusCode"], json.loads(response["body"])

    def test_fixed_set_is_the_seven_architectures(self, devices_module):
        # Validates: Requirements 7.1
        assert tuple(devices_module.TARGET_ARCHITECTURES) \
            == TARGET_ARCHITECTURES

    def test_arm64_nvidia_is_accepted_and_stored(self, env, devices_module):
        # Validates: Requirements 7.5
        status, payload = self._put(env, devices_module, "thor-set-01", ARCH)
        assert status == 200, payload
        assert payload["target_architecture"] == ARCH
        item = env.stack.tables.devices.get_item(
            Key={"device_id": "thor-set-01"}).get("Item")
        assert item["target_architecture"] == ARCH

    @pytest.mark.parametrize("value", [
        "arm64-nvidia", "arm64Nvidia", "ARM64_NVIDIA", "arm64_nvidia ",
        "arm64-cuda", "aarch64_nvidia", "arm64_gpu",
    ])
    def test_a_value_near_arm64_nvidia_is_refused(self, env, devices_module,
                                                  value):
        # Validates: Requirements 7.5
        status, payload = self._put(env, devices_module, "thor-set-02", value)
        assert status == 400, payload
        assert env.stack.tables.devices.get_item(
            Key={"device_id": "thor-set-02"}).get("Item") is None


# --------------------------------------------------------------------------
# 3. Floors: the gate reads the arm64_nvidia key
# --------------------------------------------------------------------------

class TestWorkflowFloor:

    def test_deployed_floor_map_carries_arm64_nvidia(self, deployed):
        # Validates: Requirements 9.1
        assert deployed.floors[ARCH] == "1.0.0"

    def test_packager_resolves_the_deployed_floor(self, workflow, deployed,
                                                  monkeypatch):
        # Validates: Requirements 9.1
        monkeypatch.setattr(workflow, "MIN_LOCAL_SERVER_VERSIONS",
                            dict(deployed.floors))
        monkeypatch.setattr(workflow, "MIN_LOCAL_SERVER_VERSION",
                            deployed.scalar)
        assert workflow.min_local_server_version_for(ARCH) == "1.0.0"

    def test_gate_accepts_the_first_build_under_the_deployed_map(
            self, deployments, deployed):
        """A device on arm64Nvidia 1.0.0 passes: the gate does not fall
        back to the scalar, which is another lineage's number."""
        # Validates: Requirements 9.1, 9.3
        assert deployments.check_local_server_compatibility(
            arm64_nvidia_device("1.0.0"), ["thor-wsl2"], deployed.scalar,
            dict(deployed.floors)) == []

    @pytest.mark.parametrize("installed,accepted", [
        ("1.0.4", False), ("1.0.5", True), ("1.0.6", True),
        ("1.0.10", True), ("0.9.9", False),
    ])
    def test_gate_reads_the_arm64_nvidia_key(self, deployments, installed,
                                             accepted):
        """Every other key and the scalar are out of reach (9.9.9), so the
        verdict can only come from the arm64_nvidia key."""
        # Validates: Requirements 9.3
        floors = {arch: "9.9.9" for arch in OTHER_ARCHITECTURES}
        floors[ARCH] = "1.0.5"
        incompatible = deployments.check_local_server_compatibility(
            arm64_nvidia_device(installed), ["thor-wsl2"], "9.9.9", floors)
        if accepted:
            assert incompatible == []
        else:
            (entry,) = incompatible
            assert entry["device"] == "thor-wsl2"
            assert entry["local_server_version"] == installed
            assert entry["min_local_server_version"] == "1.0.5"

    @pytest.mark.parametrize("other", OTHER_ARCHITECTURES)
    def test_gate_reads_no_other_architectures_key(self, deployments, other):
        """Only one other key is satisfiable at a time: a device that runs
        arm64Nvidia is still held to its own floor."""
        # Validates: Requirements 9.3
        floors = {arch: "9.9.9" for arch in TARGET_ARCHITECTURES}
        floors[other] = "1.0.0"
        (entry,) = deployments.check_local_server_compatibility(
            arm64_nvidia_device("1.0.5"), ["thor-wsl2"], "1.0.0", floors)
        assert entry["min_local_server_version"] == "9.9.9"

    def test_devices_of_other_variants_do_not_read_the_arm64_nvidia_key(
            self, deployments):
        # Validates: Requirements 9.3
        floors = {arch: "1.0.0" for arch in TARGET_ARCHITECTURES}
        floors[ARCH] = "9.9.9"
        greengrass = FakeGreengrass()
        for suffix in COMPONENT_SUFFIX_TO_ARCH:
            if suffix != "arm64Nvidia":
                greengrass.register_device(
                    f"dev-{suffix}", local_server_version="1.0.5", arch=suffix)
        things = sorted(greengrass.installed)
        assert len(things) == 6
        assert deployments.check_local_server_compatibility(
            greengrass, things, "1.0.0", floors) == []


class TestStreamCameraFloorIsEntered:
    """The deployed stream camera floor carries ``arm64_nvidia`` (task 17)."""

    def test_deployed_stream_floor_carries_arm64_nvidia(self, deployed):
        # Validates: Requirements 9.5
        assert deployed.stream[ARCH] == "1.0.0"
        assert "arm64_jp7" in deployed.stream

    def test_packager_gate_passes_a_stream_workflow(self, workflow, deployed,
                                                    monkeypatch):
        """Under the deployed floors the gate has no finding for
        arm64_nvidia, for an RTSP and for an RTMP source."""
        # Validates: Requirements 9.5
        monkeypatch.setattr(workflow, "STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS",
                            dict(deployed.stream))
        for node_type in ("rtsp_camera_source", "rtmp_stream_source"):
            graph = graph_of(workflow, stream_definition(node_type))
            assert workflow.stream_feature_arch_gate_findings(
                graph, [ARCH]) == [], node_type

    def test_packager_resolves_the_deployed_stream_floor(
            self, workflow, deployed, monkeypatch):
        # Validates: Requirements 9.5
        monkeypatch.setattr(workflow, "MIN_LOCAL_SERVER_VERSIONS",
                            dict(deployed.floors))
        monkeypatch.setattr(workflow, "MIN_LOCAL_SERVER_VERSION",
                            deployed.scalar)
        monkeypatch.setattr(workflow, "STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS",
                            dict(deployed.stream))
        assert workflow.min_local_server_version_for(
            ARCH, stream_features=True) == "1.0.0"

    @pytest.mark.parametrize("installed,accepted", [
        ("1.0.0", True), ("1.0.1", True), ("0.9.9", False),
    ])
    def test_gate_holds_a_device_to_the_deployed_stream_floor(
            self, deployments, deployed, monkeypatch, installed, accepted):
        """A device that runs arm64Nvidia is admitted a stream camera
        workflow from 1.0.0 on."""
        # Validates: Requirements 9.3, 9.5
        monkeypatch.setattr(
            deployments, "WORKFLOW_STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS",
            dict(deployed.stream))
        incompatible = deployments.check_local_server_compatibility(
            arm64_nvidia_device(installed), ["thor-wsl2"], deployed.scalar,
            dict(deployed.floors), stream_features=True)
        if accepted:
            assert incompatible == []
        else:
            (entry,) = incompatible
            assert entry["device"] == "thor-wsl2"
            assert entry["local_server_version"] == installed
            assert entry["min_local_server_version"] == "1.0.0"

    @pytest.mark.parametrize("installed,accepted", [
        ("1.0.4", False), ("1.0.5", True), ("1.0.6", True),
    ])
    def test_gate_reads_the_arm64_nvidia_key_of_the_stream_floor(
            self, deployments, monkeypatch, installed, accepted):
        """The deployed entry equals the lineage floor, so the refusal above
        would come out the same from the lineage floor alone. Here every
        lineage floor and the scalar are 1.0.0, which each device meets, and
        every other key of the stream floor is out of reach (9.9.9), so the
        verdict can only come from the arm64_nvidia key of the stream
        floor."""
        # Validates: Requirements 9.3, 9.5
        floors = {arch: "1.0.0" for arch in TARGET_ARCHITECTURES}
        stream = {arch: "9.9.9" for arch in OTHER_ARCHITECTURES}
        stream[ARCH] = "1.0.5"
        monkeypatch.setattr(
            deployments, "WORKFLOW_STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS",
            stream)
        incompatible = deployments.check_local_server_compatibility(
            arm64_nvidia_device(installed), ["thor-wsl2"], "1.0.0", floors,
            stream_features=True)
        if accepted:
            assert incompatible == []
        else:
            (entry,) = incompatible
            assert entry["device"] == "thor-wsl2"
            assert entry["local_server_version"] == installed
            assert entry["min_local_server_version"] == "1.0.5"


# --------------------------------------------------------------------------
# 4. Property 7: unverified features are refused
# --------------------------------------------------------------------------

class TestUnverifiedFeaturesAreRefused:
    """**Property 7: Unverified features are refused.**"""

    # ---- the deployed feature floors ------------------------------------

    def test_deployed_seg_floor_has_no_arm64_nvidia_entry(self, deployed):
        # Validates: Requirements 9.2
        assert deployed.seg, "the RF-DETR-Seg floor literal is missing"
        assert ARCH not in deployed.seg

    def test_seg_workflow_is_refused_under_the_deployed_floor(
            self, workflow, deployed, monkeypatch):
        # Validates: Requirements 9.2
        monkeypatch.setattr(workflow, "RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS",
                            dict(deployed.seg))
        (finding,) = workflow.rfdetr_seg_arch_gate_findings(SEG_MODELS, [ARCH])
        assert finding["code"] == SEG_CODE
        assert finding["arch"] == ARCH
        assert finding["models"] == SEG_MODELS
        assert "'arm64_nvidia'" in finding["message"]

    def test_layout_check_workflow_is_refused_without_a_configured_floor(
            self, workflow, monkeypatch):
        """The Layout Check floor is per-deployment configuration with no
        committed literal; unconfigured, it is the empty map."""
        # Validates: Requirements 9.2
        monkeypatch.setattr(workflow, "LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS",
                            {})
        (finding,) = workflow.layout_check_arch_gate_findings(
            LAYOUT_DEFINITION, [ARCH])
        assert finding["code"] == LAYOUT_CODE
        assert finding["arch"] == ARCH
        assert finding["nodeIds"] == ["layout"]

    # ---- for any floor map without the entry ----------------------------

    def test_floor_maps_cover_every_set_of_other_architectures(self):
        assert len(FLOOR_MAPS_WITHOUT_ARM64_NVIDIA) == 64
        assert all(ARCH not in floor_map
                   for floor_map in FLOOR_MAPS_WITHOUT_ARM64_NVIDIA)

    def test_packager_refuses_each_feature_for_any_map_without_the_entry(
            self, workflow, monkeypatch):
        """For every floor map that lacks arm64_nvidia, whatever else it
        names, packaging for arm64_nvidia yields exactly that feature's
        finding, and packaging for all seven architectures yields one
        finding for arm64_nvidia."""
        # Validates: Requirements 9.2
        graph = graph_of(workflow, stream_definition())
        features = (
            ("STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS", STREAM_CODE,
             lambda archs: workflow.stream_feature_arch_gate_findings(
                 graph, archs)),
            ("RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS", SEG_CODE,
             lambda archs: workflow.rfdetr_seg_arch_gate_findings(
                 SEG_MODELS, archs)),
            ("LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS", LAYOUT_CODE,
             lambda archs: workflow.layout_check_arch_gate_findings(
                 LAYOUT_DEFINITION, archs)),
        )
        for attribute, code, findings_for in features:
            for floor_map in FLOOR_MAPS_WITHOUT_ARM64_NVIDIA:
                monkeypatch.setattr(workflow, attribute, dict(floor_map))
                context = (attribute, sorted(floor_map))
                (finding,) = findings_for([ARCH])
                assert (finding["code"], finding["arch"]) == (code, ARCH), \
                    context
                every = findings_for(list(TARGET_ARCHITECTURES))
                assert [f["code"] for f in every
                        if f["arch"] == ARCH] == [code], context
                assert sorted(f["arch"] for f in every) == sorted(
                    set(TARGET_ARCHITECTURES) - set(floor_map)), context

    def test_packager_accepts_the_feature_once_the_entry_exists(
            self, workflow, monkeypatch):
        """The refusal is the missing entry and nothing else: with an
        arm64_nvidia floor the same requests pass (Requirement 9.5 adds
        that entry after a device run)."""
        # Validates: Requirements 9.2
        graph = graph_of(workflow, stream_definition())
        monkeypatch.setattr(workflow, "STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS",
                            {ARCH: "1.0.0"})
        monkeypatch.setattr(workflow, "RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS",
                            {ARCH: "1.0.0"})
        monkeypatch.setattr(workflow, "LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS",
                            {ARCH: "1.0.0"})
        assert workflow.stream_feature_arch_gate_findings(graph, [ARCH]) == []
        assert workflow.rfdetr_seg_arch_gate_findings(SEG_MODELS, [ARCH]) == []
        assert workflow.layout_check_arch_gate_findings(
            LAYOUT_DEFINITION, [ARCH]) == []

    def test_packager_floor_resolution_fails_closed_per_feature(
            self, workflow, monkeypatch):
        """Behind the gate, the floor resolver has no version to return
        for arm64_nvidia either."""
        # Validates: Requirements 9.2
        monkeypatch.setattr(workflow, "MIN_LOCAL_SERVER_VERSIONS",
                            {ARCH: "1.0.0"})
        for attribute, flag in (
                ("STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS", "stream_features"),
                ("RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS", "rfdetr_seg"),
                ("LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS", "layout_check")):
            monkeypatch.setattr(
                workflow, attribute,
                {arch: "1.0.0" for arch in OTHER_ARCHITECTURES})
            with pytest.raises(workflow.PackagingError):
                workflow.min_local_server_version_for(ARCH, **{flag: True})
            # The same workflow without the feature keeps its floor.
            assert workflow.min_local_server_version_for(ARCH) == "1.0.0"

    # ---- the pre-submit gate --------------------------------------------

    def test_gate_refuses_each_feature_under_the_deployed_floors(
            self, deployments, deployed, monkeypatch):
        """A device that runs arm64Nvidia, on a version far above every
        floor, is refused an RF-DETR-Seg and a Layout Check workflow with a
        reason that names arm64_nvidia."""
        # Validates: Requirements 9.2, 9.3
        monkeypatch.setattr(
            deployments, "WORKFLOW_STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS",
            dict(deployed.stream))
        monkeypatch.setattr(
            deployments, "WORKFLOW_RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS",
            dict(deployed.seg))
        monkeypatch.setattr(
            deployments, "WORKFLOW_LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS", {})
        for flag, feature in (("rfdetr_seg", "RF-DETR-Seg"),
                              ("layout_check", "layout_check")):
            (entry,) = deployments.check_local_server_compatibility(
                arm64_nvidia_device("9.9.9"), ["thor-wsl2"], deployed.scalar,
                dict(deployed.floors), **{flag: True})
            assert entry["device"] == "thor-wsl2", flag
            assert entry["local_server_version"] == "9.9.9", flag
            assert entry["min_local_server_version"] is None, flag
            assert entry["reason"].endswith(NO_FLOOR_REASON), flag
            assert feature in entry["reason"], flag

    def test_gate_refuses_each_feature_when_every_other_key_exists(
            self, deployments, monkeypatch):
        """The gate reads the arm64_nvidia key of each feature floor map:
        entries for all six other architectures do not admit the device."""
        # Validates: Requirements 9.2, 9.3
        others = {arch: "1.0.0" for arch in OTHER_ARCHITECTURES}
        for attribute, flag in (
                ("WORKFLOW_STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS",
                 "stream_features"),
                ("WORKFLOW_RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS", "rfdetr_seg"),
                ("WORKFLOW_LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS",
                 "layout_check")):
            monkeypatch.setattr(deployments, attribute, dict(others))
            (entry,) = deployments.check_local_server_compatibility(
                arm64_nvidia_device("9.9.9"), ["thor-wsl2"], "1.0.0",
                {ARCH: "1.0.0"}, **{flag: True})
            assert entry["reason"].endswith(NO_FLOOR_REASON), flag
            # With the entry, the same device is admitted at that version.
            monkeypatch.setattr(deployments, attribute,
                                dict(others, **{ARCH: "1.0.7"}))
            assert deployments.check_local_server_compatibility(
                arm64_nvidia_device("1.0.7"), ["thor-wsl2"], "1.0.0",
                {ARCH: "1.0.0"}, **{flag: True}) == [], flag

    def test_gate_admits_a_feature_free_workflow(self, deployments, deployed,
                                                 monkeypatch):
        """The refusal is per feature: a workflow without those features
        deploys to the same device."""
        # Validates: Requirements 9.1, 9.2
        monkeypatch.setattr(
            deployments, "WORKFLOW_STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS",
            dict(deployed.stream))
        monkeypatch.setattr(
            deployments, "WORKFLOW_RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS",
            dict(deployed.seg))
        assert deployments.check_local_server_compatibility(
            arm64_nvidia_device("1.0.0"), ["thor-wsl2"], deployed.scalar,
            dict(deployed.floors)) == []


# --------------------------------------------------------------------------
# 5. Publish targets and packaging maps
# --------------------------------------------------------------------------

class TestWorkflowPackagerMaps:

    def test_device_architectures_are_the_seven(self, workflow):
        # Validates: Requirements 7.1
        assert sorted(workflow.DEVICE_ARCHITECTURES) == sorted(
            TARGET_ARCHITECTURES)

    def test_platform_is_aarch64(self, workflow):
        # Validates: Requirements 7.1, 8.1
        assert workflow.ARCH_TO_GG_PLATFORM[ARCH] == "aarch64"

    def test_local_server_component_per_architecture(self, workflow):
        # Validates: Requirements 7.1, 8.1
        assert dict(workflow.ARCH_TO_LOCAL_SERVER_COMPONENT) \
            == ARCH_TO_LOCAL_SERVER

    def test_publish_targets_are_the_arm64_cuda_pair(self, workflow):
        # Validates: Requirements 8.2, 8.5
        assert workflow.publish_targets_for_arch(ARCH) == (
            PUBLISH_TARGET, ONNX_PUBLISH_TARGET)

    def test_no_other_architecture_accepts_the_arm64_cuda_targets(self,
                                                                  workflow):
        # Validates: Requirements 8.5
        for other in OTHER_ARCHITECTURES:
            accepted = workflow.publish_targets_for_arch(other)
            assert PUBLISH_TARGET not in accepted, other
            assert ONNX_PUBLISH_TARGET not in accepted, other

    def test_arm64_nvidia_accepts_no_other_architectures_target(self,
                                                                workflow):
        # Validates: Requirements 8.5
        mine = set(workflow.publish_targets_for_arch(ARCH))
        for other in OTHER_ARCHITECTURES:
            assert not mine & set(workflow.publish_targets_for_arch(other)), \
                other

    def test_single_architecture_depends_on_arm64nvidia(self, workflow,
                                                        deployed, monkeypatch):
        # Validates: Requirements 8.1
        monkeypatch.setattr(workflow, "MIN_LOCAL_SERVER_VERSIONS",
                            dict(deployed.floors))
        monkeypatch.setattr(workflow, "MIN_LOCAL_SERVER_VERSION",
                            deployed.scalar)
        assert workflow.local_server_component_dependencies([ARCH]) == {
            LOCAL_SERVER: {"VersionRequirement": ">=1.0.0",
                           "DependencyType": "HARD"}}

    @pytest.mark.parametrize("other", OTHER_ARCHITECTURES)
    def test_two_variants_carry_no_local_server_dependency(self, workflow,
                                                           other):
        """arm64Nvidia is its own variant: paired with any other
        architecture the selection spans two variants, and the recipe-wide
        dependency is left out, as for every such pair."""
        # Validates: Requirements 8.1
        assert workflow.local_server_component_dependencies(
            [other, ARCH]) == {}

    def test_recipe_platforms_alone_and_with_jetpack_7(self, workflow):
        """One arm64 manifest needs no ``variant``; two are told apart by
        it, each naming its own architecture."""
        # Validates: Requirements 8.1
        alone = workflow.build_recipe(
            "wf-1", 1, "bucket", {ARCH: "k/workflow-arm64_nvidia.zip"})
        assert [m["Platform"] for m in alone["Manifests"]] == [
            {"os": "linux", "architecture": "aarch64"}]
        both = workflow.build_recipe(
            "wf-1", 1, "bucket", {
                ARCH: "k/workflow-arm64_nvidia.zip",
                "arm64_jp7": "k/workflow-arm64_jp7.zip"})
        assert [m["Platform"] for m in both["Manifests"]] == [
            {"os": "linux", "architecture": "aarch64",
             "variant": "arm64_jp7"},
            {"os": "linux", "architecture": "aarch64", "variant": ARCH},
        ]
        assert [m["Artifacts"][0]["Uri"] for m in both["Manifests"]] == [
            "s3://bucket/k/workflow-arm64_jp7.zip",
            "s3://bucket/k/workflow-arm64_nvidia.zip"]


class TestModelPublisherMaps:

    @pytest.mark.parametrize("target", [PUBLISH_TARGET, ONNX_PUBLISH_TARGET])
    def test_target_resolves_to_aarch64_and_arm64nvidia(self, models, target):
        # Validates: Requirements 8.2
        publish = models.publish
        platform = publish.resolve_target_platform(target)
        assert platform == "aarch64"
        assert publish.resolve_local_server_component(target, platform) \
            == LOCAL_SERVER

    @pytest.mark.parametrize("target,local_server", [
        ("jetson-xavier-jp7", LOCAL_SERVER_PREFIX + "arm64JP7"),
        ("onnx-jetson-xavier-jp7", LOCAL_SERVER_PREFIX + "arm64JP7"),
        ("arm64-cpu", LOCAL_SERVER_PREFIX + "arm64"),
        ("x86_64-cuda", LOCAL_SERVER_PREFIX + "amd64Nvidia"),
    ])
    def test_neighbouring_targets_keep_their_own_local_server(
            self, models, target, local_server):
        # Validates: Requirements 8.2
        publish = models.publish
        assert publish.resolve_local_server_component(
            target, publish.resolve_target_platform(target)) == local_server

    def test_arm64nvidia_is_the_dependency_of_exactly_the_two_targets(
            self, models):
        # Validates: Requirements 8.2
        assert sorted(
            target for target, name in
            models.publish.TARGET_TO_LOCAL_SERVER.items()
            if name == LOCAL_SERVER) == [PUBLISH_TARGET, ONNX_PUBLISH_TARGET]

    @pytest.mark.parametrize("target", [
        "arm64_cuda", "arm64-nvidia", "onnx-arm64-nvidia", "arm64-cuda ",
        "onnx_arm64_cuda", "aarch64-cuda",
    ])
    def test_a_target_near_the_two_fails_closed(self, models, target):
        # Validates: Requirements 8.2
        with pytest.raises(models.publish.PublishError):
            models.publish.resolve_target_platform(target)
        with pytest.raises(models.publish.PublishError):
            models.publish.resolve_local_server_component(target, "aarch64")

    def test_supported_target_message_names_both(self, models):
        """The refusal of an unknown target lists the supported ones;
        the list is read name by name, because ``arm64-cuda`` is also
        the end of ``onnx-arm64-cuda``."""
        # Validates: Requirements 8.2
        with pytest.raises(models.publish.PublishError) as excinfo:
            models.publish.resolve_local_server_component("no-such-target",
                                                          "aarch64")
        message = str(excinfo.value)
        listed = message[message.rindex("(") + 1:message.rindex(")")]
        names = [name.strip() for name in listed.split(",")]
        assert PUBLISH_TARGET in names
        assert ONNX_PUBLISH_TARGET in names
        assert sorted(names) == sorted(
            models.publish.TARGET_TO_LOCAL_SERVER)

    def test_model_packaging_produces_the_targets_jetpack_7_has(self, models):
        """Every path that can produce a JetPack 7 target can produce the
        arm64_nvidia one from the same model."""
        # Validates: Requirements 8.3
        packaging = models.packaging
        assert packaging.ONNX_ARCH_TO_TARGET["arm64_jp7"] \
            == "onnx-jetson-xavier-jp7"
        assert packaging.ONNX_ARCH_TO_TARGET[ARCH] == ONNX_PUBLISH_TARGET
        assert ONNX_PUBLISH_TARGET in packaging.ONNX_COMPILED_TARGETS
        assert "jetson-xavier-jp7" in packaging.DETECTOR_CONVERSION_TARGETS
        assert PUBLISH_TARGET in packaging.DETECTOR_CONVERSION_TARGETS

    def test_every_packaged_target_is_publishable(self, models, workflow):
        """The ids of the three modules agree: what model packaging
        produces for arm64_nvidia, the publisher resolves and the workflow
        packager accepts."""
        # Validates: Requirements 8.2, 8.3
        produced = {
            models.packaging.ONNX_ARCH_TO_TARGET[ARCH],
            models.packaging.VLLM_ARCH_TO_TARGET[ARCH],
        }
        assert produced == {PUBLISH_TARGET, ONNX_PUBLISH_TARGET}
        assert produced == set(workflow.publish_targets_for_arch(ARCH))
        for target in produced:
            assert models.publish.resolve_target_platform(target) == "aarch64"


# --------------------------------------------------------------------------
# 6. vLLM
# --------------------------------------------------------------------------

class TestVllm:

    def test_vllm_is_offered_for_arm64_nvidia_without_a_flag(self, models,
                                                             monkeypatch):
        # Validates: Requirements 9.4
        for module in (models.packaging, models.publish):
            monkeypatch.setattr(module, "JP5_VLLM_ENABLED", False)
            assert module.vllm_supported_architectures() == [
                "arm64_jp6", "arm64_jp7", ARCH]

    def test_vllm_model_is_packaged_for_the_target_arm64_cuda(self, models):
        """The targets model packaging writes for a vLLM record: one per
        supported architecture, ``arm64-cuda`` for arm64_nvidia."""
        # Validates: Requirements 9.4
        packaging = models.packaging
        assert packaging.VLLM_ARCH_TO_TARGET[ARCH] == PUBLISH_TARGET
        targets = [packaging.VLLM_ARCH_TO_TARGET[arch]
                   for arch in packaging.vllm_supported_architectures()]
        assert PUBLISH_TARGET in targets
        assert len(set(targets)) == len(targets)

    def test_published_component_resolves_back_to_arm64_nvidia(self, models,
                                                               deployments):
        """The publisher names the component after the target, and the
        deployment gate reads the architecture back from that name."""
        # Validates: Requirements 9.4
        publish = models.publish
        assert publish.resolve_vllm_target_architecture(PUBLISH_TARGET) == ARCH
        base = publish.derive_vllm_component_name("Qwen2.5-VL 7B")
        name = f"{base}-{PUBLISH_TARGET.replace('_', '-')}"
        publish.validate_greengrass_component_name(name)
        assert deployments.split_vllm_component_name(name) == (base, ARCH)
        # The JetPack 7 component of the same model is another architecture.
        assert deployments.split_vllm_component_name(
            f"{base}-jetson-xavier-jp7") == (base, "arm64_jp7")

    def test_the_three_vllm_maps_agree(self, models, deployments):
        # Validates: Requirements 9.4
        forward = dict(models.packaging.VLLM_ARCH_TO_TARGET)
        reverse = {target: arch for arch, target in forward.items()}
        assert dict(models.publish.VLLM_TARGET_TO_ARCH) == reverse
        assert dict(deployments.VLLM_TARGET_SUFFIX_TO_ARCH) == reverse
        assert reverse[PUBLISH_TARGET] == ARCH

    def test_component_gates_on_its_own_architecture(self, deployments):
        """The ``arm64-cuda`` component of a vLLM record serves arm64_nvidia
        alone: a device recorded as arm64_jp7 is refused it, and a device
        recorded as arm64_nvidia is refused the JetPack 7 component."""
        # Validates: Requirements 7.2, 7.3, 9.4
        record = {"published_component": {
            "component_name": "model-vllm-qwen",
            "supported_architectures": ["arm64_jp6", "arm64_jp7", ARCH],
            "components": [
                {"component_name": "model-vllm-qwen-jetson-xavier-jp7",
                 "supported_architectures": ["arm64_jp7"]},
                {"component_name": "model-vllm-qwen-arm64-cuda",
                 "supported_architectures": [ARCH]},
            ]}}
        manifests = {
            name: {"version": "1.0.0",
                   "architectures": deployments.vllm_component_architectures(
                       record, name)}
            for name in ("model-vllm-qwen-arm64-cuda",
                         "model-vllm-qwen-jetson-xavier-jp7")}
        assert manifests["model-vllm-qwen-arm64-cuda"]["architectures"] \
            == [ARCH]
        assert deployments.evaluate_vllm_arch_gate(
            {"model-vllm-qwen-arm64-cuda":
             manifests["model-vllm-qwen-arm64-cuda"]}, {"thor": ARCH}) == []
        (refused,) = deployments.evaluate_vllm_arch_gate(
            {"model-vllm-qwen-arm64-cuda":
             manifests["model-vllm-qwen-arm64-cuda"]}, {"thor": "arm64_jp7"})
        assert refused["deviceArch"] == "arm64_jp7"
        (refused,) = deployments.evaluate_vllm_arch_gate(
            {"model-vllm-qwen-jetson-xavier-jp7":
             manifests["model-vllm-qwen-jetson-xavier-jp7"]}, {"thor": ARCH})
        assert refused["deviceArch"] == ARCH

    def test_suffix_fallback_uses_the_record_wide_set(self, deployments):
        """A record published before per-target entries existed: the
        ``arm64-cuda`` suffix resolves to arm64_nvidia only when the record
        supports it."""
        # Validates: Requirements 9.4
        name = "model-vllm-qwen-arm64-cuda"
        supported = {"published_component": {
            "component_name": "model-vllm-qwen",
            "supported_architectures": ["arm64_jp7", ARCH]}}
        unsupported = {"published_component": {
            "component_name": "model-vllm-qwen",
            "supported_architectures": ["arm64_jp6", "arm64_jp7"]}}
        assert deployments.vllm_component_architectures(supported, name) \
            == [ARCH]
        assert deployments.vllm_component_architectures(unsupported, name) \
            == []

    def test_llm_node_is_packaged_for_arm64_nvidia(self, workflow):
        """The workflow packager's gate for ``llm_inference`` nodes."""
        # Validates: Requirements 9.4
        definition = {"nodes": [{"id": "llm", "type": "llm_inference"}]}
        assert workflow.llm_arch_gate_findings(definition, [ARCH]) == []
        assert workflow.llm_arch_gate_findings(
            definition, ["arm64_jp7", ARCH]) == []
        (finding,) = workflow.llm_arch_gate_findings(
            definition, ["arm64_cpu", ARCH])
        assert finding["arch"] == "arm64_cpu"


# --------------------------------------------------------------------------
# 7. Sharing with use case accounts, and the amd64Nvidia notices
# --------------------------------------------------------------------------

PORTAL_ACCOUNT = "111111111111"
USECASE_ACCOUNT = "222222222222"


@pytest.fixture(scope="module")
def shared_components(aws_stack):
    mp = pytest.MonkeyPatch()
    mp.setenv("PORTAL_ACCOUNT_ID", PORTAL_ACCOUNT)
    mp.setenv("AWS_REGION", REGION)
    sys.modules.pop("shared_components", None)
    import shared_components
    yield shared_components
    mp.undo()
    sys.modules.pop("shared_components", None)


def provision(shared_components, monkeypatch, published):
    """Run provision_shared_components_for_usecase against fakes; returns
    (results, recipes created in the use case account, table items)."""
    usecase_gg = FakeUsecaseGreengrass()
    items = []
    monkeypatch.setattr(shared_components, "_component_cache", {})
    monkeypatch.setattr(shared_components, "greengrass_portal",
                        FakePortalGreengrass(published))
    monkeypatch.setattr(shared_components, "assume_cross_account_role",
                        lambda role_arn, external_id: {"AccessKeyId": "test"})
    monkeypatch.setattr(shared_components, "create_boto3_client",
                        lambda service, credentials, region: usecase_gg)
    monkeypatch.setattr(shared_components, "dynamodb", SimpleNamespace(
        Table=lambda name: SimpleNamespace(
            put_item=lambda Item: items.append(Item))))
    results = shared_components.provision_shared_components_for_usecase(
        usecase_id="uc-multi-account",
        usecase_account_id=USECASE_ACCOUNT,
        cross_account_role_arn=(
            f"arn:aws:iam::{USECASE_ACCOUNT}:role/DDAPortalAccessRole"),
        external_id="ext-1",
        user_id="portal-admin",
        usecase_region=REGION,
    )
    return results, usecase_gg.created, items


class TestSharedWithUseCaseAccounts:

    def test_arm64nvidia_is_a_shared_local_server(self, shared_components):
        # Validates: Requirements 11.1
        entry = shared_components.DDA_LOCAL_SERVER_COMPONENTS["arm64Nvidia"]
        assert entry["name"] == LOCAL_SERVER
        assert entry["platforms"] == ["linux/arm64"]

    def test_arm64nvidia_is_copied_into_the_usecase_account(
            self, shared_components, monkeypatch):
        """Copied under its own platform key: the name contains ``arm64``,
        the key of the CPU build, and is not recorded as that build."""
        # Validates: Requirements 11.1
        cpu = LOCAL_SERVER_PREFIX + "arm64"
        results, created, items = provision(shared_components, monkeypatch, {
            cpu: "1.1.3",
            LOCAL_SERVER: "1.0.2",
        })
        assert sorted(
            (r["ComponentName"], r["ComponentVersion"]) for r in created) == [
            (cpu, "1.1.3"), (LOCAL_SERVER, "1.0.2")]
        copied = {r["component_name"]: r for r in results
                  if r["component_name"].startswith(LOCAL_SERVER_PREFIX)}
        assert copied[LOCAL_SERVER]["status"] == "shared"
        assert copied[LOCAL_SERVER]["platform"] == "arm64Nvidia"
        assert copied[cpu]["platform"] == "arm64"
        assert {(i["component_name"], i["platform"]) for i in items} == {
            (cpu, "arm64"), (LOCAL_SERVER, "arm64Nvidia")}

    def test_portal_without_an_arm64nvidia_build_copies_the_others(
            self, shared_components, monkeypatch):
        """Until the first arm64Nvidia version exists in the portal
        account, provisioning a use case works as before."""
        # Validates: Requirements 11.1
        cpu = LOCAL_SERVER_PREFIX + "arm64"
        results, created, _items = provision(shared_components, monkeypatch, {
            cpu: "1.1.3"})
        assert [r["ComponentName"] for r in created] == [cpu]
        assert all(r["status"] == "shared" for r in results)


class TestAmd64NvidiaNoticesStaySilent:
    """The telemetry hint and the debug notice name a defect of the
    ``amd64Nvidia`` recipe. ``recipe-arm64-nvidia.yaml`` does not have it,
    so neither is shown for arm64_nvidia."""

    def test_telemetry_hint(self):
        # Validates: Requirements 11.2
        from telemetry import health
        assert health.variant_hint(health.SILENT, 5, "x86_64_nvidia") \
            == health.VARIANT_HINT
        assert health.variant_hint(health.SILENT, 5, ARCH) is None
        for flow_state in (health.FLOWING, health.IDLE, health.SILENT):
            for failures in (0, 1, 50, None, "7"):
                assert health.variant_hint(flow_state, failures, ARCH) is None

    def test_debug_notice(self):
        # Validates: Requirements 11.2
        from workflow_debug import views
        assert views.variant_notice("x86_64_nvidia", 3) == views.VARIANT_NOTICE
        for failures in (0, 1, 50, None, "7"):
            assert views.variant_notice(ARCH, failures) is None
