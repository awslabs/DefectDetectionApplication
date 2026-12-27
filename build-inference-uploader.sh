#!/bin/bash
set -e

# Build and publish InferenceUploader Greengrass component
# This component enables edge devices to upload inference results to S3

COMPONENT_NAME="aws.edgeml.dda.InferenceUploader"

# The component bucket name is DERIVED from the account id and region, so
# every S3 call against it asserts ExpectedBucketOwner (see the guard's header
# for the bucket-squatting threat this closes).
. "$(dirname "$0")/scripts/s3-bucket-owner-guard.sh"

echo "Building and publishing ${COMPONENT_NAME}"
echo ""

# Get account and region info
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
if [ -z "$ACCOUNT_ID" ] || [ "$ACCOUNT_ID" = "None" ]; then
    echo "❌ ERROR: Could not resolve the AWS account id (aws sts get-caller-identity)."
    exit 1
fi
REGION=$(aws configure get region 2>/dev/null)
if [ -z "$REGION" ]; then
    echo "❌ ERROR: No AWS region configured."
    echo "   Run: aws configure set region <your-region>"
    exit 1
fi
BUCKET_NAME="$(dda_component_bucket_name "$REGION" "$ACCOUNT_ID")" || exit 1

echo "Using S3 bucket: $BUCKET_NAME"
echo ""

# Verify this account owns the bucket (creating it only when S3 reports it
# absent, then re-verifying). A bucket of this name under another account is
# a hard error: the guard prints the conflict and we stop before any upload.
dda_ensure_owned_bucket "$BUCKET_NAME" "$REGION" "$ACCOUNT_ID" || exit 1

# Determine the next available component version.
# Find the latest published version and bump the minor number; if none exists, start at 1.0.0.
# NOTE: --no-paginate is required. Without it the AWS CLI auto-paginates and,
# with --output text, applies the query to *every* page of 100 versions: a
# component with more than 100 versions then gives one value per page, which
# breaks the arithmetic below. The API lists greater versions first, so [0]
# of the first page is the latest registered version.
#
# A read that fails stops the script here. Only the answer "None", which the
# CLI gives with status 0 for a component that has no version yet, starts the
# component at 1.0.0. A failed read that was taken for "None" uploaded the
# artifacts under 1.0.0 and, after each refusal of a version that exists,
# under the next one, over the artifacts of every version that exists.
echo "Determining component version..."
COMPONENT_ARN="arn:aws:greengrass:${REGION}:${ACCOUNT_ID}:components:${COMPONENT_NAME}"
if ! LATEST_VERSION=$(aws greengrassv2 list-component-versions \
    --arn "${COMPONENT_ARN}" \
    --region "${REGION}" \
    --no-paginate \
    --query 'componentVersions[0].componentVersion' \
    --output text); then
    echo "❌ ERROR: Could not read the latest version of ${COMPONENT_NAME} (aws greengrassv2 list-component-versions failed, see its error above)."
    echo "   Nothing was uploaded or published."
    exit 1
fi

# Any other answer has to be three plain numbers, or the script stops as
# well: the arithmetic below fails on another value, or works out a version
# from a part of it.
VERSION_PATTERN='^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'
COMPONENT_VERSION=""
if [ "$LATEST_VERSION" = "None" ]; then
    COMPONENT_VERSION="1.0.0"
elif [[ "$LATEST_VERSION" =~ $VERSION_PATTERN ]]; then
    MAJOR=$(echo "$LATEST_VERSION" | cut -d. -f1)
    MINOR=$(echo "$LATEST_VERSION" | cut -d. -f2)
    COMPONENT_VERSION="${MAJOR}.$((MINOR + 1)).0"
else
    echo "❌ ERROR: Could not parse the latest version of ${COMPONENT_NAME} as MAJOR.MINOR.PATCH: '${LATEST_VERSION}'"
    echo "   Nothing was uploaded or published."
    exit 1
fi
# bash does not stop at an error in the arithmetic above, with or without
# set -e: it gives up the block and goes on here, with no version. Without
# this check the script then uploaded the artifacts under a key without a
# version.
if [ -z "$COMPONENT_VERSION" ]; then
    echo "❌ ERROR: Could not work out the version to publish from the latest version '${LATEST_VERSION}' (see the error above)."
    echo "   Nothing was uploaded or published."
    exit 1
fi
echo "Publishing version: ${COMPONENT_VERSION}"
echo ""

# Publish helper: uploads artifacts for a given version and creates the component version.
# Returns 0 on success, 10 on version conflict (so the caller can retry with a higher version).
publish_version() {
    local version="$1"
    local artifact_prefix="${COMPONENT_NAME}/${version}"

    echo "Uploading artifacts to s3://${BUCKET_NAME}/${artifact_prefix}/"
    # Owner-asserted PutObject (ExpectedBucketOwner=${ACCOUNT_ID}); the guard
    # fails closed on a bucket owned by any other account.
    dda_s3_put_object "${BUCKET_NAME}" "${artifact_prefix}/inference_uploader.py" \
        inference-uploader/artifacts/inference_uploader.py "${REGION}" "${ACCOUNT_ID}" || return 1
    dda_s3_put_object "${BUCKET_NAME}" "${artifact_prefix}/requirements.txt" \
        inference-uploader/artifacts/requirements.txt "${REGION}" "${ACCOUNT_ID}" || return 1
    echo "Artifacts uploaded successfully"
    echo ""

    # Render the recipe with the bucket name and version
    local recipe_file="recipe_processed.yaml"
    cat inference-uploader/recipe.yaml | \
        sed "s|BUCKET_NAME|${BUCKET_NAME}|g" | \
        sed "s|COMPONENT_VERSION|${version}|g" | \
        sed "s|ComponentVersion: '[^']*'|ComponentVersion: '${version}'|g" > "${recipe_file}"

    echo "Creating component version ${version} in Greengrass..."
    local create_output
    if create_output=$(aws greengrassv2 create-component-version \
        --inline-recipe fileb://"${recipe_file}" \
        --region "${REGION}" \
        --tags "dda-portal:managed=true,dda-portal:component-type=inference-uploader,dda-portal:shared-component=true" 2>&1); then
        rm -f "${recipe_file}"
        return 0
    else
        rm -f "${recipe_file}"
        if echo "$create_output" | grep -q "ConflictException"; then
            echo "⚠ Version ${version} already exists, will retry with a higher version..."
            return 10
        fi
        echo "❌ ERROR creating component version:"
        echo "$create_output"
        return 1
    fi
}

# Try to publish, bumping the minor version on conflict (up to 10 attempts).
MAX_ATTEMPTS=10
attempt=0
while [ $attempt -lt $MAX_ATTEMPTS ]; do
    set +e
    publish_version "${COMPONENT_VERSION}"
    rc=$?
    set -e

    if [ $rc -eq 0 ]; then
        break
    elif [ $rc -eq 10 ]; then
        MAJOR=$(echo "$COMPONENT_VERSION" | cut -d. -f1)
        MINOR=$(echo "$COMPONENT_VERSION" | cut -d. -f2)
        COMPONENT_VERSION="${MAJOR}.$((MINOR + 1)).0"
        attempt=$((attempt + 1))
    else
        exit 1
    fi
done

if [ $attempt -ge $MAX_ATTEMPTS ]; then
    echo "❌ ERROR: Could not publish after ${MAX_ATTEMPTS} version-bump attempts."
    exit 1
fi

echo ""

# Tag the component to ensure it's discoverable
echo "Tagging component for portal discovery..."

# COMPONENT_ARN is the ARN built above for the version read. It is not looked
# up with list-components: the CLI pages that list and, with --output text,
# runs the query on every page of 100 components. An account with more than
# 100 private components then gave one line for each page ("None" or the
# ARN), tag-resource failed on that value, and the component stayed untagged.
echo "Found component ARN: $COMPONENT_ARN"

if aws greengrassv2 tag-resource \
    --resource-arn "$COMPONENT_ARN" \
    --tags "dda-portal:managed=true" \
    --region "${REGION}" 2>/dev/null; then
    echo "✓ Component tagged successfully"
else
    echo "⚠ Warning: Could not tag component (this is non-critical)"
fi

echo ""
echo "=========================================="
echo "✅ Component Published Successfully!"
echo "=========================================="
echo ""
echo "Component Name: ${COMPONENT_NAME}"
echo "Version: ${COMPONENT_VERSION}"
echo "Region: ${REGION}"
echo "S3 Bucket: ${BUCKET_NAME}"
echo ""
echo "=== Next Steps ==="
echo "1. Deploy infrastructure to create S3 bucket:"
echo "   cd edge-cv-portal/infrastructure && npm run build && rm -rf cdk.out"
echo "   cdk deploy EdgeCVPortalStack-UseCaseAccountStack"
echo ""
echo "2. Provision to usecase accounts (automatic for new usecases):"
echo "   - New usecases: Component auto-provisions during onboarding"
echo "   - Existing usecases: Use 'Update All Usecases' button in portal"
echo ""
echo "3. Deploy to devices via portal with S3 configuration:"
echo "   - s3Bucket: dda-inference-results-{account-id}"
echo "   - s3Prefix: {usecase-id}/{device-id}"
echo "   - uploadIntervalSeconds: 300"
echo ""
