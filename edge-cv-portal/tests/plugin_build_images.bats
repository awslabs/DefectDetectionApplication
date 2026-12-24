#!/usr/bin/env bats
#
# plugin-build-images/build-and-push.sh: the per-architecture images of the
# Node Designer's plugin builds. Each CodeBuild project of
# node-designer-stack.ts (dda-plugin-build-<arch>) pulls the tag named after
# its architecture.
#
# arm64_nvidia (arm64 hosts with an NVIDIA GPU and no Jetson Linux,
# arm64-nvidia-support Requirement 10.1) has no Dockerfile of its own: its
# LocalServer runs the JetPack 7 image, so its plugin build image is built
# from Dockerfile.arm64_jp7 for linux/arm64 and pushed under the tag
# arm64_nvidia. Every other architecture is built from Dockerfile.<arch>, as
# before.
#
# The script runs against the harness's stub aws and docker: nothing is
# built, pulled or pushed, and no AWS account or registry is contacted.

bats_require_minimum_version 1.5.0

load test_helper

REGISTRY="123456789012.dkr.ecr.us-east-1.amazonaws.com"
REPO_URI="$REGISTRY/dda-plugin-build"

setup() {
  portal_harness_setup
  portal_scrub_aws_env
  portal_require_stubbed_tools
  unset ECR_REPO TAG_SUFFIX
  export AWS_ACCOUNT_ID=123456789012
  install_real_if_present plugin-build-images/build-and-push.sh
  SCRIPT="$PORTAL_TREE/plugin-build-images/build-and-push.sh"
}

teardown() { portal_harness_teardown; }

# build_calls -> the arguments of every `docker buildx build` call, in call
# order, one call per line (space-joined).
build_calls() {
  stub_trace_table | awk -F'\t' '$2 == "docker" && $4 ~ /^buildx build / { print $4 }'
}

# build_call <platform> <dockerfile> <tag> -> the one line build_calls prints
# for such a build.
build_call() {
  printf 'buildx build --platform %s -f %s -t %s:%s --provenance=false --push .\n' \
    "$1" "$2" "$REPO_URI" "$3"
}

@test "arm64_nvidia is built from Dockerfile.arm64_jp7 for linux/arm64 and pushed under its own tag" {
  stub_output aws 'stub-ecr-password'

  run "$SCRIPT" arm64_nvidia

  [ "$status" -eq 0 ]
  [ "$(build_calls)" = "$(build_call linux/arm64 Dockerfile.arm64_jp7 arm64_nvidia)" ]
  [[ "$output" == *"=== Pushed $REPO_URI:arm64_nvidia ==="* ]]

  # One login to the account's registry, with the password aws printed, and
  # then the one build, run in the directory that holds the Dockerfiles.
  [ "$(stub_call_count aws)" = 1 ]
  [ "$(stub_call_count docker)" = 2 ]
  [ "$(stub_call_args_n 1 | tr '\n' ' ')" = "ecr get-login-password --region us-east-1" ]
  [ "$(stub_call_args_n 2 | tr '\n' ' ')" = "login --username AWS --password-stdin $REGISTRY" ]
  [ "$(stub_call_stdin_n 2)" = "stub-ecr-password" ]
  [ "$(stub_call_pwd_n 3)" = "$PORTAL_TREE/plugin-build-images" ]
}

@test "arm64_jp7 and x86_64 are built as before, each from its own Dockerfile" {
  run "$SCRIPT" arm64_jp7
  [ "$status" -eq 0 ]
  [ "$(build_calls)" = "$(build_call linux/arm64 Dockerfile.arm64_jp7 arm64_jp7)" ]

  : > "$STUB_TRACE"
  run "$SCRIPT" x86_64
  [ "$status" -eq 0 ]
  [ "$(build_calls)" = "$(build_call linux/amd64 Dockerfile.x86_64 x86_64)" ]
}

@test "without an argument all seven architectures are built, arm64_nvidia last" {
  run "$SCRIPT"

  [ "$status" -eq 0 ]
  expected="$(
    build_call linux/amd64 Dockerfile.x86_64 x86_64
    build_call linux/amd64 Dockerfile.x86_64_nvidia x86_64_nvidia
    build_call linux/arm64 Dockerfile.arm64_cpu arm64_cpu
    build_call linux/arm64 Dockerfile.arm64_jp5 arm64_jp5
    build_call linux/arm64 Dockerfile.arm64_jp6 arm64_jp6
    build_call linux/arm64 Dockerfile.arm64_jp7 arm64_jp7
    build_call linux/arm64 Dockerfile.arm64_jp7 arm64_nvidia
  )"
  [ "$(build_calls)" = "$expected" ]
  # One login for the whole run.
  [ "$(stub_call_count_matching docker '^login ')" = 1 ]
}

@test "every Dockerfile the script builds from exists, and arm64_nvidia has none of its own" {
  run "$SCRIPT"
  [ "$status" -eq 0 ]

  local dockerfile count=0
  while IFS= read -r dockerfile; do
    [ -f "$PORTAL_REAL_DIR/plugin-build-images/$dockerfile" ]
    count=$((count + 1))
  done < <(build_calls | sed -E 's/.* -f ([^ ]+) .*/\1/')
  [ "$count" -eq 7 ]

  [ ! -e "$PORTAL_REAL_DIR/plugin-build-images/Dockerfile.arm64_nvidia" ]
}

@test "TAG_SUFFIX is appended to the arm64_nvidia tag as to the others" {
  TAG_SUFFIX=rc1 run "$SCRIPT" arm64_nvidia
  [ "$status" -eq 0 ]
  [ "$(build_calls)" = "$(build_call linux/arm64 Dockerfile.arm64_jp7 arm64_nvidia-rc1)" ]

  : > "$STUB_TRACE"
  TAG_SUFFIX=rc1 run "$SCRIPT" arm64_jp7
  [ "$status" -eq 0 ]
  [ "$(build_calls)" = "$(build_call linux/arm64 Dockerfile.arm64_jp7 arm64_jp7-rc1)" ]
}

@test "an unknown architecture stops the script before the login and any build" {
  run "$SCRIPT" riscv64

  [ "$status" -ne 0 ]
  [[ "$output" == *"unknown architecture: riscv64"* ]]
  [ "$(stub_call_count aws)" = 0 ]
  [ "$(stub_call_count docker)" = 0 ]
}
