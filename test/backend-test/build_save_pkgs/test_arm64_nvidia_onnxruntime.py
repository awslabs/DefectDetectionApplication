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
"""The GPU code of the arm64 NVIDIA target
(``aws.edgeml.dda.LocalServer.arm64Nvidia``; spec: arm64-nvidia-support, tasks
2.3 to 2.5): its onnxruntime wheel line, the CUDA architectures of its
onnxruntime and vLLM builds, and the image build's two GPU code gates.

The target builds from the JetPack 7 image inputs with GPU code for its own
compute capabilities, so it has an onnxruntime wheel line of its own,
``arm64nvidia``: the manifest ``scripts/onnxruntime-wheels-arm64nvidia.manifest``
and the bucket key ``onnxruntime-wheels/arm64nvidia/<file>``. Nothing under
``src/backend/edge_ml1_p_camera_management/`` changes for it: the reader
``onnxruntime_wheel_manifest.sh`` already takes the manifest's path from
``ORT_MANIFEST_FILE``, and the two install scripts already take the
architectures from ``CUDA_ARCHITECTURES``.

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
  arguments;
* ``src/backend/Dockerfile.jp7``: four ``RUN`` instructions taken from the real
  file and run under ``sh``, as Docker runs them, in a temporary directory.
  The two install steps run the head of the real install script (up to where
  it has settled its inputs): with the arguments empty, as for JetPack 7, the
  onnxruntime build takes 110 and the JetPack manifest and the vLLM build
  takes 11.0, as before; for the target they take 121, the staged manifest
  and 12.1. The two GPU code gates run with a stand-in for ``cuobjdump``: for
  each supported compute capability M.m a library passes when its compiled
  GPU code names sm_M<n> with n from 0 to m and no letter suffix. PTX is not
  asked for, the flash-attention extensions of vLLM are not inspected, and an
  empty list of capabilities skips both gates.

No image is built and no AWS call is made. Runs under ``--noconftest``.

**Validates: Requirements 1.4, 2.1, 2.3, 2.4, 2.6, 2.7, 2.8, 13.1**
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys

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
DOCKERFILE_JP7 = os.path.join(REPO_ROOT, "src", "backend", "Dockerfile.jp7")
INSTALL_ORT = os.path.join(MGMT, "install_onnxruntime_gpu.sh")
INSTALL_VLLM = os.path.join(MGMT, "install_vllm_gpu.sh")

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
    "CUDA_ARCHITECTURES", "JETPACK_MAJOR", "ONNXRUNTIME_SPEC", "VLLM_ENABLE", "VLLM_VERSION",
    "CUOBJDUMP", "CUDA_HOME", "PYBIN", "PYTHONPATH",
    # A shell works out its own PWD when it inherits none, as in an image build.
    "PWD", "OLDPWD",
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


# ── src/backend/Dockerfile.jp7: its RUN instructions, run under sh ───────────

ORT_GPU_LIB = "libonnxruntime_providers_cuda.so"


def dockerfile_instructions():
    """The instructions of Dockerfile.jp7 in file order: comment and empty
    lines dropped, a line that ends in a backslash joined with the next."""
    instructions, buf = [], None
    for line in _read(DOCKERFILE_JP7).splitlines():
        if buf is None and (not line.strip() or line.lstrip().startswith("#")):
            continue
        buf = line if buf is None else buf + "\n" + line
        if line.rstrip().endswith("\\"):
            continue
        instructions.append(buf)
        buf = None
    assert buf is None, "the last instruction ends in a backslash"
    return instructions


def the_run(*needles):
    """The one RUN instruction of Dockerfile.jp7 that holds every needle."""
    found = [ins for ins in dockerfile_instructions()
             if ins.startswith("RUN ") and all(needle in ins for needle in needles)]
    assert len(found) == 1, f"expected one RUN with {needles}, found {len(found)}"
    return found[0]


def ort_install_run():
    return the_run("install_onnxruntime_gpu.sh")


def vllm_install_run():
    return the_run("install_vllm_gpu.sh")


def ort_gate_run():
    return the_run("--list-elf", ORT_GPU_LIB)


def vllm_gate_run():
    return the_run("--list-elf", "_moe_C.abi3.so")


def sh(instruction, cwd, env):
    """Run a RUN instruction as Docker does: its text, with each backslash and
    line end taken out, handed to ``sh -c``. ``env`` holds what Docker would
    put into the step's environment: the build arguments. Returns (rc, output)."""
    assert instruction.startswith("RUN ")
    script = instruction[len("RUN "):].replace("\\\n", "")
    proc = subprocess.run(["sh", "-c", script], cwd=str(cwd), capture_output=True, text=True,
                          env=_env(env), timeout=120)
    return proc.returncode, proc.stdout + proc.stderr


class TestDockerfileArguments:
    @pytest.mark.parametrize("name", [
        "ORT_CUDA_ARCHITECTURES", "ORT_WHEEL_LINE", "VLLM_CUDA_ARCHITECTURES", "ARM64_NVIDIA_COMPUTE_CAPS"])
    def test_the_targets_arguments_are_declared_once_and_empty_by_default(self, name):
        """An empty value is what a JetPack 7 build gets: build-custom.sh passes
        the four arguments for the arm64 NVIDIA target only.

        **Validates: Requirements 2.7**"""
        declared = [ins for ins in dockerfile_instructions() if re.match(rf"ARG {name}\b", ins)]
        assert declared == [f'ARG {name}=""'], declared

    def test_each_argument_is_declared_before_the_step_that_reads_it(self):
        instructions = dockerfile_instructions()
        at = instructions.index
        assert at('ARG ORT_CUDA_ARCHITECTURES=""') < at(ort_install_run())
        assert at('ARG ORT_WHEEL_LINE=""') < at(ort_install_run())
        assert at('ARG ARM64_NVIDIA_COMPUTE_CAPS=""') < at(ort_gate_run())
        assert at('ARG VLLM_CUDA_ARCHITECTURES=""') < at(vllm_install_run())

    def test_each_gate_is_the_next_step_after_its_install(self):
        """A library built for another GPU generation stops the build before
        the next long step, not after it.

        **Validates: Requirements 2.6**"""
        runs = [ins for ins in dockerfile_instructions() if ins.startswith("RUN ")]
        assert runs.index(ort_gate_run()) == runs.index(ort_install_run()) + 1
        assert runs.index(vllm_gate_run()) == runs.index(vllm_install_run()) + 1


def _script_head(path, end_marker, default_line):
    """The start of a real install script, from its ``set -e`` to where it has
    settled the inputs that Dockerfile.jp7 passes."""
    text = _read(path)
    start = text.index("\nset -e\n") + 1
    head = text[start:text.index(end_marker, start)]
    assert default_line in head, f"{os.path.basename(path)}: {default_line!r} is not in its head any more"
    return head


@pytest.fixture
def image(tmp_path):
    """A directory that stands in for the image's file system at the two
    install steps. edge_ml1_p_camera_management holds the unchanged reader and
    JetPack manifest and, for each install script, a stand-in: the head of the
    real script followed by lines that print what it settled on."""
    root = tmp_path / "image"
    mgmt = root / "edge_ml1_p_camera_management"
    mgmt.mkdir(parents=True)
    (root / "bin").mkdir()
    for name in ("onnxruntime_wheel_manifest.sh", "onnxruntime-wheels.manifest"):
        shutil.copy(os.path.join(MGMT, name), mgmt / name)
    _write_executable(mgmt / "install_onnxruntime_gpu.sh", (
        "#!/bin/bash\n"
        'echo "received CUDA_ARCHITECTURES=[${CUDA_ARCHITECTURES-<unset>}]'
        ' ORT_MANIFEST_FILE=[${ORT_MANIFEST_FILE-<unset>}]"\n'
        + _script_head(INSTALL_ORT, 'MANIFEST_VERSION="$(ort_manifest_version',
                       'CUDA_ARCHITECTURES="${CUDA_ARCHITECTURES:-110}"')
        + 'echo "builds JETPACK_MAJOR=[${JETPACK_MAJOR}] CUDA_ARCHITECTURES=[${CUDA_ARCHITECTURES}]"\n'
        'echo "manifest=[${ORT_MANIFEST_FILE}]"\n'
        'echo "row=[$(ort_manifest_version "${JETPACK_MAJOR}") $(ort_manifest_wheel_name "${JETPACK_MAJOR}")'
        ' $(ort_manifest_sha256 "${JETPACK_MAJOR}") $(ort_manifest_commit "${JETPACK_MAJOR}")]"\n'))
    _write_executable(mgmt / "install_vllm_gpu.sh", (
        "#!/bin/bash\n"
        'echo "received CUDA_ARCHITECTURES=[${CUDA_ARCHITECTURES-<unset>}]"\n'
        + _script_head(INSTALL_VLLM, "# Cap parallelism", 'CUDA_ARCHITECTURES="${CUDA_ARCHITECTURES:-11.0}"')
        + 'echo "builds VLLM_VERSION=[${VLLM_VERSION}] CUDA_ARCHITECTURES=[${CUDA_ARCHITECTURES}]"\n'))
    _write_executable(root / "bin" / "pip", '#!/bin/sh\necho "pip $*"\n')
    return root


def stage_target_manifest(image):
    staged = image / "edge_ml1_p_camera_management" / "onnxruntime-wheels"
    staged.mkdir()
    shutil.copy(TARGET_MANIFEST, staged / TARGET_MANIFEST_NAME)
    return staged / TARGET_MANIFEST_NAME


def _row_text(row):
    return f"row=[{row['version']} {row['wheel']} {row['sha256']} {row['commit']}]"


class TestDockerfileOnnxruntimeInstall:
    # The build arguments of a JetPack 7 build: the defaults of the Dockerfile.
    JETPACK_7 = {"ONNXRUNTIME_GPU": "1", "ONNXRUNTIME_SPEC": "onnxruntime==1.16.3",
                 "ORT_CUDA_ARCHITECTURES": "", "ORT_WHEEL_LINE": ""}
    # The ones build-custom.sh passes for the arm64 NVIDIA target.
    ARM64_NVIDIA = {"ONNXRUNTIME_GPU": "1", "ONNXRUNTIME_SPEC": "onnxruntime==1.16.3",
                    "ORT_CUDA_ARCHITECTURES": "121", "ORT_WHEEL_LINE": WHEEL_LINE}

    def run(self, image, args):
        env = dict(args, PATH=f"{image / 'bin'}{os.pathsep}{os.environ['PATH']}")
        return sh(ort_install_run(), image, env)

    def test_jetpack_7_builds_for_thor_from_the_jetpack_manifest_as_before(self, image):
        """The install script gets neither variable, as before the arguments
        existed: an exported CUDA_ARCHITECTURES, even an empty one, would
        reach the build tools that the script starts.

        **Validates: Requirements 2.7**"""
        rc, out = self.run(image, self.JETPACK_7)
        assert rc == 0, out
        assert out.splitlines() == [
            "received CUDA_ARCHITECTURES=[<unset>] ORT_MANIFEST_FILE=[<unset>]",
            "builds JETPACK_MAJOR=[7] CUDA_ARCHITECTURES=[110]",
            f"manifest=[{image / 'edge_ml1_p_camera_management' / 'onnxruntime-wheels.manifest'}]",
            _row_text(jetpack_row("7")),
        ]

    def test_jetpack_7_is_not_moved_by_what_the_target_staged(self, image):
        """The staged directory is part of the build context. A manifest left
        in it is not read unless the wheel line names it.

        **Validates: Requirements 2.7**"""
        stage_target_manifest(image)
        rc, out = self.run(image, self.JETPACK_7)
        assert rc == 0, out
        assert out.splitlines()[-1] == _row_text(jetpack_row("7"))

    def test_the_target_builds_for_its_capabilities_from_its_staged_manifest(self, image):
        """**Validates: Requirements 2.4**"""
        staged = stage_target_manifest(image)
        rc, out = self.run(image, self.ARM64_NVIDIA)
        assert rc == 0, out
        assert out.splitlines() == [
            f"received CUDA_ARCHITECTURES=[121] ORT_MANIFEST_FILE=[{staged}]",
            "builds JETPACK_MAJOR=[7] CUDA_ARCHITECTURES=[121]",
            f"manifest=[{staged}]",
            _row_text(manifest_rows(TARGET_MANIFEST)[0]),
        ]

    def test_the_target_stops_when_its_manifest_is_not_staged(self, image):
        """Without it the install script would read the JetPack manifest and
        install or build the JetPack 7 wheel."""
        rc, out = self.run(image, self.ARM64_NVIDIA)
        assert rc == 1, out
        missing = image / "edge_ml1_p_camera_management" / "onnxruntime-wheels" / TARGET_MANIFEST_NAME
        assert out.splitlines() == [
            f"ERROR: the manifest of the onnxruntime wheel line '{WHEEL_LINE}' is not staged: "
            f"{missing} is missing (the build script copies it there)"]

    @pytest.mark.parametrize("args", [JETPACK_7, ARM64_NVIDIA], ids=["jetpack-7", "arm64-nvidia"])
    def test_the_cpu_branch_is_what_it_was(self, image, args):
        rc, out = self.run(image, dict(args, ONNXRUNTIME_GPU="0"))
        assert (rc, out) == (0, "pip install --no-cache-dir onnxruntime==1.16.3\n")


class TestDockerfileVllmInstall:
    def run(self, image, architectures, enable="1"):
        return sh(vllm_install_run(), image, {
            "VLLM_ENABLE": enable, "VLLM_VERSION": "v0.11.2", "VLLM_CUDA_ARCHITECTURES": architectures})

    def test_jetpack_7_builds_vllm_for_thor_as_before(self, image):
        """The build script does not get the variable, as before the argument
        existed.

        **Validates: Requirements 2.7**"""
        rc, out = self.run(image, "")
        assert (rc, out.splitlines()) == (0, [
            "received CUDA_ARCHITECTURES=[<unset>]",
            "builds VLLM_VERSION=[v0.11.2] CUDA_ARCHITECTURES=[11.0]",
        ]), out

    def test_the_target_builds_vllm_for_its_capabilities(self, image):
        """**Validates: Requirements 2.8**"""
        rc, out = self.run(image, "12.1")
        assert (rc, out.splitlines()) == (0, [
            "received CUDA_ARCHITECTURES=[12.1]",
            "builds VLLM_VERSION=[v0.11.2] CUDA_ARCHITECTURES=[12.1]",
        ]), out

    def test_the_opt_out_runs_no_build(self, image):
        rc, out = self.run(image, "12.1", enable="0")
        assert (rc, out) == (0, "vLLM layer skipped (VLLM_ENABLE=0)\n")


# ── the two GPU code gates ───────────────────────────────────────────────────

# Stands in for cuobjdump. Logs each call, and prints for --list-elf LIBRARY
# one line per architecture named in $STUB_FATBIN/<library file name>, in the
# form cuobjdump prints ("ELF file    1: _C.abi3.1.sm_120.cubin"). A library
# without that file has no GPU code: an error and status 1, as cuobjdump.
# --list-ptx answers from <library file name>.ptx, so that a gate which counted
# PTX would be seen to pass where it must not.
_STUB_CUOBJDUMP = r"""#!/bin/sh
printf '%s\t%s\n' "$1" "$2" >> "$STUB_CUOBJDUMP_LOG"
name=$(basename "$2")
case "$1" in
    --list-elf) list="$STUB_FATBIN/$name"; kind=ELF; ext=cubin ;;
    --list-ptx) list="$STUB_FATBIN/$name.ptx"; kind=PTX; ext=ptx ;;
    *) echo "stub cuobjdump: unexpected option $1" >&2; exit 97 ;;
esac
[ -f "$list" ] || { echo "cuobjdump error: No $kind file found in $2" >&2; exit 1; }
n=0
while read -r arch; do
    n=$((n + 1))
    printf '%s file %4d: %s.%d.%s.%s\n' "$kind" "$n" "${name%.so}" "$n" "$arch" "$ext"
done < "$list"
"""

# What `cuobjdump --list-elf` and `--list-ptx` listed in the JP7 image for the
# libraries the gates read (verification-notes.md, tasks 1.2 and 1.5).
THOR_ORT = {"elf": ["sm_110"]}
ORT_FOR_12_1 = {"elf": ["sm_121"]}
THOR_VLLM_C = {"elf": ["sm_110", "sm_89", "sm_90"], "ptx": ["sm_89", "sm_90"]}
THOR_VLLM_MOE_C = {"elf": ["sm_110", "sm_90"], "ptx": ["sm_90"]}
VLLM_C_FOR_12_1 = {"elf": ["sm_120", "sm_120a", "sm_89", "sm_90"], "ptx": ["sm_89", "sm_90"]}
VLLM_MOE_C_FOR_12_1 = {"elf": ["sm_120", "sm_90"], "ptx": ["sm_90"]}
FLASH_ATTENTION = {
    "_vllm_fa2_C.abi3.so": {"elf": ["sm_80"], "ptx": ["sm_80"]},
    "_vllm_fa3_C.abi3.so": {"elf": ["sm_75"], "ptx": ["sm_75"]},
}


class GpuImage:
    """Stands in for the image at a gate: the packages ``onnxruntime`` and
    ``vllm`` as the gates' python3 finds them, with empty files for their
    compiled libraries, and the GPU code the stand-in cuobjdump reports for
    each library."""

    def __init__(self, root):
        self.root = root
        self.site = root / "site"
        self.fatbin = root / "fatbin"
        self.log = root / "cuobjdump-calls.log"
        self.ort_lib = self.site / "onnxruntime" / "capi" / ORT_GPU_LIB
        self.vllm = self.site / "vllm"
        for directory in (self.ort_lib.parent, self.vllm / "vllm_flash_attn", self.fatbin, root / "bin"):
            directory.mkdir(parents=True)
        for package in (self.site / "onnxruntime", self.vllm):
            (package / "__init__.py").write_text("", encoding="utf-8")
        for lib in (self.ort_lib, self.vllm / "_C.abi3.so", self.vllm / "_moe_C.abi3.so",
                    self.vllm / "cumem_allocator.abi3.so"):
            lib.write_bytes(b"")
        for name, code in FLASH_ATTENTION.items():
            (self.vllm / "vllm_flash_attn" / name).write_bytes(b"")
            self.carries(name, code)
        _write_executable(root / "bin" / "cuobjdump", _STUB_CUOBJDUMP)
        # The gates call python3. It is this interpreter without its site
        # packages (-S), so that it finds the two stand-in packages on
        # PYTHONPATH and no onnxruntime or vllm that this machine may hold.
        _write_executable(root / "bin" / "python3", f'#!/bin/sh\nexec "{sys.executable}" -S "$@"\n')

    def carries(self, library, code):
        """``code``: {"elf": [architectures], "ptx": [architectures]}; None
        for a library without GPU code."""
        for key, suffix in (("elf", ""), ("ptx", ".ptx")):
            path = self.fatbin / (library + suffix)
            if code and code.get(key):
                path.write_text("".join(arch + "\n" for arch in code[key]), encoding="utf-8")
            elif path.exists():
                path.unlink()

    def gate(self, instruction, args):
        self.log.write_text("", encoding="utf-8")
        env = dict(args)
        env.update({
            "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "PYTHONPATH": str(self.site),
            "PYTHONDONTWRITEBYTECODE": "1",
            "CUOBJDUMP": str(self.root / "bin" / "cuobjdump"),
            "STUB_FATBIN": str(self.fatbin),
            "STUB_CUOBJDUMP_LOG": str(self.log),
        })
        rc, out = sh(instruction, self.root, env)
        calls = [tuple(line.split("\t")) for line in self.log.read_text(encoding="utf-8").splitlines()]
        return rc, out, calls

    def ort_gate(self, caps, onnxruntime_gpu="1"):
        return self.gate(ort_gate_run(), {"ONNXRUNTIME_GPU": onnxruntime_gpu, "ARM64_NVIDIA_COMPUTE_CAPS": caps})

    def vllm_gate(self, caps, vllm_enable="1"):
        return self.gate(vllm_gate_run(), {"VLLM_ENABLE": vllm_enable, "ARM64_NVIDIA_COMPUTE_CAPS": caps})


@pytest.fixture
def gpu_image(tmp_path):
    return GpuImage(tmp_path / "gpu-image")


def _no_code_error(lib, cap, needs, carries):
    return (f"ERROR: {lib} contains no GPU code that runs on compute capability {cap} "
            f"(needs {needs}; it carries: {carries})")


class TestOnnxruntimeGpuCodeGate:
    """**Validates: Requirements 2.6**"""

    @pytest.mark.parametrize("elf, found", [
        (["sm_121"], "sm_121"),
        (["sm_120"], "sm_120"),
        (["sm_110", "sm_120", "sm_121", "sm_90"], "sm_120 sm_121"),
    ])
    def test_code_for_the_capability_or_an_earlier_minor_version_passes(self, gpu_image, elf, found):
        gpu_image.carries(ORT_GPU_LIB, {"elf": elf})
        rc, out, calls = gpu_image.ort_gate("12.1")
        assert rc == 0, out
        assert out == f"GPU code gate: {gpu_image.ort_lib} carries {found}, which runs on compute capability 12.1\n"
        assert calls == [("--list-elf", str(gpu_image.ort_lib))]

    def test_the_build_for_12_1_passes_and_the_thor_build_fails(self, gpu_image):
        gpu_image.carries(ORT_GPU_LIB, ORT_FOR_12_1)
        rc, out, _calls = gpu_image.ort_gate("12.1")
        assert rc == 0, out
        gpu_image.carries(ORT_GPU_LIB, THOR_ORT)
        rc, out, _calls = gpu_image.ort_gate("12.1")
        assert rc == 1, out
        assert out == _no_code_error(gpu_image.ort_lib, "12.1", "sm_120 to sm_121", "sm_110") + "\n"

    @pytest.mark.parametrize("elf, carries", [
        (["sm_120a"], "sm_120a"),              # specific to its own architecture
        (["sm_122"], "sm_122"),                # a later minor version
        (["sm_110", "sm_130"], "sm_110 sm_130"),   # other major versions
        (["sm_12"], "sm_12"),
        (["sm_1210"], "sm_1210"),
    ])
    def test_other_code_does_not_count(self, gpu_image, elf, carries):
        gpu_image.carries(ORT_GPU_LIB, {"elf": elf})
        rc, out, _calls = gpu_image.ort_gate("12.1")
        assert rc == 1, out
        assert out == _no_code_error(gpu_image.ort_lib, "12.1", "sm_120 to sm_121", carries) + "\n"

    def test_ptx_does_not_count_and_is_not_asked_for(self, gpu_image):
        gpu_image.carries(ORT_GPU_LIB, {"elf": ["sm_110"], "ptx": ["sm_120", "sm_121"]})
        rc, out, calls = gpu_image.ort_gate("12.1")
        assert rc == 1, out
        assert calls == [("--list-elf", str(gpu_image.ort_lib))]

    def test_a_library_without_gpu_code_fails(self, gpu_image):
        gpu_image.carries(ORT_GPU_LIB, None)
        rc, out, _calls = gpu_image.ort_gate("12.1")
        assert rc == 1, out
        assert _no_code_error(gpu_image.ort_lib, "12.1", "sm_120 to sm_121", "none") in out

    def test_the_minor_version_of_the_code_is_not_above_the_capabilitys(self, gpu_image):
        gpu_image.carries(ORT_GPU_LIB, {"elf": ["sm_121"]})
        rc, out, _calls = gpu_image.ort_gate("12.0")
        assert rc == 1, out
        assert out == _no_code_error(gpu_image.ort_lib, "12.0", "sm_120 to sm_120", "sm_121") + "\n"
        gpu_image.carries(ORT_GPU_LIB, {"elf": ["sm_120"]})
        rc, out, _calls = gpu_image.ort_gate("12.0")
        assert rc == 0, out

    def test_two_capabilities_need_code_for_both(self, gpu_image):
        gpu_image.carries(ORT_GPU_LIB, {"elf": ["sm_121"]})
        rc, out, _calls = gpu_image.ort_gate("12.1 13.0")
        assert rc == 1, out
        assert out.splitlines()[-1] == _no_code_error(gpu_image.ort_lib, "13.0", "sm_130 to sm_130", "sm_121")
        gpu_image.carries(ORT_GPU_LIB, {"elf": ["sm_121", "sm_130"]})
        rc, out, _calls = gpu_image.ort_gate("12.1 13.0")
        assert rc == 0, out
        assert [line.rsplit(" ", 1)[-1] for line in out.splitlines()] == ["12.1", "13.0"]

    def test_an_empty_list_skips_the_gate_as_for_jetpack_7(self, gpu_image):
        """**Validates: Requirements 2.7**"""
        gpu_image.carries(ORT_GPU_LIB, THOR_ORT)
        rc, out, calls = gpu_image.ort_gate("")
        assert (rc, calls) == (0, []), out
        assert out == "onnxruntime GPU code gate skipped (ONNXRUNTIME_GPU=1, ARM64_NVIDIA_COMPUTE_CAPS=)\n"

    def test_a_cpu_build_skips_the_gate(self, gpu_image):
        rc, out, calls = gpu_image.ort_gate("12.1", onnxruntime_gpu="0")
        assert (rc, calls) == (0, []), out
        assert out == "onnxruntime GPU code gate skipped (ONNXRUNTIME_GPU=0, ARM64_NVIDIA_COMPUTE_CAPS=12.1)\n"

    @pytest.mark.parametrize("caps", ["12", "12.", ".1", "12.1.0", "12.x", "12.1 13"])
    def test_a_malformed_capability_stops_the_build(self, gpu_image, caps):
        gpu_image.carries(ORT_GPU_LIB, {"elf": ["sm_120", "sm_121", "sm_130"]})
        rc, out, _calls = gpu_image.ort_gate(caps)
        assert rc == 1, out
        assert out.splitlines()[-1].startswith("ERROR: malformed compute capability '"), out

    def test_a_missing_package_stops_the_build(self, gpu_image):
        shutil.rmtree(gpu_image.site / "onnxruntime")
        rc, out, calls = gpu_image.ort_gate("12.1")
        assert (rc, calls) == (1, []), out
        assert "ERROR: cannot locate the CUDA provider library of onnxruntime" in out.splitlines()


class TestVllmGpuCodeGate:
    """**Validates: Requirements 2.6, 2.8**"""

    def test_the_build_for_12_1_passes_on_its_sm_120_code(self, gpu_image):
        """It carries no sm_121 code: vLLM's build takes the nearest
        architecture it supports."""
        gpu_image.carries("_C.abi3.so", VLLM_C_FOR_12_1)
        gpu_image.carries("_moe_C.abi3.so", VLLM_MOE_C_FOR_12_1)
        rc, out, calls = gpu_image.vllm_gate("12.1")
        assert rc == 0, out
        assert out.splitlines() == [
            f"GPU code gate: {gpu_image.vllm / '_C.abi3.so'} carries sm_120, which runs on compute capability 12.1",
            f"GPU code gate: {gpu_image.vllm / '_moe_C.abi3.so'} carries sm_120, which runs on compute capability 12.1",
        ]
        # The two extensions that follow the requested architecture, their
        # compiled code only. The flash-attention extensions and
        # cumem_allocator are in the package and are not inspected.
        assert calls == [("--list-elf", str(gpu_image.vllm / "_C.abi3.so")),
                         ("--list-elf", str(gpu_image.vllm / "_moe_C.abi3.so"))]

    def test_the_thor_build_fails_although_it_carries_ptx_and_older_code(self, gpu_image):
        gpu_image.carries("_C.abi3.so", THOR_VLLM_C)
        gpu_image.carries("_moe_C.abi3.so", THOR_VLLM_MOE_C)
        rc, out, calls = gpu_image.vllm_gate("12.1")
        assert rc == 1, out
        assert out == _no_code_error(gpu_image.vllm / "_C.abi3.so", "12.1", "sm_120 to sm_121",
                                     "sm_110 sm_89 sm_90") + "\n"
        assert all(option == "--list-elf" for option, _library in calls), calls

    @pytest.mark.parametrize("wrong, carries", [
        ("_C.abi3.so", "sm_110 sm_89 sm_90"),
        ("_moe_C.abi3.so", "sm_110 sm_90"),
    ])
    def test_one_wrong_extension_fails_the_gate_and_is_named(self, gpu_image, wrong, carries):
        code = {"_C.abi3.so": VLLM_C_FOR_12_1, "_moe_C.abi3.so": VLLM_MOE_C_FOR_12_1}
        code[wrong] = {"_C.abi3.so": THOR_VLLM_C, "_moe_C.abi3.so": THOR_VLLM_MOE_C}[wrong]
        for library, listed in code.items():
            gpu_image.carries(library, listed)
        rc, out, _calls = gpu_image.vllm_gate("12.1")
        assert rc == 1, out
        assert out.splitlines()[-1] == _no_code_error(gpu_image.vllm / wrong, "12.1", "sm_120 to sm_121", carries)
        assert out.count("ERROR:") == 1

    @pytest.mark.parametrize("elf, carries", [
        (["sm_120a", "sm_90"], "sm_120a sm_90"),   # specific to its own architecture
        (["sm_122", "sm_90"], "sm_122 sm_90"),     # a later minor version
    ])
    def test_other_code_of_the_major_version_does_not_count(self, gpu_image, elf, carries):
        gpu_image.carries("_C.abi3.so", {"elf": elf})
        gpu_image.carries("_moe_C.abi3.so", VLLM_MOE_C_FOR_12_1)
        rc, out, _calls = gpu_image.vllm_gate("12.1")
        assert rc == 1, out
        assert out == _no_code_error(gpu_image.vllm / "_C.abi3.so", "12.1", "sm_120 to sm_121", carries) + "\n"

    def test_code_for_the_capability_itself_passes(self, gpu_image):
        gpu_image.carries("_C.abi3.so", {"elf": ["sm_121"]})
        gpu_image.carries("_moe_C.abi3.so", {"elf": ["sm_121"]})
        rc, out, _calls = gpu_image.vllm_gate("12.1")
        assert rc == 0, out

    def test_two_capabilities_need_code_for_both_in_both_extensions(self, gpu_image):
        gpu_image.carries("_C.abi3.so", {"elf": ["sm_120", "sm_130"]})
        gpu_image.carries("_moe_C.abi3.so", {"elf": ["sm_120"]})
        rc, out, _calls = gpu_image.vllm_gate("12.1 13.0")
        assert rc == 1, out
        assert out.splitlines()[-1] == _no_code_error(
            gpu_image.vllm / "_moe_C.abi3.so", "13.0", "sm_130 to sm_130", "sm_120")
        gpu_image.carries("_moe_C.abi3.so", {"elf": ["sm_120", "sm_130"]})
        rc, out, _calls = gpu_image.vllm_gate("12.1 13.0")
        assert rc == 0, out

    def test_an_empty_list_skips_the_gate_as_for_jetpack_7(self, gpu_image):
        """**Validates: Requirements 2.7**"""
        gpu_image.carries("_C.abi3.so", THOR_VLLM_C)
        gpu_image.carries("_moe_C.abi3.so", THOR_VLLM_MOE_C)
        rc, out, calls = gpu_image.vllm_gate("")
        assert (rc, calls) == (0, []), out
        assert out == "vLLM GPU code gate skipped (VLLM_ENABLE=1, ARM64_NVIDIA_COMPUTE_CAPS=)\n"

    def test_an_image_without_vllm_skips_the_gate(self, gpu_image):
        rc, out, calls = gpu_image.vllm_gate("12.1", vllm_enable="0")
        assert (rc, calls) == (0, []), out
        assert out == "vLLM GPU code gate skipped (VLLM_ENABLE=0, ARM64_NVIDIA_COMPUTE_CAPS=12.1)\n"

    def test_a_malformed_capability_stops_the_build(self, gpu_image):
        gpu_image.carries("_C.abi3.so", VLLM_C_FOR_12_1)
        gpu_image.carries("_moe_C.abi3.so", VLLM_MOE_C_FOR_12_1)
        rc, out, _calls = gpu_image.vllm_gate("12")
        assert rc == 1, out
        assert out.splitlines()[-1] == "ERROR: malformed compute capability '12' in ARM64_NVIDIA_COMPUTE_CAPS"

    def test_a_missing_package_stops_the_build(self, gpu_image):
        shutil.rmtree(gpu_image.vllm)
        rc, out, calls = gpu_image.vllm_gate("12.1")
        assert (rc, calls) == (1, []), out
        assert "ERROR: cannot locate the installed vllm package" in out.splitlines()
