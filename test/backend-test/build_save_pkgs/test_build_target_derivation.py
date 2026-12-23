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
"""Tests of ``scripts/build-target-derivation.sh``, the single source of the
component-name -> build-target derivation that ``build-custom.sh`` sources
(spec: arm64-nvidia-support, task 2.2) — **Property 1: Build-target
derivation**, and of the copy of its list of supported compute capabilities
that ``station_install/quick_setup/detect_arch.sh`` carries to devices (task
6.7) — **Property 8: Detection accepts what the image is built for**.

What is checked:

* the six rows of the helper's derivation table with the real component
  names: the ``IS_*`` flags, ``JETPACK_ARG``, ``BACKEND_DOCKERFILE`` and the
  GPU onnxruntime default;
* for generated names with and without each token: the row is the first
  match in the order JP6, JP5, JP7, arm64Nvidia, Nvidia, none, and at most one
  ``IS_*`` flag is 1. A name with ``arm64Nvidia`` and no JetPack token never
  sets ``IS_X86_NVIDIA``. A name with ``amd64Nvidia`` and without
  ``arm64Nvidia`` never sets ``IS_ARM64_NVIDIA`` (a name that carries both
  tokens follows the table's order, as every name does);
* ``ONNXRUNTIME_GPU``: 1 by default and 0 with the opt-out on the five GPU
  rows, forced to 0 on the last row;
* ``ORT_CUDA_ARCHITECTURES``, ``VLLM_CUDA_ARCHITECTURES`` and
  ``ORT_WHEEL_LINE``: ``121``, ``12.1`` and ``arm64nvidia`` on the arm64Nvidia
  row and empty on every other row, whatever the caller's environment holds.
  Every other target therefore builds its onnxruntime and its vLLM for the
  architectures, and stages the wheel, that it did before the row existed;
* ``arm64_nvidia_cuda_architectures``: the two forms of the list of supported
  compute capabilities, and status 2 for another form, a malformed entry and
  an empty list;
* the capability parity: ``ARM64_NVIDIA_COMPUTE_CAPS`` of ``detect_arch.sh``
  equals the helper's, and for generated lists of compute capabilities that a
  stand-in ``nvidia-smi`` reports, ``detect_target_architecture`` on an
  aarch64 host without L4T prints ``arm64_nvidia`` exactly when the list is
  not empty and every entry is in the helper's list, and ``arm64_cpu``
  otherwise.

Each case sources the helper in ``bash`` and passes the name as an argument,
under the ``set -e`` and ``set -o pipefail`` of ``build-custom.sh``. The
parity cases source ``detect_arch.sh`` the same way. No build runs. Runs under
``--noconftest``.

**Validates: Requirements 1.1, 1.2, 1.3, 2.4, 2.8, 5.1, 5.7, 5.8, 13.2**
"""
import os
import subprocess

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
HELPER = os.path.join(REPO_ROOT, "scripts", "build-target-derivation.sh")
# The quick setup's detection helper, which ships to devices with a copy of
# the helper's ARM64_NVIDIA_COMPUTE_CAPS.
DETECT_ARCH = os.path.join(REPO_ROOT, "station_install", "quick_setup", "detect_arch.sh")

FLAGS = ("IS_JP5", "IS_JP6", "IS_JP7", "IS_ARM64_NVIDIA", "IS_X86_NVIDIA")
TARGET_ONLY = ("ORT_CUDA_ARCHITECTURES", "VLLM_CUDA_ARCHITECTURES", "ORT_WHEEL_LINE")
DERIVED = FLAGS + ("JETPACK_ARG", "BACKEND_DOCKERFILE", "ONNXRUNTIME_GPU") + TARGET_ONLY

# The derivation table of the helper's header, in its order: the first token
# that the name contains selects the row.
#   (token, flag, JETPACK_ARG, BACKEND_DOCKERFILE)
ROWS = (
    ("JP6", "IS_JP6", "6", "Dockerfile.jp6"),
    ("JP5", "IS_JP5", "5", "Dockerfile.jp5"),
    ("JP7", "IS_JP7", "7", "Dockerfile.jp7"),
    ("arm64Nvidia", "IS_ARM64_NVIDIA", "7", "Dockerfile.jp7"),
    ("Nvidia", "IS_X86_NVIDIA", "", "Dockerfile.x86_64_nvidia"),
)
NO_TOKEN_ROW = (None, None, "", "Dockerfile")
JETPACK_TOKENS = ("JP6", "JP5", "JP7")

# What the arm64Nvidia row alone sets, from ARM64_NVIDIA_COMPUTE_CAPS="12.1".
ARM64_NVIDIA_ONLY = {
    "ORT_CUDA_ARCHITECTURES": "121",
    "VLLM_CUDA_ARCHITECTURES": "12.1",
    "ORT_WHEEL_LINE": "arm64nvidia",
}

# The component names that exist, with the token of their row.
REAL_NAMES = (
    ("aws.edgeml.dda.LocalServer.arm64JP6", "JP6"),
    ("aws.edgeml.dda.LocalServer.arm64JP5", "JP5"),
    ("aws.edgeml.dda.LocalServer.arm64JP7", "JP7"),
    ("aws.edgeml.dda.LocalServer.arm64Nvidia", "arm64Nvidia"),
    ("aws.edgeml.dda.LocalServer.amd64Nvidia", "Nvidia"),
    ("aws.edgeml.dda.LocalServer.amd64", None),
    ("aws.edgeml.dda.LocalServer.arm64", None),
)
GPU_NAMES = tuple(name for name, token in REAL_NAMES if token is not None)
CPU_NAMES = tuple(name for name, token in REAL_NAMES if token is None)

_DERIVE = r"""
set -e
set -o pipefail
. "$1"
derive_build_target "$2"
resolve_onnxruntime_gpu
for v in IS_JP5 IS_JP6 IS_JP7 IS_ARM64_NVIDIA IS_X86_NVIDIA JETPACK_ARG BACKEND_DOCKERFILE \
         ONNXRUNTIME_GPU ORT_CUDA_ARCHITECTURES VLLM_CUDA_ARCHITECTURES ORT_WHEEL_LINE; do
  printf '%s=%s\n' "$v" "${!v}"
done
"""

_FORM = r"""
. "$1"
ARM64_NVIDIA_COMPUTE_CAPS="$2"
arm64_nvidia_cuda_architectures "$3"
"""

_DERIVE_WITH_CAPS = r"""
set -e
set -o pipefail
. "$1"
ARM64_NVIDIA_COMPUTE_CAPS="$2"
derive_build_target "$3"
echo "derived"
"""


def _env(overrides=None):
    """The caller's environment without the variables the helper sets, so that
    a developer's shell cannot decide a case, plus ``overrides``."""
    env = {k: v for k, v in os.environ.items()
           if k not in DERIVED and k != "ARM64_NVIDIA_COMPUTE_CAPS"}
    env.update(overrides or {})
    return env


def _bash(script, *args, env=None):
    proc = subprocess.run(["bash", "-c", script, "bash"] + list(args),
                          capture_output=True, text=True, env=_env(env), timeout=60)
    return proc.returncode, proc.stdout, proc.stderr


def derive(name, env=None):
    """Derive ``name`` as build-custom.sh does; returns {variable: value}."""
    rc, out, err = _bash(_DERIVE, HELPER, name, env=env)
    assert rc == 0, (name, rc, err)
    values = dict(line.split("=", 1) for line in out.splitlines())
    assert set(values) == set(DERIVED), out
    return values


def row_of(name):
    """The table row of ``name``: the first token, in the table's order, that
    the name contains."""
    for row in ROWS:
        if row[0] in name:
            return row
    return NO_TOKEN_ROW


def expected(name, onnxruntime_gpu_env=None):
    """What the table says ``name`` derives to. ``onnxruntime_gpu_env`` is the
    caller's ONNXRUNTIME_GPU (None: not set)."""
    _token, flag, jetpack_arg, dockerfile = row_of(name)
    values = {f: "1" if f == flag else "0" for f in FLAGS}
    values["JETPACK_ARG"] = jetpack_arg
    values["BACKEND_DOCKERFILE"] = dockerfile
    if flag is None:
        values["ONNXRUNTIME_GPU"] = "0"
    else:
        values["ONNXRUNTIME_GPU"] = onnxruntime_gpu_env or "1"
    for var in TARGET_ONLY:
        values[var] = ARM64_NVIDIA_ONLY[var] if flag == "IS_ARM64_NVIDIA" else ""
    return values


class TestDerivationTable:
    @pytest.mark.parametrize("name, token", REAL_NAMES)
    def test_real_component_names_take_their_row(self, name, token):
        """**Validates: Requirements 1.1, 1.2, 1.3, 13.2**"""
        assert row_of(name)[0] == token
        assert derive(name) == expected(name)

    def test_the_table_rows_are_the_documented_ones(self):
        """The rows spelled out, so that an edit of ``ROWS`` above cannot move
        the table and the helper together.

        **Validates: Requirements 1.1, 1.2, 1.3**"""
        def row(name):
            got = derive(name)
            flags = [f for f in FLAGS if got[f] == "1"]
            return flags, got["JETPACK_ARG"], got["BACKEND_DOCKERFILE"], got["ONNXRUNTIME_GPU"]

        assert row("aws.edgeml.dda.LocalServer.arm64JP6") == (["IS_JP6"], "6", "Dockerfile.jp6", "1")
        assert row("aws.edgeml.dda.LocalServer.arm64JP5") == (["IS_JP5"], "5", "Dockerfile.jp5", "1")
        assert row("aws.edgeml.dda.LocalServer.arm64JP7") == (["IS_JP7"], "7", "Dockerfile.jp7", "1")
        assert row("aws.edgeml.dda.LocalServer.arm64Nvidia") == (["IS_ARM64_NVIDIA"], "7", "Dockerfile.jp7", "1")
        assert row("aws.edgeml.dda.LocalServer.amd64Nvidia") == (
            ["IS_X86_NVIDIA"], "", "Dockerfile.x86_64_nvidia", "1")
        assert row("aws.edgeml.dda.LocalServer.amd64") == ([], "", "Dockerfile", "0")
        assert row("aws.edgeml.dda.LocalServer.arm64") == ([], "", "Dockerfile", "0")

    @pytest.mark.parametrize("name, token", [
        # a JetPack token wins over both NVIDIA tokens
        ("arm64NvidiaJP6", "JP6"),
        ("aws.edgeml.dda.LocalServer.arm64NvidiaJP7", "JP7"),
        ("amd64NvidiaJP5", "JP5"),
        # among the JetPack tokens the table's order decides, not the position
        ("JP5JP6", "JP6"),
        ("JP7JP5", "JP5"),
        # arm64Nvidia is tested before Nvidia, wherever the tokens stand
        ("xNvidiaarm64Nvidia", "arm64Nvidia"),
        ("amd64Nvidia.arm64Nvidia", "arm64Nvidia"),
        # Nvidia without arm64 directly in front of it is the x86 target
        ("arm64.Nvidia", "Nvidia"),
        ("Nvidiaarm64", "Nvidia"),
        ("arm64_Nvidia", "Nvidia"),
        ("amd64Nvidia", "Nvidia"),
        # the tokens are case-sensitive
        ("aws.edgeml.dda.LocalServer.arm64nvidia", None),
        ("ARM64NVIDIA", None),
        ("jp7", None),
        ("", None),
    ])
    def test_first_match_in_table_order_wins(self, name, token):
        """**Validates: Requirements 1.1, 1.2, 1.3**"""
        assert row_of(name)[0] == token
        assert derive(name) == expected(name)


# Generated names: tokens and printable text in any order, so a name holds no
# token, one, or several.
_TOKENS = ("JP6", "JP5", "JP7", "arm64Nvidia", "amd64Nvidia", "Nvidia")
_PRINTABLE = "".join(chr(code) for code in range(32, 127))


def _names(tokens, without=""):
    """Names made of ``tokens`` and of printable text that holds none of the
    characters in ``without``."""
    alphabet = "".join(ch for ch in _PRINTABLE if ch not in without)
    pieces = st.one_of(st.sampled_from(tokens), st.text(alphabet=alphabet, max_size=12))
    return st.lists(pieces, max_size=6).map("".join)


_NAMES = _names(_TOKENS)
# Without "J" no JetPack token can form, and without "r" no "arm64Nvidia".
_NAMES_WITHOUT_JETPACK = _names(("arm64Nvidia", "amd64Nvidia", "Nvidia"), without="J")
_NAMES_WITHOUT_ARM64_NVIDIA = _names(("JP6", "JP5", "JP7", "amd64Nvidia", "Nvidia"), without="r")
_GPU_ENV = st.sampled_from([None, "0", "1"])


class TestDerivationProperty:
    """Property 1 over generated component names."""

    @settings(max_examples=200, deadline=None)
    @given(name=_NAMES, gpu_env=_GPU_ENV)
    def test_exactly_the_first_matching_row_applies(self, name, gpu_env):
        """**Validates: Requirements 1.1, 1.2, 1.3, 13.2** (Property 1)"""
        env = {} if gpu_env is None else {"ONNXRUNTIME_GPU": gpu_env}
        got = derive(name, env)
        assert got == expected(name, gpu_env), name
        assert sum(got[f] == "1" for f in FLAGS) <= 1, (name, got)

    @settings(max_examples=100, deadline=None)
    @given(before=_NAMES_WITHOUT_JETPACK, after=_NAMES_WITHOUT_JETPACK)
    def test_arm64nvidia_without_a_jetpack_token_is_never_the_x86_target(self, before, after):
        """**Validates: Requirements 1.1, 1.2** (Property 1)"""
        name = before + "arm64Nvidia" + after
        assert not any(token in name for token in JETPACK_TOKENS), name
        got = derive(name)
        assert got["IS_X86_NVIDIA"] == "0", name
        assert got["IS_ARM64_NVIDIA"] == "1", name
        assert (got["JETPACK_ARG"], got["BACKEND_DOCKERFILE"]) == ("7", "Dockerfile.jp7"), name

    @settings(max_examples=100, deadline=None)
    @given(before=_NAMES_WITHOUT_ARM64_NVIDIA, after=_NAMES_WITHOUT_ARM64_NVIDIA)
    def test_amd64nvidia_is_never_the_arm64_target(self, before, after):
        """**Validates: Requirements 1.2** (Property 1)"""
        name = before + "amd64Nvidia" + after
        assert "arm64Nvidia" not in name, name
        got = derive(name)
        assert got["IS_ARM64_NVIDIA"] == "0", name
        assert all(got[var] == "" for var in TARGET_ONLY), (name, got)
        if not any(token in name for token in JETPACK_TOKENS):
            assert got["IS_X86_NVIDIA"] == "1", name
            assert (got["JETPACK_ARG"], got["BACKEND_DOCKERFILE"]) == ("", "Dockerfile.x86_64_nvidia"), name


class TestOnnxruntimeGpuDefault:
    @pytest.mark.parametrize("name", GPU_NAMES)
    def test_gpu_rows_default_to_1_and_honor_the_opt_out(self, name):
        """**Validates: Requirements 2.4, 1.3**"""
        assert derive(name)["ONNXRUNTIME_GPU"] == "1"
        assert derive(name, {"ONNXRUNTIME_GPU": ""})["ONNXRUNTIME_GPU"] == "1"
        assert derive(name, {"ONNXRUNTIME_GPU": "1"})["ONNXRUNTIME_GPU"] == "1"
        assert derive(name, {"ONNXRUNTIME_GPU": "0"})["ONNXRUNTIME_GPU"] == "0"

    @pytest.mark.parametrize("name", CPU_NAMES)
    def test_the_last_row_is_forced_to_0(self, name):
        """**Validates: Requirements 1.3**"""
        assert derive(name)["ONNXRUNTIME_GPU"] == "0"
        assert derive(name, {"ONNXRUNTIME_GPU": "1"})["ONNXRUNTIME_GPU"] == "0"


class TestTargetOnlyVariables:
    # Values a caller's shell could hold. The helper must not pass them on.
    INHERITED = {
        "ORT_CUDA_ARCHITECTURES": "999",
        "VLLM_CUDA_ARCHITECTURES": "9.9",
        "ORT_WHEEL_LINE": "bogus",
        "ARM64_NVIDIA_COMPUTE_CAPS": "9.9",
    }

    @pytest.mark.parametrize("env", [{}, INHERITED], ids=["clean", "inherited"])
    def test_the_arm64nvidia_row_sets_them(self, env):
        """**Validates: Requirements 2.4, 2.8**"""
        got = derive("aws.edgeml.dda.LocalServer.arm64Nvidia", env)
        assert {var: got[var] for var in TARGET_ONLY} == ARM64_NVIDIA_ONLY

    @pytest.mark.parametrize("env", [{}, INHERITED], ids=["clean", "inherited"])
    @pytest.mark.parametrize("name", [n for n, token in REAL_NAMES if token != "arm64Nvidia"])
    def test_every_other_row_leaves_them_empty(self, name, env):
        """**Validates: Requirements 1.3, 2.7**"""
        got = derive(name, env)
        assert {var: got[var] for var in TARGET_ONLY} == {var: "" for var in TARGET_ONLY}


class TestCudaArchitectureForms:
    @pytest.mark.parametrize("caps, cmake, torch", [
        ("12.1", "121", "12.1"),
        ("12.1 13.0", "121;130", "12.1;13.0"),
    ])
    def test_the_two_forms_of_the_list(self, caps, cmake, torch):
        """**Validates: Requirements 2.4, 2.8**"""
        assert _bash(_FORM, HELPER, caps, "cmake") == (0, cmake + "\n", "")
        assert _bash(_FORM, HELPER, caps, "torch") == (0, torch + "\n", "")

    @pytest.mark.parametrize("form", ["other", "CMAKE", ""])
    def test_another_form_is_refused(self, form):
        rc, out, err = _bash(_FORM, HELPER, "12.1", form)
        assert (rc, out) == (2, ""), (rc, out, err)
        assert "unknown form" in err, err

    @pytest.mark.parametrize("caps", ["12", "12.", ".1", "12.1.0", "12.x", "12.1 13"])
    @pytest.mark.parametrize("form", ["cmake", "torch"])
    def test_a_malformed_entry_is_refused(self, caps, form):
        rc, out, err = _bash(_FORM, HELPER, caps, form)
        assert (rc, out) == (2, ""), (caps, rc, out, err)
        assert "malformed compute capability" in err, err

    @pytest.mark.parametrize("form", ["cmake", "torch"])
    def test_an_empty_list_is_refused(self, form):
        rc, out, err = _bash(_FORM, HELPER, "", form)
        assert (rc, out) == (2, ""), (rc, out, err)
        assert "ARM64_NVIDIA_COMPUTE_CAPS is empty" in err, err

    @pytest.mark.parametrize("caps", ["12", ""])
    def test_a_refused_list_stops_the_derivation_of_the_target_only(self, caps):
        """The derivation of the arm64Nvidia row returns 2, which stops
        build-custom.sh under its ``set -e``. No other row reads the list."""
        rc, out, _err = _bash(_DERIVE_WITH_CAPS, HELPER, caps, "aws.edgeml.dda.LocalServer.arm64Nvidia")
        assert (rc, out) == (2, ""), (caps, rc, out)
        for name in ("aws.edgeml.dda.LocalServer.arm64JP7", "aws.edgeml.dda.LocalServer.amd64Nvidia"):
            assert _bash(_DERIVE_WITH_CAPS, HELPER, caps, name) == (0, "derived\n", ""), name


# ---------------------------------------------------------------------------
# Property 8: detection accepts what the image is built for.
# ---------------------------------------------------------------------------

_CAPS_OF = r"""
. "$1"
printf '%s' "$ARM64_NVIDIA_COMPUTE_CAPS"
"""

_DETECT = r"""
. "$1"
detect_target_architecture
"""

# A stand-in for nvidia-smi: it answers the query of the compute capabilities
# with the text of STUB_COMPUTE_CAPS and fails every other call.
_STUB_NVIDIA_SMI = r"""#!/bin/sh
[ "$*" = "--query-gpu=compute_cap --format=csv,noheader" ] || exit 1
printf '%s' "$STUB_COMPUTE_CAPS"
"""
# And one for dpkg-query: no nvidia-l4t-core package, hence no L4T signal.
_STUB_DPKG_QUERY = "#!/bin/sh\nexit 1\n"

# What nvidia-smi can report beside a capability the image is built for:
# other GPU generations, and texts that resemble "12.1" without being it.
_OTHER_CAPS = ("7.5", "8.6", "8.7", "9.0", "11.0", "12.0", "12.2", "12.10", "12", "121",
               "1.21", "2.1", "12.1.0", "13.1", "[N/A]")
# A reported list. A number stands for a capability the image is built for
# (the entry of the helper's list at that index, modulo its length). It is
# drawn twice as often as another capability, so that lists of built-for
# capabilities alone come up often.
_REPORTED = st.lists(st.one_of(st.integers(min_value=0, max_value=9),
                               st.integers(min_value=0, max_value=9),
                               st.sampled_from(_OTHER_CAPS)), max_size=6)


@pytest.fixture(scope="module")
def built_for():
    """The compute capabilities the image is built for: the helper's list."""
    rc, out, err = _bash(_CAPS_OF, HELPER)
    assert rc == 0 and out.split(), (rc, out, err)
    return tuple(out.split())


@pytest.fixture(scope="module")
def arm64_host_without_l4t(tmp_path_factory):
    """The environment of an aarch64 host that carries no L4T signal and whose
    ``nvidia-smi`` is the stand-in above, as overrides for ``_bash``."""
    root = tmp_path_factory.mktemp("arm64-host")
    bin_dir = root / "bin"
    bin_dir.mkdir()
    for name, script in (("nvidia-smi", _STUB_NVIDIA_SMI), ("dpkg-query", _STUB_DPKG_QUERY)):
        stub = bin_dir / name
        stub.write_text(script)
        stub.chmod(0o755)
    absent = str(root / "absent")
    return {
        "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
        "DETECT_ARCH_UNAME_M": "aarch64",
        "NV_TEGRA_RELEASE_FILE": absent,
        "DEVICE_TREE_COMPATIBLE_FILE": absent,
        "NVIDIA_PROC_VERSION_FILE": absent,
        "DETECT_ARCH_WSL_NVIDIA_SMI": absent,
    }


def detect(reported, host):
    """What ``detect_target_architecture`` prints on ``host`` when nvidia-smi
    reports the compute capabilities ``reported``, one GPU on each line."""
    env = dict(host, STUB_COMPUTE_CAPS="".join(cap + "\n" for cap in reported))
    rc, out, err = _bash(_DETECT, DETECT_ARCH, env=env)
    assert (rc, err) == (0, ""), (reported, rc, err)
    return out


class TestCapabilityParity:
    """Property 8 (task 6.7)."""

    @pytest.mark.parametrize("env", [{}, {"ARM64_NVIDIA_COMPUTE_CAPS": "9.9"}],
                             ids=["clean", "inherited"])
    def test_detect_arch_carries_the_helpers_list(self, env):
        """The copy that ships to devices equals the list the image is built
        for, whatever the caller's environment holds.

        **Validates: Requirements 5.8** (Property 8)"""
        rc, built, err = _bash(_CAPS_OF, HELPER, env=env)
        assert rc == 0 and built.split(), (rc, built, err)
        assert "9.9" not in built.split(), built
        rc, accepted, err = _bash(_CAPS_OF, DETECT_ARCH, env=env)
        assert rc == 0, (rc, accepted, err)
        assert accepted == built, (
            "ARM64_NVIDIA_COMPUTE_CAPS is {!r} in station_install/quick_setup/"
            "detect_arch.sh and {!r} in scripts/build-target-derivation.sh. "
            "The first is a copy of the second: a device must be classified "
            "arm64_nvidia for exactly the GPUs the image carries GPU code "
            "for. Change both.".format(accepted, built))

    def test_each_capability_the_image_is_built_for_is_accepted(self, built_for,
                                                                arm64_host_without_l4t):
        """**Validates: Requirements 5.1, 5.8** (Property 8)"""
        for cap in built_for:
            assert detect([cap], arm64_host_without_l4t) == "arm64_nvidia", cap
        assert detect(list(built_for), arm64_host_without_l4t) == "arm64_nvidia"

    @settings(max_examples=100, deadline=None)
    @given(reported=_REPORTED)
    @example(reported=[])
    @example(reported=[0])
    @example(reported=[0, 0])
    @example(reported=["7.5"])
    @example(reported=[0, "7.5"])
    @example(reported=["7.5", 0])
    @example(reported=["12.10"])
    @example(reported=[0, "12"])
    def test_arm64_nvidia_exactly_when_every_gpu_is_built_for(self, reported, built_for,
                                                              arm64_host_without_l4t):
        """**Validates: Requirements 5.1, 5.7, 5.8** (Property 8)"""
        caps = [built_for[c % len(built_for)] if isinstance(c, int) else c for c in reported]
        want = "arm64_nvidia" if caps and all(c in built_for for c in caps) else "arm64_cpu"
        assert detect(caps, arm64_host_without_l4t) == want, caps


def test_helper_parses():
    proc = subprocess.run(["bash", "-n", HELPER], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
