"""
Device compatibility for ``arm64_nvidia`` (spec arm64-nvidia-support, task
8.2).

**Property 4: Compatibility is exact-name matching.** For any LocalServer
variant and any recorded device architecture, including none, the variant is
compatible with the device only when the device's architecture is that
variant's id.

``arm64_nvidia`` is the Target_Architecture of an arm64 host with an NVIDIA
GPU and no Jetson Linux. Its image is the JetPack 7 image, and it is still
not ``arm64_jp7``: the backend never lets one stand in for the other. This
suite pins the places where the backend compares a component's
architectures with a device's recorded one, and the manifest a plugin
component publishes for the device to match. Every expected value is
spelled here and not read back from the module under test.

1. The plugin gate and the vLLM gate (Requirements 7.2 to 7.4, 9.4, 10.3):
   for every set of architectures a component can support (all 128) and
   every recorded device architecture, including none, each gate passes
   exactly when the device's architecture is a member of the set.
2. The deployment route (Requirement 10.3): ``POST /deployments`` applies
   the plugin gate to a device that runs ``arm64Nvidia``. A plugin built for
   ``arm64_jp7`` only is refused, and so is a device with no recorded
   architecture.
3. The preflight (Requirements 7.2 to 7.4): a workflow packaged for several
   arm64 architectures publishes one manifest per architecture, told apart
   by ``variant``, and the preflight takes a device's variant from its
   recorded architecture unchanged.
4. Plugin components (Requirements 10.2, 10.3): the manifest a
   Plugin_Component publishes for ``arm64_nvidia`` names that
   architecture as its ``variant``, which is what Greengrass matches on
   the device.

The LocalServer component itself and ordinary model components are matched
to a device by name on the deployment screen (the frontend), which has its
own tests.

Runs from edge-cv-portal/backend WITH conftest (the moto ``aws_stack``
fixture backs the module imports):

    python3 -m pytest tests/test_arm64_nvidia_compatibility.py \
        -q -p no:cacheprovider
"""
import itertools
import sys

import pytest

from test_deployment_plugin_gates import PluginGateEnv

#: The new value.
ARCH = "arm64_nvidia"

#: The Target_Architecture set after the change (design: data models).
TARGET_ARCHITECTURES = (
    "x86_64", "x86_64_nvidia",
    "arm64_cpu", "arm64_jp5", "arm64_jp6", "arm64_jp7", "arm64_nvidia",
)
OTHER_ARCHITECTURES = tuple(a for a in TARGET_ARCHITECTURES if a != ARCH)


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
def preflight():
    import deployment_preflight
    return deployment_preflight


@pytest.fixture(scope="module")
def plugin_components(aws_stack):
    for module_name in ("plugin_components", "workflow_packaging"):
        sys.modules.pop(module_name, None)
    import plugin_components
    return plugin_components


@pytest.fixture
def gate_env(env, deployments, monkeypatch):
    return PluginGateEnv(env, deployments, monkeypatch)


# --------------------------------------------------------------------------
# Property 4: compatibility is exact-name matching
# --------------------------------------------------------------------------

#: Every set of Target_Architectures a component can support (128 sets).
SUPPORTED_SETS = [
    frozenset(subset)
    for size in range(len(TARGET_ARCHITECTURES) + 1)
    for subset in itertools.combinations(TARGET_ARCHITECTURES, size)
]

#: Every recorded device architecture, and a device with none recorded.
DEVICE_ARCHITECTURES = TARGET_ARCHITECTURES + (None,)


class TestExactNameGates:
    """**Property 4: Compatibility is exact-name matching.**"""

    def test_plugin_gate_passes_exactly_on_membership(self, deployments):
        # Validates: Requirements 7.2, 7.3, 7.4, 10.3
        for supported in SUPPORTED_SETS:
            manifests = {"dda.plugin.p1": {
                "version": "1.0.0", "architectures": sorted(supported)}}
            for device_arch in DEVICE_ARCHITECTURES:
                offending = deployments.evaluate_plugin_arch_gate(
                    manifests, {"d1": device_arch})
                context = (sorted(supported), device_arch)
                if device_arch in supported:
                    assert offending == [], context
                else:
                    assert offending == [{
                        "pluginComponent": "dda.plugin.p1",
                        "version": "1.0.0", "device": "d1",
                        "deviceArch": device_arch}], context

    def test_vllm_gate_passes_exactly_on_membership(self, deployments):
        # Validates: Requirements 7.2, 7.3, 7.4, 9.4
        for supported in SUPPORTED_SETS:
            manifests = {"model-vllm-m1-arm64-cuda": {
                "version": "1.0.0", "architectures": sorted(supported)}}
            for device_arch in DEVICE_ARCHITECTURES:
                offending = deployments.evaluate_vllm_arch_gate(
                    manifests, {"d1": device_arch})
                context = (sorted(supported), device_arch)
                if device_arch in supported:
                    assert offending == [], context
                else:
                    assert offending == [{
                        "component": "model-vllm-m1-arm64-cuda",
                        "version": "1.0.0", "device": "d1",
                        "deviceArch": device_arch,
                        "supported": sorted(supported),
                        "reason": "ARCH_UNSUPPORTED"}], context

    @pytest.mark.parametrize("gate", ["evaluate_plugin_arch_gate",
                                      "evaluate_vllm_arch_gate"])
    def test_a_component_for_arm64_nvidia_fits_no_other_device(
            self, deployments, gate):
        """A component built for arm64_nvidia alone passes for a device
        recorded as arm64_nvidia and for no other, recorded or not."""
        # Validates: Requirements 7.2, 7.4
        evaluate = getattr(deployments, gate)
        manifests = {"c1": {"version": "1.0.0", "architectures": [ARCH]}}
        passing = [
            device_arch for device_arch in DEVICE_ARCHITECTURES
            if evaluate(manifests, {"d1": device_arch}) == []]
        assert passing == [ARCH]

    @pytest.mark.parametrize("gate", ["evaluate_plugin_arch_gate",
                                      "evaluate_vllm_arch_gate"])
    def test_a_device_recorded_as_arm64_nvidia_fits_no_other_architecture(
            self, deployments, gate):
        """A device recorded as arm64_nvidia is refused for a component
        built for every other architecture, the JetPack 7 one included."""
        # Validates: Requirements 7.3
        evaluate = getattr(deployments, gate)
        for other in OTHER_ARCHITECTURES:
            manifests = {"c1": {"version": "1.0.0", "architectures": [other]}}
            (entry,) = evaluate(manifests, {"d1": ARCH})
            assert entry["deviceArch"] == ARCH, other
        everything_else = {"c1": {"version": "1.0.0",
                                  "architectures": list(OTHER_ARCHITECTURES)}}
        assert len(evaluate(everything_else, {"d1": ARCH})) == 1


class TestPluginGateOnTheDeploymentRoute:
    """The plugin architecture gate through ``POST /deployments`` for a
    device that runs arm64Nvidia (Requirement 10.3)."""

    DEVICE = "thor-wsl2"

    def _device(self, gate_env, recorded):
        gate_env.gg.register_device(self.DEVICE, local_server_version="1.2.0",
                                    arch="arm64Nvidia")
        gate_env.put_device_record(self.DEVICE, arch=recorded)

    def test_plugin_built_for_arm64_nvidia_deploys(self, gate_env):
        # Validates: Requirements 7.2, 10.3
        gate_env.seed_plugin_record("gpufilter", 1, "prod", [ARCH])
        gate_env.mark_packaged({"dda.plugin.gpufilter": "1.0.0"})
        self._device(gate_env, ARCH)
        status, payload = gate_env.deploy_workflow(
            target_devices=[self.DEVICE])
        assert status == 201, payload

    def test_plugin_built_for_jetpack_7_only_is_refused(self, gate_env):
        """arm64_nvidia runs the JetPack 7 image, and is still not
        arm64_jp7: there is no fallback between the two."""
        # Validates: Requirements 7.3, 10.3
        gate_env.seed_plugin_record("gpufilter", 1, "prod", ["arm64_jp7"])
        gate_env.mark_packaged({"dda.plugin.gpufilter": "1.0.0"})
        self._device(gate_env, ARCH)
        status, payload = gate_env.deploy_workflow(
            target_devices=[self.DEVICE])
        assert status == 409, payload
        assert payload["error"]["code"] == "PLUGIN_ARCH_UNSUPPORTED"
        assert payload["error"]["details"]["unsupported"] == [{
            "pluginComponent": "dda.plugin.gpufilter",
            "version": "1.0.0",
            "device": self.DEVICE,
            "deviceArch": ARCH,
        }]
        assert gate_env.gg.create_deployment_calls == []

    def test_device_without_a_recorded_architecture_is_refused(self,
                                                               gate_env):
        # Validates: Requirements 7.4, 10.3
        gate_env.seed_plugin_record("gpufilter", 1, "prod", [ARCH])
        gate_env.mark_packaged({"dda.plugin.gpufilter": "1.0.0"})
        self._device(gate_env, None)
        status, payload = gate_env.deploy_workflow(
            target_devices=[self.DEVICE])
        assert status == 409, payload
        assert payload["error"]["code"] == "PLUGIN_ARCH_UNSUPPORTED"
        assert payload["error"]["details"]["unsupported"] == [{
            "pluginComponent": "dda.plugin.gpufilter",
            "version": "1.0.0",
            "device": self.DEVICE,
            "deviceArch": None,
        }]
        assert gate_env.gg.create_deployment_calls == []


class TestPreflightMatchesTheVariantByIdentity:
    """A workflow packaged for several arm64 architectures publishes one
    manifest per architecture, told apart by ``variant``. The preflight
    takes a device's variant from its recorded architecture unchanged, so
    ``arm64_nvidia`` needs no entry there."""

    @staticmethod
    def _platform(preflight, recorded):
        reported = {"platform": "linux", "architecture": (
            "amd64" if recorded in ("x86_64", "x86_64_nvidia") else "aarch64")}
        return preflight.resolve_device_platforms(
            ["d1"], lambda thing_name: reported,
            {"d1": recorded} if recorded else {})["d1"]

    def test_recorded_architecture_is_the_variant(self, preflight):
        # Validates: Requirements 7.2
        assert self._platform(preflight, ARCH) == {
            "os": "linux", "architecture": "aarch64", "variant": ARCH}

    def test_no_recorded_architecture_means_no_variant(self, preflight):
        # Validates: Requirements 7.4
        assert self._platform(preflight, None) == {
            "os": "linux", "architecture": "aarch64"}

    def test_arm64_nvidia_manifest_is_satisfied_by_that_device_only(
            self, preflight):
        # Validates: Requirements 7.2, 7.3, 7.4
        manifest = {"os": "linux", "architecture": "aarch64", "variant": ARCH}
        verdicts = {
            recorded: preflight.manifest_satisfied(
                manifest, self._platform(preflight, recorded))
            for recorded in DEVICE_ARCHITECTURES}
        assert [recorded for recorded, verdict in verdicts.items()
                if verdict is True] == [ARCH]
        # A device with no recorded architecture is undecided, never
        # satisfied: the preflight reports it as unverified.
        assert verdicts[None] is None
        assert all(verdicts[other] is False for other in OTHER_ARCHITECTURES)

    def test_arm64_nvidia_device_satisfies_no_other_variant(self, preflight):
        # Validates: Requirements 7.3
        device = self._platform(preflight, ARCH)
        for other in ("arm64_cpu", "arm64_jp5", "arm64_jp6", "arm64_jp7"):
            manifest = {"os": "linux", "architecture": "aarch64",
                        "variant": other}
            assert preflight.manifest_satisfied(manifest, device) is False

    def test_device_picks_its_own_manifest_of_a_two_variant_component(
            self, preflight):
        """The manifests of a workflow packaged for arm64_jp7 and
        arm64_nvidia: each device satisfies exactly its own."""
        # Validates: Requirements 7.2, 7.3
        manifests = [
            {"os": "linux", "architecture": "aarch64", "variant": "arm64_jp7"},
            {"os": "linux", "architecture": "aarch64", "variant": ARCH},
        ]
        for recorded, expected in ((ARCH, [False, True]),
                                   ("arm64_jp7", [True, False]),
                                   ("arm64_jp6", [False, False])):
            device = self._platform(preflight, recorded)
            assert [preflight.manifest_satisfied(manifest, device)
                    for manifest in manifests] == expected, recorded


class TestPluginComponentManifests:
    """A Plugin_Component publishes one manifest per built architecture.
    Every arm64 manifest names its architecture as ``variant``, and a device
    set up as arm64_nvidia declares that variant to Greengrass, so it
    installs its own build and no other. ``plugin_components.py`` takes the
    platform from the workflow packager's map and needed no change."""

    def test_arm64_nvidia_manifest_names_its_variant(self, plugin_components):
        # Validates: Requirements 10.2
        assert plugin_components.platform_for(ARCH) == {
            "os": "linux", "architecture": "aarch64", "variant": ARCH}

    def test_recipe_has_one_manifest_per_architecture(self, plugin_components,
                                                      preflight):
        # Validates: Requirements 10.2, 10.3
        recipe = plugin_components.build_plugin_recipe(
            "plg-1", 1, "bucket", {"arm64_jp7": "p.so", ARCH: "p.so"})
        platforms = [manifest["Platform"] for manifest in recipe["Manifests"]]
        assert platforms == [
            {"os": "linux", "architecture": "aarch64", "variant": "arm64_jp7"},
            {"os": "linux", "architecture": "aarch64", "variant": ARCH},
        ]
        uris = [manifest["Artifacts"][0]["Uri"]
                for manifest in recipe["Manifests"]]
        assert "/arm64_jp7/" in uris[0] and "/arm64_nvidia/" in uris[1]
        # A device that declares variant arm64_nvidia matches the second
        # manifest only, and a JetPack 7 device the first only.
        for variant, expected in ((ARCH, [False, True]),
                                  ("arm64_jp7", [True, False])):
            device = {"os": "linux", "architecture": "aarch64",
                      "variant": variant}
            assert [preflight.manifest_satisfied(platform, device)
                    for platform in platforms] == expected, variant
