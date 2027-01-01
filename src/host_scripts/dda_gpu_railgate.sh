#!/bin/bash
#
# The script of the Railgate_Unit: switch the GPU's Railgating off on a
# JetPack 6 station.
#
# Spec: .kiro/specs/rainier-vl-engine-support (design DD18 and section 4).
#
# The GPU's driver starts with Railgating on: it takes the GPU's power away
# when the GPU is idle and brings it back for the next piece of work. Such a
# power transition can stand still, and everything that needs the GPU then
# waits until the station is rebooted (Requirement 19 of the spec). With
# Railgating off the driver leaves the power of an idle GPU on.
# dda-gpu-railgate.service runs this script as root at every boot, before
# Docker starts, and install_gpu_railgate_service.sh installs both and
# starts the unit.
#
# The steps, in this order:
#   1. The LocalServer's artifacts have to be on the device still. The
#      installer wrote their directory, without the component's version,
#      into dda-gpu-railgate.env beside this script. Where the env file
#      names no directory, or the directory holds no version of the
#      component, the component is gone: the script disables the unit,
#      writes nothing and exits 5. So a removal of the component takes the
#      setting away at the next boot.
#   2. The GPU's device directory, found as the Load_Watchdog of the backend
#      finds it (find_gpu_load_node of
#      src/backend/dda_triton/load_watchdog.py): through
#      /sys/class/devfreq/*/device/of_node/name. The script waits at most
#      60 s for railgate_enable to appear there.
#   3. The write of 0, under `timeout 5`.
#   4. The read back of railgate_enable and of power/autosuspend_delay_ms,
#      and one line with the result. The unit's output goes to the journal.
#
# Exit codes:
#   0  the script wrote, and railgate_enable reads 0
#   2  the GPU's directory or the switch did not appear within 60 s
#   3  the write did not end within 5 s
#   4  railgate_enable does not read 0 after the write
#   5  the component is gone, and the unit is disabled
#
# A run that ends with 2, 3 or 4 leaves the unit failed. The unit runs again
# at the next boot, and when the installer starts it.
#
# The script lies in /usr/local/lib/dda/, where root alone writes, because
# root runs it at every boot.

set -u

UNIT="dda-gpu-railgate.service"

# The names that a Jetson's device tree gives the GPU's node: GPU_NODE_NAMES
# of src/backend/dda_triton/load_watchdog.py. A test holds the two equal.
GPU_NODE_NAMES="gv11b ga10b gb10b gp10b gpu"

# The host-side tests set these three, to run the script against a sysfs and
# an env file of their own and with a shorter wait. The unit sets none.
SYSFS="${DDA_GPU_RAILGATE_SYSFS:-/sys}"
ENV_FILE="${DDA_GPU_RAILGATE_ENV_FILE:-/usr/local/lib/dda/dda-gpu-railgate.env}"
WAIT_S="${DDA_GPU_RAILGATE_WAIT_S:-60}"
case "$WAIT_S" in
    ''|*[!0-9]*) WAIT_S=60 ;;
esac

log() {
    echo "dda_gpu_railgate: $*"
}

# The content of a sysfs file without its line end, or nothing where the
# file cannot be read.
read_value() {
    [ -r "$1" ] || return 0
    tr -d '\000[:space:]' < "$1" 2>/dev/null
}

# ---- 1. The component ------------------------------------------------------

ARTIFACTS_DIR=""
if [ -r "$ENV_FILE" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in
            DDA_LOCALSERVER_ARTIFACTS_DIR=*)
                ARTIFACTS_DIR="${line#DDA_LOCALSERVER_ARTIFACTS_DIR=}" ;;
        esac
    done < "$ENV_FILE"
fi

# Greengrass keeps the unarchived artifacts of each version of a component
# in a directory of that version, and removes the directory with the
# version. The directory above it can stay behind, empty.
component_is_there() {
    local version
    [ -n "$ARTIFACTS_DIR" ] || return 1
    for version in "$ARTIFACTS_DIR"/*/; do
        [ -d "$version" ] && return 0
    done
    return 1
}

if ! component_is_there; then
    if [ -n "$ARTIFACTS_DIR" ]; then
        why="$ARTIFACTS_DIR holds no version of the LocalServer"
    else
        why="$ENV_FILE names no directory of the LocalServer's artifacts"
    fi
    log "the component is gone: $why. Disabling $UNIT; nothing is written" >&2
    # --no-reload: the unit's link is removed for the next boot, and systemd
    # does not read its units anew in the middle of this one.
    systemctl disable --no-reload "$UNIT" \
        || log "systemctl disable $UNIT failed" >&2
    exit 5
fi

# ---- 2. The GPU's device directory and its switch --------------------------

GPU_DIR=""
SWITCH=""

# Goes through the entries of /sys/class/devfreq in the shell's sorted order
# and takes the first whose device-tree node has one of the GPU's names and
# whose device directory holds railgate_enable: GPU_DIR is that directory and
# SWITCH the file. Where an entry has such a name and its directory holds no
# switch yet, GPU_DIR names the directory and the function fails.
find_switch() {
    local entry name dir
    GPU_DIR=""
    SWITCH=""
    for entry in "$SYSFS"/class/devfreq/*; do
        [ -r "$entry/device/of_node/name" ] || continue
        name="$(read_value "$entry/device/of_node/name")"
        [ -n "$name" ] || continue
        case " $GPU_NODE_NAMES " in
            *" $name "*) ;;
            *) continue ;;
        esac
        dir="$(readlink -f "$entry/device")" || continue
        GPU_DIR="$dir"
        if [ -e "$dir/railgate_enable" ]; then
            SWITCH="$dir/railgate_enable"
            return 0
        fi
    done
    return 1
}

# The wait counts its own sleeps and does not read the clock, which can be
# set while a station boots.
waited=0
until find_switch; do
    if [ "$waited" -ge "$WAIT_S" ]; then
        if [ -n "$GPU_DIR" ]; then
            log "$GPU_DIR holds no railgate_enable after $WAIT_S s; nothing is written" >&2
        else
            log "no GPU under $SYSFS/class/devfreq after $WAIT_S s; nothing is written" >&2
        fi
        exit 2
    fi
    sleep 1
    waited=$((waited + 1))
done

# ---- 3. The write ----------------------------------------------------------

# `timeout` ends a writer that a signal reaches, and returns 124. A write
# that waits inside the kernel for a power transition of the GPU is out of a
# signal's reach, and `timeout` then waits for it without an end. So the
# write runs beside this script, and the script waits for it one second
# longer than the write's own limit and no more.
timeout 5 sh -c 'echo 0 > "$1"' sh "$SWITCH" &
writer=$!
ticks=0
while kill -0 "$writer" 2>/dev/null; do
    if [ "$ticks" -ge 60 ]; then
        log "the write of 0 to $SWITCH did not end within 5 s, and no signal ended it" >&2
        exit 3
    fi
    sleep 0.1
    ticks=$((ticks + 1))
done
wait "$writer"
written=$?
if [ "$written" -eq 124 ]; then
    log "the write of 0 to $SWITCH did not end within 5 s" >&2
    exit 3
fi
if [ "$written" -ne 0 ]; then
    log "the write of 0 to $SWITCH ended with status $written" >&2
fi

# ---- 4. The read back ------------------------------------------------------

railgate="$(read_value "$SWITCH")"
delay="$(read_value "$GPU_DIR/power/autosuspend_delay_ms")"
if [ "$railgate" != "0" ]; then
    log "railgate_enable reads '$railgate' after the write, and not 0" \
        "(power/autosuspend_delay_ms reads '$delay'; $GPU_DIR)" >&2
    exit 4
fi
log "Railgating is off: railgate_enable reads 0," \
    "power/autosuspend_delay_ms reads '$delay' ($GPU_DIR)"
exit 0
