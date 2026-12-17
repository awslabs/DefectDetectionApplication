#!/usr/bin/env bats
#
# The suffix of the portal's account-wide names (scripts/portal-name-suffix.sh)
# across portal deploys, for a portal in a second region of the same account.
#
# IAM role and instance profile names and S3 bucket names are account-wide, so
# the second region's portal names DDAStationProvisioningRole, the
# dda-build-role role and instance profile and dda-portal-frontend-<account>
# with a suffix (CDK context nameSuffix). An unset DDA_NAME_SUFFIX must keep
# the deployed suffix (the NameSuffix output of EdgeCVPortalComputeStack, none
# without it), a first deploy in a region must take -<region> exactly when one
# of the names is taken, an explicit value must win unless it would rename a
# deployed portal's resources, and a failed lookup must stop the deploy
# instead of guessing. deploy-portal.sh resolves it once, before any change,
# and hands it to every step.

bats_require_minimum_version 1.5.0

load test_helper

HELPER_REL="scripts/portal-name-suffix.sh"
COMPUTE="EdgeCVPortalComputeStack"
ACCOUNT="123456789012"
STEPS="deploy-account-role.sh deploy-auth.sh deploy-infrastructure.sh deploy-frontend.sh"

setup() {
  portal_harness_setup
  portal_scrub_aws_env
  _install_stub "$PORTAL_BIN/npm"
  _install_stub "$PORTAL_BIN/sleep"
  portal_require_stubbed_tools npm sleep
}
teardown() { portal_harness_teardown; }

# resolve [region] [account] -> run the helper exactly as the deploy scripts source it.
resolve() {
  bash -c 'set -euo pipefail; . "$1"; portal_name_suffix_for_deploy "${2:-}" "${3:-}"' _ \
    "$PORTAL_REAL_DIR/$HELPER_REL" "${1:-}" "${2:-}"
}

install_real() {
  local rel="$1"
  mkdir -p "$(dirname "$PORTAL_TREE/$rel")"
  rm -f "$PORTAL_TREE/$rel"
  cp "$PORTAL_REAL_DIR/$rel" "$PORTAL_TREE/$rel"
  chmod +x "$PORTAL_TREE/$rel"
}

npx_args() { stub_args_of npx; }

# deployed_suffix <suffix> -> the deployed compute stack has that NameSuffix output.
deployed_suffix() { set_cfn_output "$COMPUTE" NameSuffix "$1"; }

# first_region_taken -> the account already has the first portal's names.
first_region_taken() {
  missing_stacks "$COMPUTE"
  iam_roles_exist DDAStationProvisioningRole dda-build-role
  iam_instance_profiles_exist dda-build-role
  frontend_buckets_exist "dda-portal-frontend-$ACCOUNT"
}

install_infra() {
  install_real deploy-infrastructure.sh
  install_real scripts/portal-registry-enforcement.sh
  install_real scripts/portal-mcp-stack.sh
  install_real scripts/portal-assistant-stack.sh
  set_deployed_enforcement true
}

# ---------------------------------------------------------------------------
# The resolution rules
# ---------------------------------------------------------------------------

@test "a deployed portal without a NameSuffix output keeps no suffix, and nothing else is looked up" {
  run --separate-stderr resolve us-east-1 "$ACCOUNT"
  [ "$status" -eq 0 ]
  [ -z "$output" ]
  [[ "$stderr" == *"Name suffix: none (the portal deployed in us-east-1 has none)."* ]]
  [ "$(stub_call_count_matching aws '^iam ')" = 0 ]
  [ "$(stub_call_count_matching aws '^s3api ')" = 0 ]
}

@test "a deployed portal keeps its suffix" {
  deployed_suffix -us-west-2
  run --separate-stderr resolve us-west-2 "$ACCOUNT"
  [ "$status" -eq 0 ]
  [ "$output" = "-us-west-2" ]
  [[ "$stderr" == *"Name suffix: keeping the deployed value -us-west-2 (the NameSuffix output of EdgeCVPortalComputeStack)."* ]]
  [ "$(stub_call_count_matching aws "describe-stacks --stack-name $COMPUTE --region us-west-2 ")" = 2 ]
}

@test "the first portal in an account (every name free) gets no suffix" {
  missing_stacks "$COMPUTE"
  run --separate-stderr resolve us-east-1 "$ACCOUNT"
  [ "$status" -eq 0 ]
  [ -z "$output" ]
  [[ "$stderr" == *"Name suffix: none (the portal's account-wide names are free in account $ACCOUNT)."* ]]
  [ "$(stub_call_count_matching aws '^iam get-role --role-name DDAStationProvisioningRole$')" = 1 ]
  [ "$(stub_call_count_matching aws '^iam get-role --role-name dda-build-role$')" = 1 ]
  [ "$(stub_call_count_matching aws '^iam get-instance-profile --instance-profile-name dda-build-role$')" = 1 ]
  [ "$(stub_call_count_matching aws "^s3api head-bucket --bucket dda-portal-frontend-$ACCOUNT --expected-bucket-owner $ACCOUNT --region us-east-1$")" = 1 ]
}

@test "a second region whose names are taken gets -<region>" {
  first_region_taken
  run --separate-stderr resolve eu-west-1 "$ACCOUNT"
  [ "$status" -eq 0 ]
  [ "$output" = "-eu-west-1" ]
  [[ "$stderr" == *"Name suffix: -eu-west-1 (the role DDAStationProvisioningRole already exists in account $ACCOUNT, so this region's portal names its account-wide resources DDAStationProvisioningRole-eu-west-1, dda-build-role-eu-west-1 and dda-portal-frontend-$ACCOUNT-eu-west-1)."* ]]
}

@test "any one taken name is enough: the build role, its instance profile, the frontend bucket" {
  missing_stacks "$COMPUTE"
  iam_roles_exist dda-build-role
  run --separate-stderr resolve eu-west-1 "$ACCOUNT"
  [ "$output" = "-eu-west-1" ]
  [[ "$stderr" == *"(the role dda-build-role already exists"* ]]

  unset STUB_IAM_ROLES
  iam_instance_profiles_exist dda-build-role
  run --separate-stderr resolve eu-west-1 "$ACCOUNT"
  [ "$output" = "-eu-west-1" ]
  [[ "$stderr" == *"(the instance-profile dda-build-role already exists"* ]]

  unset STUB_IAM_INSTANCE_PROFILES
  frontend_buckets_exist "dda-portal-frontend-$ACCOUNT"
  run --separate-stderr resolve eu-west-1 "$ACCOUNT"
  [ "$output" = "-eu-west-1" ]
  [[ "$stderr" == *"(the bucket dda-portal-frontend-$ACCOUNT already exists"* ]]
}

@test "a frontend bucket name another account owns (403) counts as taken" {
  missing_stacks "$COMPUTE"
  frontend_head_bucket_fails "An error occurred (403) when calling the HeadBucket operation: Forbidden"
  run --separate-stderr resolve eu-west-1 "$ACCOUNT"
  [ "$status" -eq 0 ]
  [ "$output" = "-eu-west-1" ]
}

@test "a compute stack whose first create never completed counts as no portal" {
  local status_value
  for status_value in CREATE_FAILED ROLLBACK_IN_PROGRESS ROLLBACK_COMPLETE ROLLBACK_FAILED REVIEW_IN_PROGRESS; do
    unset STUB_CFN_STACK_STATUSES
    set_stack_status "$COMPUTE" "$status_value"
    iam_roles_exist DDAStationProvisioningRole
    run --separate-stderr resolve eu-west-1 "$ACCOUNT"
    echo "status=$status_value rc=$status output=[$output]"
    [ "$status" -eq 0 ]
    [ "$output" = "-eu-west-1" ]
  done
}

@test "a deployed stack in another state keeps its suffix" {
  set_stack_status "$COMPUTE" UPDATE_ROLLBACK_COMPLETE
  deployed_suffix -eu-west-1
  iam_roles_exist DDAStationProvisioningRole
  run --separate-stderr resolve eu-west-1 "$ACCOUNT"
  [ "$status" -eq 0 ]
  [ "$output" = "-eu-west-1" ]
  [[ "$stderr" == *"keeping the deployed value -eu-west-1"* ]]
}

@test "a refused name lookup, with no name found taken, refuses to guess" {
  missing_stacks "$COMPUTE"
  iam_lookup_denied DDAStationProvisioningRole dda-build-role
  run --separate-stderr resolve eu-west-1 "$ACCOUNT"
  [ "$status" -eq 1 ]
  [ -z "$output" ]
  [[ "$stderr" == *"Could not check whether the portal's account-wide names are free in account $ACCOUNT (role DDAStationProvisioningRole, role dda-build-role, instance-profile dda-build-role)."* ]]
  [[ "$stderr" == *"Set DDA_NAME_SUFFIX=-eu-west-1 when another region of this account already has a portal, or DDA_NAME_SUFFIX=none when this is the first, and re-run."* ]]
  [[ "$stderr" == *"(AccessDenied) when calling the GetRole operation"* ]]
}

@test "a taken name decides even when another lookup is refused" {
  missing_stacks "$COMPUTE"
  iam_lookup_denied DDAStationProvisioningRole
  frontend_buckets_exist "dda-portal-frontend-$ACCOUNT"
  run --separate-stderr resolve eu-west-1 "$ACCOUNT"
  [ "$status" -eq 0 ]
  [ "$output" = "-eu-west-1" ]
}

@test "the account comes from sts when the caller does not pass it" {
  missing_stacks "$COMPUTE"
  frontend_buckets_exist "dda-portal-frontend-$ACCOUNT"
  run --separate-stderr resolve eu-west-1
  [ "$status" -eq 0 ]
  [ "$output" = "-eu-west-1" ]
  [ "$(stub_call_count_matching aws '^sts get-caller-identity')" = 1 ]
}

@test "an unreadable compute stack refuses to guess" {
  deny_describe_stacks "$COMPUTE"
  run --separate-stderr resolve eu-west-1 "$ACCOUNT"
  [ "$status" -eq 1 ]
  [ -z "$output" ]
  [[ "$stderr" == *"Could not read the name suffix of the portal deployed in eu-west-1 (aws cloudformation describe-stacks --stack-name EdgeCVPortalComputeStack failed)."* ]]
  [[ "$stderr" == *"Set DDA_NAME_SUFFIX=<suffix> (or =none) explicitly and re-run."* ]]
}

@test "a malformed deployed NameSuffix output refuses to guess" {
  deployed_suffix "Not A Suffix"
  run --separate-stderr resolve eu-west-1 "$ACCOUNT"
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"Could not read the name suffix"* ]]
}

@test "DDA_NAME_SUFFIX names the suffix of a first deploy, without looking at the names" {
  missing_stacks "$COMPUTE"
  DDA_NAME_SUFFIX=-dr run --separate-stderr resolve eu-west-1 "$ACCOUNT"
  [ "$status" -eq 0 ]
  [ "$output" = "-dr" ]
  [[ "$stderr" == *"Name suffix: -dr (DDA_NAME_SUFFIX=-dr)"* ]]
  [ "$(stub_call_count_matching aws '^iam ')" = 0 ]
}

@test "DDA_NAME_SUFFIX=none is no suffix" {
  missing_stacks "$COMPUTE"
  iam_roles_exist DDAStationProvisioningRole
  DDA_NAME_SUFFIX=none run --separate-stderr resolve eu-west-1 "$ACCOUNT"
  [ "$status" -eq 0 ]
  [ -z "$output" ]
  [[ "$stderr" == *"Name suffix: none (DDA_NAME_SUFFIX=none)"* ]]
}

@test "a malformed DDA_NAME_SUFFIX is refused" {
  local value
  for value in eu-west-1 -EU -a_b -a- "-a b" $'-a\n-b' -é "-$(printf 'a%.0s' $(seq 1 31))"; do
    DDA_NAME_SUFFIX="$value" run --separate-stderr resolve eu-west-1 "$ACCOUNT"
    echo "value=[$value] rc=$status"
    [ "$status" -eq 1 ]
    [ -z "$output" ]
    [[ "$stderr" == *"is not a name suffix"* ]]
  done
}

@test "DDA_NAME_SUFFIX may repeat the deployed suffix" {
  deployed_suffix -eu-west-1
  DDA_NAME_SUFFIX=-eu-west-1 run --separate-stderr resolve eu-west-1 "$ACCOUNT"
  [ "$status" -eq 0 ]
  [ "$output" = "-eu-west-1" ]
}

@test "DDA_NAME_SUFFIX that would rename a deployed portal's resources is refused" {
  DDA_NAME_SUFFIX=-eu-west-1 run --separate-stderr resolve us-east-1 "$ACCOUNT"
  [ "$status" -eq 1 ]
  [ -z "$output" ]
  [[ "$stderr" == *"DDA_NAME_SUFFIX=-eu-west-1, but the portal deployed in us-east-1 uses no suffix (the NameSuffix output of EdgeCVPortalComputeStack)."* ]]
  [[ "$stderr" == *"Changing it would replace DDAStationProvisioningRole, the dda-build-role role and instance profile and the dda-portal-frontend-<account> bucket."* ]]

  deployed_suffix -eu-west-1
  DDA_NAME_SUFFIX=none run --separate-stderr resolve eu-west-1 "$ACCOUNT"
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"but the portal deployed in eu-west-1 uses -eu-west-1"* ]]
  [[ "$stderr" == *"Unset DDA_NAME_SUFFIX to keep -eu-west-1, and re-run."* ]]
}

@test "an unreadable compute stack does not block an explicit DDA_NAME_SUFFIX" {
  deny_describe_stacks "$COMPUTE"
  DDA_NAME_SUFFIX=-eu-west-1 run --separate-stderr resolve eu-west-1 "$ACCOUNT"
  [ "$status" -eq 0 ]
  [ "$output" = "-eu-west-1" ]
  [[ "$stderr" == *"Could not read the name suffix of the portal deployed in eu-west-1"* ]]
}

# ---------------------------------------------------------------------------
# The deploy scripts pass the resolved suffix to cdk deploy
# ---------------------------------------------------------------------------

@test "deploy-infrastructure.sh passes no nameSuffix for a portal without one" {
  install_infra
  run bash -c 'cd "$PORTAL_TREE" && ./deploy-infrastructure.sh'
  [ "$status" -eq 0 ]
  run npx_args
  [ "${lines[1]}" = "deploy" ]
  [[ "$output" != *"nameSuffix"* ]]
}

@test "deploy-infrastructure.sh keeps a deployed suffix" {
  install_infra
  deployed_suffix -eu-west-1
  run bash -c 'cd "$PORTAL_TREE" && AWS_REGION=eu-west-1 ./deploy-infrastructure.sh'
  [ "$status" -eq 0 ]
  [[ "$output" == *"Name suffix: keeping the deployed value -eu-west-1"* ]]
  run npx_args
  [[ "$output" == *"nameSuffix=-eu-west-1"* ]]
}

@test "deploy-infrastructure.sh on a first deploy in a second region passes -<region>" {
  install_infra
  first_region_taken
  run bash -c 'cd "$PORTAL_TREE" && AWS_REGION=eu-west-1 ./deploy-infrastructure.sh'
  [ "$status" -eq 0 ]
  run npx_args
  [[ "$output" == *"nameSuffix=-eu-west-1"* ]]
  # The second pass for the debug and telemetry stacks carries it too.
  [ "$(stub_call_count_matching npx 'cdk deploy .*nameSuffix=-eu-west-1')" = "$(stub_call_count_matching npx 'cdk deploy ')" ]
}

@test "deploy-infrastructure.sh stops before cdk deploy when it cannot decide" {
  install_infra
  missing_stacks "$COMPUTE"
  iam_lookup_denied DDAStationProvisioningRole dda-build-role
  run bash -c 'cd "$PORTAL_TREE" && AWS_REGION=eu-west-1 ./deploy-infrastructure.sh'
  [ "$status" -ne 0 ]
  [[ "$output" == *"Could not check whether the portal's account-wide names are free"* ]]
  [ "$(stub_call_count npx)" = 0 ]
}

@test "deploy-frontend.sh's compute redeploy keeps the deployed suffix" {
  install_real deploy-frontend.sh
  install_real scripts/portal-registry-enforcement.sh
  install_real scripts/portal-trusted-accounts.sh
  seed_frontend_stack_outputs
  set_deployed_enforcement true
  deployed_suffix -eu-west-1
  run bash -c 'cd "$PORTAL_TREE" && AWS_REGION=eu-west-1 TRUSTED_USECASE_ACCOUNT_IDS=123456789012 ./deploy-frontend.sh'
  [ "$status" -eq 0 ]
  run npx_args
  [ "${lines[2]}" = "EdgeCVPortalComputeStack" ]
  [[ "$output" == *"nameSuffix=-eu-west-1"* ]]
}

@test "deploy-frontend.sh stops before the compute redeploy when the deployed suffix cannot be read" {
  install_real deploy-frontend.sh
  install_real scripts/portal-registry-enforcement.sh
  install_real scripts/portal-trusted-accounts.sh
  seed_frontend_stack_outputs
  set_deployed_enforcement true
  deployed_suffix "Not A Suffix"
  run bash -c 'cd "$PORTAL_TREE" && AWS_REGION=eu-west-1 TRUSTED_USECASE_ACCOUNT_IDS=123456789012 ./deploy-frontend.sh'
  [ "$status" -ne 0 ]
  [[ "$output" == *"Could not read the name suffix of the portal deployed in eu-west-1"* ]]
  [ "$(stub_call_count_matching npx '^cdk deploy')" = 0 ]
}

@test "deploy_portal_fixes.sh keeps the deployed suffix and logs it" {
  install_real infrastructure/deploy_portal_fixes.sh
  install_real scripts/portal-registry-enforcement.sh
  install_real scripts/portal-trusted-accounts.sh
  set_deployed_enforcement true
  deployed_suffix -eu-west-1
  run bash -c 'cd "$PORTAL_TREE/infrastructure" && AWS_REGION=eu-west-1 TRUSTED_USECASE_ACCOUNT_IDS=123456789012 ./deploy_portal_fixes.sh'
  [ "$status" -eq 0 ]
  [[ "$output" == *"  nameSuffix=-eu-west-1"* ]]
  run npx_args
  [[ "$output" == *"nameSuffix=-eu-west-1"* ]]
}

# ---------------------------------------------------------------------------
# deploy-portal.sh single-account resolves it once and hands it to every step
# ---------------------------------------------------------------------------

orchestrate() {
  install_real_if_present deploy-portal.sh
  install_real_if_present scripts/portal-trusted-accounts.sh
  set_cfn_output EdgeCVPortalFrontendStack DistributionDomainName d1.cloudfront.net
  trusted_param_absent
  portal_not_deployed
  run bash -c 'cd "$PORTAL_TREE" && ./deploy-portal.sh single-account --non-interactive --log-file "$PORTAL_SANDBOX/deploy.log" "$@"' \
    _ "$@" < /dev/null
}

# every_step_got_suffix <value> -> each of the four step stubs ran with DDA_NAME_SUFFIX=<value>.
every_step_got_suffix() {
  local step
  for step in $STEPS; do
    stub_called "$step"
    [ "$(stub_env_value "$step" DDA_NAME_SUFFIX)" = "$1" ]
  done
}

# stopped_before_any_change -> no CDK call, no step and no bucket create ran.
stopped_before_any_change() {
  [ "$(stub_call_count cdk)" = 0 ]
  [ "$(stub_call_count npx)" = 0 ]
  local step
  for step in $STEPS; do [ "$(stub_call_count "$step")" = 0 ]; done
  [ "$(stub_call_count_matching aws '^s3api create-bucket')" = 0 ]
  [ "$(stub_call_count_matching aws '^ssm put-parameter')" = 0 ]
}

@test "deploy-portal.sh: the first portal in an account gets no suffix, and every step is told so" {
  missing_stacks "$COMPUTE"
  orchestrate --region us-east-1
  [ "$status" -eq 0 ]
  output_has_line "Name suffix: none (the portal's account-wide names are free in account $ACCOUNT)."
  output_has_line "Name suffix:     none"
  log_has_line "Name suffix: none (the portal's account-wide names are free in account $ACCOUNT)."
  every_step_got_suffix none
}

@test "deploy-portal.sh: a second region of the account gets -<region>, decided before any change" {
  first_region_taken
  unset_bootstrap_version
  orchestrate --region eu-west-1
  [ "$status" -eq 0 ]
  output_has_line "Name suffix:     -eu-west-1"
  log_has_line "Name suffix: -eu-west-1 (the role DDAStationProvisioningRole already exists in account $ACCOUNT, so this region's portal names its account-wide resources DDAStationProvisioningRole-eu-west-1, dda-build-role-eu-west-1 and dda-portal-frontend-$ACCOUNT-eu-west-1)."
  every_step_got_suffix -eu-west-1
  local lookup boot put
  lookup="$(stub_call_index aws '^iam get-role --role-name DDAStationProvisioningRole')"
  boot="$(stub_call_index cdk '^bootstrap')"
  put="$(stub_call_index aws '^ssm put-parameter')"
  [ -n "$lookup" ] && [ -n "$boot" ] && [ -n "$put" ]
  [ "$lookup" -lt "$put" ]
  [ "$lookup" -lt "$boot" ]
}

@test "deploy-portal.sh: a re-run in the second region keeps its suffix" {
  deployed_suffix -eu-west-1
  iam_roles_exist DDAStationProvisioningRole dda-build-role
  orchestrate --region eu-west-1
  [ "$status" -eq 0 ]
  output_has_line "Name suffix:     -eu-west-1"
  every_step_got_suffix -eu-west-1
}

@test "deploy-portal.sh --name-suffix names the suffix, and wins over DDA_NAME_SUFFIX" {
  first_region_taken
  export DDA_NAME_SUFFIX=-ignored
  orchestrate --region eu-west-1 --name-suffix -dr
  [ "$status" -eq 0 ]
  output_has_line "Name suffix: -dr (DDA_NAME_SUFFIX=-dr)"
  output_has_line "Name suffix:     -dr"
  every_step_got_suffix -dr
}

@test "deploy-portal.sh --name-suffix=<suffix> is accepted" {
  missing_stacks "$COMPUTE"
  orchestrate --region eu-west-1 --name-suffix=-eu-west-1
  [ "$status" -eq 0 ]
  every_step_got_suffix -eu-west-1
}

@test "deploy-portal.sh stops before any change when --name-suffix would rename a deployed portal" {
  orchestrate --region us-east-1 --name-suffix -us-east-1
  [ "$status" -ne 0 ]
  [[ "$output" == *"but the portal deployed in us-east-1 uses no suffix"* ]]
  stopped_before_any_change
}

@test "deploy-portal.sh stops before any change when it cannot decide" {
  missing_stacks "$COMPUTE"
  iam_lookup_denied DDAStationProvisioningRole dda-build-role
  unset_bootstrap_version
  orchestrate --region eu-west-1
  [ "$status" -ne 0 ]
  [[ "$output" == *"Could not check whether the portal's account-wide names are free in account $ACCOUNT"* ]]
  stopped_before_any_change
}

@test "deploy-portal.sh stops before any change when the compute stack cannot be read" {
  deny_describe_stacks "$COMPUTE"
  orchestrate --region eu-west-1
  [ "$status" -ne 0 ]
  [[ "$output" == *"Could not read the name suffix of the portal deployed in eu-west-1"* ]]
  stopped_before_any_change
}

@test "deploy-portal.sh usecase does not look at the portal's account-wide names" {
  install_real_if_present deploy-portal.sh
  run bash -c 'cd "$PORTAL_TREE" && ./deploy-portal.sh usecase --non-interactive --portal-account-id 999999999999 --external-id eid --log-file "$PORTAL_SANDBOX/deploy.log"' < /dev/null
  [ "$(stub_call_count_matching aws '^iam get-(role|instance-profile) --(role|instance-profile)-name (DDAStationProvisioningRole|dda-build-role)')" = 0 ]
  [[ "$output" != *"Name suffix"* ]]
}
