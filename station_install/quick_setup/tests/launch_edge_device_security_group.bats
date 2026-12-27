#!/usr/bin/env bats
#
# launch-edge-device.sh's lookup of the security group dda-edge-device-sg,
# which the script makes when no group is given with -s.
#
# The lookup answers "None" with status 0 when no group has the name, and the
# script then creates the group, opens it to the given CIDR and launches the
# instance in it. A lookup that failed used to count as "None" as well: its
# error was discarded, and the script went on to create a group, to open it
# and to launch the instance in it, without knowing whether a group of the
# name existed. A lookup that fails must stop the script before it creates
# or launches anything.
#
# The real script runs from a copy, with a stub `aws` that records its calls.
# The stub answers the lookup with what a test sets:
#   LOOKUP_ANSWER  what the lookup prints with status 0 (default: None)
#   LOOKUP_ERROR   the lookup fails with this text on the standard error
#   LOOKUP_STATUS  and with this status (default: 254)
# The texts and statuses of a failed lookup are those of AWS CLI 2.

setup() {
    WORK="$(mktemp -d)"
    STATION_DIR="$(cd "${BATS_TEST_DIRNAME}/../.." && pwd)"
    cp "${STATION_DIR}/launch-edge-device.sh" "$WORK/"

    mkdir -p "$WORK/bin"
    cat > "$WORK/bin/aws" <<'EOF'
#!/usr/bin/env bash
echo "aws $*" >> "$AWS_CALLS"
case "$1 $2" in
    "sts get-caller-identity") echo 123456789012 ;;
    "iam get-instance-profile") echo '{"InstanceProfile": {}}' ;;
    "ec2 describe-security-groups")
        if [ -n "${LOOKUP_ERROR:-}" ]; then
            printf '\n%s\n' "$LOOKUP_ERROR" >&2
            exit "${LOOKUP_STATUS:-254}"
        fi
        echo "${LOOKUP_ANSWER:-None}" ;;
    "ec2 create-security-group") echo sg-0fedcba9876543210 ;;
    "ec2 run-instances") echo i-0123456789abcdef0 ;;
    "ec2 describe-instances") echo 203.0.113.10 ;;
esac
exit 0
EOF
    chmod +x "$WORK/bin/aws"

    export AWS_CALLS="$WORK/aws-calls"
    : > "$AWS_CALLS"
    unset LOOKUP_ANSWER LOOKUP_ERROR LOOKUP_STATUS
}

teardown() {
    [ -n "${WORK:-}" ] && rm -rf "$WORK"
}

# _launch [option...] : run the script with the stub aws, for a made-up thing,
# key pair and CIDR.
_launch() {
    run env PATH="$WORK/bin:$PATH" bash "$WORK/launch-edge-device.sh" \
        -n dda-edge-example -k example-key -c 203.0.113.0/24 "$@"
}

# _calls <command> : how many calls of `aws ec2 <command>` the script made.
_calls() {
    grep -c "^aws ec2 $1 " "$AWS_CALLS" || true
}

_assert_stopped_at_the_lookup() {
    [ "$status" -eq 1 ]
    [[ "$output" == *"Could not look up the security group dda-edge-device-sg (aws ec2 describe-security-groups failed, see its error above)."* ]]
    [[ "$output" == *"No security group was created and no instance was launched."* ]]
    [[ "$output" != *"Edge Device Launched Successfully!"* ]]
    [ "$(_calls describe-security-groups)" -eq 1 ]
    [ "$(_calls create-security-group)" -eq 0 ]
    [ "$(_calls authorize-security-group-ingress)" -eq 0 ]
    [ "$(_calls authorize-security-group-egress)" -eq 0 ]
    [ "$(_calls run-instances)" -eq 0 ]
}

@test "a lookup that the service refuses stops the script before it creates a group" {
    export LOOKUP_ERROR="aws: [ERROR]: An error occurred (UnauthorizedOperation) when calling the DescribeSecurityGroups operation: You are not authorized to perform this operation."
    _launch
    _assert_stopped_at_the_lookup
    # The error of the CLI is in the output: it says why the lookup failed.
    [[ "$output" == *"UnauthorizedOperation"* ]]
}

@test "a lookup that does not reach the service stops the script before it creates a group" {
    export LOOKUP_ERROR='aws: [ERROR]: Could not connect to the endpoint URL: "https://ec2.us-east-1.amazonaws.com/"'
    export LOOKUP_STATUS=255
    _launch
    _assert_stopped_at_the_lookup
    [[ "$output" == *"Could not connect to the endpoint URL"* ]]
}

@test "no group of the name: the script creates it, opens it to the CIDR and launches the instance in it" {
    _launch
    [ "$status" -eq 0 ]
    [[ "$output" == *"Creating security group: dda-edge-device-sg"* ]]
    [[ "$output" == *"Created security group: sg-0fedcba9876543210"* ]]
    [[ "$output" == *"Edge Device Launched Successfully!"* ]]
    [ "$(_calls create-security-group)" -eq 1 ]
    [ "$(_calls authorize-security-group-ingress)" -eq 4 ]
    [ "$(grep -c -- '--group-id sg-0fedcba9876543210 .*--cidr 203.0.113.0/24 ' "$AWS_CALLS")" -eq 4 ]
    grep -q '^aws ec2 run-instances .*--security-group-ids sg-0fedcba9876543210 ' "$AWS_CALLS"
}

@test "a group of the name exists: the script launches the instance in it and creates none" {
    export LOOKUP_ANSWER=sg-0123456789abcdef0
    _launch
    [ "$status" -eq 0 ]
    [[ "$output" == *"Using existing security group: sg-0123456789abcdef0"* ]]
    [ "$(_calls create-security-group)" -eq 0 ]
    [ "$(_calls authorize-security-group-ingress)" -eq 0 ]
    grep -q '^aws ec2 run-instances .*--security-group-ids sg-0123456789abcdef0 ' "$AWS_CALLS"
}

@test "a group given with -s: the script makes no lookup, also where one would fail" {
    export LOOKUP_ERROR="aws: [ERROR]: An error occurred (UnauthorizedOperation) when calling the DescribeSecurityGroups operation: You are not authorized to perform this operation."
    _launch -s sg-0123456789abcdef0
    [ "$status" -eq 0 ]
    [ "$(_calls describe-security-groups)" -eq 0 ]
    [ "$(_calls create-security-group)" -eq 0 ]
    grep -q '^aws ec2 run-instances .*--security-group-ids sg-0123456789abcdef0 ' "$AWS_CALLS"
}
