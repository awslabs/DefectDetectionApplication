"""The floors of the x86 GPU LocalServer at the pre-submit deployment gate.

A workflow packaged for ``x86_64_nvidia`` depends on
``aws.edgeml.dda.LocalServer.amd64Nvidia``, and the packager resolves its
floors from the ``x86_64_nvidia`` entry of every floor map. The pre-submit
gate has to hold a device that runs that component to the same entry. It
used to classify the component as ``x86_64`` and read the ``x86_64`` entry:
with an ``x86_64_nvidia`` entry alone it refused every such device, and
with both entries it compared the GPU build's version with the CPU build's
number.

Covered here, for the lineage floor and the four feature floors (stream
camera and scene analytics, RF-DETR-Seg, Layout Check, Nibbler Inference):

1. the classification: each LocalServer component the packager names maps
   back to the packager's arch id, so gate and packager read one key;
2. the gate function: a device that runs ``.amd64Nvidia`` is accepted at
   the version the packager resolves for ``x86_64_nvidia`` and refused
   below it with that version named, whether the map has the
   ``x86_64_nvidia`` entry alone or beside a higher or a lower ``x86_64``
   entry;
3. a device that runs the CPU build ``.amd64`` never reads the
   ``x86_64_nvidia`` entry;
4. a feature floor without an ``x86_64_nvidia`` entry: the gate holds the
   GPU device to the ``x86_64`` entry, as it did before it told the two
   builds apart, and refuses it when the map has neither entry;
5. the floors compute-stack.ts commits: a GPU device is accepted at the
   version each of them holds for it and refused just below, which is
   what the gate did before for the committed maps;
6. the deployment route (POST /deployments), for a version item with each
   feature's discriminator and for the lineage floor;
7. every floor map of the gate is one of the floors above, so a floor
   cannot join the gate without joining this suite.

Runs from edge-cv-portal/backend WITH conftest (the moto ``aws_stack``
fixture backs the module imports):

    python3 -m pytest tests/test_x86_gpu_floor_gate.py -q -p no:cacheprovider
"""
import os
import sys
from collections import namedtuple

import boto3
import pytest

from conftest import REGION
from test_camera_binding_context import BindingEnv, camera_node
from test_jp7_localserver_floor_exploration import (
    extract_floor_map_literal,
    read_compute_stack_source,
)
from test_stream_camera_feature_floor_coverage import extract_env_json_map
from test_workflow_packaging_deployment_integration import FakeGreengrass

#: Own camera-registry table, so this module can share one moto session
#: with the other deployment suites.
REGISTRY_TABLE = "test-camera-registry-x86-gpu-floor-gate"

#: Independent oracles (not read back from the modules under test).
GPU_ARCH = "x86_64_nvidia"
CPU_ARCH = "x86_64"
GPU_SUFFIX = "amd64Nvidia"
CPU_SUFFIX = "amd64"
LOCAL_SERVER_PREFIX = "aws.edgeml.dda.LocalServer."

#: A floor of the Portal: the map the packager reads, the map the gate
#: reads, the keyword that switches the floor on in both, and the attribute
#: of the version item from which the deployment route takes that keyword.
#: The lineage floor applies to every workflow, so it has neither keyword
#: nor attribute.
Floor = namedtuple("Floor", "name packager_map gate_map flag discriminator")
LINEAGE = Floor("lineage", "MIN_LOCAL_SERVER_VERSIONS",
                "WORKFLOW_MIN_LOCAL_SERVER_VERSIONS", None, None)
FEATURE_FLOORS = (
    Floor("stream", "STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS",
          "WORKFLOW_STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS",
          "stream_features", "has_stream_features"),
    Floor("rfdetr_seg", "RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS",
          "WORKFLOW_RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS",
          "rfdetr_seg", "has_rfdetr_seg_model"),
    Floor("layout_check", "LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS",
          "WORKFLOW_LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS",
          "layout_check", "has_layout_check"),
    Floor("nibbler_inference", "NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS",
          "WORKFLOW_NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS",
          "nibbler_inference", "has_nibbler_inference"),
)
ALL_FLOORS = (LINEAGE,) + FEATURE_FLOORS

#: The lineage floor as compute-stack.ts carries it for the two x86 builds;
#: the feature floor cases run on top of it.
BASE_LINEAGE = {CPU_ARCH: "1.0.0", GPU_ARCH: "1.0.0"}
#: No device of these cases satisfies the scalar, so a verdict that comes
#: from it instead of a map entry shows.
SCALAR = "9.9.9"

#: Floor maps with an ``x86_64_nvidia`` entry of 1.0.5.
GPU_ENTRY_MAPS = {
    "alone": {GPU_ARCH: "1.0.5"},
    "beside-a-higher-x86_64": {CPU_ARCH: "2.0.0", GPU_ARCH: "1.0.5"},
    "beside-a-lower-x86_64": {CPU_ARCH: "1.0.0", GPU_ARCH: "1.0.5"},
}


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def packaging(aws_stack):
    sys.modules.pop("workflow_packaging", None)
    import workflow_packaging
    return workflow_packaging


@pytest.fixture(scope="module")
def gate_stack(aws_stack):
    """The deployments module bound to its own camera-registry table."""
    client = boto3.client("dynamodb", region_name=REGION)
    client.create_table(
        TableName=REGISTRY_TABLE,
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
    os.environ["CAMERA_REGISTRY_TABLE"] = REGISTRY_TABLE
    for module_name in ("deployments", "workflow_guards"):
        sys.modules.pop(module_name, None)
    import deployments
    resource = boto3.resource("dynamodb", region_name=REGION)
    yield {
        "deployments": deployments,
        "registry": resource.Table(REGISTRY_TABLE),
    }


@pytest.fixture(scope="module")
def deployments(gate_stack):
    return gate_stack["deployments"]


@pytest.fixture
def fleet(env, gate_stack, monkeypatch):
    return BindingEnv(env, gate_stack, monkeypatch)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def floor_ids(floors):
    return [floor.name for floor in floors]


def set_floor(packaging, deployments, monkeypatch, floor, floor_map):
    """Give the packager and the gate the same map for ``floor``. A feature
    floor stands on the committed lineage floor."""
    monkeypatch.setattr(packaging, floor.packager_map, dict(floor_map))
    if floor is LINEAGE:
        return
    monkeypatch.setattr(packaging, "MIN_LOCAL_SERVER_VERSIONS",
                        dict(BASE_LINEAGE))
    monkeypatch.setattr(deployments, floor.gate_map, dict(floor_map))


def flags(floor):
    return {floor.flag: True} if floor.flag else {}


def packager_floor(packaging, floor, arch=GPU_ARCH):
    """The version the packager stamps on a package for ``arch``."""
    return packaging.min_local_server_version_for(arch, **flags(floor))


def gate(deployments, floor, floor_map, suffix, installed):
    """The gate's verdict on one device that runs the LocalServer component
    ``suffix`` at ``installed``: the list of incompatible devices."""
    greengrass = FakeGreengrass()
    greengrass.register_device("line-a", local_server_version=installed,
                               arch=suffix)
    if floor is LINEAGE:
        # What the module derives from the deployed map at import.
        by_arch = deployments._fill_missing_arch_floors(dict(floor_map))
    else:
        by_arch = dict(BASE_LINEAGE)
    return deployments.check_local_server_compatibility(
        greengrass, ["line-a"], SCALAR, by_arch, **flags(floor))


# --------------------------------------------------------------------------
# 1. Classification
# --------------------------------------------------------------------------
class TestGateClassifiesAsThePackagerNames:
    def test_each_component_maps_back_to_its_packager_arch(
            self, packaging, deployments):
        resolved = {
            arch: deployments.local_server_component_arch(component)
            for arch, component in
            packaging.ARCH_TO_LOCAL_SERVER_COMPONENT.items()}
        assert resolved == {
            arch: arch for arch in packaging.ARCH_TO_LOCAL_SERVER_COMPONENT}

    def test_the_two_x86_builds_are_two_arch_ids(self, packaging, deployments):
        classify = deployments.local_server_component_arch
        assert packaging.ARCH_TO_LOCAL_SERVER_COMPONENT[GPU_ARCH] == \
            LOCAL_SERVER_PREFIX + GPU_SUFFIX
        assert classify(LOCAL_SERVER_PREFIX + GPU_SUFFIX) == GPU_ARCH
        assert classify(LOCAL_SERVER_PREFIX + CPU_SUFFIX) == CPU_ARCH
        # The legacy x86 name stays the CPU build.
        assert classify(LOCAL_SERVER_PREFIX + "x86_64") == CPU_ARCH

    def test_classification_ignores_the_case_of_the_suffix(self, deployments):
        for suffix in ("amd64nvidia", "AMD64NVIDIA", "Amd64Nvidia"):
            assert deployments.local_server_component_arch(
                LOCAL_SERVER_PREFIX + suffix) == GPU_ARCH

    def test_gpu_arch_is_a_floor_architecture_of_the_gate(
            self, packaging, deployments):
        assert GPU_ARCH in deployments.LOCAL_SERVER_ARCH_IDS
        assert set(deployments.LOCAL_SERVER_ARCH_IDS) == set(
            packaging.ARCH_TO_LOCAL_SERVER_COMPONENT)

    def test_lineage_map_without_the_gpu_key_gets_the_safe_floor(
            self, packaging, deployments, monkeypatch):
        """A configured lineage map that lacks the key is completed with the
        floor the packager substitutes, never with the scalar or with the
        CPU build's entry."""
        partial = {CPU_ARCH: "1.0.50", "arm64_jp6": "1.0.0"}
        monkeypatch.setattr(packaging, "MIN_LOCAL_SERVER_VERSIONS",
                            dict(partial))
        completed = deployments._fill_missing_arch_floors(dict(partial))
        assert completed[GPU_ARCH] == deployments.SAFE_LINEAGE_FLOOR
        assert completed[GPU_ARCH] == packager_floor(packaging, LINEAGE)
        assert completed[CPU_ARCH] == "1.0.50"


# --------------------------------------------------------------------------
# 2. The gate reads the entry the packager reads
# --------------------------------------------------------------------------
@pytest.mark.parametrize("floor", ALL_FLOORS, ids=floor_ids(ALL_FLOORS))
@pytest.mark.parametrize("floor_map", list(GPU_ENTRY_MAPS.values()),
                         ids=list(GPU_ENTRY_MAPS))
class TestGpuDeviceIsGatedByThePackagersEntry:
    def test_packager_resolves_the_gpu_entry(
            self, packaging, deployments, monkeypatch, floor, floor_map):
        set_floor(packaging, deployments, monkeypatch, floor, floor_map)
        assert packager_floor(packaging, floor) == "1.0.5"

    @pytest.mark.parametrize("installed", ["1.0.5", "1.0.6", "1.0.10"])
    def test_device_at_or_above_the_packagers_floor_is_accepted(
            self, packaging, deployments, monkeypatch, floor, floor_map,
            installed):
        set_floor(packaging, deployments, monkeypatch, floor, floor_map)
        assert gate(deployments, floor, floor_map, GPU_SUFFIX,
                    installed) == []

    @pytest.mark.parametrize("installed", ["1.0.4", "0.9.9"])
    def test_device_below_the_packagers_floor_is_refused_naming_it(
            self, packaging, deployments, monkeypatch, floor, floor_map,
            installed):
        set_floor(packaging, deployments, monkeypatch, floor, floor_map)
        required = packager_floor(packaging, floor)
        (entry,) = gate(deployments, floor, floor_map, GPU_SUFFIX, installed)
        assert entry["device"] == "line-a"
        assert entry["local_server_version"] == installed
        assert entry["min_local_server_version"] == required == "1.0.5"
        assert installed in entry["reason"] and required in entry["reason"]


# --------------------------------------------------------------------------
# 3. The CPU build keeps its own entry
# --------------------------------------------------------------------------
@pytest.mark.parametrize("floor", ALL_FLOORS, ids=floor_ids(ALL_FLOORS))
class TestCpuDeviceNeverReadsTheGpuEntry:
    FLOOR_MAP = {CPU_ARCH: "1.0.5", GPU_ARCH: "9.9.9"}

    def test_cpu_device_is_held_to_the_x86_64_entry(
            self, packaging, deployments, monkeypatch, floor):
        set_floor(packaging, deployments, monkeypatch, floor, self.FLOOR_MAP)
        assert packager_floor(packaging, floor, CPU_ARCH) == "1.0.5"
        assert gate(deployments, floor, self.FLOOR_MAP, CPU_SUFFIX,
                    "1.0.5") == []
        (entry,) = gate(deployments, floor, self.FLOOR_MAP, CPU_SUFFIX,
                        "1.0.4")
        assert entry["min_local_server_version"] == "1.0.5"


@pytest.mark.parametrize("floor", FEATURE_FLOORS,
                         ids=floor_ids(FEATURE_FLOORS))
class TestCpuDeviceHasNoFallback:
    def test_gpu_entry_alone_does_not_license_a_cpu_device(
            self, packaging, deployments, monkeypatch, floor):
        floor_map = {GPU_ARCH: "1.0.0"}
        set_floor(packaging, deployments, monkeypatch, floor, floor_map)
        (entry,) = gate(deployments, floor, floor_map, CPU_SUFFIX, "9.0.0")
        assert entry["min_local_server_version"] is None
        assert "(architecture 'x86_64')" in entry["reason"]


# --------------------------------------------------------------------------
# 4. A feature floor without an x86_64_nvidia entry
# --------------------------------------------------------------------------
@pytest.mark.parametrize("floor", FEATURE_FLOORS,
                         ids=floor_ids(FEATURE_FLOORS))
class TestFeatureFloorWithoutAGpuEntry:
    def test_gpu_device_is_held_to_the_x86_64_entry_as_before(
            self, packaging, deployments, monkeypatch, floor):
        floor_map = {CPU_ARCH: "1.0.56", "arm64_jp6": "1.0.85"}
        set_floor(packaging, deployments, monkeypatch, floor, floor_map)
        assert gate(deployments, floor, floor_map, GPU_SUFFIX, "1.0.56") == []
        (entry,) = gate(deployments, floor, floor_map, GPU_SUFFIX, "1.0.55")
        assert entry["min_local_server_version"] == "1.0.56"
        # The packager has no such rule: it packages the feature for
        # x86_64_nvidia only with an entry of that name.
        with pytest.raises(packaging.PackagingError):
            packager_floor(packaging, floor)

    @pytest.mark.parametrize("floor_map", [{"arm64_jp6": "1.0.85"}, {}],
                             ids=["other-archs-only", "empty"])
    def test_neither_entry_refuses_the_gpu_device_naming_its_arch(
            self, packaging, deployments, monkeypatch, floor, floor_map):
        set_floor(packaging, deployments, monkeypatch, floor, floor_map)
        (entry,) = gate(deployments, floor, floor_map, GPU_SUFFIX, "9.0.0")
        assert entry["local_server_version"] == "9.0.0"
        assert entry["min_local_server_version"] is None
        assert "(architecture 'x86_64_nvidia')" in entry["reason"]


# --------------------------------------------------------------------------
# 5. The floors compute-stack.ts commits
# --------------------------------------------------------------------------
def just_below(version):
    """The highest ``N.N.N`` this suite needs below ``version``."""
    major, minor, patch = (int(part) for part in version.split("."))
    if patch:
        return f"{major}.{minor}.{patch - 1}"
    if minor:
        return f"{major}.{minor - 1}.999"
    return f"{major - 1}.999.999"


#: The feature floors compute-stack.ts carries a literal for. The Layout
#: Check floor and the Nibbler Inference floor are per-deployment
#: configuration and have none.
FLOORS_WITH_A_COMMITTED_LITERAL = tuple(
    floor for floor in FEATURE_FLOORS if floor.name in ("stream", "rfdetr_seg"))


class TestCommittedFloors:
    """With the floors compute-stack.ts commits, a device on .amd64Nvidia is
    held to the entry each literal has for it: its ``x86_64_nvidia`` entry,
    or the ``x86_64`` entry of a feature literal without one.

    Today the lineage literal has one value for the two x86 builds, and the
    stream and RF-DETR-Seg literals carry ``x86_64`` alone. These cases
    therefore pass against the gate as it was, too: a Portal deployed with
    the committed floors accepts and refuses such a device as before."""

    @pytest.fixture(scope="class")
    def source(self):
        return read_compute_stack_source()

    def test_lineage_literal(self, deployments, source):
        lineage = extract_floor_map_literal(source)
        expected = lineage[GPU_ARCH]
        assert gate(deployments, LINEAGE, lineage, GPU_SUFFIX, expected) == []
        (entry,) = gate(deployments, LINEAGE, lineage, GPU_SUFFIX,
                        just_below(expected))
        assert entry["min_local_server_version"] == expected

    @pytest.mark.parametrize("floor", FLOORS_WITH_A_COMMITTED_LITERAL,
                             ids=floor_ids(FLOORS_WITH_A_COMMITTED_LITERAL))
    def test_committed_feature_literal(self, deployments, monkeypatch, source,
                                       floor):
        committed = extract_env_json_map(floor.gate_map, source)
        assert committed, f"{floor.gate_map} has no committed literal"
        expected = committed.get(GPU_ARCH, committed[CPU_ARCH])
        lineage = extract_floor_map_literal(source)
        monkeypatch.setattr(deployments, floor.gate_map, dict(committed))
        greengrass = FakeGreengrass()
        greengrass.register_device("at", local_server_version=expected,
                                   arch=GPU_SUFFIX)
        greengrass.register_device("below",
                                   local_server_version=just_below(expected),
                                   arch=GPU_SUFFIX)
        (entry,) = deployments.check_local_server_compatibility(
            greengrass, ["at", "below"], SCALAR, dict(lineage),
            **flags(floor))
        assert entry["device"] == "below"
        assert entry["min_local_server_version"] == expected


# --------------------------------------------------------------------------
# 6. The deployment route
# --------------------------------------------------------------------------
class TestDeploymentRouteHoldsAGpuDeviceToThePackagersEntry:
    #: The GPU build's number is the lower one, so the same map shows a
    #: device accepted below the CPU build's number and a device refused
    #: below its own.
    FLOOR_MAP = {CPU_ARCH: "2.0.0", GPU_ARCH: "1.0.5"}

    def deploy(self, fleet, monkeypatch, floor, installed):
        fleet.seed_workflow([camera_node("n1")])
        if floor.discriminator:
            fleet.env.stack.tables.versions.update_item(
                Key={"workflow_id": fleet.workflow_id, "version": 1},
                UpdateExpression="SET #flag = :v",
                ExpressionAttributeNames={"#flag": floor.discriminator},
                ExpressionAttributeValues={":v": True})
        monkeypatch.setattr(
            fleet.deployments, "WORKFLOW_MIN_LOCAL_SERVER_VERSIONS",
            dict(self.FLOOR_MAP if floor is LINEAGE else BASE_LINEAGE))
        if floor is not LINEAGE:
            monkeypatch.setattr(fleet.deployments, floor.gate_map,
                                dict(self.FLOOR_MAP))
        fleet.seed_registry("line-a", {"cfg-1": {}})
        # The harness's own fake registers the legacy x86 name; this device
        # runs the GPU build.
        fleet.gg.installed["line-a"] = [{
            "componentName": LOCAL_SERVER_PREFIX + GPU_SUFFIX,
            "componentVersion": installed,
        }]
        return fleet.deploy(
            ["line-a"],
            camera_bindings={"line-a": {"n1": {"cameraSourceId": "cfg-1"}}})

    @pytest.mark.parametrize("floor", ALL_FLOORS, ids=floor_ids(ALL_FLOORS))
    def test_device_at_the_gpu_entry_is_deployed(self, fleet, monkeypatch,
                                                 floor):
        status, payload = self.deploy(fleet, monkeypatch, floor, "1.0.5")
        assert status == 201, payload
        assert len(fleet.gg.create_deployment_calls) == 1

    @pytest.mark.parametrize("floor", ALL_FLOORS, ids=floor_ids(ALL_FLOORS))
    def test_device_below_the_gpu_entry_gets_409_naming_it(
            self, fleet, monkeypatch, floor):
        status, payload = self.deploy(fleet, monkeypatch, floor, "1.0.4")
        assert status == 409, payload
        error = payload["error"]
        assert error["code"] == "INCOMPATIBLE_LOCAL_SERVER"
        (device,) = error["details"]["incompatible_devices"]
        assert device["local_server_version"] == "1.0.4"
        assert device["min_local_server_version"] == "1.0.5"
        assert fleet.gg.create_deployment_calls == []


# --------------------------------------------------------------------------
# 7. Every floor of the gate is covered above
# --------------------------------------------------------------------------
class TestEveryFloorOfTheGateIsCovered:
    def test_floor_maps_of_the_gate_are_the_floors_of_this_suite(
            self, deployments):
        gate_maps = {
            name for name, value in vars(deployments).items()
            if name.startswith("WORKFLOW_")
            and name.endswith("MIN_LOCAL_SERVER_VERSIONS")
            and isinstance(value, dict)}
        assert gate_maps == {floor.gate_map for floor in ALL_FLOORS}, (
            "the pre-submit gate reads a floor map this suite does not "
            "cover (or no longer reads one it covers). Add the floor to "
            "FEATURE_FLOORS, and resolve its entry through "
            "deployments._feature_floor_entry so that a device on "
            ".amd64Nvidia reads the x86_64_nvidia entry")
