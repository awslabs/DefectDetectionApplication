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
"""The build entry points of the arm64 NVIDIA target
(``aws.edgeml.dda.LocalServer.arm64Nvidia``; spec: arm64-nvidia-support, tasks
3.1 to 3.4): the argument mapping of ``portal-build.sh`` and of
``gdk-component-build-and-publish.sh``, and the Build_Target mapping of
``scripts/portal-build-agent.sh``.

* ``portal-build.sh`` and ``gdk-component-build-and-publish.sh`` run as they
  are, in a temporary copy of what they read before a build starts: the
  script, ``scripts/s3-bucket-owner-guard.sh`` and the recipes. A stand-in
  ``aws`` answers the credential check and reports no region, and the
  environment holds none, so each script stops at "No AWS region configured",
  after it has printed the component and the recipe it selected and has copied
  that recipe to ``recipe.yaml``. Nothing is built or published.
  ``aarch64 nvidia`` (aliases ``--nvidia`` and ``NVIDIA``) selects the new
  component and its recipe; ``aarch64`` without a target keeps its error; the
  target ``nvidia`` with another architecture is an error, which in
  ``portal-build.sh`` names ``x86_64_nvidia``, the x86 form; every other
  argument maps as before.
* ``scripts/portal-build-agent.sh``: its two ``case "$BUILD_TARGET"`` blocks,
  cut out of the script and run in bash. ``ARM64_NVIDIA`` maps to
  ``aarch64 nvidia`` and needs an arm64 build host; the five other targets map
  as before; any other value exits 64 with a message that lists
  ``ARM64_NVIDIA``. The arguments the agent derives for each target select
  that target's component in ``portal-build.sh``.

Runs under ``--noconftest``.

**Validates: Requirements 4.1, 4.2, 4.3, 4.4, 4.9**
"""
import os
import re
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
PORTAL_BUILD = os.path.join(REPO_ROOT, "portal-build.sh")
GDK_BUILD = os.path.join(REPO_ROOT, "gdk-component-build-and-publish.sh")
AGENT = os.path.join(REPO_ROOT, "scripts", "portal-build-agent.sh")
GUARD = os.path.join(REPO_ROOT, "scripts", "s3-bucket-owner-guard.sh")

PREFIX = "aws.edgeml.dda.LocalServer."
ARM64_NVIDIA = PREFIX + "arm64Nvidia"
ARM64_NVIDIA_RECIPE = "recipe-arm64-nvidia.yaml"

# Variables that must not reach a script from the caller's shell.
_SCRUBBED = (
    "AWS_REGION", "AWS_DEFAULT_REGION", "SKIP_BUILD", "SKIP_PUBLISH", "EVENT_BUS", "BUILD_JOB_ID",
    "ATTEMPT_ID", "BUILD_INFERENCE_UPLOADER", "COMPONENT_VERSION_OVERRIDE", "BUILD_TARGET",
    "ARCH", "JETPACK", "COMPONENT_NAME", "RECIPE_FILE",
)

# Answers the credential check as an account would, and reports no region and
# no exportable credentials. Any other call is a script that went further
# than these tests let it.
_STUB_AWS = r"""#!/bin/sh
printf '%s\n' "$*" >> "$STUB_AWS_LOG"
case "$1 $2" in
    "sts get-caller-identity") echo '{"Account": "123456789012"}'; exit 0 ;;
    "configure export-credentials") exit 0 ;;
    "configure get") exit 0 ;;
esac
echo "stub aws: unexpected call: $*" >&2
exit 97
"""

_STUB_REFUSE = r"""#!/bin/sh
echo "stub $(basename "$0"): must not run in this test: $*" >&2
exit 97
"""


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _write_executable(path, text):
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _env(overrides=None):
    env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED}
    env.update(overrides or {})
    return env


@pytest.fixture
def checkout(tmp_path):
    """What the two scripts read before a build starts."""
    root = tmp_path / "checkout"
    (root / "scripts").mkdir(parents=True)
    (root / "bin").mkdir()
    for script in (PORTAL_BUILD, GDK_BUILD):
        shutil.copy(script, root / os.path.basename(script))
    shutil.copy(GUARD, root / "scripts" / "s3-bucket-owner-guard.sh")
    recipes = sorted(name for name in os.listdir(REPO_ROOT) if re.fullmatch(r"recipe-.+\.yaml", name))
    assert ARM64_NVIDIA_RECIPE in recipes
    for name in recipes:
        shutil.copy(os.path.join(REPO_ROOT, name), root / name)
    _write_executable(root / "bin" / "aws", _STUB_AWS)
    for tool in ("gdk", "docker", "docker-compose"):
        _write_executable(root / "bin" / tool, _STUB_REFUSE)
    return root


class Run:
    def __init__(self, checkout, script, args):
        log = checkout / "aws-calls.log"
        log.write_text("", encoding="utf-8")
        for leftover in ("recipe.yaml", "gdk-config.json"):
            if (checkout / leftover).exists():
                (checkout / leftover).unlink()
        proc = subprocess.run(
            ["bash", os.path.basename(script)] + list(args), cwd=str(checkout),
            capture_output=True, text=True, timeout=120,
            env=_env({"PATH": f"{checkout / 'bin'}{os.pathsep}{os.environ['PATH']}",
                      "STUB_AWS_LOG": str(log)}))
        self.rc = proc.returncode
        self.out = proc.stdout + proc.stderr
        self.lines = self.out.splitlines()
        self.checkout = checkout
        self.aws_calls = log.read_text(encoding="utf-8").splitlines()

    def value(self, label):
        """The value the script printed for ``label``, or None."""
        found = [line[len(label) + 2:] for line in self.lines if line.startswith(label + ": ")]
        assert len(found) <= 1, found
        return found[0] if found else None

    def selected(self):
        return (self.value("Architecture"), self.value("Target"),
                self.value("Component name"), self.value("Recipe file"))

    def assert_stopped_at_the_region(self):
        """The script selected a component, copied its recipe and then stopped
        for want of a region: before gdk-config.json, the build and the
        publish."""
        assert self.rc == 1, self.out
        assert "❌ ERROR: No AWS region configured." in self.lines, self.out
        assert not (self.checkout / "gdk-config.json").exists()
        assert "stub" not in self.out, self.out

    def assert_selected_nothing(self):
        assert self.rc == 1, self.out
        assert self.value("Component name") is None, self.out
        assert not (self.checkout / "recipe.yaml").exists()
        assert not (self.checkout / "gdk-config.json").exists()
        assert "No AWS region configured" not in self.out


# (arguments, architecture, target, component, recipe) for portal-build.sh.
NVIDIA_FORMS = [
    (("aarch64", "nvidia"), "aarch64", "nvidia", ARM64_NVIDIA, ARM64_NVIDIA_RECIPE),
    (("aarch64", "--nvidia"), "aarch64", "nvidia", ARM64_NVIDIA, ARM64_NVIDIA_RECIPE),
    (("NVIDIA", "aarch64"), "aarch64", "nvidia", ARM64_NVIDIA, ARM64_NVIDIA_RECIPE),
    (("arm64", "nvidia"), "aarch64", "nvidia", ARM64_NVIDIA, ARM64_NVIDIA_RECIPE),
]
AARCH64_AS_BEFORE = [
    (("aarch64", "7"), "aarch64", "7", PREFIX + "arm64JP7", "recipe-arm64-jp7.yaml"),
    (("aarch64", "6"), "aarch64", "6", PREFIX + "arm64JP6", "recipe-arm64-jp6.yaml"),
    (("aarch64", "5"), "aarch64", "5", PREFIX + "arm64JP5", "recipe-arm64-jp5.yaml"),
    (("aarch64", "cpu"), "aarch64", "cpu", PREFIX + "arm64", "recipe-arm64.yaml"),
    (("--jp7", "arm64"), "aarch64", "7", PREFIX + "arm64JP7", "recipe-arm64-jp7.yaml"),
]
X86_AS_BEFORE = [
    (("x86_64",), "x86_64", "n/a", PREFIX + "amd64", "recipe-amd64.yaml"),
    (("amd64",), "x86_64", "n/a", PREFIX + "amd64", "recipe-amd64.yaml"),
]
X86_NVIDIA_AS_BEFORE = [
    (("x86_64_nvidia",), "x86_64_nvidia", "n/a", PREFIX + "amd64Nvidia", "recipe-amd64-nvidia.yaml"),
]


def _ids(cases):
    return [" ".join(case[0]) for case in cases]


def _assert_selects(run, architecture, target, component, recipe):
    assert run.selected() == (architecture, target, component, recipe), run.out
    run.assert_stopped_at_the_region()
    assert (run.checkout / "recipe.yaml").read_bytes() == (run.checkout / recipe).read_bytes()


class TestPortalBuild:
    @pytest.mark.parametrize("args, architecture, target, component, recipe", NVIDIA_FORMS, ids=_ids(NVIDIA_FORMS))
    def test_aarch64_nvidia_selects_the_component_and_its_recipe(
            self, checkout, args, architecture, target, component, recipe):
        """**Validates: Requirements 4.1**"""
        _assert_selects(Run(checkout, PORTAL_BUILD, args), architecture, target, component, recipe)

    AS_BEFORE = AARCH64_AS_BEFORE + X86_AS_BEFORE + X86_NVIDIA_AS_BEFORE

    @pytest.mark.parametrize("args, architecture, target, component, recipe", AS_BEFORE, ids=_ids(AS_BEFORE))
    def test_every_other_configuration_maps_as_before(
            self, checkout, args, architecture, target, component, recipe):
        """**Validates: Requirements 4.1, 4.2**"""
        _assert_selects(Run(checkout, PORTAL_BUILD, args), architecture, target, component, recipe)

    def test_aarch64_without_a_target_keeps_its_error_and_lists_nvidia(self, checkout):
        """**Validates: Requirements 4.1, 4.2**"""
        run = Run(checkout, PORTAL_BUILD, ["aarch64"])
        run.assert_selected_nothing()
        assert "ERROR: A target (cpu or JetPack version) is required for aarch64 builds." in run.lines
        assert "Usage: portal-build.sh aarch64 <cpu|5|6|7|nvidia>" in run.lines
        assert "  7   = JetPack 7 (Ubuntu 24.04, L4T r38.x) -> aws.edgeml.dda.LocalServer.arm64JP7" in run.lines
        assert ("  nvidia = NVIDIA GPU, no Jetson Linux (Ubuntu 24.04) -> "
                "aws.edgeml.dda.LocalServer.arm64Nvidia") in run.lines

    @pytest.mark.parametrize("args, architecture", [
        (("x86_64", "nvidia"), "x86_64"),
        (("nvidia", "amd64"), "x86_64"),
        (("x86_64", "--nvidia"), "x86_64"),
        (("x86_64_nvidia", "nvidia"), "x86_64_nvidia"),
    ], ids=lambda value: " ".join(value) if isinstance(value, tuple) else value)
    def test_nvidia_with_another_architecture_is_an_error_that_names_the_x86_form(
            self, checkout, args, architecture):
        """Without the error, `x86_64 nvidia` would build the x86 CPU
        component: the x86 branches do not read the target.

        **Validates: Requirements 4.3**"""
        run = Run(checkout, PORTAL_BUILD, args)
        run.assert_selected_nothing()
        assert f"ERROR: The target 'nvidia' is for aarch64 builds only (architecture: {architecture})." in run.lines
        assert ("  For an x86_64 host with an NVIDIA GPU, use the architecture x86_64_nvidia: "
                "portal-build.sh x86_64_nvidia") in run.lines

    @pytest.mark.parametrize("args, first_line", [
        (("aarch64", "nvidia-gpu"), "Unknown argument: nvidia-gpu"),
        (("aarch64", "4"), "ERROR: JetPack 4 is no longer supported."),
    ], ids=["unknown", "jetpack-4"])
    def test_the_usage_line_lists_nvidia(self, checkout, args, first_line):
        """**Validates: Requirements 4.1**"""
        run = Run(checkout, PORTAL_BUILD, args)
        run.assert_selected_nothing()
        assert first_line in run.lines
        assert "Usage: portal-build.sh [x86_64|x86_64_nvidia|aarch64] [cpu|5|6|7|nvidia]" in run.lines

    def test_the_header_lists_the_configuration(self):
        text = _read(PORTAL_BUILD)
        assert ("#   aarch64 + nvidia -> aws.edgeml.dda.LocalServer.arm64Nvidia  "
                "(Ubuntu 24.04, NVIDIA GPU, no Jetson Linux)") in text
        assert "#   ./portal-build.sh aarch64 nvidia " in text


class TestGdkComponentBuildAndPublish:
    """The interactive script has the parsing and the aarch64 mapping of
    portal-build.sh, and no x86 NVIDIA form.

    **Validates: Requirements 4.9**"""

    SCRIPT = "gdk-component-build-and-publish.sh"

    @pytest.mark.parametrize("args, architecture, target, component, recipe", NVIDIA_FORMS, ids=_ids(NVIDIA_FORMS))
    def test_aarch64_nvidia_selects_the_component_and_its_recipe(
            self, checkout, args, architecture, target, component, recipe):
        _assert_selects(Run(checkout, GDK_BUILD, args), architecture, target, component, recipe)

    AS_BEFORE = AARCH64_AS_BEFORE + X86_AS_BEFORE

    @pytest.mark.parametrize("args, architecture, target, component, recipe", AS_BEFORE, ids=_ids(AS_BEFORE))
    def test_every_other_configuration_maps_as_before(
            self, checkout, args, architecture, target, component, recipe):
        _assert_selects(Run(checkout, GDK_BUILD, args), architecture, target, component, recipe)

    def test_aarch64_without_a_target_keeps_its_error_and_lists_nvidia(self, checkout):
        run = Run(checkout, GDK_BUILD, ["aarch64"])
        run.assert_selected_nothing()
        assert "ERROR: A target (cpu or JetPack version) is required for aarch64 builds." in run.lines
        assert f"Usage: {self.SCRIPT} aarch64 <cpu|5|6|7|nvidia>" in run.lines
        assert ("  nvidia = NVIDIA GPU, no Jetson Linux (Ubuntu 24.04) -> "
                "aws.edgeml.dda.LocalServer.arm64Nvidia") in run.lines

    @pytest.mark.parametrize("args", [("x86_64", "nvidia"), ("NVIDIA", "amd64")], ids=" ".join)
    def test_nvidia_with_another_architecture_is_an_error(self, checkout, args):
        run = Run(checkout, GDK_BUILD, args)
        run.assert_selected_nothing()
        assert "ERROR: The target 'nvidia' is for aarch64 builds only (architecture: x86_64)." in run.lines
        assert f"Usage: {self.SCRIPT} [x86_64|aarch64] [cpu|5|6|7|nvidia]" in run.lines

    def test_it_still_has_no_x86_nvidia_form(self, checkout):
        run = Run(checkout, GDK_BUILD, ["x86_64_nvidia"])
        run.assert_selected_nothing()
        assert "Unknown argument: x86_64_nvidia" in run.lines
        assert f"Usage: {self.SCRIPT} [x86_64|aarch64] [cpu|5|6|7|nvidia]" in run.lines


# ── scripts/portal-build-agent.sh ────────────────────────────────────────────

TARGET_MAPPING_START = "# ── Validate the Build_Target and map it to portal-build.sh arguments"
TARGET_MAPPING_END = "# ── Step 1.5"
ARCH_CHECK_START = '    MACHINE_ARCH="$(uname -m)"\n'
ARCH_CHECK_END = "    # Writable lock and log locations."

# Build_Target -> (portal-build.sh arguments, component, the build host's machine architecture)
TARGETS = {
    "JP5": ("aarch64 5", PREFIX + "arm64JP5", "aarch64"),
    "JP6": ("aarch64 6", PREFIX + "arm64JP6", "aarch64"),
    "JP7": ("aarch64 7", PREFIX + "arm64JP7", "aarch64"),
    "ARM64_NVIDIA": ("aarch64 nvidia", ARM64_NVIDIA, "aarch64"),
    "AMD64": ("x86_64", PREFIX + "amd64", "x86_64"),
    "AMD64_NVIDIA": ("x86_64_nvidia", PREFIX + "amd64Nvidia", "x86_64"),
}
SUPPORTED = "(supported: JP5, JP6, JP7, ARM64_NVIDIA, AMD64, AMD64_NVIDIA)"


def _agent_block(start_marker, end_marker):
    text = _read(AGENT)
    start = text.index(start_marker)
    return text[start:text.index(end_marker, start)]


def map_target(build_target):
    """Run the agent's Build_Target mapping; returns (rc, stdout, stderr)."""
    script = ('emit_failed() { echo "emit_failed|$1|$2"; }\n'
              + _agent_block(TARGET_MAPPING_START, TARGET_MAPPING_END)
              + '\necho "BUILD_ARGS=${BUILD_ARGS[*]}"\n')
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60,
                          env=_env({"BUILD_TARGET": build_target}))
    return proc.returncode, proc.stdout, proc.stderr


def arch_failures(build_target, machine_arch):
    """Run the agent's preflight architecture check for a build host of
    ``machine_arch``; returns what it adds to PREFLIGHT_FAILURES."""
    script = (f'PREFLIGHT_FAILURES=""\nMACHINE_ARCH="{machine_arch}"\n'
              + _agent_block(ARCH_CHECK_START, ARCH_CHECK_END).split("\n", 1)[1]
              + '\necho "failures=[$PREFLIGHT_FAILURES]"\n')
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60,
                          env=_env({"BUILD_TARGET": build_target}))
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


class TestBuildAgent:
    @pytest.mark.parametrize("build_target", sorted(TARGETS))
    def test_each_target_maps_to_its_arguments(self, build_target):
        """**Validates: Requirements 4.4**"""
        assert map_target(build_target) == (0, f"BUILD_ARGS={TARGETS[build_target][0]}\n", "")

    @pytest.mark.parametrize("build_target", ["ARM64", "arm64_nvidia", "ARM64_NVIDIA_JP7", "NVIDIA", "JP4", ""])
    def test_another_target_exits_64_and_the_message_lists_arm64_nvidia(self, build_target):
        """**Validates: Requirements 4.4**"""
        rc, out, err = map_target(build_target)
        assert rc == 64
        assert err == f"ERROR: unsupported BUILD_TARGET '{build_target}' {SUPPORTED}\n"
        assert out == f"emit_failed|building|Unsupported BUILD_TARGET '{build_target}' {SUPPORTED}\n"

    @pytest.mark.parametrize("build_target", sorted(TARGETS))
    def test_each_target_needs_its_machine_architecture(self, build_target):
        """ARM64_NVIDIA builds on an arm64 host, as the JetPack targets do."""
        required = TARGETS[build_target][2]
        other = "x86_64" if required == "aarch64" else "aarch64"
        assert arch_failures(build_target, required) == "failures=[]"
        assert arch_failures(build_target, other) == "failures=[ arch_mismatch]"

    @pytest.mark.parametrize("build_target", sorted(TARGETS))
    def test_the_agents_arguments_select_the_targets_component(self, checkout, build_target):
        """The agent hands its arguments to portal-build.sh.

        **Validates: Requirements 4.1, 4.4**"""
        rc, out, err = map_target(build_target)
        assert rc == 0 and out.startswith("BUILD_ARGS="), (rc, out, err)
        arguments = out[len("BUILD_ARGS="):].split()
        run = Run(checkout, PORTAL_BUILD, arguments)
        assert run.value("Component name") == TARGETS[build_target][1], run.out
        run.assert_stopped_at_the_region()

    def test_the_header_and_the_usage_line_list_the_target(self):
        text = _read(AGENT)
        assert "#        ARM64_NVIDIA → aarch64 nvidia  (aws.edgeml.dda.LocalServer.arm64Nvidia)" in text
        assert "[BUILD_TARGET=<JP5|JP6|JP7|ARM64_NVIDIA|AMD64|AMD64_NVIDIA>]" in text
