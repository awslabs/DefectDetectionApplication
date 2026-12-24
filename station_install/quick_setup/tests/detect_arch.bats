#!/usr/bin/env bats
#
# Shell tests for station_install/quick_setup/detect_arch.sh
# (device-arch-compatibility task 1.2).
#
# **Feature: device-arch-compatibility, Property 8: Detection range**
# **Validates: Requirements 1.1, 1.4**
#
# detect_target_architecture must print exactly one member of the fixed set
#   {x86_64, x86_64_nvidia, arm64_cpu, arm64_nvidia, arm64_jp5, arm64_jp6,
#    arm64_jp7}
# or nothing (empty) when undetermined, and must NEVER exit non-zero.
#
# The sections from "aarch64 without L4T: the GPU's compute capability" on are
# arm64-nvidia-support tasks 6.1 and 6.2:
#
# **Feature: arm64-nvidia-support, Property 2: Detection is a function of
# machine, L4T signal and GPU probe**
# **Validates: Requirements 5.1, 5.2, 5.3, 5.4, 5.5, 5.7, 13.3**
#
# Strategy: the function resolves its inputs from (a) overridable file/uname
# environment variables and (b) a small set of external commands (uname,
# dpkg-query, nvidia-smi, lspci) found on PATH. We therefore:
#   1. Point NV_TEGRA_RELEASE_FILE / NVIDIA_PROC_VERSION_FILE at fixture files
#      and set DETECT_ARCH_UNAME_M to fix the machine name.
#   2. Prepend a directory of stub executables so dpkg-query / nvidia-smi /
#      lspci behaviour is deterministic and offline. Each stub's behaviour is
#      controlled by env vars, and any command not stubbed is made to "not
#      exist" by pointing PATH exclusively at the stub dir plus coreutils.

setup() {
    STUB="$(mktemp -d)"
    FIX="$(mktemp -d)"

    DETECT_SRC="$(cd "${BATS_TEST_DIRNAME}/.." && pwd)/detect_arch.sh"

    # Keep the real coreutils (sed/grep/head/printf...) reachable, then prepend
    # the stub dir so our fakes win for the probed commands.
    ORIG_PATH="$PATH"
    _write_stubs
    PATH="${STUB}:${PATH}"
    export PATH

    # Default: probes report "no NVIDIA" and dpkg has no l4t package; individual
    # tests override these.
    export STUB_NVIDIA_SMI_OK="0"     # nvidia-smi exit code sentinel: 0=absent
    export STUB_LSPCI_OUTPUT=""       # empty lspci listing
    export STUB_DPKG_L4T_VERSION=""   # no nvidia-l4t-core installed
    unset NV_TEGRA_RELEASE_FILE NVIDIA_PROC_VERSION_FILE DETECT_ARCH_UNAME_M
    # Point the NVIDIA proc-version file at a guaranteed-absent path so the
    # x86_64 GPU probe does not pick up the host's real /proc entry.
    export NVIDIA_PROC_VERSION_FILE="${FIX}/no-such-nvidia-version"
    # Likewise the device-tree compatible list (the Thor check for R39); the
    # R39 tests write their own.
    export DEVICE_TREE_COMPATIBLE_FILE="${FIX}/no-such-device-tree-compatible"
    # And the nvidia-smi that WSL2 provides, so that a test never queries the
    # GPU of the host it runs on; the WSL tests write their own.
    export DETECT_ARCH_WSL_NVIDIA_SMI="${FIX}/no-such-wsl-nvidia-smi"
    # The stub nvidia-smi answers the arm64 GPU probe only when a test says so,
    # and records every call.
    unset STUB_NVIDIA_SMI_COMPUTE_CAPS STUB_NVIDIA_SMI_COMPUTE_CAPS_RC
    unset STUB_NVIDIA_SMI_LIST STUB_NVIDIA_SMI_STDERR
    export STUB_NVIDIA_SMI_CALLS="${FIX}/nvidia-smi-calls"
    : > "$STUB_NVIDIA_SMI_CALLS"
}

teardown() {
    [ -n "${STUB:-}" ] && rm -rf "$STUB"
    [ -n "${FIX:-}" ] && rm -rf "$FIX"
}

_write_stubs() {
    # nvidia-smi: present-but-failing vs present-and-succeeding vs absent.
    # STUB_NVIDIA_SMI_OK: "1" -> exists and succeeds; anything else -> the stub
    # exits non-zero so the probe treats the runtime as unusable.
    #
    # The two calls of the arm64 GPU probe have an answer of their own, each
    # only when a test sets its variable; without it they behave like every
    # other call:
    #   --query-gpu=compute_cap --format=csv,noheader
    #       prints STUB_NVIDIA_SMI_COMPUTE_CAPS byte for byte and exits with
    #       STUB_NVIDIA_SMI_COMPUTE_CAPS_RC (default 0)
    #   -L  prints STUB_NVIDIA_SMI_LIST and exits 0
    # Every call is recorded in STUB_NVIDIA_SMI_CALLS, its arguments on one
    # line, and writes STUB_NVIDIA_SMI_STDERR, when set, to its error output.
    cat > "${STUB}/nvidia-smi" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "${STUB_NVIDIA_SMI_CALLS:-/dev/null}"
[ -n "${STUB_NVIDIA_SMI_STDERR:-}" ] && printf '%s\n' "$STUB_NVIDIA_SMI_STDERR" >&2
case "$*" in
    "--query-gpu=compute_cap --format=csv,noheader")
        if [ -n "${STUB_NVIDIA_SMI_COMPUTE_CAPS+set}" ]; then
            printf '%s' "$STUB_NVIDIA_SMI_COMPUTE_CAPS"
            exit "${STUB_NVIDIA_SMI_COMPUTE_CAPS_RC:-0}"
        fi
        ;;
    "-L")
        if [ -n "${STUB_NVIDIA_SMI_LIST+set}" ]; then
            printf '%s\n' "$STUB_NVIDIA_SMI_LIST"
            exit 0
        fi
        ;;
esac
[ "${STUB_NVIDIA_SMI_OK:-0}" = "1" ] && exit 0
exit 1
EOF
    chmod +x "${STUB}/nvidia-smi"

    # lspci: prints the controllable listing (used to detect an NVIDIA VGA/3D
    # controller). Empty by default.
    cat > "${STUB}/lspci" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "${STUB_LSPCI_OUTPUT:-}"
exit 0
EOF
    chmod +x "${STUB}/lspci"

    # dpkg-query: emulates `-W -f '${Version}' nvidia-l4t-core`. Prints the
    # controllable version and exits 0 when set; otherwise exits 1 (package not
    # installed), matching dpkg's behaviour.
    cat > "${STUB}/dpkg-query" <<'EOF'
#!/usr/bin/env bash
if [ -n "${STUB_DPKG_L4T_VERSION:-}" ]; then
    printf '%s' "${STUB_DPKG_L4T_VERSION}"
    exit 0
fi
exit 1
EOF
    chmod +x "${STUB}/dpkg-query"
}

# run_detect <expected> : source the helper and assert the printed value and a
# zero exit code (the function must never fail the caller).
_run_detect() {
    run bash -c ". '${DETECT_SRC}'; detect_target_architecture"
    [ "$status" -eq 0 ]
    [ "$output" = "$1" ]
}

# --- helpers to build fixtures ----------------------------------------------

_tegra_release() {  # <R-major-line-body>
    printf '%s\n' "$1" > "${FIX}/nv_tegra_release"
    export NV_TEGRA_RELEASE_FILE="${FIX}/nv_tegra_release"
}

# _compatible <entry>... : a device-tree compatible list, NUL-separated and
# NUL-terminated like /proc/device-tree/compatible.
_compatible() {
    printf '%s\0' "$@" > "${FIX}/compatible"
    export DEVICE_TREE_COMPATIBLE_FILE="${FIX}/compatible"
}

THOR_COMPATIBLE=(nvidia,p3971-0080+p3834-0008 nvidia,p3834-0008 nvidia,tegra264)
ORIN_COMPATIBLE=(nvidia,p3768-0000+p3767-0005 nvidia,p3767-0005 nvidia,tegra234)

# ============================================================================
# aarch64 via /etc/nv_tegra_release (Req 1.2)
# ============================================================================

@test "aarch64: nv_tegra_release R32 (retired JetPack 4) -> empty, never arm64_cpu" {
    export DETECT_ARCH_UNAME_M="aarch64"
    _tegra_release "# R32 (release), REVISION: 7.1, GCID: 12345, BOARD: t210ref"
    _run_detect ""
}

@test "aarch64: nv_tegra_release R35 -> arm64_jp5" {
    export DETECT_ARCH_UNAME_M="aarch64"
    _tegra_release "# R35 (release), REVISION: 4.1, GCID: 12345, BOARD: t186ref"
    _run_detect "arm64_jp5"
}

@test "aarch64: nv_tegra_release R36 -> arm64_jp6" {
    export DETECT_ARCH_UNAME_M="aarch64"
    _tegra_release "# R36 (release), REVISION: 2.0, GCID: 12345, BOARD: t234"
    _run_detect "arm64_jp6"
}

@test "aarch64: nv_tegra_release R38 -> arm64_jp7" {
    export DETECT_ARCH_UNAME_M="aarch64"
    _tegra_release "# R38 (release), REVISION: 4.0, GCID: 12345, BOARD: generic"
    _run_detect "arm64_jp7"
}

# JetPack 7.2 (R39) runs on Thor and Orin; the JP7 build targets Thor only.

@test "aarch64: nv_tegra_release R39 on Thor (nvidia,tegra264) -> arm64_jp7" {
    export DETECT_ARCH_UNAME_M="aarch64"
    _tegra_release "# R39 (release), REVISION: 2.0, GCID: 12345, BOARD: generic"
    _compatible "${THOR_COMPATIBLE[@]}"
    _run_detect "arm64_jp7"
}

@test "aarch64: nv_tegra_release R39 on Orin (nvidia,tegra234) -> empty (undetermined)" {
    export DETECT_ARCH_UNAME_M="aarch64"
    _tegra_release "# R39 (release), REVISION: 2.0, GCID: 12345, BOARD: generic"
    _compatible "${ORIN_COMPATIBLE[@]}"
    _run_detect ""
}

@test "aarch64: nv_tegra_release R39 with no device-tree compatible list -> empty" {
    export DETECT_ARCH_UNAME_M="aarch64"
    _tegra_release "# R39 (release), REVISION: 2.0, GCID: 12345, BOARD: generic"
    _run_detect ""
}

@test "aarch64: tegra264 only as part of a longer compatible entry is not Thor" {
    export DETECT_ARCH_UNAME_M="aarch64"
    _tegra_release "# R39 (release), REVISION: 2.0, GCID: 12345, BOARD: generic"
    _compatible nvidia,p3768-0000+p3767-0005 nvidia,tegra264-like nvidia,tegra234
    _run_detect ""
}

@test "aarch64: Thor's compatible list does not change R36 -> arm64_jp6" {
    export DETECT_ARCH_UNAME_M="aarch64"
    _tegra_release "# R36 (release), REVISION: 4.0, GCID: 12345, BOARD: generic"
    _compatible "${THOR_COMPATIBLE[@]}"
    _run_detect "arm64_jp6"
}

@test "arm64 machine name is treated like aarch64" {
    export DETECT_ARCH_UNAME_M="arm64"
    _tegra_release "# R35 (release), REVISION: 4.1"
    _run_detect "arm64_jp5"
}

@test "aarch64: unknown L4T major -> empty (undetermined)" {
    export DETECT_ARCH_UNAME_M="aarch64"
    _tegra_release "# R28 (release), REVISION: 2.1"
    _run_detect ""
}

# ============================================================================
# aarch64 fallback via nvidia-l4t-core dpkg version (Req 1.2)
# ============================================================================

@test "aarch64: dpkg nvidia-l4t-core 35.x fallback -> arm64_jp5" {
    export DETECT_ARCH_UNAME_M="aarch64"
    # No tegra release file present -> fall back to dpkg.
    export NV_TEGRA_RELEASE_FILE="${FIX}/absent-tegra-release"
    export STUB_DPKG_L4T_VERSION="35.4.1-20230801212816"
    _run_detect "arm64_jp5"
}

@test "aarch64: dpkg nvidia-l4t-core 36.x fallback -> arm64_jp6" {
    export DETECT_ARCH_UNAME_M="aarch64"
    export NV_TEGRA_RELEASE_FILE="${FIX}/absent-tegra-release"
    export STUB_DPKG_L4T_VERSION="36.2.0-20231201000000"
    _run_detect "arm64_jp6"
}

@test "aarch64: dpkg nvidia-l4t-core 32.x (retired JetPack 4) -> empty, never arm64_cpu" {
    export DETECT_ARCH_UNAME_M="aarch64"
    export NV_TEGRA_RELEASE_FILE="${FIX}/absent-tegra-release"
    export STUB_DPKG_L4T_VERSION="32.7.1-20220219090344"
    _run_detect ""
}

@test "aarch64: dpkg nvidia-l4t-core 38.x fallback -> arm64_jp7" {
    export DETECT_ARCH_UNAME_M="aarch64"
    export NV_TEGRA_RELEASE_FILE="${FIX}/absent-tegra-release"
    export STUB_DPKG_L4T_VERSION="38.4.0-20251201000000"
    _run_detect "arm64_jp7"
}

@test "aarch64: dpkg nvidia-l4t-core 39.x fallback on Thor -> arm64_jp7" {
    export DETECT_ARCH_UNAME_M="aarch64"
    export NV_TEGRA_RELEASE_FILE="${FIX}/absent-tegra-release"
    export STUB_DPKG_L4T_VERSION="39.2.0-20260901000000"
    _compatible "${THOR_COMPATIBLE[@]}"
    _run_detect "arm64_jp7"
}

@test "aarch64: dpkg nvidia-l4t-core 39.x fallback on Orin -> empty (undetermined)" {
    export DETECT_ARCH_UNAME_M="aarch64"
    export NV_TEGRA_RELEASE_FILE="${FIX}/absent-tegra-release"
    export STUB_DPKG_L4T_VERSION="39.2.0-20260901000000"
    _compatible "${ORIN_COMPATIBLE[@]}"
    _run_detect ""
}

@test "aarch64: tegra release wins over dpkg fallback" {
    export DETECT_ARCH_UNAME_M="aarch64"
    _tegra_release "# R36 (release), REVISION: 2.0"
    export STUB_DPKG_L4T_VERSION="35.4.1-20230801212816"
    _run_detect "arm64_jp6"
}

@test "aarch64: no release file and no dpkg package -> arm64_cpu (non-Jetson host)" {
    export DETECT_ARCH_UNAME_M="aarch64"
    export NV_TEGRA_RELEASE_FILE="${FIX}/absent-tegra-release"
    export STUB_DPKG_L4T_VERSION=""
    _run_detect "arm64_cpu"
}

@test "arm64 machine name with no L4T -> arm64_cpu" {
    export DETECT_ARCH_UNAME_M="arm64"
    export NV_TEGRA_RELEASE_FILE="${FIX}/absent-tegra-release"
    _run_detect "arm64_cpu"
}

# ============================================================================
# x86_64 GPU-runtime probes (Req 1.3)
# ============================================================================

@test "x86_64: no NVIDIA runtime -> x86_64" {
    export DETECT_ARCH_UNAME_M="x86_64"
    _run_detect "x86_64"
}

@test "x86_64: nvidia-smi succeeds -> x86_64_nvidia" {
    export DETECT_ARCH_UNAME_M="x86_64"
    export STUB_NVIDIA_SMI_OK="1"
    _run_detect "x86_64_nvidia"
}

@test "x86_64: /proc/driver/nvidia/version present -> x86_64_nvidia" {
    export DETECT_ARCH_UNAME_M="x86_64"
    printf 'NVRM version: NVIDIA UNIX x86_64 Kernel Module 535.x\n' \
        > "${FIX}/nvidia-version"
    export NVIDIA_PROC_VERSION_FILE="${FIX}/nvidia-version"
    _run_detect "x86_64_nvidia"
}

@test "x86_64: lspci shows an NVIDIA VGA controller -> x86_64_nvidia" {
    export DETECT_ARCH_UNAME_M="x86_64"
    export STUB_LSPCI_OUTPUT="01:00.0 VGA compatible controller: NVIDIA Corporation GA104 [GeForce RTX 3070]"
    _run_detect "x86_64_nvidia"
}

@test "x86_64: lspci shows a non-NVIDIA VGA controller -> x86_64" {
    export DETECT_ARCH_UNAME_M="x86_64"
    export STUB_LSPCI_OUTPUT="00:02.0 VGA compatible controller: Intel Corporation UHD Graphics 630"
    _run_detect "x86_64"
}

@test "amd64 machine name is treated like x86_64" {
    export DETECT_ARCH_UNAME_M="amd64"
    export STUB_NVIDIA_SMI_OK="1"
    _run_detect "x86_64_nvidia"
}

# ============================================================================
# Unknown machine -> empty (undetermined) (Req 1.4)
# ============================================================================

@test "unknown machine name -> empty (undetermined)" {
    export DETECT_ARCH_UNAME_M="riscv64"
    _run_detect ""
}

@test "empty machine name -> empty (undetermined)" {
    export DETECT_ARCH_UNAME_M=""
    # With the override empty the helper calls uname; force a stub uname that
    # prints nothing so the machine is undetermined and the arch is empty.
    cat > "${STUB}/uname" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' ""
EOF
    chmod +x "${STUB}/uname"
    _run_detect ""
}

# ============================================================================
# aarch64 without L4T: the GPU's compute capability decides between
# arm64_nvidia and arm64_cpu (arm64-nvidia-support Req 5.1, 5.2, 5.7)
# ============================================================================

# _no_l4t [machine] : an aarch64 host that carries no L4T signal.
_no_l4t() {
    export DETECT_ARCH_UNAME_M="${1:-aarch64}"
    export NV_TEGRA_RELEASE_FILE="${FIX}/absent-tegra-release"
    export STUB_DPKG_L4T_VERSION=""
}

# _gpu_caps <text> : nvidia-smi works and answers the capability query with
# <text>, byte for byte (nvidia-smi prints one capability per GPU and line).
_gpu_caps() {
    export STUB_NVIDIA_SMI_OK="1"
    export STUB_NVIDIA_SMI_COMPUTE_CAPS="$1"
}

# _expect_detect <expected> <case> : _run_detect for a loop. A mismatch names
# the case.
_expect_detect() {
    run bash -c ". '${DETECT_SRC}'; detect_target_architecture"
    if [ "$status" -ne 0 ] || [ "$output" != "$1" ]; then
        echo "case: $2"
        echo "expected '$1', got '$output' with status $status"
        return 1
    fi
}

# _capability_queries : how often an nvidia-smi was asked for the compute
# capability since setup.
_capability_queries() {
    grep -c -e '--query-gpu' "$STUB_NVIDIA_SMI_CALLS" || true
}

# _no_nvidia_smi_on_path : take the stub off PATH. A host with an nvidia-smi
# of its own on PATH would answer in its place, so the test is skipped there.
_no_nvidia_smi_on_path() {
    rm -f "${STUB}/nvidia-smi"
    if command -v nvidia-smi >/dev/null 2>&1; then
        skip "this host has an nvidia-smi on PATH"
    fi
}

@test "aarch64, no L4T, one GPU of capability 12.1 -> arm64_nvidia" {
    _no_l4t
    _gpu_caps $'12.1\n'
    _run_detect "arm64_nvidia"
    # Asked once, in the form the design names.
    [ "$(cat "$STUB_NVIDIA_SMI_CALLS")" = "--query-gpu=compute_cap --format=csv,noheader" ]
}

@test "aarch64, no L4T, two GPUs of capability 12.1 -> arm64_nvidia" {
    _no_l4t
    _gpu_caps $'12.1\n12.1\n'
    _run_detect "arm64_nvidia"
}

@test "aarch64, no L4T, capability 12.1 with spaces and a carriage return -> arm64_nvidia" {
    _no_l4t
    _gpu_caps $' 12.1 \r\n'
    _run_detect "arm64_nvidia"
}

@test "aarch64, no L4T, capability 12.1 without a final newline -> arm64_nvidia" {
    _no_l4t
    _gpu_caps "12.1"
    _run_detect "arm64_nvidia"
}

@test "arm64 machine name, no L4T, one GPU of capability 12.1 -> arm64_nvidia" {
    _no_l4t "arm64"
    _gpu_caps $'12.1\n'
    _run_detect "arm64_nvidia"
}

@test "aarch64, no L4T, one GPU of capability 7.5 -> arm64_cpu" {
    _no_l4t
    _gpu_caps $'7.5\n'
    _run_detect "arm64_cpu"
}

@test "aarch64, no L4T, GPUs of capability 12.1 and 7.5 -> arm64_cpu" {
    _no_l4t
    _gpu_caps $'12.1\n7.5\n'
    _run_detect "arm64_cpu"
    _gpu_caps $'7.5\n12.1\n'
    _run_detect "arm64_cpu"
}

@test "aarch64, no L4T, the capability query fails -> arm64_cpu, whatever it printed" {
    _no_l4t
    # Fails without output, as the stub does for every call by default.
    export STUB_NVIDIA_SMI_OK="0"
    _run_detect "arm64_cpu"
    [ "$(_capability_queries)" -eq 1 ]
    # Fails after printing a supported capability.
    _gpu_caps $'12.1\n'
    export STUB_NVIDIA_SMI_COMPUTE_CAPS_RC="1"
    _run_detect "arm64_cpu"
    # Fails as an nvidia-smi that does not know the field does.
    _gpu_caps $'Field "compute_cap" is not a valid field to query.\n'
    export STUB_NVIDIA_SMI_COMPUTE_CAPS_RC="2"
    _run_detect "arm64_cpu"
}

@test "aarch64, no L4T, the capability query prints nothing -> arm64_cpu" {
    _no_l4t
    _gpu_caps ""
    _run_detect "arm64_cpu"
    _gpu_caps $'\n \r\n'
    _run_detect "arm64_cpu"
}

@test "aarch64, no L4T, a capability that is not a number -> arm64_cpu" {
    _no_l4t
    _gpu_caps $'[N/A]\n'
    _run_detect "arm64_cpu"
    _gpu_caps $'12.1\n[N/A]\n'
    _run_detect "arm64_cpu"
}

@test "aarch64, no L4T, a capability is matched exactly, not as a part of 12.1" {
    _no_l4t
    local cap
    for cap in "12.10" "12.0" "12.2" "12" "2.1" "112.1" "12.1.0" "12.1 12.1" "12.1," "*" "1?.1"; do
        _gpu_caps "$cap"$'\n'
        _expect_detect "arm64_cpu" "capability '$cap'"
    done
}

@test "aarch64, no L4T, no nvidia-smi -> arm64_cpu" {
    _no_l4t
    _no_nvidia_smi_on_path
    _run_detect "arm64_cpu"
}

@test "an ARM64_NVIDIA_COMPUTE_CAPS in the environment does not change the supported list" {
    _no_l4t
    export ARM64_NVIDIA_COMPUTE_CAPS="7.5"
    _gpu_caps $'7.5\n'
    _run_detect "arm64_cpu"
    _gpu_caps $'12.1\n'
    _run_detect "arm64_nvidia"
}

# ============================================================================
# aarch64 with an L4T signal: unchanged, whatever the GPU probe reports
# (arm64-nvidia-support Req 5.3)
# ============================================================================

# The L4T hosts of the cases above, by name.
L4T_HOSTS=(r32 r35 r36 r38 r39-thor r39-orin r39-no-device-tree
           r39-tegra264-like r36-thor r28 dpkg-35 dpkg-36 dpkg-32 dpkg-38
           dpkg-39-thor dpkg-39-orin r36-dpkg-35)

# _l4t_host <name> : set up one of them, or "none" for a host without L4T.
_l4t_host() {
    rm -f "${FIX}/nv_tegra_release" "${FIX}/compatible"
    export NV_TEGRA_RELEASE_FILE="${FIX}/absent-tegra-release"
    export DEVICE_TREE_COMPATIBLE_FILE="${FIX}/no-such-device-tree-compatible"
    export STUB_DPKG_L4T_VERSION=""
    case "$1" in
        none) ;;
        r32) _tegra_release "# R32 (release), REVISION: 7.1, GCID: 12345, BOARD: t210ref" ;;
        r35) _tegra_release "# R35 (release), REVISION: 4.1, GCID: 12345, BOARD: t186ref" ;;
        r36) _tegra_release "# R36 (release), REVISION: 2.0, GCID: 12345, BOARD: t234" ;;
        r38) _tegra_release "# R38 (release), REVISION: 4.0, GCID: 12345, BOARD: generic" ;;
        r39-thor)
            _tegra_release "# R39 (release), REVISION: 2.0, GCID: 12345, BOARD: generic"
            _compatible "${THOR_COMPATIBLE[@]}" ;;
        r39-orin)
            _tegra_release "# R39 (release), REVISION: 2.0, GCID: 12345, BOARD: generic"
            _compatible "${ORIN_COMPATIBLE[@]}" ;;
        r39-no-device-tree)
            _tegra_release "# R39 (release), REVISION: 2.0, GCID: 12345, BOARD: generic" ;;
        r39-tegra264-like)
            _tegra_release "# R39 (release), REVISION: 2.0, GCID: 12345, BOARD: generic"
            _compatible nvidia,p3768-0000+p3767-0005 nvidia,tegra264-like nvidia,tegra234 ;;
        r36-thor)
            _tegra_release "# R36 (release), REVISION: 4.0, GCID: 12345, BOARD: generic"
            _compatible "${THOR_COMPATIBLE[@]}" ;;
        r28) _tegra_release "# R28 (release), REVISION: 2.1" ;;
        dpkg-35) export STUB_DPKG_L4T_VERSION="35.4.1-20230801212816" ;;
        dpkg-36) export STUB_DPKG_L4T_VERSION="36.2.0-20231201000000" ;;
        dpkg-32) export STUB_DPKG_L4T_VERSION="32.7.1-20220219090344" ;;
        dpkg-38) export STUB_DPKG_L4T_VERSION="38.4.0-20251201000000" ;;
        dpkg-39-thor)
            export STUB_DPKG_L4T_VERSION="39.2.0-20260901000000"
            _compatible "${THOR_COMPATIBLE[@]}" ;;
        dpkg-39-orin)
            export STUB_DPKG_L4T_VERSION="39.2.0-20260901000000"
            _compatible "${ORIN_COMPATIBLE[@]}" ;;
        r36-dpkg-35)
            _tegra_release "# R36 (release), REVISION: 2.0"
            export STUB_DPKG_L4T_VERSION="35.4.1-20230801212816" ;;
        *) echo "unknown L4T host: $1"; return 1 ;;
    esac
}

# _l4t_result <name> : what the cases above assert for that host (nothing for
# an undetermined one).
_l4t_result() {
    case "$1" in
        r35|dpkg-35) printf 'arm64_jp5' ;;
        r36|r36-thor|dpkg-36|r36-dpkg-35) printf 'arm64_jp6' ;;
        r38|r39-thor|dpkg-38|dpkg-39-thor) printf 'arm64_jp7' ;;
        r32|r28|r39-orin|r39-no-device-tree|r39-tegra264-like|dpkg-32|dpkg-39-orin) ;;
        *) echo "unknown L4T host: $1"; return 1 ;;
    esac
}

@test "the L4T host fixtures give the results the cases above assert" {
    local host
    export DETECT_ARCH_UNAME_M="aarch64"
    for host in "${L4T_HOSTS[@]}"; do
        _l4t_host "$host"
        _expect_detect "$(_l4t_result "$host")" "$host"
    done
    [ "${#L4T_HOSTS[@]}" -eq 17 ]
}

@test "every L4T host keeps its result with a GPU of capability 12.1, and its GPU is not asked" {
    local host machine
    _gpu_caps $'12.1\n'
    for machine in aarch64 arm64; do
        export DETECT_ARCH_UNAME_M="$machine"
        for host in "${L4T_HOSTS[@]}"; do
            _l4t_host "$host"
            _expect_detect "$(_l4t_result "$host")" "$machine $host"
        done
    done
    # R32 and an Orin on R39 stay undetermined: the table says so.
    [ -z "$(_l4t_result r32)" ]
    [ -z "$(_l4t_result r39-orin)" ]
    [ -z "$(_l4t_result dpkg-32)" ]
    [ -z "$(_l4t_result dpkg-39-orin)" ]
    [ "$(_capability_queries)" -eq 0 ]
}

# ============================================================================
# x86_64: unchanged (arm64-nvidia-support Req 5.4)
# ============================================================================

@test "x86_64: a GPU of capability 12.1 -> x86_64_nvidia, and the capability is not asked for" {
    export DETECT_ARCH_UNAME_M="x86_64"
    _gpu_caps $'12.1\n'
    _run_detect "x86_64_nvidia"
    [ "$(_capability_queries)" -eq 0 ]
}

@test "x86_64: no NVIDIA runtime, a capability answer of 12.1 does not make it one -> x86_64" {
    export DETECT_ARCH_UNAME_M="x86_64"
    _gpu_caps $'12.1\n'
    export STUB_NVIDIA_SMI_OK="0"
    _run_detect "x86_64"
    [ "$(_capability_queries)" -eq 0 ]
}

# ============================================================================
# The nvidia-smi that WSL2 provides (arm64-nvidia-support Req 5.5)
# ============================================================================

# _wsl_nvidia_smi <text> : an nvidia-smi at the path of
# DETECT_ARCH_WSL_NVIDIA_SMI. It answers the capability query with <text> and
# fails every other call. Its calls are recorded with the prefix "wsl: ".
_wsl_nvidia_smi() {
    mkdir -p "${FIX}/wsl/lib"
    cat > "${FIX}/wsl/lib/nvidia-smi" <<'EOF'
#!/usr/bin/env bash
printf 'wsl: %s\n' "$*" >> "${STUB_NVIDIA_SMI_CALLS:-/dev/null}"
[ "$*" = "--query-gpu=compute_cap --format=csv,noheader" ] || exit 1
printf '%s' "${STUB_WSL_NVIDIA_SMI_COMPUTE_CAPS:-}"
EOF
    chmod +x "${FIX}/wsl/lib/nvidia-smi"
    export DETECT_ARCH_WSL_NVIDIA_SMI="${FIX}/wsl/lib/nvidia-smi"
    export STUB_WSL_NVIDIA_SMI_COMPUTE_CAPS="$1"
}

@test "aarch64, no L4T, nvidia-smi only where WSL2 provides it, capability 12.1 -> arm64_nvidia" {
    _no_l4t
    _no_nvidia_smi_on_path
    _wsl_nvidia_smi $'12.1\n'
    _run_detect "arm64_nvidia"
    [ "$(cat "$STUB_NVIDIA_SMI_CALLS")" = "wsl: --query-gpu=compute_cap --format=csv,noheader" ]
}

@test "aarch64, no L4T, nvidia-smi only where WSL2 provides it, capability 7.5 -> arm64_cpu" {
    _no_l4t
    _no_nvidia_smi_on_path
    _wsl_nvidia_smi $'7.5\n'
    _run_detect "arm64_cpu"
}

@test "aarch64, no L4T, the file at the WSL2 path is not executable -> arm64_cpu" {
    _no_l4t
    _no_nvidia_smi_on_path
    _wsl_nvidia_smi $'12.1\n'
    chmod -x "${FIX}/wsl/lib/nvidia-smi"
    _run_detect "arm64_cpu"
    [ ! -s "$STUB_NVIDIA_SMI_CALLS" ]
}

@test "aarch64, no L4T, a directory at the WSL2 path is not an nvidia-smi -> arm64_cpu" {
    _no_l4t
    _no_nvidia_smi_on_path
    mkdir -p "${FIX}/wsl/lib/nvidia-smi"
    export DETECT_ARCH_WSL_NVIDIA_SMI="${FIX}/wsl/lib/nvidia-smi"
    _run_detect "arm64_cpu"
}

@test "aarch64, no L4T, an nvidia-smi on PATH is asked, not the WSL2 copy" {
    _no_l4t
    _wsl_nvidia_smi $'12.1\n'
    _gpu_caps $'7.5\n'
    _run_detect "arm64_cpu"
    [ "$(cat "$STUB_NVIDIA_SMI_CALLS")" = "--query-gpu=compute_cap --format=csv,noheader" ]
}

@test "the WSL2 copy is looked for at /usr/lib/wsl/lib/nvidia-smi unless DETECT_ARCH_WSL_NVIDIA_SMI names another path" {
    # The default cannot be exercised without that file; pin it in the source.
    [ "$(grep -c -F 'wsl_smi="${DETECT_ARCH_WSL_NVIDIA_SMI:-/usr/lib/wsl/lib/nvidia-smi}"' "$DETECT_SRC")" -eq 1 ]
}

# ============================================================================
# Property 2: detection is a function of machine, L4T signal and GPU probe
# ============================================================================

# The states of the GPU probe, by name. _gpu_state sets one up.
GPU_STATES=(fails works-without-a-capability one-12.1 two-12.1 padded-12.1
            one-7.5 12.1-and-7.5 fails-after-12.1 only-the-capability-12.1)

# _gpu_state <name> : how nvidia-smi answers.
#   fails                      every call fails (the stub's default)
#   works-without-a-capability  every call succeeds and prints nothing
#   one-12.1, two-12.1, padded-12.1, one-7.5, 12.1-and-7.5
#                              it works; the capability query prints these
#   fails-after-12.1           it works; the capability query prints 12.1 and
#                              then fails
#   only-the-capability-12.1   every call fails but the capability query,
#                              which prints 12.1
_gpu_state() {
    unset STUB_NVIDIA_SMI_COMPUTE_CAPS STUB_NVIDIA_SMI_COMPUTE_CAPS_RC
    export STUB_NVIDIA_SMI_OK="1"
    case "$1" in
        fails) export STUB_NVIDIA_SMI_OK="0" ;;
        works-without-a-capability) ;;
        one-12.1) export STUB_NVIDIA_SMI_COMPUTE_CAPS=$'12.1\n' ;;
        two-12.1) export STUB_NVIDIA_SMI_COMPUTE_CAPS=$'12.1\n12.1\n' ;;
        padded-12.1) export STUB_NVIDIA_SMI_COMPUTE_CAPS=$' 12.1 \r\n' ;;
        one-7.5) export STUB_NVIDIA_SMI_COMPUTE_CAPS=$'7.5\n' ;;
        12.1-and-7.5) export STUB_NVIDIA_SMI_COMPUTE_CAPS=$'12.1\n7.5\n' ;;
        fails-after-12.1)
            export STUB_NVIDIA_SMI_COMPUTE_CAPS=$'12.1\n'
            export STUB_NVIDIA_SMI_COMPUTE_CAPS_RC="1" ;;
        only-the-capability-12.1)
            export STUB_NVIDIA_SMI_OK="0"
            export STUB_NVIDIA_SMI_COMPUTE_CAPS=$'12.1\n' ;;
        *) echo "unknown GPU state: $1"; return 1 ;;
    esac
}

# _all_gpus_supported <gpu-state> : 0 when, in that state, nvidia-smi lists at
# least one GPU and every GPU reports capability 12.1.
_all_gpus_supported() {
    case "$1" in
        one-12.1|two-12.1|padded-12.1|only-the-capability-12.1) return 0 ;;
        *) return 1 ;;
    esac
}

# _before <machine> <l4t-host> <gpu-state> : what detect_target_architecture
# printed before arm64_nvidia existed. On aarch64 the GPU had no part in it.
# On x86_64 the L4T signal had none, and an NVIDIA runtime was detectable when
# a plain `nvidia-smi` succeeded (these tests give it no other sign of one).
_before() {
    case "$1" in
        aarch64|arm64)
            if [ "$2" = "none" ]; then
                printf 'arm64_cpu'
            else
                _l4t_result "$2"
            fi ;;
        x86_64|amd64)
            case "$3" in
                fails|only-the-capability-12.1) printf 'x86_64' ;;
                *) printf 'x86_64_nvidia' ;;
            esac ;;
    esac
}

@test "Property 2: only an aarch64 host without L4T whose GPUs all report 12.1 changes, to arm64_nvidia" {
    local machine host gpu expected changed=0 checked=0
    for machine in aarch64 arm64 x86_64 amd64 riscv64; do
        export DETECT_ARCH_UNAME_M="$machine"
        # No L4T; a release file that is unsupported, supported, undetermined;
        # a package version that is supported, unsupported.
        for host in none r32 r35 r39-orin dpkg-38 dpkg-32; do
            _l4t_host "$host"
            for gpu in "${GPU_STATES[@]}"; do
                _gpu_state "$gpu"
                expected="$(_before "$machine" "$host" "$gpu")"
                case "$machine/$host" in
                    aarch64/none|arm64/none)
                        if _all_gpus_supported "$gpu"; then
                            expected="arm64_nvidia"
                            changed=$((changed + 1))
                        fi ;;
                esac
                _expect_detect "$expected" "machine=$machine l4t=$host gpu=$gpu"
                checked=$((checked + 1))
            done
        done
    done
    # 5 machines x 6 hosts x 9 GPU states; 2 machines x 4 GPU states changed.
    [ "${#GPU_STATES[@]}" -eq 9 ]
    [ "$checked" -eq 270 ]
    [ "$changed" -eq 8 ]
}

# ============================================================================
# detect_arm64_nvidia_gpu_report: the GPU the arm64 NVIDIA LocalServer does not
# support, for setup_station.sh's message (arm64-nvidia-support Req 6.6)
# ============================================================================

# _run_report <expected> : source the helper and assert what the report prints
# and a zero exit code.
_run_report() {
    run bash -c ". '${DETECT_SRC}'; detect_arm64_nvidia_gpu_report"
    [ "$status" -eq 0 ]
    [ "$output" = "$1" ]
}

@test "report: no NVIDIA GPU detectable -> nothing" {
    # nvidia-smi fails every call.
    _run_report ""
    # nvidia-smi works and lists no GPU.
    _gpu_caps ""
    export STUB_NVIDIA_SMI_LIST="No devices found."
    _run_report ""
}

@test "report: no nvidia-smi -> nothing" {
    _no_nvidia_smi_on_path
    _run_report ""
}

@test "report: every GPU reports a supported capability -> nothing" {
    _gpu_caps $'12.1\n'
    _run_report ""
    _gpu_caps $'12.1\n12.1\n'
    _run_report ""
}

@test "report: a GPU of another capability -> the capabilities read" {
    _gpu_caps $'7.5\n'
    _run_report "7.5"
    _gpu_caps $' 7.5 \r\n'
    _run_report "7.5"
    _gpu_caps $'12.1\n7.5\n'
    _run_report "12.1, 7.5"
    _gpu_caps $'8.7\n7.5\n6.1\n'
    _run_report "8.7, 7.5, 6.1"
}

@test "report: a GPU is listed and the capability query gives nothing -> unreadable" {
    export STUB_NVIDIA_SMI_LIST="GPU 0: Tesla T4 (UUID: GPU-00000000-0000-0000-0000-000000000000)"
    # The query fails (the stub's answer to every call).
    _run_report "unreadable"
    # The query fails with a message, as for a field nvidia-smi does not know.
    _gpu_caps $'Field "compute_cap" is not a valid field to query.\n'
    export STUB_NVIDIA_SMI_COMPUTE_CAPS_RC="2"
    _run_report "unreadable"
    # The query succeeds and prints nothing.
    _gpu_caps ""
    export STUB_NVIDIA_SMI_COMPUTE_CAPS_RC="0"
    _run_report "unreadable"
}

@test "report: the nvidia-smi that WSL2 provides is asked when PATH has none" {
    _no_nvidia_smi_on_path
    _wsl_nvidia_smi $'7.5\n'
    _run_report "7.5"
    _wsl_nvidia_smi $'12.1\n'
    _run_report ""
}

@test "report and detection agree: a report is printed only for a host that is not arm64_nvidia" {
    local gpu arch report
    _no_l4t
    for gpu in "${GPU_STATES[@]}"; do
        _gpu_state "$gpu"
        arch="$(bash -c ". '${DETECT_SRC}'; detect_target_architecture")"
        report="$(bash -c ". '${DETECT_SRC}'; detect_arm64_nvidia_gpu_report")"
        echo "gpu=$gpu arch='$arch' report='$report'"
        if _all_gpus_supported "$gpu"; then
            [ "$arch" = "arm64_nvidia" ]
            [ -z "$report" ]
        else
            [ "$arch" = "arm64_cpu" ]
        fi
        case "$gpu" in
            one-7.5) [ "$report" = "7.5" ] ;;
            12.1-and-7.5) [ "$report" = "12.1, 7.5" ] ;;
        esac
    done
}

@test "what nvidia-smi writes to its error output never reaches the caller" {
    # `run` captures both streams, so each exact comparison covers it.
    export STUB_NVIDIA_SMI_STDERR="NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver."
    _no_l4t
    _run_detect "arm64_cpu"
    _run_report ""
    _gpu_caps $'12.1\n'
    _run_detect "arm64_nvidia"
    _run_report ""
    _gpu_caps $'7.5\n'
    _run_detect "arm64_cpu"
    _run_report "7.5"
    _gpu_caps ""
    export STUB_NVIDIA_SMI_LIST="GPU 0: Tesla T4 (UUID: GPU-00000000-0000-0000-0000-000000000000)"
    _run_report "unreadable"
    # The stub did write: the same call outside the helper shows it.
    run nvidia-smi -L
    [ "${lines[0]}" = "$STUB_NVIDIA_SMI_STDERR" ]
}

# ============================================================================
# The helper under quick setup's shell options
# ============================================================================

@test "both functions run under 'set -u', which run.sh sets before it sources the helper" {
    _no_l4t
    # The default of DETECT_ARCH_WSL_NVIDIA_SMI is expanded too; the stub on
    # PATH is the nvidia-smi that answers.
    unset DETECT_ARCH_WSL_NVIDIA_SMI
    run bash -uc ". '${DETECT_SRC}'; detect_target_architecture; echo; detect_arm64_nvidia_gpu_report; echo"
    [ "$status" -eq 0 ]
    [ "$output" = "arm64_cpu" ]
    _gpu_caps $'7.5\n'
    run bash -uc ". '${DETECT_SRC}'; detect_target_architecture; echo; detect_arm64_nvidia_gpu_report; echo"
    [ "$status" -eq 0 ]
    [ "${lines[0]}" = "arm64_cpu" ]
    [ "${lines[1]}" = "7.5" ]
    _gpu_caps $'12.1\n'
    run bash -uc ". '${DETECT_SRC}'; detect_target_architecture; echo; detect_arm64_nvidia_gpu_report; echo"
    [ "$status" -eq 0 ]
    [ "$output" = "arm64_nvidia" ]
}

@test "sourcing the helper prints nothing and leaves the shell's options and status alone" {
    run bash -c "set -eu; . '${DETECT_SRC}'; echo \"flags=\$-\""
    [ "$status" -eq 0 ]
    [ "${#lines[@]}" -eq 1 ]
    [[ "$output" == flags=*e* ]]
    [[ "$output" == flags=*u* ]]
}
