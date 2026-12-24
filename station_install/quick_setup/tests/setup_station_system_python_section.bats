#!/usr/bin/env bats
#
# setup_station.sh's packages for the system python3 (arm64-nvidia-support
# Requirement 6.8). A model component's Startup and Shutdown run
# /aws_dda/model_convertor.py and /aws_dda/convert_model_cleanup.py on the host
# with the system python3, which needs protobuf 3.20 or later and requests for
# them. The script installs both with pip. Where the distribution manages the
# system python3's packages (PEP 668: Ubuntu 23.04 and later), pip refuses a
# system-wide install, so on such a host the script first installs the
# distribution's python3-protobuf and python3-requests. On every other host it
# does what it did before.
#
# The section is cut out of the real script, from the comment that introduces
# it to the next banner, and sourced with a stub `python3` whose state a test
# sets (the PEP 668 marker, what it can import, whether pip works), and with
# the helpers the section calls: add_warning, run_cmd and apt_run. The apt_run
# stub records its command and, when a test lets it succeed, makes the package
# importable.

setup() {
    WORK="$(mktemp -d)"
    STATION_DIR="$(cd "${BATS_TEST_DIRNAME}/../.." && pwd)"
    SETUP_STATION="${STATION_DIR}/setup_station.sh"
    local start end
    start=$(grep -n "^# The model component's Greengrass Startup/Shutdown lifecycle runs" "$SETUP_STATION" | cut -d: -f1)
    end=$(grep -n '^echo "▶ Installing GStreamer..."' "$SETUP_STATION" | cut -d: -f1)
    [ -n "$start" ] && [ -n "$end" ] && [ "$start" -lt "$end" ]
    sed -n "${start},$((end - 1))p" "$SETUP_STATION" > "$WORK/section.sh"

    mkdir -p "$WORK/bin" "$WORK/py"
    # python3: the host's system interpreter. Files in $PY_STATE say what it
    # is and can do:
    #   externally-managed  the distribution manages its packages (PEP 668)
    #   protobuf, requests  it can import the package
    #   pip-fails           `pip install` fails (as it does under PEP 668)
    cat > "$WORK/bin/python3" <<'EOF'
#!/usr/bin/env bash
printf 'python3 %s\n' "$*" >> "$PYTHON_CALLS"
case "$*" in
    *'"EXTERNALLY-MANAGED"'*)
        [ -e "$PY_STATE/externally-managed" ]; exit $? ;;
    "-c from google.protobuf.internal import builder")
        [ -e "$PY_STATE/protobuf" ]; exit $? ;;
    "-c import requests")
        [ -e "$PY_STATE/requests" ]; exit $? ;;
    "-m pip install --upgrade protobuf>=3.20,<5") pkg=protobuf ;;
    "-m pip install --upgrade requests") pkg=requests ;;
    *) echo "python3 stub: unexpected call: $*" >&2; exit 97 ;;
esac
if [ -e "$PY_STATE/pip-fails" ]; then
    echo "error: externally-managed-environment" >&2
    exit 1
fi
: > "$PY_STATE/$pkg"
EOF
    # The commands with which the script installs elsewhere. The section
    # reaches the host only through run_cmd and apt_run.
    local name
    for name in apt-get apt dpkg pip pip3 snap curl wget; do
        cat > "$WORK/bin/$name" <<'EOF'
#!/usr/bin/env bash
printf '%s %s\n' "$(basename "$0")" "$*" >> "$DIRECT_CALLS"
exit 0
EOF
    done
    chmod +x "$WORK/bin/"*

    # The helpers of setup_station.sh that the section calls. apt_run installs
    # the package it is asked for unless a test makes apt fail.
    cat > "$WORK/run-section.sh" <<'EOF'
#!/usr/bin/env bash
ERRORS=()
WARNINGS=()
completed=0
add_error() { ERRORS+=("$1"); echo "ERROR: $1"; }
add_warning() { WARNINGS+=("$1"); echo "WARNING: $1"; }
run_cmd() { echo "run_cmd $1" >> "$INSTALL_CALLS"; eval "$1" >> "$LOG_FILE" 2>&1; }
apt_run() {
    echo "apt_run $1" >> "$INSTALL_CALLS"
    [ "${STUB_APT_RC:-0}" -eq 0 ] || return "$STUB_APT_RC"
    case "$1" in
        "apt-get install -y python3-protobuf") : > "$PY_STATE/protobuf" ;;
        "apt-get install -y python3-requests") : > "$PY_STATE/requests" ;;
    esac
}
trap 'echo "status=$? errors=${#ERRORS[@]} warnings=${#WARNINGS[@]} completed=$completed"' EXIT
. "$1"
completed=1
EOF
    export PY_STATE="$WORK/py" PYTHON_CALLS="$WORK/python-calls"
    export INSTALL_CALLS="$WORK/install-calls" DIRECT_CALLS="$WORK/direct-calls"
    export LOG_FILE="$WORK/install.log"
    : > "$PYTHON_CALLS"
    : > "$INSTALL_CALLS"
    : > "$DIRECT_CALLS"
    : > "$LOG_FILE"
    unset STUB_APT_RC

    APT_PROTOBUF="Installing python3-protobuf for system python3 (model-conversion Startup script; pip may not install system-wide on this host)..."
    APT_REQUESTS="Installing python3-requests for system python3 (model-conversion scripts; pip may not install system-wide on this host)..."
    PIP_PROTOBUF="Installing protobuf>=3.20 for system python3 (model-conversion Startup script)..."
    PIP_REQUESTS="Installing requests for system python3 (model-conversion scripts)..."
    HAS_PROTOBUF="✓ system python3 protobuf already supports the model-conversion script"
    HAS_REQUESTS="✓ system python3 already has requests"
    WARN_PROTOBUF="WARNING: Failed to install protobuf for system python3; model deploys may fail with the 'builder' ImportError."
    WARN_REQUESTS="WARNING: Failed to install requests for system python3; model deploys may fail with 'No module named requests'."
    PIP_INSTALL_PROTOBUF="run_cmd python3 -m pip install --upgrade 'protobuf>=3.20,<5'"
    PIP_INSTALL_REQUESTS="run_cmd python3 -m pip install --upgrade requests"
    APT_INSTALL_PROTOBUF="apt_run apt-get install -y python3-protobuf"
    APT_INSTALL_REQUESTS="apt_run apt-get install -y python3-requests"
}

teardown() {
    [ -n "${WORK:-}" ] && rm -rf "$WORK"
}

# _run_section : source the section with the stubs first on PATH. The section
# ends with an empty line, so the output ends with that line and then
# "status=<n> errors=<n> warnings=<n> completed=<0|1>".
_run_section() {
    run env PATH="$WORK/bin:$PATH" bash "$WORK/run-section.sh" "$WORK/section.sh"
}

# _host <state>... : what the system python3 of the host under test is and has.
_host() {
    local state
    for state in "$@"; do
        : > "$PY_STATE/$state"
    done
}

# _expect <line>... : the whole output is these lines, the empty line that ends
# the section, and a status line with the given number of warnings.
_expect_output() {
    local warnings="$1"; shift
    local expected
    expected="$(printf '%s\n' "$@")
$(printf '\nstatus=0 errors=0 warnings=%s completed=1' "$warnings")"
    if [ "$output" != "$expected" ]; then
        echo "--- expected"; echo "$expected"; echo "--- got"; echo "$output"
        return 1
    fi
}

_install_calls() {
    cat "$INSTALL_CALLS"
}

@test "the section was found, with the distribution's packages before the two pip installs" {
    grep -q -F 'sysconfig.get_path("stdlib"), "EXTERNALLY-MANAGED"' "$WORK/section.sh"
    local managed apt_protobuf apt_requests pip_protobuf pip_requests
    managed=$(grep -n -F 'if system_python3_is_externally_managed; then' "$WORK/section.sh" | cut -d: -f1)
    apt_protobuf=$(grep -n -F 'apt_run "apt-get install -y python3-protobuf"' "$WORK/section.sh" | cut -d: -f1)
    apt_requests=$(grep -n -F 'apt_run "apt-get install -y python3-requests"' "$WORK/section.sh" | cut -d: -f1)
    pip_protobuf=$(grep -n -F "run_cmd \"python3 -m pip install --upgrade 'protobuf>=3.20,<5'\"" "$WORK/section.sh" | cut -d: -f1)
    pip_requests=$(grep -n -F 'run_cmd "python3 -m pip install --upgrade requests"' "$WORK/section.sh" | cut -d: -f1)
    [[ "$managed" =~ ^[0-9]+$ ]] && [[ "$apt_protobuf" =~ ^[0-9]+$ ]] && [[ "$apt_requests" =~ ^[0-9]+$ ]]
    [[ "$pip_protobuf" =~ ^[0-9]+$ ]] && [[ "$pip_requests" =~ ^[0-9]+$ ]]
    [ "$managed" -lt "$apt_protobuf" ]
    [ "$apt_protobuf" -lt "$apt_requests" ]
    [ "$apt_requests" -lt "$pip_protobuf" ]
    [ "$pip_protobuf" -lt "$pip_requests" ]
}

# ---------------------------------------------------------------------------
# Hosts whose distribution manages the system python3 (PEP 668)
# ---------------------------------------------------------------------------

@test "PEP 668 host without protobuf (the arm64 NVIDIA reference device): python3-protobuf is installed, pip is not called, no warning" {
    _host externally-managed requests pip-fails
    _run_section
    [ "$status" -eq 0 ]
    _expect_output 0 "$APT_PROTOBUF" "$HAS_PROTOBUF" "$HAS_REQUESTS"
    [ "$(_install_calls)" = "$APT_INSTALL_PROTOBUF" ]
    [ ! -s "$DIRECT_CALLS" ]
}

@test "PEP 668 host without either package: both come from the distribution, pip is not called, no warning" {
    _host externally-managed pip-fails
    _run_section
    [ "$status" -eq 0 ]
    _expect_output 0 "$APT_PROTOBUF" "$APT_REQUESTS" "$HAS_PROTOBUF" "$HAS_REQUESTS"
    [ "$(_install_calls)" = "$APT_INSTALL_PROTOBUF
$APT_INSTALL_REQUESTS" ]
    [ ! -s "$DIRECT_CALLS" ]
}

@test "PEP 668 host that has both packages: nothing is installed" {
    _host externally-managed protobuf requests pip-fails
    _run_section
    [ "$status" -eq 0 ]
    _expect_output 0 "$HAS_PROTOBUF" "$HAS_REQUESTS"
    [ ! -s "$INSTALL_CALLS" ]
    [ ! -s "$DIRECT_CALLS" ]
}

@test "PEP 668 host where apt fails: pip is tried as before and the two warnings are given, the setup goes on" {
    _host externally-managed pip-fails
    export STUB_APT_RC=100
    _run_section
    [ "$status" -eq 0 ]
    _expect_output 2 "$APT_PROTOBUF" "$APT_REQUESTS" "$PIP_PROTOBUF" "$WARN_PROTOBUF" "$PIP_REQUESTS" "$WARN_REQUESTS"
    [ "$(_install_calls)" = "$APT_INSTALL_PROTOBUF
$APT_INSTALL_REQUESTS
$PIP_INSTALL_PROTOBUF
$PIP_INSTALL_REQUESTS" ]
    grep -q -F 'error: externally-managed-environment' "$LOG_FILE"
}

# ---------------------------------------------------------------------------
# Every other host: as before this block existed
# ---------------------------------------------------------------------------

@test "host without the PEP 668 marker and without either package: the two pip installs run, apt is not called" {
    _host
    _run_section
    [ "$status" -eq 0 ]
    _expect_output 0 "$PIP_PROTOBUF" "$PIP_REQUESTS"
    [ "$(_install_calls)" = "$PIP_INSTALL_PROTOBUF
$PIP_INSTALL_REQUESTS" ]
    [ ! -s "$DIRECT_CALLS" ]
}

@test "host without the PEP 668 marker where pip fails: the two warnings, apt is not called" {
    _host pip-fails
    _run_section
    [ "$status" -eq 0 ]
    _expect_output 2 "$PIP_PROTOBUF" "$WARN_PROTOBUF" "$PIP_REQUESTS" "$WARN_REQUESTS"
    [ "$(_install_calls)" = "$PIP_INSTALL_PROTOBUF
$PIP_INSTALL_REQUESTS" ]
}

@test "host without the PEP 668 marker that has both packages: nothing is installed" {
    _host protobuf requests
    _run_section
    [ "$status" -eq 0 ]
    _expect_output 0 "$HAS_PROTOBUF" "$HAS_REQUESTS"
    [ ! -s "$INSTALL_CALLS" ]
    [ ! -s "$DIRECT_CALLS" ]
}

@test "the marker is asked of the system python3 once, before any install" {
    _host externally-managed pip-fails
    _run_section
    [ "$status" -eq 0 ]
    [ "$(grep -c -F '"EXTERNALLY-MANAGED"' "$PYTHON_CALLS")" -eq 1 ]
    # The first call of python3 is the marker probe.
    head -n 1 "$PYTHON_CALLS" | grep -q -F '"EXTERNALLY-MANAGED"'
}
