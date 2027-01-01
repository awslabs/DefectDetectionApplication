#!/bin/bash
# Deploy the Edge CV Portal CDK stacks (Auth / Storage / Compute / Frontend).
#
# Handles two things that a bare `cdk deploy` trips over in this repo:
#   1. Credentials: CDK's JS SDK does not read the SSO / login-helper credential
#      cache that the AWS CLI resolves, so this exports the resolved session into
#      standard env vars first (drops AWS_CREDENTIAL_EXPIRATION so botocore treats
#      them as static and does not try to "refresh" them into an expired state).
#   2. trustedUseCaseAccountIds: the ComputeStack constructor REJECTS an empty
#      list at synth time (the IAM least-privilege fix removed the wildcard-account
#      trust fallback), so a value must be supplied. It is resolved like
#      deploy-portal.sh does (../scripts/portal-trusted-accounts.sh): CDK context >
#      TRUSTED_USECASE_ACCOUNT_IDS > SSM /dda-portal/trusted-usecase-account-ids >
#      the list the deployed portal stacks grant. Only a fresh install (none of
#      these, no EdgeCVPortalComputeStack) uses the deploying account.
#
# Portal_Identity enforcement is kept at its deployed value unless
# PORTAL_REGISTRY_ENFORCED=true|false says otherwise (see
# ../scripts/portal-registry-enforcement.sh); without it the CDK default
# would turn enforcement off for every stack deployed here. The Build Fleet
# NAT gateway is kept the same way unless BUILD_FLEET_NAT_GATEWAY=true|false
# says otherwise (see ../scripts/portal-build-fleet-nat.sh), and so is the
# suffix of the account-wide names of a portal in a second region of the
# account unless DDA_NAME_SUFFIX names one (see ../scripts/portal-name-suffix.sh).
#
# Usage:
#   ./deploy_portal_fixes.sh
#   TRUSTED_USECASE_ACCOUNT_IDS="111111111111,222222222222" ./deploy_portal_fixes.sh
#   CDK_STACKS="EdgeCVPortalComputeStack" ./deploy_portal_fixes.sh   # subset
#   PORTAL_REGISTRY_ENFORCED=true ./deploy_portal_fixes.sh           # turn on
#   BUILD_FLEET_NAT_GATEWAY=true ./deploy_portal_fixes.sh            # Build Fleet NAT gateway on
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR" || exit 1

# Resolve + export credentials for CDK's JS SDK.
if _CREDS_ENV=$(aws configure export-credentials --format env 2>/dev/null | grep -v AWS_CREDENTIAL_EXPIRATION); then
  eval "$_CREDS_ENV"
  unset _CREDS_ENV
fi

REGION="${CDK_DEFAULT_REGION:-${AWS_REGION:-us-east-1}}"
ACCOUNT="${CDK_DEFAULT_ACCOUNT:-$(aws sts get-caller-identity --query Account --output text 2>/dev/null)}"
if [ -z "$ACCOUNT" ] || [ "$ACCOUNT" = "None" ]; then
  echo "ERROR: could not resolve AWS account. Check credentials (aws sts get-caller-identity)." >&2
  exit 1
fi
export CDK_DEFAULT_ACCOUNT="$ACCOUNT"
export CDK_DEFAULT_REGION="$REGION"
export AWS_REGION="$REGION"

# Trusted UseCase account IDs for the portal's cross-account role assumption
# (see the header): never the deploying account on an existing portal.
. "$SCRIPT_DIR/../scripts/portal-trusted-accounts.sh"
if ! TRUSTED_RESOLVED=$(portal_trusted_accounts_resolve "$REGION"); then
  exit 1
fi
if [ "$TRUSTED_RESOLVED" = "none" ]; then
  TRUSTED_SOURCE="fresh-default"
  TRUSTED="$ACCOUNT"
else
  TRUSTED_SOURCE="${TRUSTED_RESOLVED%% *}"
  TRUSTED="${TRUSTED_RESOLVED#* }"
fi
echo "Trusted UseCase accounts: $TRUSTED ($(portal_trusted_accounts_label "$TRUSTED_SOURCE"))"
if [ "$TRUSTED_SOURCE" != "deployed" ] && [ "$TRUSTED_SOURCE" != "fresh-default" ]; then
  portal_trusted_accounts_compare "$REGION" "$TRUSTED"
fi

# Which stacks to deploy (default: all).
CDK_STACKS="${CDK_STACKS:---all}"

# Optional data-bucket allowlist (comma-separated bucket names or ARNs) for the
# portal Lambda roles' S3 data plane. Read only under the 'tag-objects-only' and
# 'allowlist' data-plane scopings (dataPlaneGrant in lib/context-helpers.ts);
# the deployed 'tag' scoping conditions the data plane on the bucket's
# dda-portal:managed tag and ignores it.
DATA_BUCKET_ALLOWLIST="${DATA_BUCKET_ALLOWLIST:-}"

# Portal_Identity enforcement: keep the deployed value unless asked otherwise.
. "$SCRIPT_DIR/../scripts/portal-registry-enforcement.sh"
if ! ENFORCED=$(portal_registry_enforced_for_deploy "$REGION"); then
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
    ENFORCEMENT_PROVENANCE="Portal_Identity enforcement: $ENFORCED (requested)"
  else
    ENFORCEMENT_PROVENANCE="Portal_Identity enforcement: $ENFORCED (kept from deployed)"
  fi
else
  ENFORCED=true
  ENFORCED_ARGS=(-c "portalRegistryEnforced=$ENFORCED")
  ENFORCEMENT_PROVENANCE="Portal_Identity enforcement: $ENFORCED (new install)"
fi
# The DDA permissions boundary the account was bootstrapped with: every role
# the app creates must carry it. See scripts/portal-permissions-boundary.sh.
. "$SCRIPT_DIR/../scripts/portal-permissions-boundary.sh"
if ! BOUNDARY=$(portal_permissions_boundary "$REGION"); then
  exit 1
fi
if [ -n "$BOUNDARY" ]; then ENFORCED_ARGS+=(-c "ddaPermissionsBoundary=$BOUNDARY"); fi
# The Build Fleet's optional NAT gateway: keep the deployed state unless
# BUILD_FLEET_NAT_GATEWAY=true|false says otherwise. See
# scripts/portal-build-fleet-nat.sh.
. "$SCRIPT_DIR/../scripts/portal-build-fleet-nat.sh"
if ! BUILD_FLEET_NAT=$(portal_build_fleet_nat_for_deploy "$REGION"); then
  exit 1
fi
if [ -n "$BUILD_FLEET_NAT" ]; then ENFORCED_ARGS+=(-c "buildFleetNatGateway=$BUILD_FLEET_NAT"); fi
# The suffix of the account-wide names (a portal in a second region of this
# account): keep the deployed one unless DDA_NAME_SUFFIX says otherwise. See
# scripts/portal-name-suffix.sh.
. "$SCRIPT_DIR/../scripts/portal-name-suffix.sh"
if ! NAME_SUFFIX=$(portal_name_suffix_for_deploy "$REGION" "$ACCOUNT"); then
  exit 1
fi
if [ -n "$NAME_SUFFIX" ]; then ENFORCED_ARGS+=(-c "nameSuffix=$NAME_SUFFIX"); fi

# The deploy itself needs no build (cdk.json runs bin/app.ts through ts-node);
# the build writes lib/context-helpers.js, from which the data-plane scoping
# this deploy gives every portal handler (DATA_PLANE_SCOPING;
# portal-authorization-and-iam-scoping, design I5) is read for the log.
npm run build || exit 1

echo "=== $(date -u '+%FT%TZ') portal deploy start ==="
echo "  account=$ACCOUNT region=$REGION"
echo "  trustedUseCaseAccountIds=$TRUSTED"
echo "  dataBucketAllowlist=${DATA_BUCKET_ALLOWLIST:-<unset>}"
echo "  portalRegistryEnforced=$ENFORCED"
echo "  buildFleetNatGateway=${BUILD_FLEET_NAT:-<CDK default (off)>}"
echo "  nameSuffix=${NAME_SUFFIX:-<none>}"
echo "  stacks=$CDK_STACKS"
echo "$ENFORCEMENT_PROVENANCE"
echo "Data-plane scoping: $(node -e "console.log(require('./lib/context-helpers').DATA_PLANE_SCOPING)")"

npx cdk deploy $CDK_STACKS \
  --require-approval never \
  -c "trustedUseCaseAccountIds=$TRUSTED" \
  -c "dataBucketAllowlist=$DATA_BUCKET_ALLOWLIST" \
  ${ENFORCED_ARGS[@]+"${ENFORCED_ARGS[@]}"}
rc=$?
echo "=== $(date -u '+%FT%TZ') portal deploy END exit=$rc ==="
exit $rc
