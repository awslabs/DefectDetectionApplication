#!/bin/bash
set -e
set -o pipefail

# Build and publish Greengrass components using GDK
# This script builds components and publishes them to the Greengrass component repository

# ── Mode conflict guard ──────────────────────────────────────────────────────
# SKIP_BUILD=1 skips the build (publish-only); SKIP_PUBLISH=1 skips the
# publish (build-only). Setting both would mean "do nothing" — reject it
# before any credential check, argument parsing, or side effect.
if [ "${SKIP_BUILD:-0}" = "1" ] && [ "${SKIP_PUBLISH:-0}" = "1" ]; then
    echo "❌ ERROR: SKIP_BUILD=1 and SKIP_PUBLISH=1 are mutually exclusive"
    echo "   (together they would skip both the build and the publish)."
    exit 1
fi

# The component bucket name is DERIVED from the account id and region
# (dda-component-<region>-<account>), so every S3 call against it asserts
# ExpectedBucketOwner and a bucket of that name under another account is a hard
# error (see the guard's header for the bucket-squatting threat this closes).
. "$(dirname "$0")/scripts/s3-bucket-owner-guard.sh"

# ── Pre-flight: verify AWS credentials before the (long) build ──────────────
# Publishing needs valid credentials. Check them up front so an expired session
# fails in seconds rather than after a full image build + packaging (which can
# take 10-15+ minutes). This check was on main and was dropped during the rebase.
echo "Checking AWS credentials..."
if ! CALLER_IDENTITY=$(aws sts get-caller-identity 2>&1); then
    if [ "${SKIP_PUBLISH:-0}" = "1" ]; then
        # Build-only mode: the Build_Phase makes no AWS API calls and the
        # Docker base images pull anonymously (nvcr.io / public.ecr.aws), so
        # invalid or expired credentials are not fatal here.
        echo "⚠ AWS credentials are not valid — continuing anyway (SKIP_PUBLISH=1;"
        echo "  the build needs no AWS credentials; base images pull anonymously)."
        echo "  Re-authenticate before publishing with SKIP_BUILD=1."
    else
        echo ""
        echo "❌ ERROR: AWS credentials are not valid or have expired."
        echo "   ${CALLER_IDENTITY}"
        echo ""
        echo "   Re-authenticate before building/publishing, e.g.:"
        echo "     aws sso login --profile <name>"
        echo "     aws login"
        echo "     export AWS_PROFILE=<name>"
        echo ""
        echo "   (Credentials are required to publish the Greengrass component.)"
        exit 1
    fi
else
    echo "✓ AWS credentials valid"
fi

# ── Propagate resolved credentials to GDK ───────────────────────────────────
# The AWS CLI v2 bundles a modern botocore and can resolve credentials from SSO
# / login-helper sources (e.g. an `~/.aws/config` with only `region` +
# `login_session` and no static `~/.aws/credentials`). However, `gdk component
# publish` runs on its own older botocore (1.26.x under Python 3.6) that cannot
# read those sources and fails with `NoCredentialsError: Unable to locate
# credentials` even though `aws` works. Materialize the already-resolved session
# into standard env vars (highest-priority in every SDK's credential chain) so
# GDK's old botocore can authenticate. No-op if the running CLI predates
# `export-credentials`.
if _CREDS_ENV=$(aws configure export-credentials --format env 2>/dev/null | grep -v AWS_CREDENTIAL_EXPIRATION); then
    eval "$_CREDS_ENV"
    unset _CREDS_ENV
    echo "✓ Exported resolved credentials to the environment for GDK"
else
    echo "ℹ AWS CLI does not support 'export-credentials'; relying on the ambient"
    echo "  credential chain. If 'gdk component publish' reports NoCredentialsError,"
    echo "  export AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY / AWS_SESSION_TOKEN manually."
fi

# Step tracking
STEP=0
TOTAL_STEPS=8
START_TIME=$(date +%s)

print_step() {
    STEP=$((STEP + 1))
    echo ""
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    echo "[$STEP/$TOTAL_STEPS] $1"
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
}

# Usage: ./gdk-component-build-and-publish.sh [ARCH] [TARGET]
#   ARCH:    x86_64 or aarch64 (default: auto-detect from host)
#   TARGET:  cpu, 5, 6, 7, or nvidia (required for aarch64 builds; cpu =
#            generic non-Jetson arm64 host, 5/6/7 = JetPack generation,
#            nvidia = arm64 host with an NVIDIA GPU and no Jetson Linux;
#            nvidia is an aarch64 target only)
#
# Supported configurations:
#   x86_64           -> aws.edgeml.dda.LocalServer.amd64      (Ubuntu 20.04)
#   aarch64 + cpu    -> aws.edgeml.dda.LocalServer.arm64      (generic arm64 CPU, e.g. AWS Graviton)
#   aarch64 + JP5    -> aws.edgeml.dda.LocalServer.arm64JP5   (Ubuntu 20.04, L4T r35.x)
#   aarch64 + JP6    -> aws.edgeml.dda.LocalServer.arm64JP6   (Ubuntu 22.04, L4T r36.x)
#   aarch64 + JP7    -> aws.edgeml.dda.LocalServer.arm64JP7   (Ubuntu 24.04, L4T r38.x)
#   aarch64 + nvidia -> aws.edgeml.dda.LocalServer.arm64Nvidia (Ubuntu 24.04, NVIDIA GPU, no Jetson Linux)
# JetPack 4 is no longer supported.
#
# Examples:
#   ./gdk-component-build-and-publish.sh                 # auto-detect arch (x86_64)
#   ./gdk-component-build-and-publish.sh aarch64 cpu     # generic ARM64 CPU
#   ./gdk-component-build-and-publish.sh aarch64 5       # ARM64 JetPack 5
#   ./gdk-component-build-and-publish.sh aarch64 6       # ARM64 JetPack 6
#   ./gdk-component-build-and-publish.sh aarch64 7       # ARM64 JetPack 7
#   ./gdk-component-build-and-publish.sh aarch64 nvidia  # ARM64 + NVIDIA GPU, no Jetson Linux
#
# Environment variables:
#   SKIP_BUILD=1    Publish-only: re-publish existing greengrass-build/ artifacts
#                   without rebuilding (e.g. after a transient publish failure).
#   SKIP_PUBLISH=1  Build-only: build + package the component, then exit without
#                   publishing/tagging (no valid AWS credentials required).
#                   Mutually exclusive with SKIP_BUILD=1.
#
# Examples:
#   SKIP_PUBLISH=1 ./gdk-component-build-and-publish.sh aarch64 6   # build only
#   SKIP_BUILD=1   ./gdk-component-build-and-publish.sh aarch64 6   # publish only
#
# Argument parsing is order-independent and accepts the positional target
# (cpu|5|6|7|nvidia) and the --cpu/--jp5/--jp6/--jp7/--nvidia flags (kept as
# backward-compatible aliases).
ARCH=""
JETPACK=""
for arg in "$@"; do
    case "$arg" in
        x86_64|amd64)        ARCH="x86_64" ;;
        aarch64|arm64)       ARCH="aarch64" ;;
        cpu|CPU|--cpu)       JETPACK="cpu" ;;
        5|jp5|JP5|--jp5)     JETPACK="5" ;;
        6|jp6|JP6|--jp6)     JETPACK="6" ;;
        7|jp7|JP7|--jp7)     JETPACK="7" ;;
        nvidia|NVIDIA|--nvidia) JETPACK="nvidia" ;;
        4|jp4|JP4|--jp4)
            echo "ERROR: JetPack 4 is no longer supported."
            echo "Usage: $0 [x86_64|aarch64] [cpu|5|6|7|nvidia]"
            exit 1
            ;;
        *)
            echo "Unknown argument: $arg"
            echo "Usage: $0 [x86_64|aarch64] [cpu|5|6|7|nvidia]"
            exit 1
            ;;
    esac
done

# Default ARCH to the host architecture when not supplied.
if [ -z "$ARCH" ]; then
    ARCH=$(uname -m)
fi

# The target nvidia is the arm64 NVIDIA component and exists for aarch64 only.
# The x86 branch below does not read the target, so without this check
# `x86_64 nvidia` would build the x86 CPU component.
if [ "$JETPACK" = "nvidia" ] && [ "$ARCH" != "aarch64" ]; then
    echo "ERROR: The target 'nvidia' is for aarch64 builds only (architecture: $ARCH)."
    echo "Usage: $0 [x86_64|aarch64] [cpu|5|6|7|nvidia]"
    exit 1
fi

# Determine recipe file and component name.
case $ARCH in
    x86_64)
        RECIPE_FILE="recipe-amd64.yaml"
        COMPONENT_NAME="aws.edgeml.dda.LocalServer.amd64"
        ;;
    aarch64)
        # The target is required for aarch64 so we never silently publish the
        # wrong component (passing nothing once defaulted to the bare
        # aws.edgeml.dda.LocalServer.arm64 even when JP5 was intended).
        if [ -z "$JETPACK" ]; then
            echo "ERROR: A target (cpu or JetPack version) is required for aarch64 builds."
            echo "Usage: $0 aarch64 <cpu|5|6|7|nvidia>"
            echo "  cpu = generic arm64 CPU (non-Jetson)      -> aws.edgeml.dda.LocalServer.arm64"
            echo "  5   = JetPack 5 (Ubuntu 20.04, L4T r35.x) -> aws.edgeml.dda.LocalServer.arm64JP5"
            echo "  6   = JetPack 6 (Ubuntu 22.04, L4T r36.x) -> aws.edgeml.dda.LocalServer.arm64JP6"
            echo "  7   = JetPack 7 (Ubuntu 24.04, L4T r38.x) -> aws.edgeml.dda.LocalServer.arm64JP7"
            echo "  nvidia = NVIDIA GPU, no Jetson Linux (Ubuntu 24.04) -> aws.edgeml.dda.LocalServer.arm64Nvidia"
            exit 1
        fi
        if [ "$JETPACK" = "7" ]; then
            RECIPE_FILE="recipe-arm64-jp7.yaml"
            COMPONENT_NAME="aws.edgeml.dda.LocalServer.arm64JP7"
        elif [ "$JETPACK" = "nvidia" ]; then
            # arm64 host with an NVIDIA GPU and no Jetson Linux: the JetPack 7
            # image inputs (src/backend/Dockerfile.jp7) with GPU code for the
            # target's compute capabilities.
            RECIPE_FILE="recipe-arm64-nvidia.yaml"
            COMPONENT_NAME="aws.edgeml.dda.LocalServer.arm64Nvidia"
        elif [ "$JETPACK" = "6" ]; then
            RECIPE_FILE="recipe-arm64-jp6.yaml"
            COMPONENT_NAME="aws.edgeml.dda.LocalServer.arm64JP6"
        elif [ "$JETPACK" = "5" ]; then
            RECIPE_FILE="recipe-arm64-jp5.yaml"
            COMPONENT_NAME="aws.edgeml.dda.LocalServer.arm64JP5"
        else
            # cpu: the generic arm64 CPU image (src/backend/Dockerfile).
            RECIPE_FILE="recipe-arm64.yaml"
            COMPONENT_NAME="aws.edgeml.dda.LocalServer.arm64"
        fi
        ;;
    *)
        echo "Unsupported architecture: $ARCH"
        exit 1
        ;;
esac

print_step "Detecting architecture and preparing configuration"
echo "Architecture: $ARCH"
echo "Target: ${JETPACK:-n/a}"
echo "Component name: $COMPONENT_NAME"
echo "Recipe file: $RECIPE_FILE"

# Use architecture-specific recipe
cp $RECIPE_FILE recipe.yaml

print_step "Creating GDK configuration"

# Use the configured AWS region (fall back to env vars; aws configure get
# returns exit 1 when unset, which would abort the script under `set -e`)
GDK_REGION=$(aws configure get region 2>/dev/null || true)
if [ -z "$GDK_REGION" ]; then
    GDK_REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-}}"
fi
if [ -z "$GDK_REGION" ]; then
    if [ "${SKIP_PUBLISH:-0}" = "1" ]; then
        # Build-only mode: gdk-config.json needs a syntactically valid
        # publish.region, but `gdk component build` never reads it.
        GDK_REGION="us-east-1"
        echo "ℹ No AWS region configured — using placeholder '${GDK_REGION}' in"
        echo "  gdk-config.json (unused during build-only)."
    else
        echo "❌ ERROR: No AWS region configured."
        echo "   Run: aws configure set region <your-region>"
        echo "   Or:  export AWS_REGION=<your-region>"
        exit 1
    fi
fi
echo "Using region: $GDK_REGION"

# Create gdk-config.json with architecture-specific component name
cat > gdk-config.json << EOF
{
  "component": {
    "${COMPONENT_NAME}": {
      "author": "Amazon",
      "version": "NEXT_PATCH",
      "build": {
        "build_system": "custom",
        "custom_build_command": [
          "bash",
          "build-custom.sh",
          "${COMPONENT_NAME}",
          "NEXT_PATCH"
        ]
      },
      "publish": {
        "bucket": "dda-component",
        "region": "${GDK_REGION}"
      }
    }
  },
  "gdk_version": "1.0.0"
}
EOF
echo "✓ GDK configuration created"

# SKIP_BUILD=1 re-uses the already-built artifacts in greengrass-build/ and the
# locally-tagged flask-app/react-webapp images, skipping the (long) clean +
# `gdk component build`. Use it to re-run ONLY the publish step — e.g. when a
# build succeeded but publish failed on a transient credential expiry — without
# a full ~1h rebuild. Default (unset) preserves the original clean+build+publish.
if [ "${SKIP_BUILD:-0}" = "1" ]; then
    print_step "Reusing existing build (SKIP_BUILD=1)"
    echo "⏭  SKIP_BUILD=1 — skipping clean + gdk component build; publishing the"
    echo "   already-built artifacts in greengrass-build/ and the local images."
    if ! ls greengrass-build/artifacts/"${COMPONENT_NAME}"/NEXT_PATCH/*.zip >/dev/null 2>&1; then
        echo "✗ SKIP_BUILD=1 but no built artifact found at"
        echo "  greengrass-build/artifacts/${COMPONENT_NAME}/NEXT_PATCH/*.zip — run a full build first."
        exit 1
    fi
    echo "✓ Found existing artifact for ${COMPONENT_NAME}"
else
    print_step "Cleaning build directories"
    # Clean GDK cache and build directories
    rm -rf greengrass-build/
    rm -rf .gdk/
    echo "✓ Build directories cleaned"

    print_step "Building LocalServer component"
    # Build and publish component
    BUILD_LOG="/tmp/gdk-build-$(date +%s).log"
    echo "Build log: $BUILD_LOG"
    echo ""

    # Run build with real-time output and log capture
    if gdk component build 2>&1 | tee "$BUILD_LOG"; then
        echo ""
        echo "✓ Component built successfully"
    else
        BUILD_EXIT_CODE=${PIPESTATUS[0]}
        echo ""
        echo "✗ Component build failed (exit code: $BUILD_EXIT_CODE)"
        echo ""
        echo "Last 50 lines of build log:"
        echo "---"
        tail -50 "$BUILD_LOG"
        echo "---"
        echo ""
        echo "Full log saved to: $BUILD_LOG"
        exit 1
    fi
fi

# ── Publish gate ─────────────────────────────────────────────────────────────
# Build-only mode: exit successfully before publish, tagging, and the
# InferenceUploader prompt (Requirements 1.1–1.3).
if [ "${SKIP_PUBLISH:-0}" = "1" ]; then
    print_step "Skipping publish (SKIP_PUBLISH=1)"
    echo "⏭  SKIP_PUBLISH=1 — build artifacts are in greengrass-build/artifacts/"
    echo "   To publish this build later without rebuilding, run:"
    echo "     SKIP_BUILD=1 $0 $*"
    END_TIME=$(date +%s)
    echo "✅ Build complete (publish skipped). Total time: $((END_TIME - START_TIME))s"
    exit 0
fi

print_step "Publishing LocalServer component"
PUBLISH_LOG="/tmp/gdk-publish-$(date +%s).log"
echo "Publish log: $PUBLISH_LOG"
echo ""

# The image build above can take far longer than a session token's lifetime, so
# the credentials exported during pre-flight may now be expired (gdk would fail
# with "Credentials were refreshed, but the refreshed credentials are still
# expired"). Re-resolve a fresh session immediately before publishing.
#
# IMPORTANT: strip AWS_CREDENTIAL_EXPIRATION. With it set, gdk's old botocore
# treats the env credentials as *refreshable* and, when it thinks they're past
# expiry, "refreshes" by re-reading the same env vars and then raises
# "refreshed credentials are still expired" — even when the underlying token is
# actually valid (the export can emit a stale/past expiration for SSO/login
# credential sources). Without the expiration var, botocore uses the token as a
# static credential and signs successfully.
#
# ALSO IMPORTANT: unset any static AWS env credentials BEFORE re-exporting.
# Env credentials sit first in the AWS CLI credential chain, so if the shell
# that launched this script exported static session creds, `aws configure
# export-credentials` just re-reads those same (now expired) env vars instead
# of resolving the underlying login/SSO source — making this refresh a no-op
# on expired tokens. That exact failure killed builds v49 and v50 at publish.
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_CREDENTIAL_EXPIRATION
if _CREDS_ENV=$(aws configure export-credentials --format env 2>/dev/null | grep -v AWS_CREDENTIAL_EXPIRATION); then
    eval "$_CREDS_ENV"
    unset _CREDS_ENV
    echo "✓ Refreshed AWS credentials for publish"
fi

# Resolve account/region up front (needed for the ECR path and tagging).
PUB_REGION=$(aws configure get region 2>/dev/null || true)
if [ -z "$PUB_REGION" ]; then
    PUB_REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-}}"
fi
# Don't swallow STS errors: surface them so a credential failure is visible in
# the log (the empty-check guard below still handles the failure path).
PUB_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text 2>&1) || {
    echo "⚠ WARNING: 'aws sts get-caller-identity' failed: $PUB_ACCOUNT_ID"
    PUB_ACCOUNT_ID=""
}
echo "Publish identity: account='${PUB_ACCOUNT_ID:-<unresolved>}' region='${PUB_REGION:-<unresolved>}'"

# Measure total built-artifact size. Greengrass rejects single artifacts over
# 2 GB, so when the packaged zip exceeds that we publish the Docker images to
# ECR and ship only the scripts/compose via S3 (the >2GB path re-integrated
# from main, adapted to this branch's single-zip layout).
GG_LIMIT=2147483648
ARTIFACT_DIR="greengrass-build/artifacts/${COMPONENT_NAME}/NEXT_PATCH"
TOTAL_SIZE=0
for z in "$ARTIFACT_DIR"/*.zip; do
    [ -f "$z" ] || continue
    sz=$(stat --format=%s "$z" 2>/dev/null || echo 0)
    TOTAL_SIZE=$((TOTAL_SIZE + sz))
done
echo "Total artifact size: $(numfmt --to=iec "$TOTAL_SIZE" 2>/dev/null || echo "${TOTAL_SIZE} bytes")"

# Set to 1 where the publish below has succeeded, and checked behind it.
PUBLISH_DONE=0

# COMPONENT_VERSION_OVERRIDE is honored only by the ECR + API publish path:
# `gdk component publish` always resolves NEXT_PATCH itself, so a small
# artifact would otherwise ignore the override and publish latest+1 (the
# first arm64 CPU build published 1.0.0 instead of 1.1.0 this way).
if [ "$TOTAL_SIZE" -gt "$GG_LIMIT" ] || [ -n "${COMPONENT_VERSION_OVERRIDE:-}" ]; then
    echo ""
    if [ "$TOTAL_SIZE" -gt "$GG_LIMIT" ]; then
        echo "Artifacts exceed the Greengrass 2GB limit — using ECR for Docker images + S3 for scripts."
    else
        echo "COMPONENT_VERSION_OVERRIDE=${COMPONENT_VERSION_OVERRIDE} — using the ECR + S3 publish path (the only path that honors an explicit version)."
    fi
    echo ""

    if [ -z "$PUB_REGION" ] || [ -z "$PUB_ACCOUNT_ID" ] || [ "$PUB_ACCOUNT_ID" = "None" ]; then
        echo "✗ ECR publish requires a resolvable AWS region and account."
        echo "  region='$PUB_REGION' account='$PUB_ACCOUNT_ID'"
        exit 1
    fi

    ECR_REGISTRY="${PUB_ACCOUNT_ID}.dkr.ecr.${PUB_REGION}.amazonaws.com"
    ECR_REPO_BACKEND="${ECR_REGISTRY}/dda/flask-app"
    ECR_REPO_FRONTEND="${ECR_REGISTRY}/dda/react-webapp"
    S3_BUCKET="$(dda_component_bucket_name "$PUB_REGION" "$PUB_ACCOUNT_ID")" || exit 1

    # Verify this account owns the derived bucket BEFORE any image push or
    # upload (creating it only when S3 reports it absent, then re-verifying).
    # A bucket of this name under another account is a hard error.
    dda_ensure_owned_bucket "$S3_BUCKET" "$PUB_REGION" "$PUB_ACCOUNT_ID" || exit 1

    # Determine the next component version (bump patch; start at 1.0.0).
    # NOTE: --no-paginate is required. Without it the AWS CLI auto-paginates
    # and, with --output text, applies the query to *every* page of 100
    # versions: a component with more than 100 versions then gives one value
    # per page (e.g. "1.0.100\n1.0.0"), which breaks the arithmetic below.
    # The API lists greater versions first, so [0] of the first page is the
    # latest registered version.
    #
    # A read that fails stops the publish here. Only the answer "None", which
    # the CLI gives with status 0 for a component that has no version yet,
    # starts a component at 1.0.0. A failed read that was taken for "None"
    # pushed the images and uploaded the scripts under 1.0.0, over the
    # artifacts of the version 1.0.0 that exists. With
    # COMPONENT_VERSION_OVERRIDE the version is given and the list is not read.
    if [ -n "${COMPONENT_VERSION_OVERRIDE:-}" ]; then
        # Explicit version, e.g. to start a lineage above versions still
        # installed in the field (the first arm64 CPU build of the bare
        # aws.edgeml.dda.LocalServer.arm64 name publishes above its JetPack
        # 4-era 1.0.x builds). Must be higher than the latest registered one.
        COMPONENT_VERSION="$COMPONENT_VERSION_OVERRIDE"
    else
        if ! LATEST_VERSION=$(aws greengrassv2 list-component-versions \
            --arn "arn:aws:greengrass:${PUB_REGION}:${PUB_ACCOUNT_ID}:components:${COMPONENT_NAME}" \
            --no-paginate --query 'componentVersions[0].componentVersion' --output text); then
            echo ""
            echo "✗ Could not read the latest registered version of ${COMPONENT_NAME} (aws greengrassv2 list-component-versions failed, see its error above)."
            echo "  Nothing was pushed, uploaded or published."
            exit 1
        fi
        # Any other answer has to be three plain numbers, or the publish
        # stops as well: the arithmetic below fails on another value, or
        # works out a version from a part of it.
        VERSION_PATTERN='^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'
        if [ "$LATEST_VERSION" = "None" ]; then
            COMPONENT_VERSION="1.0.0"
        elif [[ "$LATEST_VERSION" =~ $VERSION_PATTERN ]]; then
            V_MAJOR=$(echo "$LATEST_VERSION" | cut -d. -f1)
            V_MINOR=$(echo "$LATEST_VERSION" | cut -d. -f2)
            V_PATCH=$(echo "$LATEST_VERSION" | cut -d. -f3)
            COMPONENT_VERSION="${V_MAJOR}.${V_MINOR}.$((V_PATCH + 1))"
        else
            echo ""
            echo "✗ Could not parse the latest registered version of ${COMPONENT_NAME} as MAJOR.MINOR.PATCH: '${LATEST_VERSION}'"
            echo "  Nothing was pushed, uploaded or published."
            exit 1
        fi
    fi
    echo "Publishing version: $COMPONENT_VERSION"
    # The dda/flask-app and dda/react-webapp ECR repos are shared by every
    # LocalServer variant, so the image tag is scoped by variant: two variants
    # at the same component version must never overwrite each other's image
    # (arm64JP7 1.0.44 once overwrote the arm64JP5 1.0.44 image this way).
    IMAGE_TAG_PREFIX="${COMPONENT_NAME#aws.edgeml.dda.LocalServer.}-"
    IMAGE_TAG="${IMAGE_TAG_PREFIX}${COMPONENT_VERSION}"

    # Authenticate to ECR and ensure the repositories exist.
    aws ecr get-login-password --region "$PUB_REGION" | docker login --username AWS --password-stdin "$ECR_REGISTRY"
    aws ecr describe-repositories --repository-names dda/flask-app --region "$PUB_REGION" >/dev/null 2>&1 || \
        aws ecr create-repository --repository-name dda/flask-app --region "$PUB_REGION" >/dev/null
    aws ecr describe-repositories --repository-names dda/react-webapp --region "$PUB_REGION" >/dev/null 2>&1 || \
        aws ecr create-repository --repository-name dda/react-webapp --region "$PUB_REGION" >/dev/null

    # Push the locally-built images (left tagged flask-app/react-webapp by build-custom.sh).
    echo "Pushing flask-app to ECR..."
    docker tag flask-app:latest "${ECR_REPO_BACKEND}:${IMAGE_TAG_PREFIX}${COMPONENT_VERSION}"
    docker push "${ECR_REPO_BACKEND}:${IMAGE_TAG_PREFIX}${COMPONENT_VERSION}"
    echo "Pushing react-webapp to ECR..."
    docker tag react-webapp:latest "${ECR_REPO_FRONTEND}:${IMAGE_TAG_PREFIX}${COMPONENT_VERSION}"
    docker push "${ECR_REPO_FRONTEND}:${IMAGE_TAG_PREFIX}${COMPONENT_VERSION}"

    # Repackage a scripts-only zip with the SAME name/layout as the full zip
    # (minus the image tars) so the recipe's decompressedPath references stay valid.
    STAGE_DIR="custom-build/${COMPONENT_NAME}"
    if [ ! -d "$STAGE_DIR" ]; then
        echo "✗ Expected staging dir $STAGE_DIR not found (build-custom.sh output)."
        exit 1
    fi
    rm -f "${STAGE_DIR}/flask-app.tar" "${STAGE_DIR}/react-webapp.tar" "${STAGE_DIR}"/.tmp-* 2>/dev/null || true
    APP_ZIP="custom-build/${COMPONENT_NAME}-${ARCH}.zip"
    rm -f "$APP_ZIP"
    zip -r -X "$APP_ZIP" "custom-build/${COMPONENT_NAME}" -x '*/.tmp-*'

    S3_KEY="${COMPONENT_NAME}/${COMPONENT_VERSION}/${COMPONENT_NAME}-${ARCH}.zip"
    S3_URI="s3://${S3_BUCKET}/${S3_KEY}"
    echo "Uploading scripts artifact to ${S3_URI} ($(numfmt --to=iec "$(stat --format=%s "$APP_ZIP")" 2>/dev/null || echo "?"))..."
    # Owner-asserted PutObject (ExpectedBucketOwner=${PUB_ACCOUNT_ID}).
    dda_s3_put_object "$S3_BUCKET" "$S3_KEY" "$APP_ZIP" "$PUB_REGION" "$PUB_ACCOUNT_ID" || exit 1

    # Rewrite the recipe: docker: image artifacts + S3 scripts artifact, add the
    # Docker/TES dependencies, and swap the in-Install `docker load -i ...tar`
    # commands for `docker tag <ecr> ...:latest` (preserving CSI/host_scripts steps).
    python3 -c "import yaml" 2>/dev/null || pip3 install --user pyyaml >/dev/null 2>&1 || true
    ECR_RECIPE="greengrass-build/recipes/recipe-ecr.yaml"
    mkdir -p greengrass-build/recipes
    python3 - "recipe.yaml" "$ECR_RECIPE" "$ECR_REPO_BACKEND" "$ECR_REPO_FRONTEND" "$COMPONENT_VERSION" "$S3_URI" "$IMAGE_TAG" <<'PYEOF'
import re, sys, yaml

src, out, ecr_backend, ecr_frontend, version, s3_uri, image_tag = sys.argv[1:8]

with open(src) as f:
    recipe = yaml.safe_load(f)

recipe['ComponentVersion'] = version

deps = recipe.setdefault('ComponentDependencies', {})
deps.setdefault('aws.greengrass.Cli', {'VersionRequirement': '>=2.6.0'})['DependencyType'] = 'SOFT'
deps['aws.greengrass.DockerApplicationManager'] = {'VersionRequirement': '~2.0.0'}
deps['aws.greengrass.TokenExchangeService'] = {'VersionRequirement': '~2.0.0'}

def rewrite_install(script: str) -> str:
    # Replace the tar-load commands with ECR retags so docker-compose still
    # finds the flask-app / react-webapp image names at Run time.
    script = re.sub(r'docker load -i \S*flask-app\.tar',
                    f'docker tag {ecr_backend}:{image_tag} flask-app:latest', script)
    script = re.sub(r'docker load -i \S*react-webapp\.tar(?:\.gz)?',
                    f'docker tag {ecr_frontend}:{image_tag} react-webapp:latest', script)
    return script

changed = False
for manifest in recipe.get('Manifests', []):
    lifecycle = manifest.get('Lifecycle', {})
    install = lifecycle.get('Install')
    if isinstance(install, dict) and 'Script' in install:
        new_script = rewrite_install(install['Script'])
        if new_script != install['Script']:
            changed = True
        install['Script'] = new_script
    manifest['Artifacts'] = [
        {'URI': f'docker:{ecr_backend}:{image_tag}'},
        {'URI': f'docker:{ecr_frontend}:{image_tag}'},
        {'URI': s3_uri, 'Unarchive': 'ZIP'},
    ]

if not changed:
    sys.stderr.write('ERROR: did not find docker load commands to rewrite in Install; recipe format may have changed.\n')
    sys.exit(2)

with open(out, 'w') as f:
    yaml.dump(recipe, f, default_flow_style=False, sort_keys=False)
print(f'Wrote ECR recipe: {out}')
PYEOF

    echo "Creating component version via API..."
    if aws greengrassv2 create-component-version \
        --inline-recipe fileb://"$ECR_RECIPE" \
        --region "$PUB_REGION" 2>&1 | tee "$PUBLISH_LOG"; then
        PUBLISH_DONE=1
        echo ""
        echo "✓ Component published successfully (ECR + S3): ${COMPONENT_NAME} v${COMPONENT_VERSION}"
    else
        echo ""
        echo "✗ ECR component publish failed"
        echo "Full log saved to: $PUBLISH_LOG"
        exit 1
    fi
else
    # Under 2GB — standard GDK publish.
    #
    # GDK derives the same dda-component-<region>-<account> name from
    # gdk-config.json and, finding a bucket of that name reachable, uploads
    # into it with no ownership check of its own. So, before handing over to
    # GDK: (1) verify the bucket exists in THIS account (creating it only when
    # absent, re-verifying after), and (2) make GDK's own uploads assert
    # ExpectedBucketOwner through publish.options.file_upload_args.
    if [ -z "$PUB_ACCOUNT_ID" ] || [ "$PUB_ACCOUNT_ID" = "None" ]; then
        echo "✗ Cannot verify component bucket ownership: the AWS account id is unresolved."
        echo "  Refusing to publish (region='$GDK_REGION' account='$PUB_ACCOUNT_ID')."
        exit 1
    fi
    GDK_BUCKET="$(dda_component_bucket_name "$GDK_REGION" "$PUB_ACCOUNT_ID")" || exit 1
    dda_ensure_owned_bucket "$GDK_BUCKET" "$GDK_REGION" "$PUB_ACCOUNT_ID" || exit 1
    dda_gdk_config_assert_owner gdk-config.json "$PUB_ACCOUNT_ID" || exit 1

    if gdk component publish 2>&1 | tee "$PUBLISH_LOG"; then
        PUBLISH_DONE=1
        echo ""
        echo "✓ Component published successfully"
    else
        PUBLISH_EXIT_CODE=${PIPESTATUS[0]}
        echo ""
        echo "✗ Component publish failed (exit code: $PUBLISH_EXIT_CODE)"
        echo ""
        echo "Last 50 lines of publish log:"
        echo "---"
        tail -50 "$PUBLISH_LOG"
        echo "---"
        echo ""
        echo "Full log saved to: $PUBLISH_LOG"
        exit 1
    fi
fi

# bash does not stop at an error in an expansion, with or without set -e. An
# arithmetic expansion on a value that is no number is such an error. bash
# gives up the command it is in, which is the whole block above, and goes on
# here. Without this check the script then tagged the component, printed
# "All components built and published successfully!" and ended with status 0.
if [ "$PUBLISH_DONE" != "1" ]; then
    echo ""
    echo "✗ The publish step ended before ${COMPONENT_NAME} was published: bash gave up the step at the error above."
    echo "  No component version was registered."
    exit 1
fi

print_step "Tagging component for portal discovery"
# Tag the published component with dda-portal:managed=true

REGION=$(aws configure get region 2>/dev/null || true)
if [ -z "$REGION" ]; then
    REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-}}"
fi
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text 2>/dev/null || true)

# Construct the component ARN directly instead of searching
# list-components: the CLI auto-paginates that call and applies the
# --query JMESPath PER PAGE, so once the account exceeds one page of
# components the output becomes "None\n<arn>" (one line per page) and
# the subsequent tag-resource call fails on the mangled multi-line ARN,
# leaving the component untagged and invisible to portal discovery.
COMPONENT_ARN=""
if [ -n "$ACCOUNT_ID" ] && [ "$ACCOUNT_ID" != "None" ] && [ -n "$REGION" ]; then
    COMPONENT_ARN="arn:aws:greengrass:${REGION}:${ACCOUNT_ID}:components:${COMPONENT_NAME}"
fi

if [ -n "$COMPONENT_ARN" ] && [ "$COMPONENT_ARN" != "None" ]; then
    echo "Found component ARN: $COMPONENT_ARN"
    
    if aws greengrassv2 tag-resource \
        --resource-arn "$COMPONENT_ARN" \
        --tags "dda-portal:managed=true" \
        --region $REGION 2>/dev/null; then
        echo "✓ Component tagged successfully"
    else
        echo "⚠ Warning: Could not tag component (this is non-critical)"
    fi
else
    echo "⚠ Warning: Could not find component ARN for tagging (this is non-critical)"
fi

print_step "Optional: Build InferenceUploader component"
# Ask if user wants to build InferenceUploader component
echo ""
echo "The InferenceUploader component enables edge devices to automatically"
echo "upload inference results (images and metadata) to S3 for centralized storage."
echo ""
# Guard the prompt for non-interactive runs (nohup/setsid detachment closes or
# detaches stdin, and a bare `read` then aborts the script under `set -e` with
# "read error: 0: Bad file descriptor"). Behavior:
#   - interactive TTY:            prompt as before
#   - piped stdin (echo n | ...): consume the piped answer
#   - no usable stdin (detached): default to "n" (skip InferenceUploader)
if [ -t 0 ]; then
    read -p "Build and publish InferenceUploader component now? (y/n): " BUILD_INFERENCE_UPLOADER
else
    if ! read -r BUILD_INFERENCE_UPLOADER 2>/dev/null || [ -z "$BUILD_INFERENCE_UPLOADER" ]; then
        BUILD_INFERENCE_UPLOADER="n"
    fi
    echo "Non-interactive stdin detected; InferenceUploader answer: '$BUILD_INFERENCE_UPLOADER' (defaults to 'n' when no input is available)"
fi

if [ "$BUILD_INFERENCE_UPLOADER" = "y" ] || [ "$BUILD_INFERENCE_UPLOADER" = "Y" ]; then
    echo ""
    INFERENCE_LOG="/tmp/inference-uploader-build-$(date +%s).log"
    echo "Build log: $INFERENCE_LOG"
    echo ""
    
    if bash build-inference-uploader.sh 2>&1 | tee "$INFERENCE_LOG"; then
        echo ""
        echo "✅ InferenceUploader component built and published successfully!"
    else
        INFERENCE_EXIT_CODE=${PIPESTATUS[0]}
        echo ""
        echo "✗ InferenceUploader build failed (exit code: $INFERENCE_EXIT_CODE)"
        echo ""
        echo "Last 50 lines of build log:"
        echo "---"
        tail -50 "$INFERENCE_LOG"
        echo "---"
        echo ""
        echo "Full log saved to: $INFERENCE_LOG"
        echo ""
        echo "You can run ./build-inference-uploader.sh later to retry"
        # The script was asked for both components and ends with status 1
        # when it has published only one of them. It went on from here,
        # printed "All components built and published successfully!" and
        # ended with status 0.
        echo ""
        echo "✗ ${COMPONENT_NAME} was published, but the InferenceUploader was not: its build failed (see above)."
        echo "  The LocalServer needs no new build."
        exit 1
    fi
else
    echo ""
    echo "ℹ You can build the InferenceUploader component later by running:"
    echo "  ./build-inference-uploader.sh"
fi

print_step "Build and publish complete"
END_TIME=$(date +%s)
ELAPSED=$((END_TIME - START_TIME))
echo "✅ All components built and published successfully!"
echo "Total time: ${ELAPSED}s"
echo ""
