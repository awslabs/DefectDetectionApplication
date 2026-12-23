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
"""The GPU onnxruntime of the arm64 NVIDIA target
(``aws.edgeml.dda.LocalServer.arm64Nvidia``; spec: arm64-nvidia-support, tasks
2.3 to 2.5).

The target builds from the JetPack 7 image inputs with GPU code for its own
compute capabilities, so it has an onnxruntime wheel line of its own,
``arm64nvidia``: the manifest ``scripts/onnxruntime-wheels-arm64nvidia.manifest``
and the bucket key ``onnxruntime-wheels/arm64nvidia/<file>``. Nothing under
``src/backend/edge_ml1_p_camera_management/`` changes for it: the reader
``onnxruntime_wheel_manifest.sh`` already takes the manifest's path from
``ORT_MANIFEST_FILE``.

What is checked here:

* the target's manifest: one row for line 7 with the version, the wheel name
  and the release commit of row 7 of the JetPack manifest and a digest of its
  own;
* the unchanged reader: the target's row with ``ORT_MANIFEST_FILE`` set,
  JetPack 7's without, and a file of the wheel's name with other bytes
  refused under both;
* ``build-custom.sh``: three blocks cut out of the real script and run in a
  temporary tree with stubs of ``aws`` and ``docker-compose`` on PATH, with
  the real derivation helper deriving the target from the component name.
  The start of the script: the target keeps the build host's Ubuntu release
  and is logged with the other flags. The staged-wheel block: the target
  reads its own manifest, looks for the wheel under its own key and stages the
  manifest for the image build. The image build command: the target passes
  its CUDA architectures, its wheel line and its compute capabilities. Every
  other target keeps its release, its manifest, its key and its build
  arguments.

No image is built and no AWS call is made. Runs under ``--noconftest``.

**Validates: Requirements 1.4, 2.1, 2.3, 2.4, 2.7, 13.1**
"""
import hashlib
import os
import re
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
MGMT_REL = os.path.join("src", "backend", "edge_ml1_p_camera_management")
MGMT = os.path.join(REPO_ROOT, MGMT_REL)
JETPACK_MANIFEST = os.path.join(MGMT, "onnxruntime-wheels.manifest")
READER = os.path.join(MGMT, "onnxruntime_wheel_manifest.sh")
SCRIPTS = os.path.join(REPO_ROOT, "scripts")
TARGET_MANIFEST_NAME = "onnxruntime-wheels-arm64nvidia.manifest"
TARGET_MANIFEST = os.path.join(SCRIPTS, TARGET_MANIFEST_NAME)
BUILD_CUSTOM = os.path.join(REPO_ROOT, "build-custom.sh")

TARGET = "aws.edgeml.dda.LocalServer.arm64Nvidia"
JP7 = "aws.edgeml.dda.LocalServer.arm64JP7"
WHEEL_LINE = "arm64nvidia"
# The wheel of both lines: one onnxruntime release, two builds of it.
WHEEL = "onnxruntime_gpu-1.23.2-cp311-cp311-linux_aarch64.whl"

ACCOUNT = "123456789012"
REGION = "us-east-1"
BUCKET = f"dda-component-{REGION}-{ACCOUNT}"
STAGED_REL = os.path.join(MGMT_REL, "onnxruntime-wheels")

# Variables that must not reach a case from the caller's shell.
_SCRUBBED = (
    "ORT_MANIFEST_FILE", "ORT_STAGED_WHEEL", "ONNXRUNTIME_GPU", "ORT_CUDA_ARCHITECTURES",
    "VLLM_CUDA_ARCHITECTURES", "ORT_WHEEL_LINE", "ARM64_NVIDIA_COMPUTE_CAPS", "JETPACK_ARG",
    "BACKEND_DOCKERFILE", "IS_JP5", "IS_JP6", "IS_JP7", "IS_ARM64_NVIDIA", "IS_X86_NVIDIA",
    "AWS_REGION", "AWS_DEFAULT_REGION", "DDA_COMPONENT_BUCKET_PREFIX", "DOCKER_BUILD_CACHE_ARGS",
)


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _env(overrides=None):
    env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED}
    env.update(overrides or {})
    return env


def manifest_rows(path):
    """The data rows of a wheel manifest, in file order."""
    rows = []
    for line in _read(path).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split()
        assert len(parts) == 5, f"manifest row must have 5 columns: {line!r}"
        rows.append({"line": parts[0], "version": parts[1], "wheel": parts[2],
                     "sha256": parts[3], "commit": parts[4]})
    return rows


def jetpack_row(line):
    rows = [row for row in manifest_rows(JETPACK_MANIFEST) if row["line"] == line]
    assert len(rows) == 1, rows
    return rows[0]


def reader(snippet, manifest=None):
    """Run ``snippet`` in bash with the unchanged reader sourced, with
    ``ORT_MANIFEST_FILE`` set to ``manifest`` or not set at all; returns
    (rc, stdout, stderr)."""
    env = _env({"ORT_MANIFEST_FILE": manifest} if manifest else None)
    proc = subprocess.run(["bash", "-c", f'. "{READER}"\n{snippet}'],
                          capture_output=True, text=True, env=env, timeout=120)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


class TestTargetManifest:
    def test_one_row_for_line_7_with_the_jetpack_7_release_and_its_own_digest(self):
        """**Validates: Requirements 2.4**"""
        rows = manifest_rows(TARGET_MANIFEST)
        assert len(rows) == 1, rows
        row, jp7 = rows[0], jetpack_row("7")
        # The unchanged scripts find a row by the JetPack line they build with,
        # and the target builds with JETPACK_ARG=7 and JETPACK_MAJOR=7.
        assert row["line"] == "7"
        assert (row["version"], row["wheel"], row["commit"]) == (jp7["version"], jp7["wheel"], jp7["commit"])
        assert row["wheel"] == WHEEL
        assert re.fullmatch(r"[0-9a-f]{64}", row["sha256"]), row["sha256"]
        assert row["sha256"] != jp7["sha256"], "the target's wheel is another build than JetPack 7's"
        assert row["sha256"] not in {r["sha256"] for r in manifest_rows(JETPACK_MANIFEST)}

    def test_the_header_names_the_line_its_key_and_the_state_of_the_row(self):
        text = _read(TARGET_MANIFEST)
        assert f'the wheel line "{WHEEL_LINE}"' in text
        assert f"onnxruntime-wheels/{WHEEL_LINE}/<file>" in text
        assert "ORT_MANIFEST_FILE" in text
        assert "No published image has shipped this wheel yet." in text
        assert 'README.md "ONNX Runtime wheels for the Jetson images"' in text

    def test_the_manifest_is_not_beside_the_jetpack_manifest(self):
        """A file under edge_ml1_p_camera_management is part of every backend
        image's build context: adding one there reruns the installs of every
        target at its next build.

        **Validates: Requirements 13.1**"""
        assert os.path.isfile(TARGET_MANIFEST)
        assert not os.path.exists(os.path.join(MGMT, TARGET_MANIFEST_NAME))


class TestReaderSelection:
    def test_the_targets_row_with_the_variable_and_jetpack_7s_without(self):
        """**Validates: Requirements 2.4, 2.7**"""
        target, jp7 = manifest_rows(TARGET_MANIFEST)[0], jetpack_row("7")
        fields = ('echo "$(ort_manifest_version 7)|$(ort_manifest_wheel_name 7)|'
                  '$(ort_manifest_sha256 7)|$(ort_manifest_commit 7)"')
        rc, out, err = reader(fields, TARGET_MANIFEST)
        assert (rc, out) == (0, f"{target['version']}|{target['wheel']}|{target['sha256']}|{target['commit']}"), err
        rc, out, err = reader(fields)
        assert (rc, out) == (0, f"{jp7['version']}|{jp7['wheel']}|{jp7['sha256']}|{jp7['commit']}"), err

    def test_the_targets_manifest_has_no_row_for_another_line(self):
        for line in ("5", "6", WHEEL_LINE):
            rc, out, _ = reader(f'ort_manifest_version "{line}"; echo rc=$?', TARGET_MANIFEST)
            assert out == "rc=1", (line, out)

    def test_other_bytes_under_the_wheels_name_are_refused_under_both(self, tmp_path):
        """**Validates: Requirements 2.4**"""
        fake = tmp_path / WHEEL
        fake.write_bytes(b"\x00" * 16)
        target, jp7 = manifest_rows(TARGET_MANIFEST)[0], jetpack_row("7")
        rc, out, err = reader(f'ort_manifest_verify "{fake}" 7; echo rc=$?', TARGET_MANIFEST)
        assert out == "rc=2" and "sha256 mismatch" in err and target["sha256"] in err, (out, err)
        rc, out, err = reader(f'ort_manifest_verify "{fake}" 7; echo rc=$?')
        assert out == "rc=2" and "sha256 mismatch" in err and jp7["sha256"] in err, (out, err)


# ── build-custom.sh, run in a temporary tree ─────────────────────────────────

DERIVATION_START = '. "$(dirname "$0")/scripts/build-target-derivation.sh"'
DERIVATION_END = "# copy recipe to greengrass-build"
STAGING_START = "# ── Staged GPU onnxruntime wheel (JP5/JP6/JP7)"
COMPOSE_START = 'echo "Building docker-compose images from'
COMPOSE_END = "# ── Run backend unit tests inside the freshly built flask-app image"

# Records each call as one line of tab-separated arguments, and answers as the
# AWS CLI would for an account that owns the component bucket. STUB_AWS_OBJECT
# is the file the bucket holds under the requested key (empty: no object).
_STUB_AWS = r"""#!/bin/sh
{ printf '%s\t' "$@"; printf '\n'; } >> "$STUB_AWS_LOG"
case "$1 $2" in
    "configure get") exit 0 ;;
    "sts get-caller-identity") [ -z "$STUB_AWS_ACCOUNT" ] || printf '%s\n' "$STUB_AWS_ACCOUNT"; exit 0 ;;
    "s3api head-bucket") exit 0 ;;
    "s3api head-object") [ -n "$STUB_AWS_OBJECT" ]; exit $? ;;
    "s3api get-object") for last; do :; done; cp "$STUB_AWS_OBJECT" "$last"; exit $? ;;
esac
echo "stub aws: unexpected call: $*" >&2
exit 97
"""

_STUB_DOCKER_COMPOSE = r"""#!/bin/sh
printf '%s\n' "$@" > "$STUB_COMPOSE_LOG"
"""

# What build-custom.sh does before the block under test: derive the target
# from the component name with the real helper, then work in src/.
_DRIVER_HEAD = r"""set -e
set -o pipefail
cd "$TREE"
. scripts/build-target-derivation.sh
derive_build_target "$COMPONENT_NAME"
resolve_onnxruntime_gpu
cd src
"""


def _build_custom_block(start_marker, end_marker):
    text = _read(BUILD_CUSTOM)
    start = text.index(start_marker)
    return text[start:text.index(end_marker, start)]


def _write_executable(path, text):
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def tree(tmp_path):
    """A checkout reduced to what the two blocks read: the derivation helper,
    the bucket guard and the target's manifest in scripts/, the reader and the
    JetPack manifest in src/backend/edge_ml1_p_camera_management/, and the
    stubs in bin/."""
    root = tmp_path / "checkout"
    (root / "scripts").mkdir(parents=True)
    (root / MGMT_REL).mkdir(parents=True)
    (root / "bin").mkdir()
    for name in ("build-target-derivation.sh", "s3-bucket-owner-guard.sh", TARGET_MANIFEST_NAME):
        shutil.copy(os.path.join(SCRIPTS, name), root / "scripts" / name)
    for name in ("onnxruntime_wheel_manifest.sh", "onnxruntime-wheels.manifest"):
        shutil.copy(os.path.join(MGMT, name), root / MGMT_REL / name)
    _write_executable(root / "bin" / "aws", _STUB_AWS)
    _write_executable(root / "bin" / "docker-compose", _STUB_DOCKER_COMPOSE)
    return root


def _run(tree, component, body, env=None, head=_DRIVER_HEAD):
    """Run ``head`` (by default the derivation of ``component``) and then
    ``body`` in bash, in the tree; returns (rc, output, aws calls)."""
    driver = tree / "driver.sh"
    driver.write_text(head + body, encoding="utf-8")
    log = tree / "aws-calls.log"
    log.write_text("", encoding="utf-8")
    full_env = _env({
        "PATH": f"{tree / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "TREE": str(tree),
        "COMPONENT_NAME": component,
        "AWS_REGION": REGION,
        "STUB_AWS_LOG": str(log),
        "STUB_AWS_ACCOUNT": ACCOUNT,
        "STUB_AWS_OBJECT": "",
        "STUB_COMPOSE_LOG": str(tree / "compose-args.log"),
    })
    full_env.update(env or {})
    proc = subprocess.run(["bash", str(driver)], capture_output=True, text=True,
                          env=full_env, timeout=120)
    calls = [line.rstrip("\t").split("\t") for line in log.read_text(encoding="utf-8").splitlines()]
    return proc.returncode, proc.stdout + proc.stderr, calls


def stage(tree, component, env=None):
    """Run the staged-wheel block of build-custom.sh for ``component``."""
    body = (_build_custom_block(STAGING_START, COMPOSE_START)
            + '\necho "STAGING DONE manifest=${ORT_MANIFEST_FILE:-}"\n')
    return _run(tree, component, body, env)


def staged_files(tree):
    staged = tree / STAGED_REL
    return sorted(p.name for p in staged.iterdir()) if staged.is_dir() else None


def s3api(calls, operation):
    return [call for call in calls if call[:2] == ["s3api", operation]]


def option(call, name):
    return call[call.index(name) + 1]


class TestBuildCustomTargetAndRelease:
    """The start of build-custom.sh: the derivation, the Ubuntu release of the
    image and the lines that log the target, on an aarch64 build host that
    runs Ubuntu 24.04."""

    def target_block(self, tree, component):
        head = ('set -e\nset -o pipefail\ncd "$TREE"\n'
                'ARCHITECTURE=aarch64\nIMAGE_VER=24.04\nPYTHON_VERSION=3.11\n')
        body = _build_custom_block(DERIVATION_START, DERIVATION_END)
        rc, out, _calls = _run(tree, component, body, head=head)
        assert rc == 0, out
        return out.splitlines()

    def test_the_target_keeps_the_build_hosts_release_and_logs_its_flag(self, tree):
        """**Validates: Requirements 1.4, 2.3**"""
        lines = self.target_block(tree, TARGET)
        assert "Ubuntu version: 24.04" in lines
        at = lines.index("JetPack 7: 0")
        assert lines[at + 1:at + 4] == [
            "arm64 NVIDIA: 1",
            "arm64 NVIDIA compute capabilities: 12.1 "
            "(onnxruntime CUDA architectures: 121, vLLM CUDA architectures: 12.1)",
            "x86 NVIDIA: 0",
        ]

    @pytest.mark.parametrize("component, release, flags", [
        ("aws.edgeml.dda.LocalServer.arm64JP5", "24.04", ["JetPack 5: 1", "JetPack 6: 0", "JetPack 7: 0"]),
        ("aws.edgeml.dda.LocalServer.arm64JP6", "24.04", ["JetPack 5: 0", "JetPack 6: 1", "JetPack 7: 0"]),
        (JP7, "24.04", ["JetPack 5: 0", "JetPack 6: 0", "JetPack 7: 1"]),
        # the generic arm64 CPU image is Ubuntu 22.04 whatever the host runs
        ("aws.edgeml.dda.LocalServer.arm64", "22.04", ["JetPack 5: 0", "JetPack 6: 0", "JetPack 7: 0"]),
    ])
    def test_every_other_aarch64_target_keeps_its_release_and_its_lines(self, tree, component, release, flags):
        """**Validates: Requirements 2.3, 13.1**"""
        lines = self.target_block(tree, component)
        assert f"Ubuntu version: {release}" in lines
        at = lines.index(flags[0])
        assert lines[at:at + 5] == flags + ["arm64 NVIDIA: 0", "x86 NVIDIA: 0"]
        assert not any(line.startswith("arm64 NVIDIA compute capabilities") for line in lines)


class TestBuildCustomStagedWheel:
    def test_jetpack_7_looks_under_its_key_and_stages_no_manifest(self, tree):
        """**Validates: Requirements 2.7**"""
        rc, out, calls = stage(tree, JP7)
        assert rc == 0, out
        (head,) = s3api(calls, "head-object")
        assert option(head, "--key") == f"onnxruntime-wheels/{WHEEL}"
        assert option(head, "--bucket") == BUCKET
        assert f"s3://{BUCKET}/onnxruntime-wheels/{WHEEL} absent; the image build compiles onnxruntime from source." in out
        assert staged_files(tree) is None
        assert out.rstrip().endswith(
            f"STAGING DONE manifest={tree / MGMT_REL / 'onnxruntime-wheels.manifest'}")

    def test_the_target_looks_under_its_own_key_and_stages_its_manifest(self, tree):
        """**Validates: Requirements 2.4**"""
        rc, out, calls = stage(tree, TARGET)
        assert rc == 0, out
        (head,) = s3api(calls, "head-object")
        assert option(head, "--key") == f"onnxruntime-wheels/{WHEEL_LINE}/{WHEEL}"
        assert option(head, "--bucket") == BUCKET
        assert f"s3://{BUCKET}/onnxruntime-wheels/{WHEEL_LINE}/{WHEEL} absent; the image build compiles onnxruntime from source." in out
        # The image build reads the release to compile from the staged copy.
        assert staged_files(tree) == [TARGET_MANIFEST_NAME]
        assert _read(tree / STAGED_REL / TARGET_MANIFEST_NAME) == _read(TARGET_MANIFEST)
        assert out.rstrip().endswith(f"STAGING DONE manifest={tree / 'scripts' / TARGET_MANIFEST_NAME}")

    @pytest.mark.parametrize("component, line", [
        ("aws.edgeml.dda.LocalServer.arm64JP5", "5"),
        ("aws.edgeml.dda.LocalServer.arm64JP6", "6"),
        (JP7, "7"),
    ])
    def test_the_jetpack_lines_keep_their_keys(self, tree, component, line):
        """**Validates: Requirements 2.7, 13.1**"""
        rc, out, calls = stage(tree, component)
        assert rc == 0, out
        assert [option(c, "--key") for c in s3api(calls, "head-object")] == [
            f"onnxruntime-wheels/{jetpack_row(line)['wheel']}"]
        assert staged_files(tree) is None

    @pytest.mark.parametrize("component", [
        "aws.edgeml.dda.LocalServer.amd64Nvidia",
        "aws.edgeml.dda.LocalServer.amd64",
        "aws.edgeml.dda.LocalServer.arm64",
    ])
    def test_targets_without_a_staged_wheel_make_no_call(self, tree, component):
        """**Validates: Requirements 13.1**"""
        rc, out, calls = stage(tree, component)
        assert rc == 0, out
        assert calls == [] and staged_files(tree) is None
        assert out.rstrip().endswith("STAGING DONE manifest=")

    def test_every_s3_read_asserts_the_bucket_owner(self, tree, tmp_path):
        wheel = tmp_path / "object"
        wheel.write_bytes(b"other bytes\n")
        _rc, _out, calls = stage(tree, TARGET, {"STUB_AWS_OBJECT": str(wheel)})
        reads = [c for c in calls if c[0] == "s3api"]
        assert [c[1] for c in reads] == ["head-bucket", "head-object", "get-object"]
        assert all(option(c, "--expected-bucket-owner") == ACCOUNT for c in reads), reads

    def test_a_downloaded_wheel_with_another_digest_stops_the_build(self, tree, tmp_path):
        """**Validates: Requirements 2.4**"""
        wheel = tmp_path / "object"
        wheel.write_bytes(b"not the wheel the manifest lists\n")
        rc, out, calls = stage(tree, TARGET, {"STUB_AWS_OBJECT": str(wheel)})
        assert rc == 1, out
        (get,) = s3api(calls, "get-object")
        assert option(get, "--key") == f"onnxruntime-wheels/{WHEEL_LINE}/{WHEEL}"
        assert f"ERROR: the downloaded onnxruntime wheel does not match {TARGET_MANIFEST_NAME}; aborting build." in out
        assert "STAGING DONE" not in out

    def test_jetpack_7_still_stops_on_another_digest_with_its_message(self, tree, tmp_path):
        """**Validates: Requirements 2.7**"""
        wheel = tmp_path / "object"
        wheel.write_bytes(b"not the wheel the manifest lists\n")
        rc, out, calls = stage(tree, JP7, {"STUB_AWS_OBJECT": str(wheel)})
        assert rc == 1, out
        (get,) = s3api(calls, "get-object")
        assert option(get, "--key") == f"onnxruntime-wheels/{WHEEL}"
        assert "ERROR: the downloaded onnxruntime wheel does not match onnxruntime-wheels.manifest; aborting build." in out

    def test_each_line_verifies_a_download_against_its_own_manifest(self, tree, tmp_path):
        """The tree's copy of the target's manifest lists the digest of a
        stand-in wheel. The target stages it. JetPack 7, whose manifest lists
        another digest for the same file name, refuses the same bytes.

        **Validates: Requirements 2.4, 2.7**"""
        wheel = tmp_path / "object"
        wheel.write_bytes(b"a stand-in for the wheel built for the target\n")
        manifest = tree / "scripts" / TARGET_MANIFEST_NAME
        listed = manifest_rows(TARGET_MANIFEST)[0]["sha256"]
        manifest.write_text(_read(manifest).replace(listed, _sha256(wheel)), encoding="utf-8")

        rc, out, _calls = stage(tree, TARGET, {"STUB_AWS_OBJECT": str(wheel)})
        assert rc == 0, out
        assert (f"Staged onnxruntime wheel: {WHEEL} verified against {TARGET_MANIFEST_NAME}; "
                "the image build installs it instead of compiling.") in out
        assert staged_files(tree) == sorted([WHEEL, TARGET_MANIFEST_NAME])
        assert _sha256(tree / STAGED_REL / WHEEL) == _sha256(wheel)

        rc, out, _calls = stage(tree, JP7, {"STUB_AWS_OBJECT": str(wheel)})
        assert rc == 1, out
        assert "does not match onnxruntime-wheels.manifest; aborting build." in out

    def test_what_the_target_staged_does_not_reach_the_next_jetpack_7_build(self, tree, tmp_path):
        """Both wheels have one file name. The block clears the staged
        directory first, so a JetPack 7 build that follows a build of the
        target on the same host finds neither the target's wheel nor its
        manifest.

        **Validates: Requirements 2.7**"""
        staged = tree / STAGED_REL
        staged.mkdir()
        (staged / WHEEL).write_bytes(b"the target's wheel\n")
        shutil.copy(TARGET_MANIFEST, staged / TARGET_MANIFEST_NAME)
        rc, out, _calls = stage(tree, JP7)
        assert rc == 0, out
        assert staged_files(tree) is None

    def test_without_staging_the_target_still_stages_its_manifest(self, tree):
        """ORT_STAGED_WHEEL=0 downloads nothing. The source build in the image
        still needs the manifest: it names the release to compile.

        **Validates: Requirements 2.4**"""
        rc, out, calls = stage(tree, TARGET, {"ORT_STAGED_WHEEL": "0"})
        assert rc == 0, out
        assert calls == []
        assert staged_files(tree) == [TARGET_MANIFEST_NAME]

    def test_without_credentials_the_target_still_stages_its_manifest(self, tree):
        rc, out, calls = stage(tree, TARGET, {"STUB_AWS_ACCOUNT": ""})
        assert rc == 0, out
        assert [c for c in calls if c[0] == "s3api"] == []
        assert "no AWS region/account resolved; the image build compiles onnxruntime from source." in out
        assert staged_files(tree) == [TARGET_MANIFEST_NAME]

    def test_the_cpu_opt_out_stages_nothing(self, tree):
        """**Validates: Requirements 2.4**"""
        rc, out, calls = stage(tree, TARGET, {"ONNXRUNTIME_GPU": "0"})
        assert rc == 0, out
        assert calls == [] and staged_files(tree) is None

    def test_a_missing_manifest_stops_the_build_of_the_target(self, tree):
        (tree / "scripts" / TARGET_MANIFEST_NAME).unlink()
        rc, out, calls = stage(tree, TARGET)
        assert rc == 1, out
        assert (f"ERROR: {tree / 'scripts' / TARGET_MANIFEST_NAME}, the onnxruntime wheel manifest "
                f"of the line '{WHEEL_LINE}', is missing") in out
        assert calls == [] and staged_files(tree) is None
        # No other target reads that file.
        rc, out, _calls = stage(tree, JP7)
        assert rc == 0, out


class TestBuildCustomImageBuildArguments:
    """The aarch64 ``docker-compose ... build`` command of build-custom.sh."""

    COMMON = ["--profile", "tegra", "--profile", "generic", "-f", "docker-compose.yaml", "build",
              "--build-arg", "OS=24.04", "--build-arg", "PYTHON_VERSION=3.11"]

    def compose_arguments(self, tree, component, env=None):
        body = ('ARCHITECTURE=aarch64\nIMAGE_VER=24.04\nBACKEND_PYTHON_VERSION=3.11\n'
                'DOCKER_BUILD_CACHE_ARGS=""\n'
                + _build_custom_block(COMPOSE_START, COMPOSE_END))
        rc, out, _calls = _run(tree, component, body, env)
        assert rc == 0, out
        return (tree / "compose-args.log").read_text(encoding="utf-8").splitlines()

    def test_the_target_passes_its_architectures_its_line_and_its_capabilities(self, tree):
        """**Validates: Requirements 2.1, 2.4, 2.8**"""
        assert self.compose_arguments(tree, TARGET) == self.COMMON + [
            "--build-arg", "ONNXRUNTIME_GPU=1",
            "--build-arg", "ORT_CUDA_ARCHITECTURES=121",
            "--build-arg", "VLLM_CUDA_ARCHITECTURES=12.1",
            "--build-arg", f"ORT_WHEEL_LINE={WHEEL_LINE}",
            "--build-arg", "ARM64_NVIDIA_COMPUTE_CAPS=12.1",
        ]

    @pytest.mark.parametrize("component, onnxruntime_gpu", [
        ("aws.edgeml.dda.LocalServer.arm64JP5", "1"),
        ("aws.edgeml.dda.LocalServer.arm64JP6", "1"),
        (JP7, "1"),
        ("aws.edgeml.dda.LocalServer.arm64", "0"),
    ])
    def test_every_other_target_passes_the_arguments_it_did(self, tree, component, onnxruntime_gpu):
        """No value of the caller's environment adds one.

        **Validates: Requirements 2.7, 13.1**"""
        inherited = {"ORT_CUDA_ARCHITECTURES": "999", "VLLM_CUDA_ARCHITECTURES": "9.9",
                     "ORT_WHEEL_LINE": "bogus", "ARM64_NVIDIA_COMPUTE_CAPS": "9.9"}
        expected = self.COMMON + ["--build-arg", f"ONNXRUNTIME_GPU={onnxruntime_gpu}"]
        assert self.compose_arguments(tree, component) == expected
        assert self.compose_arguments(tree, component, inherited) == expected
