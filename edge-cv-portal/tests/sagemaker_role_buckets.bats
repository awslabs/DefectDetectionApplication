#!/usr/bin/env bats
#
# deploy-account-role.sh single-account: DDASageMakerExecutionRole reaches the
# buckets the portal manages. The portal creates and attaches buckets with any
# name, tags them dda-portal:managed=true and enables ABAC on them, so the
# role gets the inline policy PortalManagedBucketAccess (the role's S3 actions
# under that tag condition), and its permissions boundary
# (iam/sagemaker-execution-boundary-policy.json) allows the same statement.
# A boundary created by an earlier release is brought up to the file when the
# identity running the script may, and reported otherwise.
#
# Offline: `aws` is a fake (Python) that keeps IAM state in $STUB_STATE:
# managed policies with their versions and default version, and roles with
# their boundary, trust policy and inline policies. It records every call in
# $STUB_STATE/calls.log, refuses the actions named in $STUB_DENY and fails on
# a call it does not know. The script runs from a copy in the sandbox, with
# the real policy files.

bats_require_minimum_version 1.5.0

ACCOUNT=111111111111
BOUNDARY=dda-sagemaker-execution-boundary
ROLE=DDASageMakerExecutionRole

setup() {
    SANDBOX="$(mktemp -d)"
    BIN="$SANDBOX/bin"
    export STUB_STATE="$SANDBOX/state"
    mkdir -p "$BIN" "$STUB_STATE/policies" "$STUB_STATE/roles" "$SANDBOX/home" "$SANDBOX/portal"
    PORTAL_SRC="$(cd "${BATS_TEST_DIRNAME}/.." && pwd)"
    cp "$PORTAL_SRC/deploy-account-role.sh" "$SANDBOX/portal/"
    cp -R "$PORTAL_SRC/iam" "$SANDBOX/portal/iam"
    SCRIPT="$SANDBOX/portal/deploy-account-role.sh"
    _write_fake_aws
    printf '#!/usr/bin/env bash\nexit 0\n' > "$BIN/sleep"
    chmod +x "$BIN/sleep"
    unset AWS_PROFILE AWS_DEFAULT_PROFILE AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY \
          AWS_SESSION_TOKEN AWS_DEFAULT_REGION STUB_DENY
    export AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null
    export AWS_EC2_METADATA_DISABLED=true HOME="$SANDBOX/home"
    export AWS_REGION=us-east-1 STUB_ACCOUNT="$ACCOUNT"
    export PATH="$BIN:/usr/bin:/bin"
    [ "$(command -v aws)" = "$BIN/aws" ]
}

teardown() {
    [ -n "${SANDBOX:-}" ] && rm -rf "$SANDBOX"
}

_write_fake_aws() {
    cat > "$BIN/aws" <<'PY'
#!/usr/bin/env python3
import json
import os
import pathlib
import sys

state = pathlib.Path(os.environ["STUB_STATE"])
args = sys.argv[1:]
with open(state / "calls.log", "a") as log:
    log.write(" ".join(a.replace("\n", " ") for a in args) + "\n")


def opt(name):
    return args[args.index(name) + 1] if name in args else None


def fail(code):
    sys.stderr.write(f"An error occurred ({code})\n")
    sys.exit(254)


def document(value):
    if value.startswith("file://"):
        return pathlib.Path(value[len("file://"):]).read_text()
    return value


def policy_dir(arn):
    return state / "policies" / arn.rsplit("/", 1)[1]


def versions(pdir):
    return sorted((pdir / "versions").glob("v*.json"), key=lambda f: int(f.stem[1:]))


def add_version(pdir, text, set_default):
    (pdir / "versions").mkdir(parents=True, exist_ok=True)
    existing = versions(pdir)
    number = int(existing[-1].stem[1:]) + 1 if existing else 1
    (pdir / "versions" / f"v{number}.json").write_text(text)
    if set_default:
        (pdir / "default").write_text(f"v{number}")


command = args[:2]
action = {"get-policy-version": "iam:GetPolicyVersion",
          "create-policy-version": "iam:CreatePolicyVersion",
          "create-policy": "iam:CreatePolicy"}.get(args[1] if len(args) > 1 else "")
if action and action in os.environ.get("STUB_DENY", "").split():
    fail("AccessDenied")

if command == ["sts", "get-caller-identity"]:
    print(os.environ["STUB_ACCOUNT"])
elif command == ["configure", "get"]:
    sys.exit(1)
elif command == ["iam", "get-policy"]:
    pdir = policy_dir(opt("--policy-arn"))
    if not pdir.exists():
        fail("NoSuchEntity")
    print((pdir / "default").read_text())
elif command == ["iam", "get-policy-version"]:
    pdir = policy_dir(opt("--policy-arn"))
    print((pdir / "versions" / f"{opt('--version-id')}.json").read_text())
elif command == ["iam", "list-policy-versions"]:
    pdir = policy_dir(opt("--policy-arn"))
    query = opt("--query")
    if query == "length(Versions)":
        print(len(versions(pdir)))
    elif query.startswith("sort_by(Versions[?IsDefaultVersion==`false`], &CreateDate)[0]"):
        default = (pdir / "default").read_text()
        print(next(f.stem for f in versions(pdir) if f.stem != default))
    else:
        fail("UnknownQuery")
elif command == ["iam", "delete-policy-version"]:
    (policy_dir(opt("--policy-arn")) / "versions" / f"{opt('--version-id')}.json").unlink()
elif command == ["iam", "create-policy-version"]:
    add_version(policy_dir(opt("--policy-arn")), document(opt("--policy-document")),
                "--set-as-default" in args)
    print("{}")
elif command == ["iam", "create-policy"]:
    pdir = state / "policies" / opt("--policy-name")
    if pdir.exists():
        fail("EntityAlreadyExists")
    add_version(pdir, document(opt("--policy-document")), True)
    print("{}")
elif command == ["iam", "create-role"]:
    rdir = state / "roles" / opt("--role-name")
    if rdir.exists():
        fail("EntityAlreadyExists")
    (rdir / "inline").mkdir(parents=True)
    (rdir / "trust.json").write_text(document(opt("--assume-role-policy-document")))
    if opt("--permissions-boundary"):
        (rdir / "boundary").write_text(opt("--permissions-boundary"))
    print("{}")
elif command == ["iam", "get-role"]:
    rdir = state / "roles" / opt("--role-name")
    if not rdir.exists():
        fail("NoSuchEntity")
    query = opt("--query")
    if query == "Role.PermissionsBoundary.PermissionsBoundaryArn":
        boundary = rdir / "boundary"
        print(boundary.read_text() if boundary.exists() else "None")
    elif query == "Role.AssumeRolePolicyDocument":
        print((rdir / "trust.json").read_text())
    else:
        print(json.dumps({"Role": {"RoleName": opt("--role-name")}}))
elif command == ["iam", "put-role-permissions-boundary"]:
    (state / "roles" / opt("--role-name") / "boundary").write_text(opt("--permissions-boundary"))
elif command == ["iam", "update-assume-role-policy"]:
    (state / "roles" / opt("--role-name") / "trust.json").write_text(document(opt("--policy-document")))
elif command == ["iam", "put-role-policy"]:
    inline = state / "roles" / opt("--role-name") / "inline"
    inline.mkdir(parents=True, exist_ok=True)
    (inline / f"{opt('--policy-name')}.json").write_text(document(opt("--policy-document")))
elif command == ["iam", "attach-role-policy"]:
    pass
elif command == ["greengrassv2", "get-service-role-for-account"]:
    print(json.dumps({"roleArn": "arn:aws:iam::%s:role/Greengrass_ServiceRole" % os.environ["STUB_ACCOUNT"]}))
else:
    sys.stderr.write("fake aws: unhandled call: " + " ".join(args) + "\n")
    sys.exit(255)
PY
    chmod +x "$BIN/aws"
}

# --- seed and query helpers --------------------------------------------------

# _boundary_file -> the boundary policy file with this test's account.
_boundary_file() {
    sed -e "s/ACCOUNT_ID/${ACCOUNT}/g" "$SANDBOX/portal/iam/sagemaker-execution-boundary-policy.json"
}

# _boundary_before -> the boundary as an earlier release wrote it: the file
# without its PortalManagedBuckets statement.
_boundary_before() {
    _boundary_file | python3 -c '
import json, sys
doc = json.load(sys.stdin)
doc["Statement"] = [s for s in doc["Statement"] if s.get("Sid") != "PortalManagedBuckets"]
print(json.dumps(doc, indent=2))'
}

# _seed_boundary <document>... : the boundary with these versions, the last
# one being the default.
_seed_boundary() {
    local n=0 doc
    mkdir -p "$STUB_STATE/policies/$BOUNDARY/versions"
    for doc in "$@"; do
        n=$((n + 1))
        printf '%s' "$doc" > "$STUB_STATE/policies/$BOUNDARY/versions/v$n.json"
    done
    printf 'v%s' "$n" > "$STUB_STATE/policies/$BOUNDARY/default"
}

# _seed_role : DDASageMakerExecutionRole as an earlier run left it, with the
# boundary attached.
_seed_role() {
    mkdir -p "$STUB_STATE/roles/$ROLE/inline"
    printf '{"Version":"2012-10-17","Statement":[]}' > "$STUB_STATE/roles/$ROLE/trust.json"
    printf 'arn:aws:iam::%s:policy/%s' "$ACCOUNT" "$BOUNDARY" > "$STUB_STATE/roles/$ROLE/boundary"
}

_boundary_default_doc() {
    cat "$STUB_STATE/policies/$BOUNDARY/versions/$(cat "$STUB_STATE/policies/$BOUNDARY/default").json"
}

_boundary_version_count() {
    ls "$STUB_STATE/policies/$BOUNDARY/versions" | wc -l | tr -d ' '
}

_calls() { grep -c -- "$1" "$STUB_STATE/calls.log" || true; }

# _same_json <a> <b> : the two JSON documents are equal.
_same_json() {
    python3 -c 'import json, sys; sys.exit(0 if json.loads(sys.argv[1]) == json.loads(sys.argv[2]) else 1)' "$1" "$2"
}

_single_account() {
    run bash -c 'cd "$1" && ./deploy-account-role.sh single-account' _ "$SANDBOX/portal" < /dev/null
}

# --- the policy the role gets --------------------------------------------------

@test "a fresh account: the boundary is created from the file and the role gets PortalManagedBucketAccess" {
    _single_account
    [ "$status" -eq 0 ]
    _same_json "$(_boundary_default_doc)" "$(_boundary_file)"
    [ "$(cat "$STUB_STATE/roles/$ROLE/boundary")" = "arn:aws:iam::${ACCOUNT}:policy/${BOUNDARY}" ]
    [ -f "$STUB_STATE/roles/$ROLE/inline/PortalManagedBucketAccess.json" ]
    [[ "$output" == *"Portal-managed bucket policy attached"* ]]
    [ "$(_calls 'iam create-policy-version')" = 0 ]
}

@test "PortalManagedBucketAccess grants the S3Access actions on every bucket, only under the managed tag" {
    _single_account
    [ "$status" -eq 0 ]
    run python3 - "$STUB_STATE/roles/$ROLE/inline" <<'PY'
import json, pathlib, sys
inline = pathlib.Path(sys.argv[1])
managed = json.loads((inline / "PortalManagedBucketAccess.json").read_text())
s3 = json.loads((inline / "S3Access.json").read_text())
(statement,) = managed["Statement"]
assert statement["Effect"] == "Allow"
assert statement["Action"] == s3["Statement"][0]["Action"], statement["Action"]
assert statement["Resource"] == ["arn:aws:s3:::*", "arn:aws:s3:::*/*"]
assert statement["Condition"] == {"StringEquals": {"aws:ResourceTag/dda-portal:managed": "true"}}
# The name-scoped policy is as it was: no bucket wildcard without the condition.
assert s3["Statement"][0]["Resource"] == [
    "arn:aws:s3:::dda-*", "arn:aws:s3:::dda-*/*",
    "arn:aws:s3:::sagemaker-*", "arn:aws:s3:::sagemaker-*/*"]
PY
    [ "$status" -eq 0 ]
}

@test "the boundary file allows exactly the statement the role's policy carries" {
    _single_account
    [ "$status" -eq 0 ]
    run python3 - "$STUB_STATE/roles/$ROLE/inline/PortalManagedBucketAccess.json" \
        "$SANDBOX/portal/iam/sagemaker-execution-boundary-policy.json" <<'PY'
import json, sys
(statement,) = json.load(open(sys.argv[1]))["Statement"]
boundary = {s["Sid"]: s for s in json.load(open(sys.argv[2]))["Statement"]}
assert boundary["PortalManagedBuckets"] == statement, boundary["PortalManagedBuckets"]
# Every other bucket statement of the boundary stays name-scoped.
assert boundary["DdaAndSageMakerBuckets"]["Resource"] == ["arn:aws:s3:::dda-*", "arn:aws:s3:::sagemaker-*"]
assert "Condition" not in boundary["DdaAndSageMakerBuckets"]
PY
    [ "$status" -eq 0 ]
}

# --- a boundary from an earlier release ----------------------------------------

@test "an older boundary gets the file as its new default version, and the earlier version is kept" {
    _seed_boundary "$(_boundary_before)"
    _seed_role
    _single_account
    [ "$status" -eq 0 ]
    [[ "$output" == *"Updated permissions boundary ${BOUNDARY}"* ]]
    _same_json "$(_boundary_default_doc)" "$(_boundary_file)"
    [ "$(cat "$STUB_STATE/policies/$BOUNDARY/default")" = v2 ]
    [ "$(_boundary_version_count)" = 2 ]
    [ "$(_calls 'iam delete-policy-version')" = 0 ]
    [ -f "$STUB_STATE/roles/$ROLE/inline/PortalManagedBucketAccess.json" ]
}

@test "a boundary equal to the file is left alone" {
    _seed_boundary "$(_boundary_file)"
    _seed_role
    _single_account
    [ "$status" -eq 0 ]
    [[ "$output" == *"Permissions boundary ${BOUNDARY} is up to date"* ]]
    [ "$(_calls 'iam create-policy-version')" = 0 ]
    [ "$(_boundary_version_count)" = 1 ]
}

@test "a boundary equal to the file in another layout is left alone" {
    _seed_boundary "$(_boundary_file | python3 -c 'import json, sys; print(json.dumps(json.load(sys.stdin), separators=(",", ":")))')"
    _seed_role
    _single_account
    [ "$status" -eq 0 ]
    [ "$(_calls 'iam create-policy-version')" = 0 ]
}

@test "with five versions the oldest one that is not the default goes first" {
    local old; old="$(_boundary_before)"
    _seed_boundary "$old" "$old" "$old" "$old" "$old"
    _seed_role
    _single_account
    [ "$status" -eq 0 ]
    [ ! -e "$STUB_STATE/policies/$BOUNDARY/versions/v1.json" ]
    [ "$(cat "$STUB_STATE/policies/$BOUNDARY/default")" = v6 ]
    [ "$(_boundary_version_count)" = 5 ]
    _same_json "$(_boundary_default_doc)" "$(_boundary_file)"
}

# --- an identity that may not change or read the boundary -----------------------

@test "an identity that cannot update the boundary is told who can, and the run goes on" {
    _seed_boundary "$(_boundary_before)"
    _seed_role
    export STUB_DENY="iam:CreatePolicyVersion"
    _single_account
    [ "$status" -eq 0 ]
    [[ "$output" == *"is older than"* ]]
    [[ "$output" == *"this identity cannot update it"* ]]
    [[ "$output" == *"iam/setup-account.sh portal"* ]]
    _same_json "$(_boundary_default_doc)" "$(_boundary_before)"
    [ -f "$STUB_STATE/roles/$ROLE/inline/PortalManagedBucketAccess.json" ]
    [[ "$output" == *"Single-Account Role Created Successfully"* ]]
}

@test "an identity that cannot read the boundary's document is told so, and nothing is written to the boundary" {
    _seed_boundary "$(_boundary_before)"
    _seed_role
    export STUB_DENY="iam:GetPolicyVersion"
    _single_account
    [ "$status" -eq 0 ]
    [[ "$output" == *"cannot read the document of ${BOUNDARY}"* ]]
    [[ "$output" == *"iam/setup-account.sh portal"* ]]
    [ "$(_calls 'iam create-policy-version')" = 0 ]
    [ "$(_boundary_version_count)" = 1 ]
}

@test "the installer policy lets the installer read the boundary's document" {
    run python3 - "$SANDBOX/portal/iam/portal-installer-policy.json" <<'PY'
import json, sys
statements = {s["Sid"]: s for s in json.load(open(sys.argv[1]))["Statement"]}
read = statements["SageMakerExecutionRoleRead"]
assert "iam:GetPolicyVersion" in read["Action"], read["Action"]
assert "arn:aws:iam::ACCOUNT_ID:policy/dda-sagemaker-execution-boundary" in read["Resource"]
# It still may not change the boundary.
for statement in statements.values():
    actions = statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]]
    resources = statement["Resource"] if isinstance(statement["Resource"], list) else [statement["Resource"]]
    if any("dda-sagemaker-execution-boundary" in r for r in resources):
        assert not {"iam:CreatePolicyVersion", "iam:DeletePolicyVersion",
                    "iam:SetDefaultPolicyVersion", "iam:CreatePolicy"} & set(actions), statement["Sid"]
PY
    [ "$status" -eq 0 ]
}
