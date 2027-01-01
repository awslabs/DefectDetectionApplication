#!/bin/bash

# Edge CV Portal - Frontend Deployment Script

set -e

# Capture the script's directory at the start (before any cd commands)
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "=========================================="
echo "DDA - Frontend Deployment"
echo "=========================================="
echo ""

# Region for every AWS and CDK call below: an exported AWS_REGION /
# AWS_DEFAULT_REGION wins (the AWS CLI's own order; deploy-portal.sh exports
# the region it resolved), else the profile's configured region. `aws configure
# get region` exits 1 when none is set, hence `|| true` under set -e. Exported
# so the stack-output reads here and the compute-stack redeploy in Step 6 use
# the same region (Step 6 used to fall back to us-east-1).
AWS_REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-$(aws configure get region 2>/dev/null || true)}}"
if [ -z "$AWS_REGION" ]; then
  echo "❌ ERROR: No AWS region set." >&2
  echo "   Run: export AWS_REGION=us-east-1" >&2
  echo "   Or:  aws configure set region us-east-1" >&2
  exit 1
fi
export AWS_REGION
echo "Region: $AWS_REGION"

# Trusted UseCase account list for the compute-stack redeploy in Step 6,
# resolved first so a failure stops before any stack output is read or anything
# is built, uploaded or deployed (scripts/portal-trusted-accounts.sh, the
# helper deploy-portal.sh uses): CDK context trustedUseCaseAccountIds >
# TRUSTED_USECASE_ACCOUNT_IDS > SSM /dda-portal/trusted-usecase-account-ids >
# the list the deployed portal stacks grant. It never falls back to the
# deploying account: on a multi-account portal that would drop every UseCase
# account from the compute stack's grants.
. "$SCRIPT_DIR/scripts/portal-trusted-accounts.sh"
if ! TRUSTED_RESOLVED=$(portal_trusted_accounts_resolve "$AWS_REGION"); then
  exit 1
fi
if [ "$TRUSTED_RESOLVED" = "none" ]; then
  echo "❌ ERROR: no trusted UseCase account list is configured and EdgeCVPortalComputeStack is not deployed." >&2
  echo "   Deploy the portal first (./deploy-portal.sh single-account), or set the list:" >&2
  echo "   export TRUSTED_USECASE_ACCOUNT_IDS=<account-id>[,<account-id>...]" >&2
  exit 1
fi
TRUSTED_SOURCE="${TRUSTED_RESOLVED%% *}"
TRUSTED="${TRUSTED_RESOLVED#* }"
echo "Trusted UseCase accounts: $TRUSTED ($(portal_trusted_accounts_label "$TRUSTED_SOURCE"))"
if [ "$TRUSTED_SOURCE" != "deployed" ]; then
  portal_trusted_accounts_compare "$AWS_REGION" "$TRUSTED"
fi

# Get the bucket name from CloudFormation
BUCKET_NAME=$(aws cloudformation describe-stacks \
  --stack-name EdgeCVPortalFrontendStack \
  --query 'Stacks[0].Outputs[?OutputKey==`FrontendBucketName`].OutputValue' \
  --output text)

DISTRIBUTION_ID=$(aws cloudformation describe-stacks \
  --stack-name EdgeCVPortalFrontendStack \
  --query 'Stacks[0].Outputs[?OutputKey==`DistributionId`].OutputValue' \
  --output text)

echo "Bucket: $BUCKET_NAME"
echo "Distribution: $DISTRIBUTION_ID"
echo ""

# Navigate to frontend directory
cd "$SCRIPT_DIR/frontend"

# Auto-generate config.json from CDK stack outputs
echo "Step 1: Generating config.json from CDK outputs..."

AUTH_CONFIG=$(aws cloudformation describe-stacks \
  --stack-name EdgeCVPortalAuthStack \
  --query 'Stacks[0].Outputs[?OutputKey==`AuthConfig`].OutputValue' \
  --output text 2>/dev/null || echo "")

API_URL=$(aws cloudformation describe-stacks \
  --stack-name EdgeCVPortalComputeStack \
  --query 'Stacks[0].Outputs[?OutputKey==`ApiUrl`].OutputValue' \
  --output text 2>/dev/null || echo "")

# The Portal assistant's API (portal-ai-assistant design §11): absent when
# the stack is not deployed, in which case the frontend shows no assistant.
ASSISTANT_API_URL=$(aws cloudformation describe-stacks \
  --stack-name EdgeCVPortalAssistantStack \
  --query 'Stacks[0].Outputs[?OutputKey==`AssistantApiUrl`].OutputValue' \
  --output text 2>/dev/null || echo "")
if [ "$ASSISTANT_API_URL" = "None" ]; then ASSISTANT_API_URL=""; fi
ASSISTANT_API_URL="${ASSISTANT_API_URL%/}"
# The RF-DETR-Seg Seg_Switch as deployed (rfdetr-seg-support Requirement
# 15.1): the RfDetrSegEnabled output lives on EdgeCVPortalComputeStack, the
# stack the ApiUrl read above queries — 'true' or 'false'. Empty when the
# deployed compute stack predates the output, in which case the config key
# is dropped and the frontend applies its absent-means-on default.
RFDETR_SEG_ENABLED=$(aws cloudformation describe-stacks \
  --stack-name EdgeCVPortalComputeStack \
  --query 'Stacks[0].Outputs[?OutputKey==`RfDetrSegEnabled`].OutputValue' \
  --output text 2>/dev/null || echo "")
if [ "$RFDETR_SEG_ENABLED" = "None" ]; then RFDETR_SEG_ENABLED=""; fi

if [ -n "$AUTH_CONFIG" ] && [ -n "$API_URL" ] && [ "$AUTH_CONFIG" != "None" ] && [ "$API_URL" != "None" ]; then
  USER_POOL_ID=$(echo "$AUTH_CONFIG" | python3 -c "import sys,json; print(json.load(sys.stdin)['userPoolId'])")
  CLIENT_ID=$(echo "$AUTH_CONFIG" | python3 -c "import sys,json; print(json.load(sys.stdin)['userPoolWebClientId'])")
  REGION=$(echo "$AUTH_CONFIG" | python3 -c "import sys,json; print(json.load(sys.stdin)['region'])")

  # Remove trailing slash from API URL if present
  API_URL="${API_URL%/}"

  # Merge with existing config.json to preserve branding/custom fields; a
  # missing file starts from {}. One writer for both cases: the earlier
  # heredoc for the create case used `${ASSISTANT_API_URL:+...}` and a heredoc
  # strips the quotes inside that expansion, which published an unquoted
  # `assistantApiUrl:` line (invalid JSON) on the first assistant deploy.
  if [ -f public/config.json ]; then
    CONFIG_VERB="updated (branding preserved)"
  else
    CONFIG_VERB="created"
    echo '{}' > public/config.json
  fi
  API_URL="$API_URL" USER_POOL_ID="$USER_POOL_ID" CLIENT_ID="$CLIENT_ID" REGION="$REGION" \
  ASSISTANT_API_URL="$ASSISTANT_API_URL" RFDETR_SEG_ENABLED="$RFDETR_SEG_ENABLED" python3 -c "
import json, os
with open('public/config.json') as f:
    existing = json.load(f)
existing['apiUrl'] = os.environ['API_URL']
existing['userPoolId'] = os.environ['USER_POOL_ID']
existing['userPoolClientId'] = os.environ['CLIENT_ID']
existing['region'] = os.environ['REGION']
assistant_url = os.environ.get('ASSISTANT_API_URL', '')
if assistant_url:
    existing['assistantApiUrl'] = assistant_url
else:
    existing.pop('assistantApiUrl', None)
# rfDetrSegEnabled mirrors the deployed Seg_Switch output ('true' / 'false');
# absent output -> key dropped, which the frontend reads as ON.
rfdetr_seg_enabled = os.environ.get('RFDETR_SEG_ENABLED', '')
if rfdetr_seg_enabled in ('true', 'false'):
    existing['rfDetrSegEnabled'] = (rfdetr_seg_enabled == 'true')
else:
    existing.pop('rfDetrSegEnabled', None)
with open('public/config.json', 'w') as f:
    json.dump(existing, f, indent=2)
    f.write('\n')
"
  python3 -c "import json; json.load(open('public/config.json'))" || { echo "❌ public/config.json is not valid JSON" >&2; exit 1; }
  echo "✅ config.json $CONFIG_VERB:"
  echo "   API URL:      $API_URL"
  echo "   Assistant:    ${ASSISTANT_API_URL:-not deployed}"
  echo "   RF-DETR-Seg:  ${RFDETR_SEG_ENABLED:-output absent (frontend default: on)}"
  echo "   User Pool:    $USER_POOL_ID"
  echo "   Client ID:    $CLIENT_ID"
  echo "   Region:       $REGION"
else
  echo "⚠️  Could not read CDK outputs. Using existing config.json."
  echo "   Make sure infrastructure is deployed first (./deploy-infrastructure.sh)"
  if [ ! -f public/config.json ]; then
    echo "❌ ERROR: public/config.json does not exist and could not be generated."
    echo "   Deploy infrastructure first, then re-run this script."
    exit 1
  fi
fi
echo ""

# Install dependencies
echo "Step 2: Installing dependencies..."
npm ci

# Build the application
echo "Step 3: Building application..."
npm run build

# Deploy to S3.
# Hashed assets are immutable and safe to cache for a year; the entry
# point (index.html) and runtime config (config.json) must always be
# revalidated so browsers pick up new deployments immediately instead of
# holding a stale index.html that references deleted hashed chunks.
echo "Step 4: Deploying to S3..."
aws s3 sync dist/ s3://$BUCKET_NAME/ --delete \
  --exclude "index.html" --exclude "config.json" \
  --cache-control "public, max-age=31536000, immutable"
aws s3 cp dist/index.html s3://$BUCKET_NAME/index.html \
  --cache-control "no-cache"
if [ -f dist/config.json ]; then
  aws s3 cp dist/config.json s3://$BUCKET_NAME/config.json \
    --cache-control "no-cache"
fi

# Invalidate CloudFront cache
echo "Step 5: Invalidating CloudFront cache..."
aws cloudfront create-invalidation \
  --distribution-id $DISTRIBUTION_ID \
  --paths "/*" \
  --query 'Invalidation.Id' \
  --output text

# Get CloudFront URL from stack outputs
CLOUDFRONT_URL=$(aws cloudformation describe-stacks \
  --stack-name EdgeCVPortalFrontendStack \
  --query 'Stacks[0].Outputs[?OutputKey==`DistributionDomainName`].OutputValue' \
  --output text)

# Step 6: Update Lambda env with CloudFront domain for auto-CORS configuration
echo ""
echo "Step 6: Deploying backend with CloudFront domain for auto-CORS..."
cd "$SCRIPT_DIR/infrastructure"

# The ComputeStack constructor refuses to synth an sts:AssumeRole grant on a
# wildcard account, so trustedUseCaseAccountIds must be supplied: $TRUSTED,
# resolved at the top of this script, never the deploying account by default.
# infrastructure/deploy_portal_fixes.sh resolves it the same way.

# Resolve + export credentials for CDK's JS SDK (guarded so failure is non-fatal).
if _CREDS_ENV=$(aws configure export-credentials --format env 2>/dev/null | grep -v AWS_CREDENTIAL_EXPIRATION); then
  eval "$_CREDS_ENV"
  unset _CREDS_ENV
fi

CDK_REGION="$AWS_REGION"  # the region the stack outputs were read from (resolved at the top)
ACCOUNT="${CDK_DEFAULT_ACCOUNT:-$(aws sts get-caller-identity --query Account --output text 2>/dev/null)}"
if [ -z "$ACCOUNT" ] || [ "$ACCOUNT" = "None" ]; then
  echo "❌ ERROR: could not resolve AWS account. Check credentials (aws sts get-caller-identity)." >&2
  exit 1
fi
export CDK_DEFAULT_ACCOUNT="$ACCOUNT"
export CDK_DEFAULT_REGION="$CDK_REGION"
export AWS_REGION="$CDK_REGION"

# Portal_Identity enforcement: this redeploy must carry the flag, or it turns
# enforcement off for every ComputeStack handler (the CDK default is off).
# Unset keeps the deployed value; PORTAL_REGISTRY_ENFORCED=true|false changes
# it. See scripts/portal-registry-enforcement.sh.
. "$SCRIPT_DIR/scripts/portal-registry-enforcement.sh"
if ! ENFORCED=$(portal_registry_enforced_for_deploy "$CDK_REGION"); then
  exit 1
fi
# bin/app.ts refuses to synthesize without a recognized portalRegistryEnforced,
# so a value is always passed. The helper prints none where the region has no
# portal yet, a new install, which deploys with enforcement on. The effective
# value and its provenance go to the deploy log
# (portal-authorization-and-iam-scoping, D7-A).
if [ -n "$ENFORCED" ]; then
  ENFORCED_ARGS=(-c "portalRegistryEnforced=$ENFORCED")
  if [ -n "${PORTAL_REGISTRY_ENFORCED:-}" ]; then
    echo "Portal_Identity enforcement: $ENFORCED (requested)"
  else
    echo "Portal_Identity enforcement: $ENFORCED (kept from deployed)"
  fi
else
  ENFORCED=true
  ENFORCED_ARGS=(-c "portalRegistryEnforced=$ENFORCED")
  echo "Portal_Identity enforcement: $ENFORCED (new install)"
fi

# The DDA permissions boundary the account was bootstrapped with: every role
# the app creates must carry it. See scripts/portal-permissions-boundary.sh.
. "$SCRIPT_DIR/scripts/portal-permissions-boundary.sh"
if ! BOUNDARY=$(portal_permissions_boundary "$CDK_REGION"); then
  exit 1
fi
if [ -n "$BOUNDARY" ]; then ENFORCED_ARGS+=(-c "ddaPermissionsBoundary=$BOUNDARY"); fi
# The suffix of the account-wide names: without the deployed one this
# redeploy would rename DDAStationProvisioningRole. See
# scripts/portal-name-suffix.sh.
. "$SCRIPT_DIR/scripts/portal-name-suffix.sh"
if ! NAME_SUFFIX=$(portal_name_suffix_for_deploy "$CDK_REGION" "$ACCOUNT"); then
  exit 1
fi
if [ -n "$NAME_SUFFIX" ]; then ENFORCED_ARGS+=(-c "nameSuffix=$NAME_SUFFIX"); fi

echo "Redeploying compute stack with CloudFront domain: $CLOUDFRONT_URL"
echo "   Trusted UseCase accounts: $TRUSTED"
npm run build
# The S3 data-plane scoping this build gives every portal handler
# (DATA_PLANE_SCOPING; portal-authorization-and-iam-scoping, design I5), read
# from the built lib/context-helpers.js, the source the CDK synthesizes from.
echo "Data-plane scoping: $(node -e "console.log(require('./lib/context-helpers').DATA_PLANE_SCOPING)")"
npx cdk deploy EdgeCVPortalComputeStack --require-approval never \
  -c cloudFrontDomain="$CLOUDFRONT_URL" \
  -c "trustedUseCaseAccountIds=$TRUSTED" \
  -c "dataBucketAllowlist=${DATA_BUCKET_ALLOWLIST:-}" \
  ${ENFORCED_ARGS[@]+"${ENFORCED_ARGS[@]}"}
echo "✅ Backend updated with CloudFront domain for auto-CORS configuration."

echo ""
echo "=========================================="
echo "Frontend Deployment Complete!"
echo "=========================================="
echo ""
echo "Access your portal at:"
echo "https://$CLOUDFRONT_URL"
echo ""
echo "Note: CloudFront cache invalidation may take a few minutes."
echo "=========================================="
