#!/bin/bash
#
# detect_arch.sh — Station DDA Target_Architecture detection for Quick Setup.
#
# Exposes one pure function, detect_target_architecture, that prints exactly
# one of:
#     x86_64 | x86_64_nvidia | arm64_cpu | arm64_nvidia | arm64_jp5 |
#     arm64_jp6 | arm64_jp7
# or nothing (empty output) when the architecture cannot be resolved to the
# fixed set. It is read-only (no system changes) and NEVER exits non-zero, so
# the caller can capture its output without risking the provisioning run
# (device-arch-compatibility Requirements 1.1-1.5).
#
# Source it and call the function:
#     . detect_arch.sh
#     arch="$(detect_target_architecture)"
#
# On aarch64/arm64 the JetPack major is derived from the installed L4T release
# (which distinguishes JetPack 5/6/7 — the kernel CPU arch does not): R35 is
# arm64_jp5, R36 is arm64_jp6, and R38 (JetPack 7.0/7.1, Thor only) is
# arm64_jp7. R39 (JetPack 7.2) runs on both Thor and Orin, and the JP7 build
# targets Thor's GPU, so R39 is arm64_jp7 only when the device tree names the
# Thor SoC (nvidia,tegra264); an Orin on R39 stays undetermined. An aarch64
# host with no L4T at all is a non-Jetson arm64 host. It is arm64_nvidia when
# nvidia-smi lists at least one NVIDIA GPU and every GPU it lists reports a
# CUDA compute capability of ARM64_NVIDIA_COMPUTE_CAPS (below): the GPUs the
# arm64 NVIDIA LocalServer image carries GPU code for (arm64-nvidia-support
# Requirement 5). Otherwise it is a generic arm64 CPU host (arm64_cpu): no
# NVIDIA GPU, a GPU of another capability, or a capability that cannot be
# read. An L4T release outside the supported set (e.g. JetPack 4's R32) stays
# undetermined rather than being misreported as CPU, whatever GPU the host
# has. On x86_64/amd64 the value is x86_64_nvidia when an NVIDIA GPU runtime
# is detectable, else x86_64.
#
# A second function, detect_arm64_nvidia_gpu_report, serves the station
# setup's message about an NVIDIA GPU that the arm64 NVIDIA LocalServer does
# not support (see the function).
#
# Detection sources are overridable via environment variables so the function
# is unit-testable with fixtures:
#     NV_TEGRA_RELEASE_FILE     path to the L4T release file
#                               (default /etc/nv_tegra_release)
#     NVIDIA_PROC_VERSION_FILE  path to the NVIDIA kernel-module version file
#                               (default /proc/driver/nvidia/version)
#     DEVICE_TREE_COMPATIBLE_FILE  path to the device tree's NUL-separated
#                               compatible list
#                               (default /proc/device-tree/compatible)
#     DETECT_ARCH_UNAME_M       overrides the `uname -m` machine name
#     DETECT_ARCH_WSL_NVIDIA_SMI  path to the nvidia-smi that WSL2 provides,
#                               queried on aarch64 when PATH has no nvidia-smi
#                               (it is not on root's PATH there)
#                               (default /usr/lib/wsl/lib/nvidia-smi)
# The dpkg-query / nvidia-smi / lspci probes resolve through PATH so they can
# be stubbed in tests.

# The CUDA compute capabilities of the NVIDIA GPUs that the arm64 NVIDIA
# LocalServer image carries GPU code for (space-separated, <major>.<minor> as
# `nvidia-smi --query-gpu=compute_cap` prints them). A GPU of another
# capability cannot run that image's GPU code, so its host stays arm64_cpu.
#
# This is a copy of ARM64_NVIDIA_COMPUTE_CAPS in
# scripts/build-target-derivation.sh, the list the image is built for. This
# file ships to devices in the quick setup bundle, without the build scripts,
# so it cannot source that one;
# test/backend-test/build_save_pkgs/test_build_target_derivation.py fails when
# the two lists differ. To support another GPU generation, add its capability
# there and here, and rebuild.
ARM64_NVIDIA_COMPUTE_CAPS="12.1"

# _detect_arch_machine -> the CPU machine name (uname -m), honoring an override.
_detect_arch_machine() {
    if [ -n "${DETECT_ARCH_UNAME_M:-}" ]; then
        printf '%s' "$DETECT_ARCH_UNAME_M"
    else
        uname -m 2>/dev/null || true
    fi
}

# _detect_is_thor -> 0 (true) when the device tree's compatible list names the
# Jetson Thor SoC (nvidia,tegra264), else 1. Read-only.
_detect_is_thor() {
    local file="${DEVICE_TREE_COMPATIBLE_FILE:-/proc/device-tree/compatible}"
    [ -r "$file" ] || return 1
    tr '\0' '\n' < "$file" 2>/dev/null | grep -qxF 'nvidia,tegra264'
}

# _detect_jetpack_arch_from_major <major> -> the arch token for a supported
# L4T major (35/36/38, and 39 on Thor), else nothing (JetPack 4's R32 is no
# longer supported).
_detect_jetpack_arch_from_major() {
    case "$1" in
        35) printf 'arm64_jp5' ;;
        36) printf 'arm64_jp6' ;;
        38) printf 'arm64_jp7' ;;
        # JetPack 7.2 (R39) also runs on Orin, which the JP7 build does not
        # support. The if keeps the exit status 0 on a non-Thor device.
        39) if _detect_is_thor; then printf 'arm64_jp7'; fi ;;
        *)  : ;;   # unknown / empty -> undetermined
    esac
}

# _detect_jetpack_from_tegra_release <file> -> arm64_jp{5,6,7} or nothing.
# The first line of nv_tegra_release looks like:
#   # R35 (release), REVISION: 4.1, GCID: ..., BOARD: ...
_detect_jetpack_from_tegra_release() {
    local file="$1" major
    [ -n "$file" ] && [ -r "$file" ] || return 0
    major=$(sed -nE 's/^#[[:space:]]*R([0-9]+).*/\1/p' "$file" 2>/dev/null | head -1)
    _detect_jetpack_arch_from_major "$major"
}

# _detect_jetpack_from_dpkg -> arm64_jp{5,6,7} or nothing.
# Fallback source: the leading major of the nvidia-l4t-core package version,
# e.g. "35.4.1-20230..." -> 35.
_detect_jetpack_from_dpkg() {
    local version major
    command -v dpkg-query >/dev/null 2>&1 || return 0
    version=$(dpkg-query -W -f '${Version}' nvidia-l4t-core 2>/dev/null) || return 0
    major=$(printf '%s' "$version" | sed -nE 's/^([0-9]+).*/\1/p')
    _detect_jetpack_arch_from_major "$major"
}

# _detect_l4t_present -> 0 (true) when this host carries ANY L4T signal (the
# release file or an installed nvidia-l4t-core package), supported or not.
_detect_l4t_present() {
    local file="${NV_TEGRA_RELEASE_FILE:-/etc/nv_tegra_release}" version
    [ -e "$file" ] && return 0
    command -v dpkg-query >/dev/null 2>&1 || return 1
    version=$(dpkg-query -W -f '${Version}' nvidia-l4t-core 2>/dev/null) || return 1
    [ -n "$version" ]
}

# _detect_has_nvidia_gpu -> 0 (true) when an NVIDIA GPU runtime is detectable,
# else 1. Read-only probes only.
_detect_has_nvidia_gpu() {
    local proc_file="${NVIDIA_PROC_VERSION_FILE:-/proc/driver/nvidia/version}"
    if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi >/dev/null 2>&1; then
        return 0
    fi
    if [ -e "$proc_file" ]; then
        return 0
    fi
    if command -v lspci >/dev/null 2>&1 \
            && lspci 2>/dev/null | grep -iE '(VGA|3D)' | grep -qi 'nvidia'; then
        return 0
    fi
    return 1
}

# _detect_nvidia_smi -> prints the nvidia-smi to query: the one on PATH, else
# the copy that WSL2 provides, which is not on root's PATH there. Status 1 and
# no output when the host has neither.
_detect_nvidia_smi() {
    local wsl_smi="${DETECT_ARCH_WSL_NVIDIA_SMI:-/usr/lib/wsl/lib/nvidia-smi}"
    if command -v nvidia-smi >/dev/null 2>&1; then
        printf 'nvidia-smi'
    elif [ -x "$wsl_smi" ]; then
        printf '%s' "$wsl_smi"
    else
        return 1
    fi
}

# _detect_nvidia_compute_caps -> the CUDA compute capability of every NVIDIA
# GPU that nvidia-smi lists, one per line (e.g. "12.1"), without surrounding
# whitespace. Status 1 and no output when there is no nvidia-smi, when the
# query fails, or when it lists no GPU. Read-only.
_detect_nvidia_compute_caps() {
    local smi caps
    smi="$(_detect_nvidia_smi)" || return 1
    caps="$("$smi" --query-gpu=compute_cap --format=csv,noheader 2>/dev/null)" \
        || return 1
    caps="$(printf '%s\n' "$caps" \
        | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e '/^$/d')"
    [ -n "$caps" ] || return 1
    printf '%s\n' "$caps"
}

# _detect_compute_caps_supported <caps> -> 0 (true) when every line of <caps>
# is, exactly, an entry of ARM64_NVIDIA_COMPUTE_CAPS, else 1.
_detect_compute_caps_supported() {
    local cap known found
    while IFS= read -r cap; do
        found=0
        for known in $ARM64_NVIDIA_COMPUTE_CAPS; do
            if [ "$cap" = "$known" ]; then
                found=1
                break
            fi
        done
        [ "$found" -eq 1 ] || return 1
    done <<EOF
$1
EOF
    return 0
}

# _detect_arm64_nvidia_supported -> 0 (true) when nvidia-smi lists at least
# one NVIDIA GPU and every GPU it lists reports a compute capability of
# ARM64_NVIDIA_COMPUTE_CAPS, else 1: no nvidia-smi, no GPU, a capability that
# cannot be read, or a GPU of another capability. Read-only.
_detect_arm64_nvidia_supported() {
    local caps
    caps="$(_detect_nvidia_compute_caps)" || return 1
    _detect_compute_caps_supported "$caps"
}

# detect_arm64_nvidia_gpu_report -> for the station setup's message about an
# NVIDIA GPU that the arm64 NVIDIA LocalServer does not support (on an aarch64
# host without L4T, detect_target_architecture then prints arm64_cpu). Prints
#     nothing       when no NVIDIA GPU is detectable, and when every GPU
#                   reports a supported compute capability;
#     e.g. "7.5"    the compute capabilities read, joined with ", ", when one
#                   of them is not supported;
#     "unreadable"  when nvidia-smi lists a GPU and reports no capability.
# Read-only, and never exits non-zero.
detect_arm64_nvidia_gpu_report() {
    local smi caps cap report=""
    smi="$(_detect_nvidia_smi)" || return 0
    if caps="$(_detect_nvidia_compute_caps)"; then
        if ! _detect_compute_caps_supported "$caps"; then
            while IFS= read -r cap; do
                report="${report:+$report, }$cap"
            done <<EOF
$caps
EOF
            printf '%s' "$report"
        fi
    elif "$smi" -L 2>/dev/null | grep -qE '^GPU [0-9]+:'; then
        printf 'unreadable'
    fi
    return 0
}

# detect_target_architecture -> prints one fixed-set value or nothing.
# Never exits non-zero.
detect_target_architecture() {
    local machine arch=""
    machine="$(_detect_arch_machine)"
    case "$machine" in
        aarch64|arm64)
            arch="$(_detect_jetpack_from_tegra_release \
                "${NV_TEGRA_RELEASE_FILE:-/etc/nv_tegra_release}")"
            [ -n "$arch" ] || arch="$(_detect_jetpack_from_dpkg)"
            # No L4T at all: a non-Jetson arm64 host. With NVIDIA GPUs that
            # all report a supported compute capability it runs the arm64
            # NVIDIA LocalServer; any other is a generic arm64 CPU host.
            if [ -z "$arch" ] && ! _detect_l4t_present; then
                if _detect_arm64_nvidia_supported; then
                    arch="arm64_nvidia"
                else
                    arch="arm64_cpu"
                fi
            fi
            ;;
        x86_64|amd64)
            if _detect_has_nvidia_gpu; then
                arch="x86_64_nvidia"
            else
                arch="x86_64"
            fi
            ;;
        *)
            arch=""
            ;;
    esac
    printf '%s' "$arch"
    return 0
}
