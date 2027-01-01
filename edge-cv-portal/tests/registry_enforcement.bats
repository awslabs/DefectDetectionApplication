#!/usr/bin/env bats
#
# Portal_Identity enforcement across portal deploys
# (scripts/portal-registry-enforcement.sh).
#
# The CDK resolves `portalRegistryEnforced` default-OFF, so a deploy that
# omitted PORTAL_REGISTRY_ENFORCED used to switch enforcement off for every
# stack it touched (production, 2026-09-26). An unset value must keep what
# the deployed handlers carry, an explicit value must win, and an unreadable
# deployed state must stop the deploy instead of guessing. Where no handler
# carries a value, a region without a portal is a new install, which the
# deploy scripts deploy with enforcement on, and a deployed portal keeps
# enforcement off.

bats_require_minimum_version 1.5.0

load test_helper

HELPER_REL="scripts/portal-registry-enforcement.sh"

setup() {
  portal_harness_setup
  unset PORTAL_REGISTRY_ENFORCED
  # The deploy scripts run npm ci / npm run build; stub npm like the other tools.
  _install_stub "$PORTAL_BIN/npm"
}
teardown() { portal_harness_teardown; }

# resolve [region] -> run the helper exactly as the deploy scripts source it.
resolve() {
  bash -c '. "$1"; portal_registry_enforced_for_deploy "${2:-}"' _ \
    "$PORTAL_REAL_DIR/$HELPER_REL" "${1:-}"
}

# install_real <path relative to edge-cv-portal/>
#   Copy a real script into the fake tree. The harness seeds some of these
#   paths as symlinks to helpers/stub.sh, so remove the path first rather
#   than copy through the link onto the stub itself.
install_real() {
  local rel="$1"
  mkdir -p "$(dirname "$PORTAL_TREE/$rel")"
  rm -f "$PORTAL_TREE/$rel"
  cp "$PORTAL_REAL_DIR/$rel" "$PORTAL_TREE/$rel"
  chmod +x "$PORTAL_TREE/$rel"
}

# npx_args -> the arguments of the (single) `npx cdk deploy` call, one per line.
npx_args() { stub_args_of npx; }

# ---------------------------------------------------------------------------
# The resolution rules
# ---------------------------------------------------------------------------

@test "unset keeps a deployed 'true'" {
  set_deployed_enforcement true true true
  run --separate-stderr resolve us-east-1
  [ "$status" -eq 0 ]
  [ "$output" = "true" ]
  [[ "$stderr" == *"keeping the deployed value 'true' (3 handler(s) on, 0 off)"* ]]
}

@test "unset resolves a mixed deployed state to on" {
  set_deployed_enforcement false true false
  run --separate-stderr resolve us-east-1
  [ "$status" -eq 0 ]
  [ "$output" = "true" ]
  [[ "$stderr" == *"(1 handler(s) on, 2 off)"* ]]
}

@test "unset keeps a deployed 'false'" {
  set_deployed_enforcement false false
  run --separate-stderr resolve us-east-1
  [ "$status" -eq 0 ]
  [ "$output" = "false" ]
}

@test "unset in a region without a portal prints nothing: a new install" {
  set_deployed_enforcement
  missing_stacks EdgeCVPortalComputeStack
  run --separate-stderr resolve us-east-1
  [ "$status" -eq 0 ]
  [ -z "$output" ]
  [[ "$stderr" == *"no portal is deployed in this region yet; a new install starts with enforcement on"* ]]
  [[ "$stderr" == *"first PortalAdmin needs a row in the dda-portal-user-roles table"* ]]
}

@test "a Compute stack whose first create never completed counts as no portal" {
  local stack_status
  for stack_status in CREATE_FAILED ROLLBACK_IN_PROGRESS ROLLBACK_COMPLETE ROLLBACK_FAILED REVIEW_IN_PROGRESS; do
    unset STUB_CFN_STACK_STATUSES
    set_deployed_enforcement
    set_stack_status EdgeCVPortalComputeStack "$stack_status"
    run --separate-stderr resolve us-east-1
    [ "$status" -eq 0 ]
    [ -z "$output" ]
    [[ "$stderr" == *"a new install starts with enforcement on"* ]]
  done
}

@test "unset with a deployed portal whose handlers carry no value keeps enforcement off" {
  set_deployed_enforcement
  set_stack_status EdgeCVPortalComputeStack UPDATE_COMPLETE
  run --separate-stderr resolve us-east-1
  [ "$status" -eq 0 ]
  [ "$output" = "false" ]
  [[ "$stderr" == *"carry no enforcement value; keeping enforcement off"* ]]
  [[ "$stderr" == *"after the role of each account in the plan of backfill_portal_registry.py has been reviewed"* ]]
}

@test "unset refuses to guess when it cannot read whether a portal is deployed" {
  set_deployed_enforcement
  deny_describe_stacks EdgeCVPortalComputeStack
  run --separate-stderr resolve us-east-1
  [ "$status" -eq 1 ]
  [ -z "$output" ]
  [[ "$stderr" == *"Set PORTAL_REGISTRY_ENFORCED=true or PORTAL_REGISTRY_ENFORCED=false explicitly"* ]]
}

@test "a value the handlers carry, or an explicit one, needs no stack lookup" {
  deny_describe_stacks EdgeCVPortalComputeStack
  set_deployed_enforcement false
  run --separate-stderr resolve us-east-1
  [ "$status" -eq 0 ]
  [ "$output" = "false" ]
  set_deployed_enforcement
  PORTAL_REGISTRY_ENFORCED=true run --separate-stderr resolve us-east-1
  [ "$status" -eq 0 ]
  [ "$output" = "true" ]
  [ "$(stub_call_count_matching aws '^cloudformation ')" = "0" ]
}

@test "the stack lookup reads the given region" {
  set_deployed_enforcement
  missing_stacks EdgeCVPortalComputeStack
  run resolve eu-west-1
  local index
  index="$(stub_call_index aws '^cloudformation describe-stacks ')"
  [ -n "$index" ]
  stub_call_has_pair "$index" --stack-name EdgeCVPortalComputeStack
  stub_call_has_pair "$index" --region eu-west-1
}

@test "an explicit value wins and says what it changes" {
  set_deployed_enforcement true true
  PORTAL_REGISTRY_ENFORCED=false run --separate-stderr resolve us-east-1
  [ "$status" -eq 0 ]
  [ "$output" = "false" ]
  [[ "$stderr" == *"changes enforcement from 'true' (deployed now) to 'false'"* ]]
}

@test "an explicit value is passed through unchanged" {
  set_deployed_enforcement true
  PORTAL_REGISTRY_ENFORCED=yes run --separate-stderr resolve us-east-1
  [ "$status" -eq 0 ]
  [ "$output" = "yes" ]
  [[ "$stderr" != *"changes enforcement"* ]]
}

@test "an empty value counts as unset" {
  set_deployed_enforcement true
  PORTAL_REGISTRY_ENFORCED= run --separate-stderr resolve us-east-1
  [ "$status" -eq 0 ]
  [ "$output" = "true" ]
}

@test "a failed lookup refuses to guess" {
  fail_lambda_list
  run --separate-stderr resolve us-east-1
  [ "$status" -eq 1 ]
  [ -z "$output" ]
  [[ "$stderr" == *"Set PORTAL_REGISTRY_ENFORCED=true or PORTAL_REGISTRY_ENFORCED=false explicitly"* ]]
}

@test "a failed lookup does not block an explicit value" {
  fail_lambda_list
  PORTAL_REGISTRY_ENFORCED=true run --separate-stderr resolve us-east-1
  [ "$status" -eq 0 ]
  [ "$output" = "true" ]
}

@test "the lookup reads the EdgeCVPortal handlers in the given region" {
  set_deployed_enforcement true
  run resolve eu-west-1
  run stub_args_of aws
  [ "${lines[0]}" = "lambda" ]
  [ "${lines[1]}" = "list-functions" ]
  [ "${lines[2]}" = "--region" ]
  [ "${lines[3]}" = "eu-west-1" ]
  [[ "$output" == *"starts_with(FunctionName, 'EdgeCVPortal')"* ]]
  [[ "$output" == *"Environment.Variables.PORTAL_REGISTRY_ENFORCED"* ]]
}

@test "the helper is safe under set -euo pipefail with no region" {
  set_deployed_enforcement
  run bash -c 'set -euo pipefail; . "$1"; portal_registry_enforced_for_deploy; echo done' _ \
    "$PORTAL_REAL_DIR/$HELPER_REL"
  [ "$status" -eq 0 ]
  [[ "$output" == *"done"* ]]
}

# ---------------------------------------------------------------------------
# The deploy scripts pass the resolved value to cdk deploy
# ---------------------------------------------------------------------------

@test "deploy-infrastructure.sh keeps the deployed value when the variable is unset" {
  install_real deploy-infrastructure.sh
  install_real scripts/portal-mcp-stack.sh
  install_real scripts/portal-assistant-stack.sh
  install_real "$HELPER_REL"
  set_cfn_output EdgeCVPortalFrontendStack DistributionDomainName d1.cloudfront.net
  set_deployed_enforcement true true

  run bash -c 'cd "$PORTAL_TREE" && ./deploy-infrastructure.sh'
  [ "$status" -eq 0 ]

  run npx_args
  [ "${lines[0]}" = "cdk" ]
  [ "${lines[1]}" = "deploy" ]
  [[ "$output" == *"portalRegistryEnforced=true"* ]]
  [[ "$output" == *"cloudFrontDomain=d1.cloudfront.net"* ]]
}

@test "deploy-infrastructure.sh passes an explicit PORTAL_REGISTRY_ENFORCED=false" {
  install_real deploy-infrastructure.sh
  install_real scripts/portal-mcp-stack.sh
  install_real scripts/portal-assistant-stack.sh
  install_real "$HELPER_REL"
  set_deployed_enforcement true

  run bash -c 'cd "$PORTAL_TREE" && PORTAL_REGISTRY_ENFORCED=false ./deploy-infrastructure.sh'
  [ "$status" -eq 0 ]
  run npx_args
  [[ "$output" == *"portalRegistryEnforced=false"* ]]
  [[ "$output" != *"portalRegistryEnforced=true"* ]]
}

@test "deploy-infrastructure.sh deploys a new install with enforcement on" {
  install_real deploy-infrastructure.sh
  install_real scripts/portal-mcp-stack.sh
  install_real scripts/portal-assistant-stack.sh
  install_real "$HELPER_REL"
  set_deployed_enforcement
  missing_stacks EdgeCVPortalComputeStack

  run bash -c 'cd "$PORTAL_TREE" && ./deploy-infrastructure.sh'
  [ "$status" -eq 0 ]
  [[ "$output" == *"Portal_Identity enforcement: true (new install)"* ]]
  [[ "$output" != *"Portal_Identity enforcement is OFF"* ]]
  run npx_args
  [ "${lines[0]}" = "cdk" ]
  [ "${lines[1]}" = "deploy" ]
  [[ "$output" == *"portalRegistryEnforced=true"* ]]
  [[ "$output" != *"allowLegacyRoles"* ]]
}

@test "deploy-infrastructure.sh keeps enforcement off for a deployed portal whose handlers carry no value" {
  install_real deploy-infrastructure.sh
  install_real scripts/portal-mcp-stack.sh
  install_real scripts/portal-assistant-stack.sh
  install_real "$HELPER_REL"
  set_deployed_enforcement
  set_stack_status EdgeCVPortalComputeStack UPDATE_COMPLETE

  run bash -c 'cd "$PORTAL_TREE" && ./deploy-infrastructure.sh'
  [ "$status" -eq 0 ]
  [[ "$output" == *"Portal_Identity enforcement: false (kept from deployed)"* ]]
  [[ "$output" == *"Portal_Identity enforcement is OFF"* ]]
  [[ "$output" == *"has been reviewed and the plan applied (ADMIN_GUIDE.md"* ]]
  run npx_args
  [[ "$output" == *"portalRegistryEnforced=false"* ]]
  [[ "$output" != *"portalRegistryEnforced=true"* ]]
  [[ "$output" != *"allowLegacyRoles"* ]]
}

@test "deploy-infrastructure.sh stops before cdk deploy when the lookup fails" {
  install_real deploy-infrastructure.sh
  install_real scripts/portal-mcp-stack.sh
  install_real scripts/portal-assistant-stack.sh
  install_real "$HELPER_REL"
  fail_lambda_list

  run bash -c 'cd "$PORTAL_TREE" && ./deploy-infrastructure.sh'
  [ "$status" -ne 0 ]
  [[ "$output" == *"Could not read the deployed Portal_Identity enforcement value"* ]]
  ! stub_called npx
}

@test "deploy-frontend.sh's ComputeStack redeploy keeps the deployed value" {
  install_real deploy-frontend.sh
  install_real "$HELPER_REL"
  install_real scripts/portal-trusted-accounts.sh
  set_cfn_output EdgeCVPortalFrontendStack FrontendBucketName portal-frontend-bucket
  set_cfn_output EdgeCVPortalFrontendStack DistributionId EDISTRIBUTION1
  set_cfn_output EdgeCVPortalFrontendStack DistributionDomainName d1.cloudfront.net
  set_cfn_output EdgeCVPortalAuthStack AuthConfig \
    '{"userPoolId":"us-east-1_pool","userPoolWebClientId":"client1","region":"us-east-1"}'
  set_cfn_output EdgeCVPortalComputeStack ApiUrl https://api.example.invalid/v1/
  # `aws configure export-credentials` must fail so its output is not eval'd.
  # The stub then has no configured region either, so the region comes from
  # AWS_REGION (deploy-frontend.sh no longer falls back to us-east-1).
  set_region ""
  set_deployed_enforcement true

  # The trusted UseCase account list no longer defaults to the deploying
  # account; set it, as the aws stub answers every ssm read with "21".
  run bash -c 'cd "$PORTAL_TREE" && AWS_REGION=us-east-1 TRUSTED_USECASE_ACCOUNT_IDS=123456789012 ./deploy-frontend.sh'
  [ "$status" -eq 0 ]

  run npx_args
  [ "${lines[0]}" = "cdk" ]
  [ "${lines[1]}" = "deploy" ]
  [ "${lines[2]}" = "EdgeCVPortalComputeStack" ]
  [[ "$output" == *"portalRegistryEnforced=true"* ]]
}

@test "deploy_portal_fixes.sh passes an explicit PORTAL_REGISTRY_ENFORCED" {
  install_real infrastructure/deploy_portal_fixes.sh
  install_real "$HELPER_REL"
  install_real scripts/portal-trusted-accounts.sh
  set_region ""
  set_deployed_enforcement true

  # The trusted UseCase account list no longer defaults to the deploying
  # account; set it, as the aws stub answers every ssm read with "21".
  run bash -c 'cd "$PORTAL_TREE/infrastructure" && PORTAL_REGISTRY_ENFORCED=false TRUSTED_USECASE_ACCOUNT_IDS=123456789012 ./deploy_portal_fixes.sh'
  [ "$status" -eq 0 ]
  [[ "$output" == *"portalRegistryEnforced=false"* ]]
  run npx_args
  [[ "$output" == *"portalRegistryEnforced=false"* ]]
}
