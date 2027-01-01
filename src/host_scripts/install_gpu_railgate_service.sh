#!/bin/bash
#
# Install the Railgate_Unit on a JetPack 6 station.
#
# Spec: .kiro/specs/rainier-vl-engine-support (design DD18 and section 4).
#
# This script is for the Install step of the JetPack 6 LocalServer recipe,
# recipe-arm64-jp6.yaml, and for no recipe of another target. Greengrass runs
# that step as root at a deployment of the LocalServer, and at each launch of
# its own software.
#
# It puts these on the host, each with `install`, which names the owner, the
# group and the mode of what it writes:
#
#   /usr/local/lib/dda/                           root:root 0755
#   /usr/local/lib/dda/dda_gpu_railgate.sh        root:root 0755
#       the unit's script
#   /usr/local/lib/dda/dda-gpu-railgate.env       root:root 0644
#       the directory of the LocalServer's unarchived artifacts, without the
#       component's version, which the unit's script looks into at each boot
#   /etc/systemd/system/dda-gpu-railgate.service  root:root 0644
#       the unit
#
# Then it has systemd read its units anew, enables the unit, starts it once
# and prints its status.
#
# Root runs the unit's script at every boot, so the script lies where root
# alone writes, and not in /aws_dda/system/ with the scripts of the CSI
# capture unit.
#
# Exit code: non-zero only when a copy, the reload or the enable fails, with
# a line that names the step. Greengrass then reports the deployment as
# failed. A unit that runs and fails does not fail the deployment: the status
# that this script prints says why, and the unit runs again at the next boot
# and at the next run of this script. `systemctl enable --now` would return
# non-zero for such a unit, so the unit is enabled and started by two
# commands.

set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UNIT="dda-gpu-railgate.service"
UNIT_SCRIPT="dda_gpu_railgate.sh"
ENV_NAME="dda-gpu-railgate.env"
LIB_DIR="/usr/local/lib/dda"
UNIT_DIR="/etc/systemd/system"

fail() {
    echo "install_gpu_railgate_service: FAILED: $*" >&2
    exit 1
}

# Greengrass unpacks the component's archive into
#   <root>/packages/artifacts-unarchived/<component>/<version>/<archive>/
# and the archive holds this directory as
#   custom-build/<component>/host_scripts/
# (build-custom.sh). So the directory of the component's unarchived
# artifacts, without its version, lies five levels above this one. It is the
# same for every version of the component.
ARTIFACTS_DIR="$(cd "$SCRIPT_DIR/../../../../.." && pwd)"

echo "Installing the GPU Railgating unit ($UNIT)..."
echo "The directory of the LocalServer's artifacts: $ARTIFACTS_DIR"

install -d -o root -g root -m 0755 "$LIB_DIR" \
    || fail "making $LIB_DIR"

install -o root -g root -m 0755 "$SCRIPT_DIR/$UNIT_SCRIPT" "$LIB_DIR/$UNIT_SCRIPT" \
    || fail "the copy of $UNIT_SCRIPT to $LIB_DIR"

ENV_TMP="$(mktemp)" \
    || fail "the copy of $ENV_NAME to $LIB_DIR: no temporary file"
trap 'rm -f "$ENV_TMP"' EXIT
{
    echo "# Written by install_gpu_railgate_service.sh, in the Install step of the LocalServer."
    echo "# dda_gpu_railgate.sh reads the one line below, as it stands."
    echo "DDA_LOCALSERVER_ARTIFACTS_DIR=$ARTIFACTS_DIR"
} > "$ENV_TMP" \
    || fail "the copy of $ENV_NAME to $LIB_DIR: the temporary file cannot be written"
install -o root -g root -m 0644 "$ENV_TMP" "$LIB_DIR/$ENV_NAME" \
    || fail "the copy of $ENV_NAME to $LIB_DIR"

install -o root -g root -m 0644 "$SCRIPT_DIR/$UNIT" "$UNIT_DIR/$UNIT" \
    || fail "the copy of $UNIT to $UNIT_DIR"

systemctl daemon-reload \
    || fail "systemctl daemon-reload"
systemctl enable "$UNIT" \
    || fail "systemctl enable $UNIT"

# From here on nothing fails the Install step.
systemctl start "$UNIT" \
    || echo "install_gpu_railgate_service: the start of $UNIT failed. Its status follows."
systemctl status --no-pager "$UNIT" || true
exit 0
