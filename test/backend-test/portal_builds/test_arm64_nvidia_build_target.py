# Copyright 2026 Amazon Web Services, Inc.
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

"""
Unit tests for the Build_Target ``ARM64_NVIDIA`` (arm64-nvidia-support
tasks 7.1 to 7.3): the LocalServer build for arm64 hosts with an NVIDIA
GPU on stock Ubuntu 24.04, without Jetson Linux.

**Property 3: Target matrix exactness.** A build request is accepted
only when its target is in the matrix and its component identity equals
that target's component. For ``ARM64_NVIDIA`` and ``JP7``, and for no
other target, the required build host is Ubuntu 24.04 arm64.

**Validates: Requirements 4.5, 4.6, 4.7**

Asserted here, with every expected value re-spelled in this file and
not derived from the production table:

* the definition of the target: component, recipe, architecture and
  build-host release (Req 4.5);
* the dispatch preflight refuses an ``ARM64_NVIDIA`` job that records
  the component of another target, in both execution modes, refuses
  another target's job that records the arm64Nvidia component, and
  accepts the target's own component (Req 4.7);
* the dedicated capability gate (``server_os_release_mismatch``) refuses
  the target on a server recorded at 22.04, at 20.04 and with no
  recorded release, and accepts a running arm64 server recorded at
  24.04; an x86_64 server recorded at 24.04 is refused by the
  architecture rule alone (Req 4.6);
* the ephemeral plan carries ``os_release`` 24.04 and arm64 (Req 4.6);
* over every supported target, the required build-host release is 24.04
  exactly for ``JP7`` and ``ARM64_NVIDIA``, and both require arm64.

The generated target x mode x component-identity matrix of
``test_preflight_target_matrix_properties.py`` covers the same target
through its ``FROZEN_MATRIX``; this file holds the focused cases.

All tests are pure-function tests on ``build_domain``,
``build_planner.plan_runner`` and ``build_dispatcher.decide_preflight``:
no AWS call, SSM send or instance action. Run only this file, from the
repository root:

    python3 -m pytest \\
        test/backend-test/portal_builds/test_arm64_nvidia_build_target.py \\
        --noconftest -q
"""

import os
import sys
import types

import pytest

# ---------------------------------------------------------------------------
# Environment BEFORE any import: build_dispatcher binds its boto3 handles
# and env-derived configuration at import time. Nothing live is called;
# the dummy credentials only satisfy client construction.
# ---------------------------------------------------------------------------
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ["AWS_ACCESS_KEY_ID"] = "testing"
os.environ["AWS_SECRET_ACCESS_KEY"] = "testing"
os.environ["AWS_SECURITY_TOKEN"] = "testing"
os.environ["AWS_SESSION_TOKEN"] = "testing"
os.environ.setdefault("BUILD_JOBS_TABLE",
                      "dda-portal-build-jobs-arm64-nvidia-target")
os.environ.setdefault("BUILD_SERVERS_TABLE",
                      "dda-portal-build-servers-arm64-nvidia-target")
os.environ.pop("BUILD_REPO_DIR", None)

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.normpath(os.path.join(_HERE, "..", "..", ".."))
_FUNCTIONS_DIR = os.path.join(
    _REPO_ROOT, "edge-cv-portal", "backend", "functions")
if _FUNCTIONS_DIR not in sys.path:
    sys.path.insert(0, _FUNCTIONS_DIR)

# Stand-in for the Lambda layer module build_dispatcher imports (same
# convention as test_preflight_target_matrix_properties.py: installed
# only when no sibling suite installed one).
if "shared_utils" not in sys.modules:
    _stub = types.ModuleType("shared_utils")
    _stub.log_audit_event = lambda **kwargs: None
    sys.modules["shared_utils"] = _stub

import build_domain  # noqa: E402
import build_dispatcher  # noqa: E402
import build_planner  # noqa: E402


# ---------------------------------------------------------------------------
# The expected values, re-spelled here on purpose so a drift in
# build_domain fails this oracle.
# ---------------------------------------------------------------------------

TARGET = "ARM64_NVIDIA"

#: The definition of the target (Req 4.5).
EXPECTED_DEFINITION = {
    "component_name": "aws.edgeml.dda.LocalServer.arm64Nvidia",
    "recipe": "recipe-arm64-nvidia.yaml",
    "required_arch": "arm64",
    "required_os_release": "24.04",
}

#: The component of every other supported target (Req 4.7).
OTHER_TARGET_COMPONENTS = {
    "JP5": "aws.edgeml.dda.LocalServer.arm64JP5",
    "JP6": "aws.edgeml.dda.LocalServer.arm64JP6",
    "JP7": "aws.edgeml.dda.LocalServer.arm64JP7",
    "AMD64": "aws.edgeml.dda.LocalServer.amd64",
    "AMD64_NVIDIA": "aws.edgeml.dda.LocalServer.amd64Nvidia",
}

#: The targets whose build host is Ubuntu 24.04 arm64 (Property 3).
NOBLE_TARGETS = ("ARM64_NVIDIA", "JP7")

#: Every supported target and its required build-host release.
EXPECTED_OS_RELEASE = {
    "JP5": "22.04",
    "JP6": "22.04",
    "JP7": "24.04",
    "ARM64_NVIDIA": "24.04",
    "AMD64": "22.04",
    "AMD64_NVIDIA": "22.04",
}

VALID_MODES = ("dedicated", "ephemeral")

REPO_DIR = "/home/ubuntu/DefectDetectionApplication"
SERVER_ID = "srv-arm64-nvidia-target-0001"


def _job(target, mode, component_name):
    return {
        "build_job_id": "job-arm64-nvidia-1",
        "build_target": target,
        "execution_mode": mode,
        "component_name": component_name,
        "status": build_domain.STATUS_QUEUED,
        "config_snapshot": {"max_runtime_hours": 4},
    }


def _preflight(job):
    return build_dispatcher.decide_preflight(
        job, REPO_DIR, event_bus="dda-bus", region="us-east-1")


def _server(lifecycle_state="running", arch="arm64", ubuntu_version=...):
    """A Dedicated_Build_Server record. ``ubuntu_version=...`` (the
    default sentinel) omits the field entirely: a record that predates
    the field and is treated as the 22.04 host it is."""
    record = {
        "server_id": SERVER_ID,
        "name": "dedicated-arm64-nvidia-1",
        "lifecycle_state": lifecycle_state,
        "arch": arch,
    }
    if ubuntu_version is not ...:
        record["ubuntu_version"] = ubuntu_version
    return record


def _request(targets):
    return {
        "targets": list(targets),
        "execution_mode": "dedicated",
        "server_id": SERVER_ID,
    }


def _rules(result):
    return [error["rule"] for error in result.errors]


# ===========================================================================
# The definition (Req 4.5)
# ===========================================================================

class TestDefinition:

    def test_constant_names_the_target(self):
        assert build_domain.TARGET_ARM64_NVIDIA == TARGET

    def test_target_is_in_the_matrix(self):
        assert build_domain.is_supported_target(TARGET)
        assert TARGET in build_domain.SUPPORTED_BUILD_TARGETS

    def test_definition_is_exact(self):
        """Component, recipe, architecture and build-host release, and
        no other key."""
        assert build_domain.target_definition(TARGET) == EXPECTED_DEFINITION

    def test_accessors_agree_with_the_definition(self):
        assert build_domain.required_arch_for_target(TARGET) == "arm64"
        assert build_domain.required_os_release_for_target(TARGET) \
            == "24.04"

    def test_component_and_recipe_belong_to_no_other_target(self):
        """The target's component and recipe identify it alone."""
        for other, definition in build_domain.BUILD_TARGETS.items():
            if other == TARGET:
                continue
            assert definition["component_name"] \
                != EXPECTED_DEFINITION["component_name"], other
            assert definition["recipe"] != EXPECTED_DEFINITION["recipe"], \
                other

    @pytest.mark.parametrize("mode", VALID_MODES)
    def test_created_job_records_the_component(self, mode):
        """A validated request for the target creates a job that records
        the target's own component and architecture."""
        server_id = SERVER_ID if mode == "dedicated" else None
        (job,) = build_domain.create_build_jobs(
            [TARGET], mode, server_id, "request-arm64-nvidia-1",
            ["job-arm64-nvidia-1"], "unit-user", 1700000000)
        assert job["build_target"] == TARGET
        assert job["component_name"] \
            == EXPECTED_DEFINITION["component_name"]
        assert job["required_arch"] == "arm64"

    @pytest.mark.parametrize("bad_target", [
        "arm64_nvidia",      # the Target_Architecture id is not a target
        "ARM64_NVIDIA ",     # trailing whitespace is a different name
        "ARM64-NVIDIA",
        "ARM64NVIDIA",
        "arm64Nvidia",       # the component suffix is not a target
        "ARM64",
    ])
    def test_near_miss_names_are_not_targets(self, bad_target):
        assert not build_domain.is_supported_target(bad_target)
        with pytest.raises(ValueError):
            build_domain.target_definition(bad_target)


# ===========================================================================
# Component identity (Req 4.7)
# ===========================================================================

class TestComponentIdentity:

    @pytest.mark.parametrize("mode", VALID_MODES)
    def test_own_component_is_accepted(self, mode):
        decision = _preflight(
            _job(TARGET, mode, EXPECTED_DEFINITION["component_name"]))
        assert decision.ok, decision.failures
        assert decision.checks["build_target"] == TARGET
        assert decision.checks["required_arch"] == "arm64"
        assert decision.checks["component_name"] \
            == EXPECTED_DEFINITION["component_name"]
        assert decision.checks["execution_mode"] == mode

    @pytest.mark.parametrize("mode", VALID_MODES)
    @pytest.mark.parametrize(
        "other", sorted(OTHER_TARGET_COMPONENTS),
        ids=sorted(OTHER_TARGET_COMPONENTS))
    def test_another_targets_component_is_refused(self, other, mode):
        """An ARM64_NVIDIA job that records the component of any other
        target is cross-wired and does not dispatch."""
        decision = _preflight(
            _job(TARGET, mode, OTHER_TARGET_COMPONENTS[other]))
        assert not decision.ok
        assert "component_identity_mismatch" in decision.failures

    @pytest.mark.parametrize("mode", VALID_MODES)
    @pytest.mark.parametrize(
        "other", sorted(OTHER_TARGET_COMPONENTS),
        ids=sorted(OTHER_TARGET_COMPONENTS))
    def test_arm64_nvidia_component_is_refused_for_another_target(
            self, other, mode):
        """The reverse wiring: another target's job that records the
        arm64Nvidia component does not dispatch either, and that
        target's own component still does."""
        decision = _preflight(
            _job(other, mode, EXPECTED_DEFINITION["component_name"]))
        assert not decision.ok
        assert "component_identity_mismatch" in decision.failures
        assert _preflight(
            _job(other, mode, OTHER_TARGET_COMPONENTS[other])).ok

    def test_other_components_are_the_matrix_without_the_target(self):
        """The re-spelled table above is exactly the production matrix
        without ARM64_NVIDIA, so no target escapes the two refusals."""
        expected = dict(OTHER_TARGET_COMPONENTS)
        expected[TARGET] = EXPECTED_DEFINITION["component_name"]
        assert {
            target: definition["component_name"]
            for target, definition in build_domain.BUILD_TARGETS.items()
        } == expected


# ===========================================================================
# The Ubuntu 24.04 arm64 build host: dedicated capability gate (Req 4.6)
# ===========================================================================

class TestDedicatedBuildHost:

    @pytest.mark.parametrize(
        "ubuntu_version, actual_release",
        [("22.04", "22.04"),   # explicit jammy record
         ("20.04", "20.04"),   # older release, still not capable
         (..., "22.04")],      # field absent: a 22.04 host
        ids=["ubuntu_version=22.04", "ubuntu_version=20.04",
             "ubuntu_version-absent"])
    def test_refused_on_a_server_that_is_not_noble(
            self, ubuntu_version, actual_release):
        """ARM64_NVIDIA + dedicated on a running arm64 server whose
        recorded release is not 24.04 is refused by the capability rule
        alone; the message names the target, the required host and the
        server's release."""
        result = build_domain.validate_build_request(
            _request([TARGET]), [_server(ubuntu_version=ubuntu_version)])
        assert not result.valid
        assert _rules(result) == ["server_os_release_mismatch"]
        (error,) = result.errors
        assert TARGET in error["message"]
        assert "Ubuntu 24.04 arm64" in error["message"]
        assert f"Ubuntu {actual_release}" in error["message"]
        assert SERVER_ID in error["message"]

    def test_accepted_on_a_noble_arm64_server(self):
        result = build_domain.validate_build_request(
            _request([TARGET]), [_server(ubuntu_version="24.04")])
        assert result.valid
        assert result.errors == ()

    def test_noble_x86_64_server_is_refused_by_the_architecture_rule(self):
        """The release matches and the architecture does not: only the
        architecture rule fires."""
        result = build_domain.validate_build_request(
            _request([TARGET]),
            [_server(arch="x86_64", ubuntu_version="24.04")])
        assert not result.valid
        assert _rules(result) == ["server_arch_mismatch"]

    def test_both_noble_targets_are_refused_on_a_jammy_server(self):
        """One request for JP7 and ARM64_NVIDIA on a 22.04 server reports
        the capability rule once per target."""
        result = build_domain.validate_build_request(
            _request(["JP7", TARGET]), [_server(ubuntu_version="22.04")])
        assert not result.valid
        assert _rules(result) == ["server_os_release_mismatch"] * 2
        messages = [error["message"] for error in result.errors]
        assert "Build_Target JP7 " in messages[0]
        assert f"Build_Target {TARGET} " in messages[1]

    def test_both_noble_targets_are_accepted_on_a_noble_server(self):
        result = build_domain.validate_build_request(
            _request(["JP7", TARGET]), [_server(ubuntu_version="24.04")])
        assert result.valid
        assert result.errors == ()

    def test_ephemeral_request_needs_no_server(self):
        result = build_domain.validate_build_request(
            {"targets": [TARGET], "execution_mode": "ephemeral"}, [])
        assert result.valid
        assert result.errors == ()


# ===========================================================================
# The Ubuntu 24.04 arm64 build host: ephemeral plan (Req 4.6)
# ===========================================================================

class TestEphemeralPlan:

    @pytest.mark.parametrize("config_snapshot", [
        None,
        {},
        {"arm64_instance_type": "c7g.8xlarge", "volume_size_gb": 300},
        {"x86_64_instance_type": "c6i.8xlarge",
         "use_spot_for_ephemeral": True},
    ], ids=["no-snapshot", "empty-snapshot", "arm64-sizing",
            "x86_64-sizing-ignored"])
    def test_plan_is_noble_arm64(self, config_snapshot):
        """The plan for an ARM64_NVIDIA ephemeral job carries os_release
        24.04 and arm64 whatever the job's configuration snapshot holds,
        and takes its instance type from the arm64 setting."""
        job = {
            "build_job_id": "job-arm64-nvidia-1",
            "build_target": TARGET,
            "execution_mode": "ephemeral",
        }
        if config_snapshot is not None:
            job["config_snapshot"] = dict(config_snapshot)
        plan = build_planner.plan_runner(job)
        assert (plan.os_release, plan.arch) == ("24.04", "arm64")
        expected_type = (config_snapshot or {}).get(
            "arm64_instance_type", "m6g.4xlarge")
        assert plan.instance_type == expected_type

    def test_plan_equals_the_jp7_plan(self):
        """ARM64_NVIDIA builds on the same host as JP7: apart from the
        job id, the two plans are equal field by field."""
        snapshot = {"arm64_instance_type": "m6g.4xlarge",
                    "volume_size_gb": 200}
        plans = [
            build_planner.plan_runner({
                "build_job_id": "job-same-host",
                "build_target": target,
                "execution_mode": "ephemeral",
                "config_snapshot": dict(snapshot),
            })
            for target in (TARGET, "JP7")
        ]
        assert plans[0] == plans[1]


# ===========================================================================
# Property 3 over the whole matrix: 24.04 for JP7 and ARM64_NVIDIA only
# ===========================================================================

class TestNobleTargetsAreExactlyJp7AndArm64Nvidia:

    def test_expected_table_covers_the_whole_matrix(self):
        assert set(EXPECTED_OS_RELEASE) \
            == set(build_domain.SUPPORTED_BUILD_TARGETS)

    @pytest.mark.parametrize(
        "target", sorted(EXPECTED_OS_RELEASE), ids=sorted(EXPECTED_OS_RELEASE))
    def test_required_release_per_target(self, target):
        release = build_domain.required_os_release_for_target(target)
        assert release == EXPECTED_OS_RELEASE[target]
        assert (release == "24.04") == (target in NOBLE_TARGETS)

    def test_noble_targets_are_exactly_the_pair(self):
        noble = sorted(
            target for target in build_domain.SUPPORTED_BUILD_TARGETS
            if build_domain.required_os_release_for_target(target)
            == "24.04")
        assert noble == sorted(NOBLE_TARGETS)

    @pytest.mark.parametrize("target", NOBLE_TARGETS)
    def test_noble_targets_require_arm64(self, target):
        assert build_domain.required_arch_for_target(target) == "arm64"

    @pytest.mark.parametrize(
        "target", sorted(EXPECTED_OS_RELEASE), ids=sorted(EXPECTED_OS_RELEASE))
    def test_plan_release_per_target(self, target):
        """The ephemeral plan asks for a 24.04 host exactly for the two
        noble targets."""
        plan = build_planner.plan_runner({
            "build_job_id": "job-matrix-release",
            "build_target": target,
            "execution_mode": "ephemeral",
        })
        assert plan.os_release == EXPECTED_OS_RELEASE[target]
        assert (plan.os_release == "24.04") == (target in NOBLE_TARGETS)

    @pytest.mark.parametrize(
        "target", sorted(set(EXPECTED_OS_RELEASE) - set(NOBLE_TARGETS)))
    @pytest.mark.parametrize(
        "ubuntu_version", ["22.04", "24.04", ...],
        ids=["ubuntu_version=22.04", "ubuntu_version=24.04",
             "ubuntu_version-absent"])
    def test_other_targets_have_no_release_constraint(
            self, target, ubuntu_version):
        """A dedicated request for a target outside the pair is never
        refused by the capability rule, whatever the server records."""
        arch = "x86_64" if target.startswith("AMD64") else "arm64"
        result = build_domain.validate_build_request(
            _request([target]),
            [_server(arch=arch, ubuntu_version=ubuntu_version)])
        assert result.valid
        assert result.errors == ()
