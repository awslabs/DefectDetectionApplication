#!/usr/bin/env bats
#
# infrastructure/add-usecase-to-data-account.sh: the read of a bucket's
# policy, which the script makes before it writes a policy to the bucket.
#
# The script adds a use case account to the statement
# AllowUseCaseAccountAccess of the policy that the bucket has, and writes a
# new policy with that one statement to a bucket that has none. `aws s3api
# get-bucket-policy` ends with an error in both cases that matter here: for
# a bucket without a policy (NoSuchBucketPolicy), and for a read that failed.
# The script used to discard the error and take every failed read for "no
# policy". After a read that was refused, throttled or cut off, it wrote the
# new policy of one statement over the bucket's own policy and reported
# success. Only NoSuchBucketPolicy may lead to a new policy. Any other failed
# read, and an empty answer, must stop the script before it writes.
#
# Offline: `aws` is a fake that keeps each bucket's policy in
# $STUB_STATE/<bucket>.policy.json and records every call in
# $STUB_STATE/calls.log. A bucket without that file has no policy. A test
# sets what the read of a bucket does besides:
#   <bucket>.read-error   the read fails with this text on the standard error
#   <bucket>.read-status  and with this status (default: 254)
#   <bucket>.read-empty   the read ends with status 0 and prints nothing
# The texts and statuses of a failed read are those of AWS CLI 2. A call that
# the fake does not know fails the script.
#
# AWS CLI 2.34 and later word an error in the format that the operator has
# set: cli_error_format in the config file, or AWS_CLI_ERROR_FORMAT in the
# environment, which goes before the file. The fake words its error for a
# bucket without a policy as AWS CLI 2.35 does in the format of the call.
# Only enhanced, the default, and legacy hold the code as
# "(NoSuchBucketPolicy)". In json, yaml, text and table it stands without the
# brackets. The script must give a bucket without a policy its new policy
# whichever of them is set.
#
# The script runs from a copy in the sandbox. One thing differs in the copy:
# the script writes the new policy to the fixed path /tmp/bucket-policy.json,
# and the copy writes it into the sandbox, so that a test neither reads nor
# removes a file of that name on the machine. The script runs with a TMPDIR
# in the sandbox, so a test can see whether it left a temporary file behind.
#
# The tests of a bucket that has a policy need jq, which the script uses to
# change it, and skip without it.

DATA_ACCOUNT=111122223333
USECASE_ACCOUNT=444455556666
OTHER_USECASE_ACCOUNT=123456789012
BUCKET=amzn-s3-demo-bucket
BUCKET2=amzn-s3-demo-bucket1
DENIED="aws: [ERROR]: An error occurred (AccessDenied) when calling the GetBucketPolicy operation: User is not authorized to perform: s3:GetBucketPolicy"

setup() {
    SANDBOX="$(mktemp -d)"
    BIN="$SANDBOX/bin"
    export STUB_STATE="$SANDBOX/state"
    SCRIPT_TMP="$SANDBOX/tmp"
    mkdir -p "$BIN" "$STUB_STATE" "$SCRIPT_TMP"

    PORTAL_SRC="$(cd "${BATS_TEST_DIRNAME}/.." && pwd)"
    SCRIPT="$SANDBOX/add-usecase-to-data-account.sh"
    sed "s#/tmp/bucket-policy\.json#$SANDBOX/bucket-policy.json#g" \
        "$PORTAL_SRC/infrastructure/add-usecase-to-data-account.sh" > "$SCRIPT"
    # The copy names the sandbox's file where the script names the fixed
    # path: where it writes the policy, where it hands it over, and where it
    # removes it.
    [ "$(grep -c "$SANDBOX/bucket-policy.json" "$SCRIPT")" -eq 3 ]
    [ "$(grep -c '/tmp/bucket-policy' "$SCRIPT")" -eq 0 ]

    cat > "$BIN/aws" <<'EOF'
#!/usr/bin/env bash
echo "aws $*" >> "$STUB_STATE/calls.log"
option() {  # option <name> <argument...> : the value behind the option
    local name="$1"; shift
    while [ $# -gt 1 ]; do
        if [ "$1" = "$name" ]; then printf '%s' "$2"; return 0; fi
        shift
    done
    return 1
}
bucket="$(option --bucket "$@")"
# The error format of this call, as AWS CLI 2 settles it.
error_format="${AWS_CLI_ERROR_FORMAT:-}"
if [ -z "$error_format" ] && [ -f "${AWS_CONFIG_FILE:-}" ]; then
    error_format="$(sed -n 's/^cli_error_format *= *//p' "$AWS_CONFIG_FILE" | head -n 1)"
fi
no_policy_error() {  # what AWS CLI 2.35 prints for a bucket without a policy
    case "$error_format" in
        json)  printf '%s\n' '{' '    "Code": "NoSuchBucketPolicy",' \
                   '    "Message": "The bucket policy does not exist"' '}' ;;
        yaml)  printf '%s\n' 'Code: NoSuchBucketPolicy' \
                   'Message: The bucket policy does not exist' ;;
        text)  printf '%s\t%s\n' 'NoSuchBucketPolicy' 'The bucket policy does not exist' ;;
        table) printf '%s\n' \
                   '------------------------------------------------------------' \
                   '|                           error                          |' \
                   '+---------------------+------------------------------------+' \
                   '|        Code         |              Message               |' \
                   '+---------------------+------------------------------------+' \
                   '|  NoSuchBucketPolicy |  The bucket policy does not exist  |' \
                   '+---------------------+------------------------------------+' ;;
        *)     printf '\n%s\n' "${STUB_NO_POLICY_ERROR}" ;;
    esac
}
case "$1 $2" in
    "s3api get-bucket-policy")
        if [ -f "$STUB_STATE/$bucket.read-error" ]; then
            printf '\n%s\n' "$(cat "$STUB_STATE/$bucket.read-error")" >&2
            exit "$(cat "$STUB_STATE/$bucket.read-status" 2>/dev/null || echo 254)"
        fi
        if [ -f "$STUB_STATE/$bucket.read-empty" ]; then
            exit 0
        fi
        if [ ! -f "$STUB_STATE/$bucket.policy.json" ]; then
            no_policy_error >&2
            exit 254
        fi
        # S3 hands a policy back as one line.
        tr -d '\n' < "$STUB_STATE/$bucket.policy.json"
        echo
        exit 0 ;;
    "s3api put-bucket-policy")
        document="$(option --policy "$@")"
        cp "${document#file://}" "$STUB_STATE/$bucket.policy.json"
        exit 0 ;;
esac
echo "fake aws: unexpected call: $*" >&2
exit 97
EOF
    chmod +x "$BIN/aws"

    # What AWS CLI 2 prints for a bucket that has no policy, in its error
    # formats enhanced and legacy.
    export STUB_NO_POLICY_ERROR="aws: [ERROR]: An error occurred (NoSuchBucketPolicy) when calling the GetBucketPolicy operation: The bucket policy does not exist"
    # No error format is set, whatever the machine that runs the tests has.
    unset AWS_CLI_ERROR_FORMAT
    export AWS_CONFIG_FILE="$SANDBOX/aws-config"
    echo '[default]' > "$AWS_CONFIG_FILE"
    : > "$STUB_STATE/calls.log"
    export PATH="$BIN:$PATH"
    [ "$(command -v aws)" = "$BIN/aws" ]
}

teardown() {
    [ -n "${SANDBOX:-}" ] && rm -rf "$SANDBOX"
}

# _policy <bucket> <statement...> : give the bucket a policy of these statements.
_policy() {
    local bucket="$1"; shift
    local IFS=,
    printf '{"Version": "2012-10-17", "Statement": [%s]}\n' "$*" > "$STUB_STATE/$bucket.policy.json"
    cp "$STUB_STATE/$bucket.policy.json" "$SANDBOX/$bucket.before.json"
}

_deny_statement() {
    printf '{"Sid": "DenyInsecureTransport", "Effect": "Deny", "Principal": "*", "Action": "s3:*", "Resource": ["arn:aws:s3:::%s", "arn:aws:s3:::%s/*"], "Condition": {"Bool": {"aws:SecureTransport": "false"}}}' "$1" "$1"
}

_usecase_statement() {
    printf '{"Sid": "AllowUseCaseAccountAccess", "Effect": "Allow", "Principal": {"AWS": "arn:aws:iam::%s:role/DDASageMakerExecutionRole"}, "Action": ["s3:GetObject", "s3:ListBucket"], "Resource": ["arn:aws:s3:::%s", "arn:aws:s3:::%s/*"]}' "$OTHER_USECASE_ACCOUNT" "$1" "$1"
}

# _two_statements <bucket> : a policy that denies insecure transport and
# gives another use case account its access.
_two_statements() {
    _policy "$1" "$(_deny_statement "$1")" "$(_usecase_statement "$1")"
}

# _add_usecase <buckets> : run the script with its four answers: the data
# account, the use case account, the buckets, and "y".
_add_usecase() {
    run env TMPDIR="$SCRIPT_TMP" bash -c 'printf "%s\n" "$1" "$2" "$3" y | bash "$4"' _ \
        "$DATA_ACCOUNT" "$USECASE_ACCOUNT" "$1" "$SCRIPT"
}

# _writes : how many times the script wrote a bucket policy.
_writes() {
    grep -c '^aws s3api put-bucket-policy ' "$STUB_STATE/calls.log" || true
}

# _sids <bucket> : the Sids of the bucket's policy, in their order.
_sids() {
    python3 -c 'import json, sys; print(" ".join(s["Sid"] for s in json.load(open(sys.argv[1]))["Statement"]))' \
        "$STUB_STATE/$1.policy.json"
}

# _principals <bucket> : the principals of AllowUseCaseAccountAccess, sorted.
_principals() {
    python3 -c '
import json, sys
for statement in json.load(open(sys.argv[1]))["Statement"]:
    if statement["Sid"] == "AllowUseCaseAccountAccess":
        aws = statement["Principal"]["AWS"]
        print(" ".join(sorted([aws] if isinstance(aws, str) else aws)))
' "$STUB_STATE/$1.policy.json"
}

_role() {
    printf 'arn:aws:iam::%s:role/DDASageMakerExecutionRole' "$1"
}

# _assert_stopped_at_the_read_of <bucket> : the script ended with status 1
# and its message for that bucket, did not report success, and left the
# bucket's policy and no temporary file behind.
_assert_stopped_at_the_read_of() {
    [ "$status" -eq 1 ]
    [[ "$output" == *"✗ Could not read the bucket policy of $1"* ]]
    [[ "$output" == *"Its policy was not changed, and no bucket after it in the list was processed."* ]]
    [[ "$output" != *"No existing policy found"* ]]
    [[ "$output" != *"✓ Bucket policy updated for $1"* ]]
    [[ "$output" != *"UseCase Account Added Successfully"* ]]
    if [ -f "$SANDBOX/$1.before.json" ]; then
        cmp -s "$STUB_STATE/$1.policy.json" "$SANDBOX/$1.before.json"
    else
        [ ! -e "$STUB_STATE/$1.policy.json" ]
    fi
    [ -z "$(ls -A "$SCRIPT_TMP")" ]
    [ ! -e "$SANDBOX/bucket-policy.json" ]
}

# --- A read that fails --------------------------------------------------------

@test "a read that the service refuses stops the script, and the bucket keeps its policy" {
    _two_statements "$BUCKET"
    echo "$DENIED" > "$STUB_STATE/$BUCKET.read-error"
    _add_usecase "$BUCKET"
    _assert_stopped_at_the_read_of "$BUCKET"
    [ "$(_writes)" -eq 0 ]
    # The error of the CLI is in the output: it says why the read failed.
    [[ "$output" == *"(AccessDenied) when calling the GetBucketPolicy operation"* ]]
}

@test "a read that does not reach the service stops the script, and the bucket keeps its policy" {
    _two_statements "$BUCKET"
    echo 'aws: [ERROR]: Could not connect to the endpoint URL: "https://amzn-s3-demo-bucket.s3.amazonaws.com/?policy"' \
        > "$STUB_STATE/$BUCKET.read-error"
    echo 255 > "$STUB_STATE/$BUCKET.read-status"
    _add_usecase "$BUCKET"
    _assert_stopped_at_the_read_of "$BUCKET"
    [ "$(_writes)" -eq 0 ]
    [[ "$output" == *"Could not connect to the endpoint URL"* ]]
}

@test "a read that the service throttles stops the script, and the bucket keeps its policy" {
    _two_statements "$BUCKET"
    echo "aws: [ERROR]: An error occurred (SlowDown) when calling the GetBucketPolicy operation (reached max retries: 2): Please reduce your request rate." \
        > "$STUB_STATE/$BUCKET.read-error"
    _add_usecase "$BUCKET"
    _assert_stopped_at_the_read_of "$BUCKET"
    [ "$(_writes)" -eq 0 ]
}

@test "an empty answer of the read stops the script, and the bucket keeps its policy" {
    _two_statements "$BUCKET"
    : > "$STUB_STATE/$BUCKET.read-empty"
    _add_usecase "$BUCKET"
    _assert_stopped_at_the_read_of "$BUCKET"
    [ "$(_writes)" -eq 0 ]
    [[ "$output" == *"gave an empty answer"* ]]
}

@test "a bucket that does not exist stops the script at the read" {
    echo "aws: [ERROR]: An error occurred (NoSuchBucket) when calling the GetBucketPolicy operation: The specified bucket does not exist" \
        > "$STUB_STATE/$BUCKET.read-error"
    _add_usecase "$BUCKET"
    _assert_stopped_at_the_read_of "$BUCKET"
    [ "$(_writes)" -eq 0 ]
}

@test "the read of the second bucket fails: the second bucket keeps its policy, and the script does not report success" {
    command -v jq >/dev/null || skip "needs jq"
    _two_statements "$BUCKET"
    _two_statements "$BUCKET2"
    echo "$DENIED" > "$STUB_STATE/$BUCKET2.read-error"
    _add_usecase "$BUCKET, $BUCKET2"
    _assert_stopped_at_the_read_of "$BUCKET2"
    # The first bucket was done before the read of the second one failed.
    [[ "$output" == *"✓ Bucket policy updated for $BUCKET"* ]]
    [ "$(_writes)" -eq 1 ]
    [ "$(_principals "$BUCKET")" = "$(_role "$OTHER_USECASE_ACCOUNT") $(_role "$USECASE_ACCOUNT")" ]
}

# --- A bucket without a policy ------------------------------------------------

@test "a bucket without a policy gets a new policy with the one statement" {
    _add_usecase "$BUCKET"
    [ "$status" -eq 0 ]
    [[ "$output" == *"No existing policy found. Creating new policy..."* ]]
    [[ "$output" == *"✓ UseCase Account Added Successfully"* ]]
    [ "$(_writes)" -eq 1 ]
    [ "$(_sids "$BUCKET")" = "AllowUseCaseAccountAccess" ]
    [ "$(_principals "$BUCKET")" = "$(_role "$USECASE_ACCOUNT")" ]
    [ -z "$(ls -A "$SCRIPT_TMP")" ]
}

@test "a bucket without a policy gets one also where the CLI words the error without its own prefix" {
    # AWS CLI 1, and AWS CLI 2 before 2.34: they have no error format to set
    # and do not mark their errors with "aws: [ERROR]:".
    export STUB_NO_POLICY_ERROR="An error occurred (NoSuchBucketPolicy) when calling the GetBucketPolicy operation: The bucket policy does not exist"
    _add_usecase "$BUCKET"
    [ "$status" -eq 0 ]
    [ "$(_writes)" -eq 1 ]
    [ "$(_sids "$BUCKET")" = "AllowUseCaseAccountAccess" ]
}

# --- A bucket without a policy, and an error format that the operator has set -

# _assert_got_the_new_policy : the script took the answer of the read for "no
# policy" and wrote the new policy of one statement to the bucket.
_assert_got_the_new_policy() {
    [ "$status" -eq 0 ]
    [[ "$output" == *"No existing policy found. Creating new policy..."* ]]
    [[ "$output" != *"Could not read the bucket policy"* ]]
    [ "$(_writes)" -eq 1 ]
    [ "$(_sids "$BUCKET")" = "AllowUseCaseAccountAccess" ]
    [ "$(_principals "$BUCKET")" = "$(_role "$USECASE_ACCOUNT")" ]
}

@test "a bucket without a policy gets one where AWS_CLI_ERROR_FORMAT is json" {
    export AWS_CLI_ERROR_FORMAT=json
    _add_usecase "$BUCKET"
    _assert_got_the_new_policy
}

@test "a bucket without a policy gets one where AWS_CLI_ERROR_FORMAT is yaml" {
    export AWS_CLI_ERROR_FORMAT=yaml
    _add_usecase "$BUCKET"
    _assert_got_the_new_policy
}

@test "a bucket without a policy gets one where AWS_CLI_ERROR_FORMAT is text" {
    export AWS_CLI_ERROR_FORMAT=text
    _add_usecase "$BUCKET"
    _assert_got_the_new_policy
}

@test "a bucket without a policy gets one where AWS_CLI_ERROR_FORMAT is table" {
    export AWS_CLI_ERROR_FORMAT=table
    _add_usecase "$BUCKET"
    _assert_got_the_new_policy
}

@test "a bucket without a policy gets one where the config file sets cli_error_format to json" {
    echo 'cli_error_format = json' >> "$AWS_CONFIG_FILE"
    _add_usecase "$BUCKET"
    _assert_got_the_new_policy
}

# --- A bucket with a policy ---------------------------------------------------

@test "a policy with the statement gets the account added, and keeps its other statements" {
    command -v jq >/dev/null || skip "needs jq"
    _two_statements "$BUCKET"
    _add_usecase "$BUCKET"
    [ "$status" -eq 0 ]
    [[ "$output" == *"Existing policy found. Updating..."* ]]
    [ "$(_writes)" -eq 1 ]
    [ "$(_sids "$BUCKET")" = "DenyInsecureTransport AllowUseCaseAccountAccess" ]
    [ "$(_principals "$BUCKET")" = "$(_role "$OTHER_USECASE_ACCOUNT") $(_role "$USECASE_ACCOUNT")" ]
}

@test "a policy without the statement gets it appended, and keeps its other statements" {
    command -v jq >/dev/null || skip "needs jq"
    _policy "$BUCKET" "$(_deny_statement "$BUCKET")"
    _add_usecase "$BUCKET"
    [ "$status" -eq 0 ]
    [ "$(_writes)" -eq 1 ]
    [ "$(_sids "$BUCKET")" = "DenyInsecureTransport AllowUseCaseAccountAccess" ]
    [ "$(_principals "$BUCKET")" = "$(_role "$USECASE_ACCOUNT")" ]
}
