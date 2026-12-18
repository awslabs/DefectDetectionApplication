#!/usr/bin/env bats
#
# deploy-portal.sh's checks of the machine it runs on (README "Prerequisites"
# and "Docker"), each made before anything is changed:
#   * the Node.js version the frontend step's build needs;
#   * on a container daemon that is not x86_64 (arm64: AWS Graviton, Windows
#     on Arm under WSL2, Apple silicon), an emulator for the linux/amd64
#     container images of EdgeCVPortalComputeStack.
#
# Hermetic: the AWS environment is scrubbed in setup and every tool is the
# stub (helpers/stub.sh). `node --version` and `docker info` answer what a
# test sets, so the host's Node.js, Docker and architecture do not change an
# outcome. The orchestrator's steps stay stubs.

# shellcheck disable=SC2016  # single quotes on purpose: code for bash -c
bats_require_minimum_version 1.5.0

load test_helper

STEPS="deploy-account-role.sh deploy-auth.sh deploy-infrastructure.sh deploy-frontend.sh"
PROBE_TAG=dda-portal-deploy-amd64-probe
PROBE_BUILD="^build --platform linux/amd64 --no-cache --tag $PROBE_TAG -\$"
EXEC_FORMAT_ERROR='#5 [2/2] RUN true
#5 0.391 exec /bin/sh: exec format error
#5 ERROR: process "/bin/sh -c true" did not complete successfully: exit code: 255
ERROR: failed to build: failed to solve: process "/bin/sh -c true" did not complete successfully: exit code: 255'

setup() {
  portal_harness_setup
  portal_scrub_aws_env
  _install_stub "$PORTAL_BIN/npm"
  _install_stub "$PORTAL_BIN/sleep"
  portal_require_stubbed_tools npm sleep
  # print_summary needs the Portal URL, or the orchestrator exits 1.
  set_cfn_output EdgeCVPortalFrontendStack DistributionDomainName d1.cloudfront.net
  trusted_param_absent
  portal_not_deployed
  install_real_if_present deploy-portal.sh
  install_real_if_present scripts/portal-trusted-accounts.sh
  install_real_if_present scripts/portal-registry-enforcement.sh
  install_real_if_present scripts/portal-mcp-stack.sh
}

teardown() { portal_harness_teardown; }

# ---- runners and fixtures -----------------------------------------------------

# orchestrate <topology> [option ...] -> deploy-portal.sh, non-interactive,
# Deployment_Log in the sandbox
orchestrate() {
  run bash -c 'cd "$PORTAL_TREE" && ./deploy-portal.sh "$@" --non-interactive --log-file "$PORTAL_SANDBOX/deploy.log"' \
    _ "$@" < /dev/null
}

# node_version <text> -> what `node --version` prints
node_version() { stub_output node "$1"; }

# node_check <text> -> check_node_version alone, with that `node --version`
node_check() {
  node_version "$1"
  run bash -c 'source "$PORTAL_TREE/deploy-portal.sh"; check_node_version' < /dev/null
}

# daemon_arch <architecture> [runtime] -> `<runtime> info` succeeds and names
# that architecture, the way Docker prints it among its server details
daemon_arch() {
  stub_output "${2:-docker}" "Client:
 Version:    29.1.3
 Context:    default

Server:
 Containers: 0
 Server Version: 29.1.3
 Kernel Version: 6.8.0-1021-aws
 Operating System: Ubuntu 24.04.5 LTS
 OSType: linux
 Architecture: $1
 CPUs: 8"
}

# probe_fails <build output> [runtime] -> the linux/amd64 probe build exits 1
# with that output; `info` still succeeds
probe_fails() {
  local key; key="$(_stub_key "${2:-docker}")"
  export "STUB_${key}_BUILD_EXIT=1" "STUB_${key}_BUILD_STDERR=$1"
}

# ---- assertions -------------------------------------------------------------

# stopped_before_any_change -> no step, no CDK call and no AWS write ran
stopped_before_any_change() {
  [ "$(stub_call_count cdk)" = 0 ]
  [ "$(stub_call_count npx)" = 0 ]
  local step
  for step in $STEPS; do
    [ "$(stub_call_count "$step")" = 0 ]
  done
  [ "$(stub_call_count_matching aws '^ssm put-parameter')" = 0 ]
  [ "$(stub_call_count_matching aws '^s3api create-bucket')" = 0 ]
  [ "$(stub_call_count_matching aws ' delete-')" = 0 ]
}

# every_step_ran -> each of the four steps ran
every_step_ran() {
  local step
  for step in $STEPS; do
    stub_called "$step"
  done
}

# probes [runtime] -> number of linux/amd64 probe builds
probes() { stub_call_count_matching "${1:-docker}" '^build '; }

# ---------------------------------------------------------------------------
# The Node.js version
# ---------------------------------------------------------------------------

@test "Node.js 18: stops before the container runtime check and any change, naming the versions the build needs" {
  node_version v18.19.1
  orchestrate single-account --region eu-west-1
  [ "$status" -eq 2 ]
  [[ "$output" == *"Node.js v18.19.1 cannot build the portal frontend."* ]]
  [[ "$output" == *"needs Node.js 20.19 or a later 20.x, or 22.12 or later (^20.19.0 || >=22.12.0)"* ]]
  [[ "$output" == *"nothing was changed"* ]]
  [ "$(stub_call_count docker)" = 0 ]
  stopped_before_any_change
}

@test "the versions vite's range leaves out are refused, the ones in it accepted" {
  local version
  for version in v16.20.2 v18.19.1 v20.18.3 v21.7.3 v22.11.0; do
    node_check "$version"
    [ "$status" -eq 2 ] || { echo "$version was accepted"; false; }
    [[ "$output" == *"Node.js $version cannot build the portal frontend."* ]]
  done
  for version in v20.19.0 v20.20.2 v22.12.0 v22.22.1 v23.0.0 v24.1.0 22.12.0; do
    node_check "$version"
    [ "$status" -eq 0 ] || { echo "$version was refused: $output"; false; }
    [ -z "$output" ]
  done
}

@test "a Node.js version it cannot read does not stop the deploy" {
  local text
  for text in "" "node: unknown option" "v22"; do
    node_check "$text"
    [ "$status" -eq 0 ] || { echo "'$text' stopped the deploy: $output"; false; }
  done
  node_version ""
  orchestrate single-account --region eu-west-1
  [ "$status" -eq 0 ]
  every_step_ran
}

@test "an accepted Node.js: asked once for its version, and the deploy goes on" {
  node_version v22.22.1
  orchestrate single-account --region eu-west-1
  [ "$status" -eq 0 ]
  [ "$(stub_call_count_matching node '^--version$')" = 1 ]
  every_step_ran
}

@test "usecase topology builds no frontend: Node.js 18 is not refused" {
  node_version v18.19.1
  orchestrate usecase --portal-account-id 999999999999 --external-id ext-1 --region eu-west-1
  [[ "$output" != *"cannot build the portal frontend"* ]]
  [ "$(stub_call_count_matching node '^--version$')" = 0 ]
  stub_called deploy-account-role.sh
}

@test "the range checked is vite's, as locked for the frontend" {
  local lock="$PORTAL_REAL_DIR/frontend/package-lock.json"
  [ -f "$lock" ]
  run python3 -c '
import json, sys
print(json.load(open(sys.argv[1]))["packages"]["node_modules/vite"]["engines"]["node"])
' "$lock"
  [ "$status" -eq 0 ]
  local locked="$output"
  run bash -c 'source "$PORTAL_TREE/deploy-portal.sh"; printf "%s" "$PORTAL_NODE_ENGINES"' < /dev/null
  [ "$status" -eq 0 ]
  # A vite upgrade that moves its range: update PORTAL_NODE_ENGINES, the
  # comparison in check_node_version, the versions two tests up and the
  # README's Prerequisites.
  [ "$output" = "$locked" ]
  [ "$locked" = "^20.19.0 || >=22.12.0" ]
}

# ---------------------------------------------------------------------------
# linux/amd64 image builds on a daemon of another architecture
# ---------------------------------------------------------------------------

@test "x86_64 daemon: no probe build" {
  daemon_arch x86_64
  orchestrate single-account --region eu-west-1
  [ "$status" -eq 0 ]
  [ "$(probes)" = 0 ]
  [ "$(stub_call_count docker)" = 1 ]
  every_step_ran
}

@test "a daemon that names no architecture: no probe build" {
  probe_fails "$EXEC_FORMAT_ERROR"
  orchestrate single-account --region eu-west-1
  [ "$status" -eq 0 ]
  [ "$(probes)" = 0 ]
  every_step_ran
}

@test "arm64 daemon with an emulator: one uncached linux/amd64 build step before any change, then the deploy goes on" {
  daemon_arch aarch64
  orchestrate single-account --region eu-west-1
  [ "$status" -eq 0 ]
  [ "$(probes)" = 1 ]
  local build; build="$(stub_call_index docker "$PROBE_BUILD")"
  [ -n "$build" ]
  [ "$(stub_call_stdin_n "$build")" = "FROM public.ecr.aws/docker/library/busybox:stable
RUN true" ]
  # before the first write to the account and the first step
  [ "$build" -lt "$(stub_call_index aws '^ssm put-parameter')" ]
  [ "$build" -lt "$(stub_order_of deploy-account-role.sh)" ]
  # the throwaway image is removed
  [ "$(stub_call_count_matching docker "^image rm $PROBE_TAG\$")" = 1 ]
  [[ "$output" != *"linux/amd64"* ]]
  every_step_ran
}

@test "arm64 daemon without an emulator: stops before any change, with the two ways out" {
  daemon_arch aarch64
  probe_fails "$EXEC_FORMAT_ERROR"
  orchestrate single-account --region eu-west-1
  [ "$status" -eq 2 ]
  output_has_line "deploy-portal.sh: this container runtime (aarch64) cannot run linux/amd64 build steps (exec format error)."
  output_has_line "      docker run --privileged --rm tonistiigi/binfmt --install amd64"
  [[ "$output" == *'set "deployGroundedSamWorker": false in'* ]]
  output_has_line "  Nothing was changed."
  [ "$(probes)" = 1 ]
  [ "$(stub_call_count_matching docker '^image rm ')" = 0 ]
  stopped_before_any_change
}

@test "a probe that fails for another reason warns, shows the error and does not stop the deploy" {
  daemon_arch aarch64
  probe_fails 'ERROR: failed to build: failed to solve: public.ecr.aws/docker/library/busybox:stable: failed to resolve source metadata: dial tcp: lookup public.ecr.aws: i/o timeout'
  orchestrate single-account --region eu-west-1
  [ "$status" -eq 0 ]
  [[ "$output" == *"warning: could not check whether this container runtime (aarch64) can build linux/amd64 images; the deploy continues."* ]]
  [[ "$output" == *"lookup public.ecr.aws: i/o timeout"* ]]
  [[ "$output" != *"tonistiigi/binfmt"* ]]
  every_step_ran
}

@test "no linux/amd64 image to build (deployGroundedSamWorker false): no probe build" {
  daemon_arch aarch64
  probe_fails "$EXEC_FORMAT_ERROR"
  local value
  for value in false '"false"' '" False "'; do
    : > "$STUB_TRACE"
    set_cdk_json_context "{\"deployGroundedSamWorker\": $value}"
    orchestrate single-account --region eu-west-1
    [ "$status" -eq 0 ] || { echo "deployGroundedSamWorker=$value: $output"; false; }
    [ "$(probes)" = 0 ]
    every_step_ran
  done
}

@test "the SAM worker is a linux/amd64 image too: deploySamWorker true is probed with the Grounded-SAM worker off" {
  daemon_arch aarch64
  probe_fails "$EXEC_FORMAT_ERROR"
  set_cdk_json_context '{"deployGroundedSamWorker": false, "deploySamWorker": true}'
  orchestrate single-account --region eu-west-1
  [ "$status" -eq 2 ]
  [ "$(probes)" = 1 ]
  stopped_before_any_change
}

@test "the context files decide in the CDK CLI's order: cdk.json, cdk.context.json, ~/.cdk.json" {
  daemon_arch aarch64
  probe_fails "$EXEC_FORMAT_ERROR"

  # ~/.cdk.json alone turns the worker off
  set_user_cdk_json '{"context": {"deployGroundedSamWorker": false}}'
  orchestrate single-account --region eu-west-1
  [ "$status" -eq 0 ]
  [ "$(probes)" = 0 ]

  # cdk.context.json overrides it
  : > "$STUB_TRACE"
  set_cdk_context_json '{"deployGroundedSamWorker": true}'
  orchestrate single-account --region eu-west-1
  [ "$status" -eq 2 ]
  [ "$(probes)" = 1 ]

  # and cdk.json overrides both
  : > "$STUB_TRACE"
  set_cdk_json_context '{"deployGroundedSamWorker": false}'
  orchestrate single-account --region eu-west-1
  [ "$status" -eq 0 ]
  [ "$(probes)" = 0 ]
}

@test "a context file that is not valid JSON defines nothing: the worker is built, so the probe runs" {
  daemon_arch aarch64
  probe_fails "$EXEC_FORMAT_ERROR"
  printf '{ "context": { "deployGroundedSamWorker": false ' > "$HOME/.cdk.json"
  orchestrate single-account --region eu-west-1
  [ "$status" -eq 2 ]
  [ "$(probes)" = 1 ]
}

@test "CDK_DOCKER=finch on arm64: finch runs the probe and is named in the remedy" {
  _install_stub "$PORTAL_BIN/finch"
  export CDK_DOCKER=finch
  daemon_arch aarch64 finch

  orchestrate single-account --region eu-west-1
  [ "$status" -eq 0 ]
  [ "$(stub_call_count_matching finch "$PROBE_BUILD")" = 1 ]
  [ "$(stub_call_count docker)" = 0 ]
  every_step_ran

  : > "$STUB_TRACE"
  probe_fails "$EXEC_FORMAT_ERROR" finch
  orchestrate single-account --region eu-west-1
  [ "$status" -eq 2 ]
  output_has_line "      finch run --privileged --rm tonistiigi/binfmt --install amd64"
  [ "$(stub_call_count docker)" = 0 ]
  stopped_before_any_change
}

@test "usecase topology builds no image: no container runtime call at all" {
  daemon_arch aarch64
  probe_fails "$EXEC_FORMAT_ERROR"
  orchestrate usecase --portal-account-id 999999999999 --external-id ext-1 --region eu-west-1
  stub_called deploy-account-role.sh
  [ "$(stub_call_count docker)" = 0 ]
}
