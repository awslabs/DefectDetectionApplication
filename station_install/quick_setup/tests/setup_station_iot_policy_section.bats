#!/usr/bin/env bats
#
# setup_station.sh's "Ensuring IoT thing policy allows shadow data-plane sync"
# section under Quick Setup. The portal prepares the shared IoT policies itself
# (edge-cv-portal/backend/functions/iot_policies.py), the station's
# provisioning credentials carry no IoT policy write, and run.sh passes
# DDA_IOT_POLICIES_PREPARED=1 when the portal reports success. The section must
# then make no IoT call and print no warning; without the flag (a manual
# install) it checks and repairs the thing policy as before.
#
# The section is cut out of the real script between its banner and the next
# one, and sourced with a stub `aws` that records its calls and the helpers it
# needs from the top of setup_station.sh (add_warning, run_cmd).

setup() {
    WORK="$(mktemp -d)"
    STATION_DIR="$(cd "${BATS_TEST_DIRNAME}/../.." && pwd)"
    SETUP_STATION="${STATION_DIR}/setup_station.sh"
    local start end
    start=$(grep -n '^echo "▶ Ensuring IoT thing policy allows shadow data-plane sync..."' "$SETUP_STATION" | cut -d: -f1)
    end=$(grep -n '^echo "▶ Configuring Greengrass permissions..."' "$SETUP_STATION" | cut -d: -f1)
    [ -n "$start" ] && [ -n "$end" ] && [ "$start" -lt "$end" ]
    sed -n "${start},$((end - 1))p" "$SETUP_STATION" > "$WORK/section.sh"
    # The section finds its helper next to "$0".
    cp "${STATION_DIR}/iot_policy_shadow_statement.py" "$WORK/"
    mkdir -p "$WORK/bin"
    # A thing policy with the installer's MQTT-only document at version 1.
    cat > "$WORK/bin/aws" <<'EOF'
#!/usr/bin/env bash
echo "aws $*" >> "$AWS_CALLS"
case "$1 $2" in
    "sts get-caller-identity") echo 123456789012 ;;
    "iot get-policy") echo 1 ;;
    "iot get-policy-version")
        echo '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":["iot:Publish","iot:Subscribe","iot:Receive","iot:Connect","greengrass:*"],"Resource":["*"]}]}' ;;
    "iot list-policy-versions") echo 1 ;;
esac
exit 0
EOF
    chmod +x "$WORK/bin/aws"
    export AWS_CALLS="$WORK/aws-calls" LOG_FILE="$WORK/install.log"
    : > "$AWS_CALLS"
    unset DDA_IOT_POLICIES_PREPARED
}

teardown() {
    [ -n "${WORK:-}" ] && rm -rf "$WORK"
}

# _run_section : source the section with the stub aws, from the directory that
# holds the helper, and print the number of warnings it added on the last line.
_run_section() {
    run env PATH="$WORK/bin:$PATH" bash -c '
        cd "$2"
        WARNINGS=()
        thing_name=test-thing
        add_warning() { WARNINGS+=("$1"); echo "WARNING: $1"; }
        run_cmd() { eval "$1" >> "$LOG_FILE" 2>&1; }
        . "$1"
        echo "warnings=${#WARNINGS[@]}"
    ' "$WORK/section.sh" "$WORK/section.sh" "$WORK"
}

@test "the section was found and is the thing policy check" {
    grep -q "create-policy-version" "$WORK/section.sh"
    grep -q "DDA_IOT_POLICIES_PREPARED" "$WORK/section.sh"
}

@test "DDA_IOT_POLICIES_PREPARED=1: no IoT call, no warning, says the portal prepared the policy" {
    export DDA_IOT_POLICIES_PREPARED=1
    _run_section
    [ "$status" -eq 0 ]
    [[ "$output" == *"GreengrassV2IoTThingPolicy was prepared by the Edge CV Portal; skipping the thing policy check"* ]]
    [ "${lines[-1]}" = "warnings=0" ]
    ! grep -q '^aws iot' "$AWS_CALLS"
}

@test "without the flag (a manual install): the shadow statement is added as a new default version" {
    _run_section
    [ "$status" -eq 0 ]
    [[ "$output" == *"Added ShadowManagerHttpsDataPlaneSync statement to GreengrassV2IoTThingPolicy"* ]]
    [ "${lines[-1]}" = "warnings=0" ]
    grep -q '^aws iot get-policy-version --policy-name GreengrassV2IoTThingPolicy --policy-version-id 1 ' "$AWS_CALLS"
    grep -q '^aws iot create-policy-version --policy-name GreengrassV2IoTThingPolicy .*--set-as-default' "$AWS_CALLS"
}

@test "DDA_IOT_POLICIES_PREPARED=0 behaves like a manual install" {
    export DDA_IOT_POLICIES_PREPARED=0
    _run_section
    [ "$status" -eq 0 ]
    grep -q '^aws iot create-policy-version --policy-name GreengrassV2IoTThingPolicy ' "$AWS_CALLS"
}
