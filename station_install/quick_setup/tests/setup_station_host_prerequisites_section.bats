#!/usr/bin/env bats
#
# setup_station.sh's "Checking host prerequisites (systemd, GPU containers)"
# section (arm64-nvidia-support tasks 6.3 to 6.6, Requirement 6). Before
# Greengrass is installed, the script stops on a host that does not run
# systemd and, on a host classified arm64_nvidia, on one whose containers do
# not get the GPU. It says so when an arm64 host has an NVIDIA GPU that the
# GPU LocalServer does not support, and under WSL2 it prints the settings a
# device needs there. It installs nothing, and it neither reads nor changes
# anything on the Windows side.
#
# The section is cut out of the real script between its banner and the next
# one, and sourced with a stub `docker` that records its calls, the helpers it
# needs from the top of setup_station.sh (add_error, add_warning, run_cmd) and
# an EXIT trap in the place of the script's summary. The architecture comes
# from DDA_PLATFORM_VARIANT, as under quick setup, or from the real
# detect_arch.sh, which the section finds beside itself and whose probes are
# stubbed as in detect_arch.bats.

setup() {
    WORK="$(mktemp -d)"
    STATION_DIR="$(cd "${BATS_TEST_DIRNAME}/../.." && pwd)"
    SETUP_STATION="${STATION_DIR}/setup_station.sh"
    local start end
    start=$(grep -n '^echo "▶ Checking host prerequisites (systemd, GPU containers)..."' "$SETUP_STATION" | cut -d: -f1)
    end=$(grep -n '^echo "▶ Installing Greengrass Core..."' "$SETUP_STATION" | cut -d: -f1)
    [ -n "$start" ] && [ -n "$end" ] && [ "$start" -lt "$end" ]
    sed -n "${start},$((end - 1))p" "$SETUP_STATION" > "$WORK/section.sh"
    SECTION_START="$start"

    # The section looks for the detection helper in its own directory and in
    # quick_setup/ below it, where the repository and the bundle have it.
    mkdir -p "$WORK/quick_setup" "$WORK/bin" "$WORK/fix"
    cp "${STATION_DIR}/quick_setup/detect_arch.sh" "$WORK/quick_setup/detect_arch.sh"

    # docker: records its arguments, prints and exits as a test says.
    cat > "$WORK/bin/docker" <<'EOF'
#!/usr/bin/env bash
printf 'docker %s\n' "$*" >> "$DOCKER_CALLS"
[ -n "${STUB_DOCKER_STDOUT:-}" ] && printf '%s\n' "$STUB_DOCKER_STDOUT"
[ -n "${STUB_DOCKER_STDERR:-}" ] && printf '%s\n' "$STUB_DOCKER_STDERR" >&2
exit "${STUB_DOCKER_RC:-0}"
EOF
    # nvidia-smi, for detect_arch.sh: answers its two calls when a test sets
    # their variables and fails every other call (no GPU).
    cat > "$WORK/bin/nvidia-smi" <<'EOF'
#!/usr/bin/env bash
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
exit 1
EOF
    # dpkg-query, for detect_arch.sh: no nvidia-l4t-core package.
    cat > "$WORK/bin/dpkg-query" <<'EOF'
#!/usr/bin/env bash
exit 1
EOF
    # Commands that reach the Windows side from a WSL2 distribution. The
    # section must call none of them.
    local name
    for name in powershell.exe cmd.exe wsl.exe wslpath wslvar wslinfo; do
        cat > "$WORK/bin/$name" <<'EOF'
#!/usr/bin/env bash
printf '%s %s\n' "$(basename "$0")" "$*" >> "$WINDOWS_CALLS"
exit 0
EOF
    done
    # Commands the script installs and configures with elsewhere. The
    # section must call none of them either: it installs nothing.
    for name in apt-get apt dpkg snap curl wget pip pip3 systemctl service nvidia-ctk modprobe; do
        cat > "$WORK/bin/$name" <<'EOF'
#!/usr/bin/env bash
printf '%s %s\n' "$(basename "$0")" "$*" >> "$INSTALL_CALLS"
exit 0
EOF
    done
    chmod +x "$WORK/bin/"*

    # The helpers of setup_station.sh that the section calls, and its summary:
    # the EXIT trap runs whether the section ends or exits, as the script's
    # does, and prints the last line of the output. run_cmd and apt_run, with
    # which the script changes the host, are recorded like the commands above.
    cat > "$WORK/run-section.sh" <<'EOF'
#!/usr/bin/env bash
ERRORS=()
WARNINGS=()
completed=0
add_error() { ERRORS+=("$1"); echo "ERROR: $1" | tee -a "$LOG_FILE"; }
add_warning() { WARNINGS+=("$1"); echo "WARNING: $1" | tee -a "$LOG_FILE"; }
run_cmd() { echo "run_cmd $1" >> "$INSTALL_CALLS"; eval "$1" >> "$LOG_FILE" 2>&1; }
apt_run() { echo "apt_run $1" >> "$INSTALL_CALLS"; }
trap 'echo "status=$? errors=${#ERRORS[@]} warnings=${#WARNINGS[@]} completed=$completed"' EXIT
. "$1"
completed=1
EOF

    export DOCKER_CALLS="$WORK/docker-calls" WINDOWS_CALLS="$WORK/windows-calls"
    export INSTALL_CALLS="$WORK/install-calls" LOG_FILE="$WORK/install.log"
    : > "$DOCKER_CALLS"
    : > "$WINDOWS_CALLS"
    : > "$INSTALL_CALLS"
    : > "$LOG_FILE"

    # Unless a test says otherwise: a host that runs systemd, not under WSL2.
    mkdir -p "$WORK/fix/run-systemd-system"
    export DDA_SYSTEMD_RUNTIME_DIR="$WORK/fix/run-systemd-system"
    printf '6.8.0-1021-aws\n' > "$WORK/fix/osrelease"
    export DDA_KERNEL_OSRELEASE_FILE="$WORK/fix/osrelease"
    # For detect_arch.sh: an aarch64 host without L4T, whose nvidia-smi fails.
    export DETECT_ARCH_UNAME_M="aarch64"
    export NV_TEGRA_RELEASE_FILE="$WORK/fix/no-such-tegra-release"
    export NVIDIA_PROC_VERSION_FILE="$WORK/fix/no-such-nvidia-version"
    export DEVICE_TREE_COMPATIBLE_FILE="$WORK/fix/no-such-compatible"
    export DETECT_ARCH_WSL_NVIDIA_SMI="$WORK/fix/no-such-wsl-nvidia-smi"
    unset DDA_PLATFORM_VARIANT DDA_GPU_CHECK_IMAGE
    unset STUB_DOCKER_STDOUT STUB_DOCKER_STDERR STUB_DOCKER_RC
    unset STUB_NVIDIA_SMI_COMPUTE_CAPS STUB_NVIDIA_SMI_COMPUTE_CAPS_RC
    unset STUB_NVIDIA_SMI_LIST
    # The default image of the GPU container check: a tag with its digest.
    GPU_CHECK_IMAGE="nvcr.io/nvidia/cuda:13.0.2-base-ubuntu24.04@sha256:2ab6381d970b211fb93853796dc6707eb8a72575a375c422b17cf4d8b2641701"
    GPU_CHECK="docker run --rm --gpus all $GPU_CHECK_IMAGE nvidia-smi"
    WSL2_RELEASE="6.18.58.1-microsoft-standard-WSL2"
    CLEAN_END="status=0 errors=0 warnings=0 completed=1"
    # Everything a host prints that passes the systemd check and has no other:
    # the banner, the systemd line, the blank line that ends the section.
    NO_OTHER_CHECK="▶ Checking host prerequisites (systemd, GPU containers)...
✓ systemd is running

${CLEAN_END}"
    # And a host classified arm64_nvidia whose GPU container runs.
    GPU_CHECK_PASSED="▶ Checking host prerequisites (systemd, GPU containers)...
✓ systemd is running
[RUN] ${GPU_CHECK}
✓ A container with all GPUs requested runs nvidia-smi

${CLEAN_END}"
}

teardown() {
    [ -n "${WORK:-}" ] && rm -rf "$WORK"
}

# _run_section : source the section with the stubs first on PATH. The last
# line of its output is "status=<n> errors=<n> warnings=<n> completed=<0|1>".
_run_section() {
    run env PATH="$WORK/bin:$PATH" bash "$WORK/run-section.sh" "$WORK/section.sh"
}

# _supported_caps : the list detect_arch.sh accepts, as the message prints it.
_supported_caps() {
    bash -c '. "$1"; printf "%s" "$ARM64_NVIDIA_COMPUTE_CAPS"' _ "$WORK/quick_setup/detect_arch.sh"
}

# _line_of <fixed text> : the number of the one line of setup_station.sh that
# holds the text.
_line_of() {
    local found
    found=$(grep -n -F -- "$1" "$SETUP_STATION" | cut -d: -f1)
    [[ "$found" =~ ^[0-9]+$ ]] || { echo "not exactly one line holds: $1"; return 1; }
    printf '%s' "$found"
}

@test "the section was found, holds the checks and stands after the Docker setup and before Greengrass" {
    grep -q -F '"${DDA_SYSTEMD_RUNTIME_DIR:-/run/systemd/system}"' "$WORK/section.sh"
    grep -q -F '"${DDA_KERNEL_OSRELEASE_FILE:-/proc/sys/kernel/osrelease}"' "$WORK/section.sh"
    grep -q -F 'docker run --rm --gpus all "$gpu_check_image" nvidia-smi' "$WORK/section.sh"
    grep -q -F "\"\${DDA_GPU_CHECK_IMAGE:-$GPU_CHECK_IMAGE}\"" "$WORK/section.sh"
    # After the last step that sets Docker up (the Jetson runtime block), and
    # before the Greengrass download, the provisioning and the installer.
    local docker jetson install provision installer
    docker=$(_line_of 'echo "▶ Enabling and starting Docker service..."')
    jetson=$(_line_of 'echo "▶ Configuring NVIDIA Container Runtime for Docker (Jetson)..."')
    install=$(_line_of 'echo "▶ Installing Greengrass Core..."')
    provision=$(_line_of 'echo "▶ Provisioning Greengrass Core Device..."')
    installer=$(_line_of '-jar ./GreengrassInstaller/lib/Greengrass.jar')
    [ "$docker" -lt "$jetson" ]
    [ "$jetson" -lt "$SECTION_START" ]
    [ "$SECTION_START" -lt "$install" ]
    [ "$install" -lt "$provision" ]
    [ "$provision" -lt "$installer" ]
}

# ---------------------------------------------------------------------------
# systemd (Requirement 6.1)
# ---------------------------------------------------------------------------

@test "no systemd: stops with status 1 before any docker call and says Greengrass is a systemd service" {
    export DDA_SYSTEMD_RUNTIME_DIR="$WORK/fix/no-such-run-systemd-system"
    # A host whose next step would be the docker call.
    export DDA_PLATFORM_VARIANT="arm64_nvidia"
    _run_section
    [ "$status" -eq 1 ]
    [ "${lines[-1]}" = "status=1 errors=1 warnings=0 completed=0" ]
    [[ "$output" == *"ERROR: systemd is not running on this host. Greengrass is installed as a systemd service, so the setup stops here, before it installs Greengrass."* ]]
    [ ! -s "$DOCKER_CALLS" ]
    [ ! -s "$INSTALL_CALLS" ]
    # Not under WSL2: nothing about WSL.
    [[ "$output" != *"wsl"* ]]
    [[ "$output" != *"WSL"* ]]
    # The message is in the log too.
    grep -q -F "systemd is not running on this host" "$LOG_FILE"
}

@test "no systemd, whatever the architecture: stops with status 1" {
    export DDA_SYSTEMD_RUNTIME_DIR="$WORK/fix/no-such-run-systemd-system"
    local arch
    for arch in arm64_cpu arm64_jp5 arm64_jp6 arm64_jp7 x86_64 x86_64_nvidia ""; do
        export DDA_PLATFORM_VARIANT="$arch"
        _run_section
        echo "architecture '$arch': $output"
        [ "$status" -eq 1 ]
        [ "${lines[-1]}" = "status=1 errors=1 warnings=0 completed=0" ]
        [[ "$output" == *"Greengrass is installed as a systemd service"* ]]
    done
    [ ! -s "$DOCKER_CALLS" ]
}

@test "a file in the place of the systemd directory is not systemd" {
    : > "$WORK/fix/a-file"
    export DDA_SYSTEMD_RUNTIME_DIR="$WORK/fix/a-file"
    export DDA_PLATFORM_VARIANT="x86_64"
    _run_section
    [ "$status" -eq 1 ]
    [[ "$output" == *"systemd is not running on this host"* ]]
}

@test "no systemd under WSL2: the message also names the /etc/wsl.conf setting, and stops before any docker call" {
    export DDA_SYSTEMD_RUNTIME_DIR="$WORK/fix/no-such-run-systemd-system"
    printf '%s\n' "$WSL2_RELEASE" > "$WORK/fix/osrelease"
    export DDA_PLATFORM_VARIANT="arm64_nvidia"
    _run_section
    [ "$status" -eq 1 ]
    [ "${lines[-1]}" = "status=1 errors=1 warnings=0 completed=0" ]
    [[ "$output" == *"Greengrass is installed as a systemd service"* ]]
    [[ "$output" == *"This host runs under WSL2, where /etc/wsl.conf turns systemd on: add the two lines '[boot]' and 'systemd=true' to that file in this distribution, run 'wsl --shutdown' in Windows"* ]]
    [ ! -s "$DOCKER_CALLS" ]
    # One error with both parts, and no list of settings for a host that
    # did not pass.
    [[ "$output" != *"instanceIdleTimeout"* ]]
}

# ---------------------------------------------------------------------------
# GPU containers on arm64_nvidia (Requirements 6.2, 6.3)
# ---------------------------------------------------------------------------

@test "arm64_nvidia, the GPU container runs: one docker call with all GPUs requested, and the setup continues" {
    export DDA_PLATFORM_VARIANT="arm64_nvidia"
    export STUB_DOCKER_STDOUT="| NVIDIA-SMI 617.74      Driver Version: 617.74      CUDA Version: 13.4 |"
    _run_section
    [ "$status" -eq 0 ]
    [ "${lines[-1]}" = "$CLEAN_END" ]
    [ "$(cat "$DOCKER_CALLS")" = "$GPU_CHECK" ]
    # What the container printed is in the log, not on the console.
    [ "$output" = "$GPU_CHECK_PASSED" ]
    grep -q -F "NVIDIA-SMI 617.74" "$LOG_FILE"
    [ ! -s "$INSTALL_CALLS" ]
}

@test "the default image of the GPU container check is pinned by digest" {
    # The script pulls this image and runs it as root. A tag alone can be
    # moved to other content; a digest names one manifest list.
    local default pinned
    default=$(sed -n 's/^ *gpu_check_image="\${DDA_GPU_CHECK_IMAGE:-\(.*\)}"$/\1/p' "$WORK/section.sh")
    pinned='^nvcr\.io/nvidia/cuda:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}$'
    [[ "$default" =~ $pinned ]] || { echo "not a tag with a sha256 digest: $default"; return 1; }
    [ "$default" = "$GPU_CHECK_IMAGE" ]
}
@test "arm64_nvidia: DDA_GPU_CHECK_IMAGE names another image for the check" {
    export DDA_PLATFORM_VARIANT="arm64_nvidia"
    export DDA_GPU_CHECK_IMAGE="registry.example/cuda:local"
    _run_section
    [ "$status" -eq 0 ]
    [ "$(cat "$DOCKER_CALLS")" = "docker run --rm --gpus all registry.example/cuda:local nvidia-smi" ]
}

@test "arm64_nvidia, the GPU container fails: stops with status 1, names the three prerequisites and shows the container's error" {
    export DDA_PLATFORM_VARIANT="arm64_nvidia"
    export STUB_DOCKER_RC="125"
    export STUB_DOCKER_STDERR='docker: Error response from daemon: could not select device driver "" with capabilities: [[gpu]].'
    _run_section
    [ "$status" -eq 1 ]
    [ "${lines[-1]}" = "status=1 errors=1 warnings=0 completed=0" ]
    [ "$(cat "$DOCKER_CALLS")" = "$GPU_CHECK" ]
    [[ "$output" == *"ERROR: A container started with all GPUs requested could not run nvidia-smi ($GPU_CHECK)."* ]]
    [[ "$output" == *"the NVIDIA driver (nvidia-smi lists the GPU)"* ]]
    [[ "$output" == *"the NVIDIA Container Toolkit"* ]]
    [[ "$output" == *"Docker's GPU support (sudo nvidia-ctk runtime configure --runtime=docker, then sudo systemctl restart docker)"* ]]
    [[ "$output" == *"The setup stops here, before it installs Greengrass, and has installed none of the three."* ]]
    [[ "$output" == *'could not select device driver "" with capabilities: [[gpu]].'* ]]
    [[ "$output" != *"✓ A container"* ]]
    # Nothing was installed or configured to work around it.
    [ ! -s "$INSTALL_CALLS" ]
    # The error, with the container's output, is in the log too.
    grep -q -F 'could not select device driver "" with capabilities: [[gpu]].' "$LOG_FILE"
}

@test "arm64_nvidia, nvidia-smi fails inside the container: its output is shown too" {
    export DDA_PLATFORM_VARIANT="arm64_nvidia"
    export STUB_DOCKER_RC="255"
    export STUB_DOCKER_STDOUT="Failed to initialize NVML: Unknown Error"
    _run_section
    [ "$status" -eq 1 ]
    [ "${lines[-1]}" = "status=1 errors=1 warnings=0 completed=0" ]
    [[ "$output" == *"Output of that command:"* ]]
    [[ "$output" == *"Failed to initialize NVML: Unknown Error"* ]]
}

@test "arm64_nvidia, the GPU container fails without output: the message says so" {
    export DDA_PLATFORM_VARIANT="arm64_nvidia"
    export STUB_DOCKER_RC="1"
    _run_section
    [ "$status" -eq 1 ]
    [[ "$output" == *"Output of that command:"* ]]
    [[ "$output" == *"(none)"* ]]
}

@test "arm64_nvidia detected by the section itself: the GPU container is checked" {
    # No DDA_PLATFORM_VARIANT (a manual install): detect_arch.sh classifies
    # this aarch64 host without L4T by its GPU.
    export STUB_NVIDIA_SMI_COMPUTE_CAPS=$'12.1\n'
    _run_section
    [ "$status" -eq 0 ]
    [ "${lines[-1]}" = "$CLEAN_END" ]
    [ "$(cat "$DOCKER_CALLS")" = "$GPU_CHECK" ]
    # An empty DDA_PLATFORM_VARIANT, as quick setup passes for an undetermined
    # architecture, is no architecture either.
    : > "$DOCKER_CALLS"
    export DDA_PLATFORM_VARIANT=""
    _run_section
    [ "$status" -eq 0 ]
    [ "$(cat "$DOCKER_CALLS")" = "$GPU_CHECK" ]
}

@test "the detection helper is also found in the section's own directory" {
    mv "$WORK/quick_setup/detect_arch.sh" "$WORK/detect_arch.sh"
    export STUB_NVIDIA_SMI_COMPUTE_CAPS=$'12.1\n'
    _run_section
    [ "$status" -eq 0 ]
    [ "$(cat "$DOCKER_CALLS")" = "$GPU_CHECK" ]
}

# ---------------------------------------------------------------------------
# Other architectures (Requirement 6.5)
# ---------------------------------------------------------------------------

@test "arm64_cpu, the JetPack architectures and x86_64: no docker call, and nothing but the systemd line" {
    # A docker call would fail and stop the section.
    export STUB_DOCKER_RC="1"
    local arch
    for arch in arm64_cpu arm64_jp5 arm64_jp6 arm64_jp7 x86_64 x86_64_nvidia; do
        export DDA_PLATFORM_VARIANT="$arch"
        _run_section
        echo "architecture $arch: $output"
        [ "$status" -eq 0 ]
        [ "$output" = "$NO_OTHER_CHECK" ]
    done
    [ ! -s "$DOCKER_CALLS" ]
    [ ! -s "$INSTALL_CALLS" ]
}

@test "an architecture that cannot be determined: no docker call" {
    export STUB_DOCKER_RC="1"
    # Detection prints nothing for this machine.
    export DETECT_ARCH_UNAME_M="riscv64"
    _run_section
    [ "$status" -eq 0 ]
    [ "$output" = "$NO_OTHER_CHECK" ]
    # Nor for an L4T release outside the supported set, even with a GPU of a
    # supported capability.
    export DETECT_ARCH_UNAME_M="aarch64"
    printf '# R32 (release), REVISION: 7.1, GCID: 12345, BOARD: t210ref\n' > "$WORK/fix/nv_tegra_release"
    export NV_TEGRA_RELEASE_FILE="$WORK/fix/nv_tegra_release"
    export STUB_NVIDIA_SMI_COMPUTE_CAPS=$'12.1\n'
    _run_section
    [ "$status" -eq 0 ]
    [ "${lines[-1]}" = "$CLEAN_END" ]
    [ ! -s "$DOCKER_CALLS" ]
}

@test "without the detection helper and without DDA_PLATFORM_VARIANT: no docker call, and the setup continues" {
    export STUB_DOCKER_RC="1"
    rm "$WORK/quick_setup/detect_arch.sh"
    export STUB_NVIDIA_SMI_COMPUTE_CAPS=$'12.1\n'
    _run_section
    [ "$status" -eq 0 ]
    [ "${lines[-1]}" = "$CLEAN_END" ]
    [ ! -s "$DOCKER_CALLS" ]
    # The helper is not needed for an architecture that quick setup passes.
    export STUB_DOCKER_RC="0"
    export DDA_PLATFORM_VARIANT="arm64_nvidia"
    _run_section
    [ "$status" -eq 0 ]
    [ "$(cat "$DOCKER_CALLS")" = "$GPU_CHECK" ]
}

@test "DDA_PLATFORM_VARIANT decides, not the section's own detection" {
    export STUB_DOCKER_RC="1"
    # Detection would say arm64_nvidia.
    export STUB_NVIDIA_SMI_COMPUTE_CAPS=$'12.1\n'
    export DDA_PLATFORM_VARIANT="arm64_cpu"
    _run_section
    [ "$status" -eq 0 ]
    [ "${lines[-1]}" = "$CLEAN_END" ]
    [ ! -s "$DOCKER_CALLS" ]
    # The GPU is one the GPU LocalServer supports: no line says otherwise.
    [[ "$output" != *"does not support"* ]]
}

# ---------------------------------------------------------------------------
# A GPU the GPU LocalServer does not support (Requirement 6.6)
# ---------------------------------------------------------------------------

@test "arm64_cpu with a GPU of another capability: says the GPU LocalServer does not support it, and continues with the CPU setup" {
    export STUB_DOCKER_RC="1"
    # What quick setup detects for this host, and passes.
    export DDA_PLATFORM_VARIANT="arm64_cpu"
    export STUB_NVIDIA_SMI_COMPUTE_CAPS=$'7.5\n'
    local caps
    caps="$(_supported_caps)"
    [ -n "$caps" ]
    _run_section
    [ "$status" -eq 0 ]
    [ "${lines[-1]}" = "$CLEAN_END" ]
    [ "${lines[2]}" = "• The GPU LocalServer does not support the NVIDIA GPU of this host: nvidia-smi reports compute capability 7.5, and every GPU has to report a supported one (${caps})." ]
    [ "${lines[3]}" = "  This device is set up for the CPU LocalServer (arm64_cpu)." ]
    [ ! -s "$DOCKER_CALLS" ]
    # Plain lines, also in the log.
    grep -q -F "The GPU LocalServer does not support the NVIDIA GPU of this host: nvidia-smi reports compute capability 7.5" "$LOG_FILE"
    grep -q -F "This device is set up for the CPU LocalServer (arm64_cpu)." "$LOG_FILE"
}

@test "arm64_cpu detected by the section itself, GPUs of capability 12.1 and 7.5: both are named" {
    export STUB_DOCKER_RC="1"
    export STUB_NVIDIA_SMI_COMPUTE_CAPS=$'12.1\n7.5\n'
    _run_section
    [ "$status" -eq 0 ]
    [ "${lines[-1]}" = "$CLEAN_END" ]
    [[ "$output" == *"• The GPU LocalServer does not support the NVIDIA GPU of this host: nvidia-smi reports compute capability 12.1, 7.5, and every GPU has to report a supported one ("* ]]
    [[ "$output" == *"  This device is set up for the CPU LocalServer (arm64_cpu)."* ]]
    [ ! -s "$DOCKER_CALLS" ]
}

@test "arm64_cpu with a GPU whose capability cannot be read: says so, and continues with the CPU setup" {
    export STUB_DOCKER_RC="1"
    export STUB_NVIDIA_SMI_LIST="GPU 0: Tesla T4 (UUID: GPU-00000000-0000-0000-0000-000000000000)"
    _run_section
    [ "$status" -eq 0 ]
    [ "${lines[-1]}" = "$CLEAN_END" ]
    [[ "$output" == *"• The GPU LocalServer does not support the NVIDIA GPU of this host: nvidia-smi lists an NVIDIA GPU and reports no compute capability for it, and every GPU has to report a supported one ("* ]]
    [[ "$output" == *"  This device is set up for the CPU LocalServer (arm64_cpu)."* ]]
    [ ! -s "$DOCKER_CALLS" ]
}

@test "arm64_cpu without an NVIDIA GPU: no line about a GPU" {
    export DDA_PLATFORM_VARIANT="arm64_cpu"
    _run_section
    [ "$status" -eq 0 ]
    [ "${lines[-1]}" = "$CLEAN_END" ]
    [[ "$output" != *"GPU LocalServer"* ]]
    [[ "$output" != *"CPU LocalServer"* ]]
}

@test "the line about an unsupported GPU is for arm64_cpu only" {
    export STUB_NVIDIA_SMI_COMPUTE_CAPS=$'7.5\n'
    local arch
    for arch in arm64_nvidia arm64_jp5 arm64_jp6 arm64_jp7 x86_64 x86_64_nvidia; do
        export DDA_PLATFORM_VARIANT="$arch"
        _run_section
        echo "architecture $arch: $output"
        [ "$status" -eq 0 ]
        [ "${lines[-1]}" = "$CLEAN_END" ]
        [[ "$output" != *"does not support"* ]]
        [[ "$output" != *"CPU LocalServer"* ]]
    done
}

# ---------------------------------------------------------------------------
# WSL2 (Requirement 6.7)
# ---------------------------------------------------------------------------

@test "under WSL2: prints the settings a device needs, as plain lines, also to the log" {
    printf '%s\n' "$WSL2_RELEASE" > "$WORK/fix/osrelease"
    export DDA_PLATFORM_VARIANT="arm64_nvidia"
    _run_section
    [ "$status" -eq 0 ]
    [ "${lines[-1]}" = "$CLEAN_END" ]
    [ "$(cat "$DOCKER_CALLS")" = "$GPU_CHECK" ]
    [[ "$output" == *"• This host runs under WSL2. A DDA device needs these settings there:"* ]]
    [[ "$output" == *'  - %UserProfile%\.wslconfig on Windows: [general] instanceIdleTimeout=-1. Without it WSL stops the distribution when it is idle.'* ]]
    [[ "$output" == *"  - Windows power settings: the machine must not go to sleep."* ]]
    [[ "$output" == *"  - /etc/wsl.conf in this distribution: [boot] systemd=true."* ]]
    [[ "$output" == *"  This script reads and changes nothing on the Windows side: check the first two there."* ]]
    grep -q -F 'This host runs under WSL2.' "$LOG_FILE"
    grep -q -F '%UserProfile%\.wslconfig on Windows: [general] instanceIdleTimeout=-1' "$LOG_FILE"
    grep -q -F 'the machine must not go to sleep' "$LOG_FILE"
    grep -q -F '/etc/wsl.conf in this distribution: [boot] systemd=true' "$LOG_FILE"
}

@test "under WSL2 every architecture gets the settings, after its own lines" {
    printf '%s\n' "$WSL2_RELEASE" > "$WORK/fix/osrelease"
    export STUB_NVIDIA_SMI_COMPUTE_CAPS=$'7.5\n'
    local arch
    for arch in arm64_cpu arm64_jp7 x86_64 x86_64_nvidia; do
        export DDA_PLATFORM_VARIANT="$arch"
        _run_section
        echo "architecture $arch: $output"
        [ "$status" -eq 0 ]
        [ "${lines[-1]}" = "$CLEAN_END" ]
        [[ "$output" == *"instanceIdleTimeout=-1"* ]]
    done
    [ ! -s "$DOCKER_CALLS" ]
    # arm64_cpu with an unsupported GPU: both messages, the GPU's first.
    export DDA_PLATFORM_VARIANT="arm64_cpu"
    _run_section
    [[ "${lines[2]}" == "• The GPU LocalServer does not support the NVIDIA GPU of this host:"* ]]
    [ "${lines[4]}" = "• This host runs under WSL2. A DDA device needs these settings there:" ]
}

@test "not under WSL2: no line about WSL" {
    export DDA_PLATFORM_VARIANT="arm64_nvidia"
    local release
    # A cloud kernel, a Jetson kernel, WSL1 (which writes Microsoft with a
    # capital letter and runs neither systemd nor Docker), an empty file.
    for release in "6.8.0-1021-aws" "5.15.148-tegra" "4.4.0-19041-Microsoft" ""; do
        printf '%s\n' "$release" > "$WORK/fix/osrelease"
        _run_section
        echo "kernel release '$release': $output"
        [ "$status" -eq 0 ]
        [ "${lines[-1]}" = "$CLEAN_END" ]
        [[ "$output" != *"WSL"* ]]
        [[ "$output" != *"wsl"* ]]
    done
    # A kernel release that cannot be read is not WSL2 either, and no error
    # is printed for it.
    export DDA_KERNEL_OSRELEASE_FILE="$WORK/fix/no-such-osrelease"
    _run_section
    [ "$status" -eq 0 ]
    [ "$output" = "$GPU_CHECK_PASSED" ]
}

@test "under WSL2 nothing on the Windows side is read or changed" {
    # A Windows profile as WSL2 mounts it, with the file the settings name,
    # last read and written long ago.
    local profile="$WORK/mnt/c/Users/operator"
    mkdir -p "$profile"
    printf '[general]\r\ninstanceIdleTimeout=15000\r\n' > "$profile/.wslconfig"
    local sum_before names_before stat_before
    sum_before="$(sha256sum < "$profile/.wslconfig")"
    touch -a -m -d '2001-02-03 04:05:06' "$profile/.wslconfig"
    names_before="$(cd "$WORK/mnt" && find . | sort)"
    # Size, modification time and access time. A filesystem mounted noatime
    # does not show a read; the checks of the section's text below do.
    stat_before="$(stat -c '%s %Y %X' "$profile/.wslconfig")"

    printf '%s\n' "$WSL2_RELEASE" > "$WORK/fix/osrelease"
    export DDA_PLATFORM_VARIANT="arm64_nvidia"
    export USERPROFILE="$profile" HOME="$profile"
    cd "$profile"
    _run_section
    [ "$status" -eq 0 ]
    [ "${lines[-1]}" = "$CLEAN_END" ]
    [[ "$output" == *"instanceIdleTimeout=-1"* ]]

    [ "$(stat -c '%s %Y %X' "$profile/.wslconfig")" = "$stat_before" ]
    [ "$(cd "$WORK/mnt" && find . | sort)" = "$names_before" ]
    [ "$(sha256sum < "$profile/.wslconfig")" = "$sum_before" ]
    # No command that reaches Windows was called, and nothing was installed.
    [ ! -s "$WINDOWS_CALLS" ]
    [ ! -s "$INSTALL_CALLS" ]

    # The section names no path under /mnt and none of those commands, and
    # every line that names the Windows file or the profile prints it.
    [ "$(grep -c -F '/mnt' "$WORK/section.sh")" -eq 0 ]
    [ "$(grep -c -E 'powershell|cmd\.exe|wsl\.exe|wslpath|wslvar|wslinfo' "$WORK/section.sh")" -eq 0 ]
    [ "$(grep -c -F '.wslconfig' "$WORK/section.sh")" -eq 1 ]
    [ "$(grep -i -F -e '.wslconfig' -e 'userprofile' "$WORK/section.sh" | grep -c -v '^ *echo ')" -eq 0 ]
}
