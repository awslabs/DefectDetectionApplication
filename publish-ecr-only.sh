#!/bin/bash
set -e
set -o pipefail
# Publish-only (ECR + S3) for an already-built LocalServer component, WITHOUT
# rebuilding. Mirrors the >2GB ECR path in gdk-component-build-and-publish.sh,
# reusing the locally-built flask-app:latest / react-webapp:latest images and the
# existing custom-build staging dir. For aarch64 (JetPack 5 by default).

ARCH="aarch64"

# The component bucket name is DERIVED from the account id and region
# (dda-component-<region>-<account>), so every S3 call against it asserts
# ExpectedBucketOwner and a bucket of that name under another account is a hard
# error (see the guard's header for the bucket-squatting threat this closes).
. "$(dirname "$0")/scripts/s3-bucket-owner-guard.sh"

# Component selection. An explicit component name may be passed as $1 to publish a
# pre-built image without rebuilding — required for JP6 (arm64JP6), JP7 (arm64JP7),
# the arm64 NVIDIA component (arm64Nvidia) and the generic arm64 CPU component
# (the bare aws.edgeml.dda.LocalServer.arm64).
# With no arg the JP5 component is published (JetPack 4 is no longer supported,
# so the build host's OS release no longer selects the component).
COMPONENT_BASE="aws.edgeml.dda.LocalServer.arm64"

if [ -n "${1:-}" ]; then
    COMPONENT_NAME="$1"
    echo "Using explicit component name override: ${COMPONENT_NAME}"
else
    COMPONENT_NAME="${COMPONENT_BASE}JP5"
    echo "No component name given: using JP5 artifacts (${COMPONENT_NAME})"
fi

echo "Checking AWS credentials..."
aws sts get-caller-identity >/dev/null || { echo "ERROR: AWS credentials invalid/expired"; exit 1; }

PUB_REGION=$(aws configure get region 2>/dev/null || true)
[ -z "$PUB_REGION" ] && PUB_REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-}}"
PUB_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
if [ -z "$PUB_REGION" ] || [ -z "$PUB_ACCOUNT_ID" ] || [ "$PUB_ACCOUNT_ID" = "None" ]; then
    echo "ERROR: cannot resolve region/account (region='$PUB_REGION' account='$PUB_ACCOUNT_ID')"; exit 1
fi

ECR_REGISTRY="${PUB_ACCOUNT_ID}.dkr.ecr.${PUB_REGION}.amazonaws.com"
ECR_REPO_BACKEND="${ECR_REGISTRY}/dda/flask-app"
ECR_REPO_FRONTEND="${ECR_REGISTRY}/dda/react-webapp"
S3_BUCKET="$(dda_component_bucket_name "$PUB_REGION" "$PUB_ACCOUNT_ID")" || exit 1

# Verify this account owns the derived bucket BEFORE any image push or upload
# (creating it only when S3 reports it absent, then re-verifying). A bucket of
# this name under another account is a hard error.
dda_ensure_owned_bucket "$S3_BUCKET" "$PUB_REGION" "$PUB_ACCOUNT_ID" || exit 1

# Pre-flight: the images and staging dir must already exist (built, not rebuilt here).
docker image inspect flask-app:latest >/dev/null 2>&1 || { echo "ERROR: flask-app:latest not found"; exit 1; }
docker image inspect react-webapp:latest >/dev/null 2>&1 || { echo "ERROR: react-webapp:latest not found"; exit 1; }
STAGE_DIR="custom-build/${COMPONENT_NAME}"
[ -d "$STAGE_DIR" ] || { echo "ERROR: staging dir $STAGE_DIR not found"; exit 1; }

# Next version = bump patch of the latest registered version (start at 1.0.0).
# NOTE: --no-paginate is required. Without it the AWS CLI auto-paginates and
# applies the `componentVersions[0]` query to *every* page, returning one value
# per page (e.g. "1.0.112\n1.0.12"), which corrupts the version parsing below.
# The first page is newest-first, so [0] is the latest registered version.
LATEST_VERSION=$(aws greengrassv2 list-component-versions \
    --arn "arn:aws:greengrass:${PUB_REGION}:${PUB_ACCOUNT_ID}:components:${COMPONENT_NAME}" \
    --no-paginate --query 'componentVersions[0].componentVersion' --output text 2>/dev/null | head -n1)
LATEST_VERSION=$(echo "$LATEST_VERSION" | tr -d '[:space:]')
if [ -n "${COMPONENT_VERSION_OVERRIDE:-}" ]; then
    # Explicit version (see gdk-component-build-and-publish.sh); must be
    # higher than the latest registered one.
    COMPONENT_VERSION="$COMPONENT_VERSION_OVERRIDE"
elif [ "$LATEST_VERSION" = "None" ] || [ -z "$LATEST_VERSION" ]; then
    COMPONENT_VERSION="1.0.0"
else
    V_MAJOR=$(echo "$LATEST_VERSION" | cut -d. -f1)
    V_MINOR=$(echo "$LATEST_VERSION" | cut -d. -f2)
    V_PATCH=$(echo "$LATEST_VERSION" | cut -d. -f3)
    if ! [ "$V_MAJOR" -eq "$V_MAJOR" ] 2>/dev/null || \
       ! [ "$V_MINOR" -eq "$V_MINOR" ] 2>/dev/null || \
       ! [ "$V_PATCH" -eq "$V_PATCH" ] 2>/dev/null; then
        echo "ERROR: could not parse latest version '$LATEST_VERSION' into MAJOR.MINOR.PATCH"; exit 1
    fi
    COMPONENT_VERSION="${V_MAJOR}.${V_MINOR}.$((V_PATCH + 1))"
fi
if [ -z "$COMPONENT_VERSION" ]; then
    echo "ERROR: failed to compute COMPONENT_VERSION (latest='$LATEST_VERSION')"; exit 1
fi
echo "Latest registered: ${LATEST_VERSION}; publishing version: $COMPONENT_VERSION"
# The dda/flask-app and dda/react-webapp ECR repos are shared by every
# LocalServer variant, so the image tag is scoped by variant: two variants
# at the same component version must never overwrite each other's image
# (arm64JP7 1.0.44 once overwrote the arm64JP5 1.0.44 image this way).
IMAGE_TAG_PREFIX="${COMPONENT_NAME#aws.edgeml.dda.LocalServer.}-"
IMAGE_TAG="${IMAGE_TAG_PREFIX}${COMPONENT_VERSION}"

# Authenticate to ECR and ensure repos exist.
aws ecr get-login-password --region "$PUB_REGION" | docker login --username AWS --password-stdin "$ECR_REGISTRY"
aws ecr describe-repositories --repository-names dda/flask-app --region "$PUB_REGION" >/dev/null 2>&1 || \
    aws ecr create-repository --repository-name dda/flask-app --region "$PUB_REGION" >/dev/null
aws ecr describe-repositories --repository-names dda/react-webapp --region "$PUB_REGION" >/dev/null 2>&1 || \
    aws ecr create-repository --repository-name dda/react-webapp --region "$PUB_REGION" >/dev/null

echo "Pushing flask-app to ECR (${ECR_REPO_BACKEND}:${IMAGE_TAG_PREFIX}${COMPONENT_VERSION})..."
docker tag flask-app:latest "${ECR_REPO_BACKEND}:${IMAGE_TAG_PREFIX}${COMPONENT_VERSION}"
docker push "${ECR_REPO_BACKEND}:${IMAGE_TAG_PREFIX}${COMPONENT_VERSION}"
echo "Pushing react-webapp to ECR (${ECR_REPO_FRONTEND}:${IMAGE_TAG_PREFIX}${COMPONENT_VERSION})..."
docker tag react-webapp:latest "${ECR_REPO_FRONTEND}:${IMAGE_TAG_PREFIX}${COMPONENT_VERSION}"
docker push "${ECR_REPO_FRONTEND}:${IMAGE_TAG_PREFIX}${COMPONENT_VERSION}"

# Repackage a scripts-only zip (same name/layout as the full zip, minus the image tars).
rm -f "${STAGE_DIR}/flask-app.tar" "${STAGE_DIR}/react-webapp.tar" "${STAGE_DIR}"/.tmp-* 2>/dev/null || true
APP_ZIP="custom-build/${COMPONENT_NAME}-${ARCH}.zip"
rm -f "$APP_ZIP"
zip -r -X "$APP_ZIP" "custom-build/${COMPONENT_NAME}" -x '*/.tmp-*'

S3_KEY="${COMPONENT_NAME}/${COMPONENT_VERSION}/${COMPONENT_NAME}-${ARCH}.zip"
S3_URI="s3://${S3_BUCKET}/${S3_KEY}"
echo "Uploading scripts artifact to ${S3_URI} ($(numfmt --to=iec "$(stat --format=%s "$APP_ZIP")" 2>/dev/null || echo "?"))..."
# Owner-asserted PutObject (ExpectedBucketOwner=${PUB_ACCOUNT_ID}).
dda_s3_put_object "$S3_BUCKET" "$S3_KEY" "$APP_ZIP" "$PUB_REGION" "$PUB_ACCOUNT_ID" || exit 1

# Rewrite the recipe: docker image artifacts + S3 scripts artifact, add Docker/TES
# deps, and swap the in-Install `docker load -i ...tar` for `docker tag <ecr> ...:latest`.
python3 -c "import yaml" 2>/dev/null || pip3 install --user pyyaml >/dev/null 2>&1 || true
ECR_RECIPE="greengrass-build/recipes/recipe-ecr.yaml"
mkdir -p greengrass-build/recipes
python3 - "recipe.yaml" "$ECR_RECIPE" "$ECR_REPO_BACKEND" "$ECR_REPO_FRONTEND" "$COMPONENT_VERSION" "$S3_URI" "$COMPONENT_NAME" "$IMAGE_TAG" <<'PYEOF'
import re, sys, yaml

src, out, ecr_backend, ecr_frontend, version, s3_uri, component_name, image_tag = sys.argv[1:9]

with open(src) as f:
    text = f.read()

# recipe.yaml on disk is written for whichever target (arm64 CPU/JP5/JP6/JP7/
# arm64Nvidia) was published last; retarget every occurrence of its component name (the
# ComponentName field, access-control policy keys, and lifecycle script
# paths under custom-build/<name>/...) to the component being published,
# so alternating JP5/JP6 publishes don't register under the wrong name.
old_name = yaml.safe_load(text).get('ComponentName')
if old_name and old_name != component_name:
    text = text.replace(old_name, component_name)

recipe = yaml.safe_load(text)
recipe['ComponentName'] = component_name
recipe['ComponentVersion'] = version

deps = recipe.setdefault('ComponentDependencies', {})
deps.setdefault('aws.greengrass.Cli', {'VersionRequirement': '>=2.6.0'})['DependencyType'] = 'SOFT'
deps['aws.greengrass.DockerApplicationManager'] = {'VersionRequirement': '~2.0.0'}
deps['aws.greengrass.TokenExchangeService'] = {'VersionRequirement': '~2.0.0'}

def rewrite_install(script: str) -> str:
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
aws greengrassv2 create-component-version --inline-recipe fileb://"$ECR_RECIPE" --region "$PUB_REGION"

echo "Tagging component for portal discovery..."
# The component ARN is deterministic — construct it directly instead of
# searching list-components (whose paginated filter query returned "None"
# whenever the component sat past the first page, silently skipping the tag).
COMPONENT_ARN="arn:aws:greengrass:${PUB_REGION}:${PUB_ACCOUNT_ID}:components:${COMPONENT_NAME}"
aws greengrassv2 tag-resource --resource-arn "$COMPONENT_ARN" \
    --tags "dda-portal:managed=true" --region "$PUB_REGION" \
    && echo "Tagged $COMPONENT_ARN" || echo "WARN: tagging failed (non-critical)"

echo "DONE: published ${COMPONENT_NAME} v${COMPONENT_VERSION} (ECR + S3)"
