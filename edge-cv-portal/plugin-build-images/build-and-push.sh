#!/usr/bin/env bash
# Build and push the per-architecture dda-plugin-build images (custom-node-designer).
#
# Usage:
#   AWS_ACCOUNT_ID=123456789012 ./build-and-push.sh             # build + push all seven architectures
#   AWS_ACCOUNT_ID=123456789012 ./build-and-push.sh arm64_jp5   # build + push one architecture
#
# AWS_ACCOUNT_ID is required: it names the account that owns the ECR
# repository (AWS_REGION defaults to us-east-1, ECR_REPO to dda-plugin-build).
#
# The image tag is the architecture name, matching the default tag the
# CodeBuild projects in node-designer-stack.ts pull (override the tag
# suffix there with the `pluginBuildImageTag` CDK context and here with
# TAG_SUFFIX=<suffix>).
#
# x86_64 images target linux/amd64 (emulated via qemu on an arm64 host);
# the arm64 images are native linux/arm64 builds: arm64_cpu from plain
# Ubuntu 22.04, the JetPack images from NVIDIA L4T bases (arm64_jp7 from the
# CUDA 13 Ubuntu 24.04 base shared with Dockerfile.jp7). arm64_nvidia (arm64
# hosts with an NVIDIA GPU and no Jetson Linux) has no Dockerfile of its own:
# its LocalServer runs the JetPack 7 image, so its plugin build image is built
# from Dockerfile.arm64_jp7 and pushed under the tag arm64_nvidia
# (arm64-nvidia-support Requirement 10.1).
set -euo pipefail
cd "$(dirname "$0")"

AWS_ACCOUNT_ID="${AWS_ACCOUNT_ID:?set AWS_ACCOUNT_ID}"
AWS_REGION="${AWS_REGION:-us-east-1}"
ECR_REPO="${ECR_REPO:-dda-plugin-build}"
TAG_SUFFIX="${TAG_SUFFIX:-}"
REPO_URI="$AWS_ACCOUNT_ID.dkr.ecr.$AWS_REGION.amazonaws.com/$ECR_REPO"

ALL_ARCHES=(x86_64 x86_64_nvidia arm64_cpu arm64_jp5 arm64_jp6 arm64_jp7 arm64_nvidia)

platform_for() {
  case "$1" in
    x86_64|x86_64_nvidia) echo linux/amd64 ;;
    arm64_*)              echo linux/arm64 ;;
    *) echo "unknown architecture: $1" >&2; return 1 ;;
  esac
}

# dockerfile_for <arch>: the Dockerfile the architecture's image is built from.
dockerfile_for() {
  case "$1" in
    arm64_nvidia) echo Dockerfile.arm64_jp7 ;;
    *)            echo "Dockerfile.$1" ;;
  esac
}

ARCHES=("${ALL_ARCHES[@]}")
if [ "$#" -ge 1 ]; then
  ARCHES=("$1")
  platform_for "$1" > /dev/null
fi

echo "Logging in to $REPO_URI"
aws ecr get-login-password --region "$AWS_REGION" \
  | docker login --username AWS --password-stdin \
      "$AWS_ACCOUNT_ID.dkr.ecr.$AWS_REGION.amazonaws.com"

for arch in "${ARCHES[@]}"; do
  platform="$(platform_for "$arch")"
  dockerfile="$(dockerfile_for "$arch")"
  tag="$arch${TAG_SUFFIX:+-$TAG_SUFFIX}"
  echo "=== Building $REPO_URI:$tag ($platform) ==="
  docker buildx build \
    --platform "$platform" \
    -f "$dockerfile" \
    -t "$REPO_URI:$tag" \
    --provenance=false \
    --push \
    .
  echo "=== Pushed $REPO_URI:$tag ==="
done
