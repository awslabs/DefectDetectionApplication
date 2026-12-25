"""
Nibbler Inference feature-floor shape guard.

The Nibbler Inference floor is per-deployment configuration: compute-stack.ts
holds no literal for ``WORKFLOW_NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS``
(it serialises the parsed ``nibblerInferenceMinLocalServerVersions`` context,
``{}`` when absent — asserted by
infrastructure/test/nibbler-inference-floor-infra.test.ts), so this suite
pins the SHAPE, not a key set, and does not reuse ``extract_env_json_map``.
Modelled on ``test_layout_check_feature_floor_coverage.py``:

1. any map set through the env var parses, in the packager and in the
   deployment gate alike, to keys that are packager arch ids and values that
   are ``N.N.N``, gates exactly the archs it lacks, and is the map each of
   the two Lambdas holds after a cold start;
2. the empty map (and absent or malformed configuration) fails closed for
   every architecture, in both Lambdas;
3. compute-stack.ts names the variable and carries no literal for it.

Runs from edge-cv-portal/backend WITH conftest:

    python3 -m pytest tests/test_nibbler_inference_feature_floor_coverage.py \
        -q -p no:cacheprovider
"""
import importlib
import json
import re
import sys

import pytest

from test_jp7_localserver_floor_exploration import read_compute_stack_source

FEATURE_FLOOR_ENV = 'WORKFLOW_NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS'
_SEMVER = re.compile(r"\d+\.\d+\.\d+")
NIBBLER_DEFINITION = {"nodes": [{"id": "nib", "type": "nibbler_inference"}]}

CONFIGURED_MAPS = [
    {"arm64_nvidia": "1.0.3"},
    {"arm64_jp5": "1.0.4", "arm64_jp6": "1.0.90", "arm64_nvidia": "1.0.3",
     "x86_64": "1.0.60", "x86_64_nvidia": "1.0.60"},
]


@pytest.fixture(scope="module")
def packaging(aws_stack):
    sys.modules.pop("workflow_packaging", None)
    import workflow_packaging
    return workflow_packaging


@pytest.fixture(scope="module")
def deployments(aws_stack):
    for module_name in ("deployments", "workflow_guards"):
        sys.modules.pop(module_name, None)
    import deployments
    return deployments


def cold_start(module_name, monkeypatch):
    """``functions/<module_name>.py`` imported anew, as a Lambda cold start
    does: the floor maps are read from the environment at import. The
    module the fixtures hold is back in ``sys.modules`` after the test."""
    monkeypatch.delitem(sys.modules, module_name, raising=False)
    return importlib.import_module(module_name)


class TestConfiguredFloorShape:
    @pytest.mark.parametrize("floor_map", CONFIGURED_MAPS)
    def test_configured_map_has_the_packager_shape(
            self, packaging, deployments, monkeypatch, floor_map):
        monkeypatch.setenv(FEATURE_FLOOR_ENV, json.dumps(floor_map))
        parsed = packaging._parse_min_versions_map(FEATURE_FLOOR_ENV)
        assert parsed == floor_map
        assert deployments._parse_min_versions_map(FEATURE_FLOOR_ENV) == floor_map
        assert set(parsed) <= set(packaging.ARCH_TO_LOCAL_SERVER_COMPONENT)
        assert all(_SEMVER.fullmatch(version) for version in parsed.values())

    @pytest.mark.parametrize("floor_map", CONFIGURED_MAPS)
    def test_configured_map_gates_exactly_the_archs_it_lacks(
            self, packaging, monkeypatch, floor_map):
        monkeypatch.setattr(
            packaging, "NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS",
            dict(floor_map))
        archs = sorted(packaging.ARCH_TO_LOCAL_SERVER_COMPONENT)
        findings = packaging.nibbler_inference_arch_gate_findings(
            NIBBLER_DEFINITION, archs)
        assert sorted(f['arch'] for f in findings) == \
            sorted(set(archs) - set(floor_map))

    @pytest.mark.parametrize("floor_map", CONFIGURED_MAPS)
    def test_both_lambdas_hold_the_map_the_variable_carries(
            self, packaging, deployments, monkeypatch, floor_map):
        # The map compute-stack.ts puts into the variable is the one the
        # packager and the deployment gate read: each module reads the
        # variable by this name when it is imported.
        monkeypatch.setenv(FEATURE_FLOOR_ENV, json.dumps(floor_map))
        assert cold_start("workflow_packaging", monkeypatch) \
            .NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS == floor_map
        assert cold_start("deployments", monkeypatch) \
            .WORKFLOW_NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS == floor_map


class TestEmptyMapFailsClosed:
    @pytest.mark.parametrize("raw", [json.dumps({}), "not-json{", "[]", None])
    def test_empty_absent_or_malformed_configuration_is_the_empty_map(
            self, packaging, deployments, monkeypatch, raw):
        if raw is None:
            monkeypatch.delenv(FEATURE_FLOOR_ENV, raising=False)
        else:
            monkeypatch.setenv(FEATURE_FLOOR_ENV, raw)
        assert packaging._parse_min_versions_map(FEATURE_FLOOR_ENV) == {}
        assert deployments._parse_min_versions_map(FEATURE_FLOOR_ENV) == {}
        # And that is what each Lambda holds after a cold start.
        assert cold_start("workflow_packaging", monkeypatch) \
            .NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS == {}
        assert cold_start("deployments", monkeypatch) \
            .WORKFLOW_NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS == {}

    def test_empty_map_rejects_every_architecture_in_both_lambdas(
            self, packaging, deployments, monkeypatch):
        monkeypatch.setattr(
            packaging, "NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS", {})
        monkeypatch.setattr(
            deployments,
            "WORKFLOW_NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS", {})
        archs = sorted(packaging.ARCH_TO_LOCAL_SERVER_COMPONENT)
        findings = packaging.nibbler_inference_arch_gate_findings(
            NIBBLER_DEFINITION, archs)
        assert sorted(f['arch'] for f in findings) == archs
        for arch in archs:
            with pytest.raises(packaging.PackagingError):
                packaging.min_local_server_version_for(
                    arch, nibbler_inference=True)
        for arch in deployments.LOCAL_SERVER_ARCH_IDS:
            assert deployments.nibbler_inference_feature_floor_for(arch) is None


class TestCdkConfiguration:
    def test_compute_stack_holds_no_literal_for_this_floor(self):
        source = read_compute_stack_source()
        assert FEATURE_FLOOR_ENV in source
        assert not re.search(
            re.escape(FEATURE_FLOOR_ENV) + r"\s*:\s*JSON\.stringify\s*\(\s*\{", source)
        assert re.search(
            re.escape(FEATURE_FLOOR_ENV)
            + r"\s*:\s*JSON\.stringify\s*\(\s*parseNibblerInferenceFloor\s*\(", source)
