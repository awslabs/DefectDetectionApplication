#!/bin/bash

# Deploy Authentication Stack for Edge CV Portal
# Usage: ./deploy-auth.sh [--sso] [--profile aws-profile]

set -e

# This script's directory (infrastructure/), for the enforcement helper below.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Default values
SSO_ENABLED=false
AWS_PROFILE="${AWS_PROFILE:-}"
REGION=""

# Parse command line arguments
while [[ $# -gt 0 ]]; do
  case $1 in
    --sso)
      SSO_ENABLED=true
      shift
      ;;
    --profile)
      AWS_PROFILE="$2"
      shift 2
      ;;
    --region)
      REGION="$2"
      shift 2
      ;;
    --help)
      echo "Usage: $0 [--sso] [--profile aws-profile] [--region region]"
      echo ""
      echo "Options:"
      echo "  --sso              Enable SSO integration (requires SSO_* environment variables)"
      echo "  --profile PROFILE  AWS CLI profile to use (default: the exported AWS_PROFILE)"
      echo "  --region REGION    AWS region (default: AWS_REGION, then AWS_DEFAULT_REGION, then the profile's region)"
      echo "  --help             Show this help message"
      echo ""
      echo "SSO Environment Variables (required when --sso is used):"
      echo "  SSO_METADATA_URL      SAML metadata URL from your identity provider"
      echo "  SSO_PROVIDER_NAME     Display name for your SSO provider (optional)"
      echo "  COGNITO_DOMAIN_PREFIX Unique domain prefix for Cognito (optional)"
      echo ""
      echo "Examples:"
      echo "  $0                                    # Deploy without SSO"
      echo "  $0 --sso --profile production        # Deploy with SSO using production profile"
      echo "  $0 --region us-west-2                # Deploy to us-west-2 region"
      exit 0
      ;;
    *)
      echo "Unknown option: $1"
      echo "Use --help for usage information"
      exit 1
      ;;
  esac
done

# Set AWS profile if provided
if [[ -n "$AWS_PROFILE" ]]; then
  export AWS_PROFILE="$AWS_PROFILE"
  echo "Using AWS profile: $AWS_PROFILE"
fi

# Region: --region wins, then AWS_REGION / AWS_DEFAULT_REGION (the AWS CLI's
# own order), then the profile's configured region. Exported as AWS_REGION:
# the CDK CLI ignores an inherited CDK_DEFAULT_REGION and deploys to
# AWS_REGION (or its own default), so exporting only CDK_DEFAULT_REGION let
# `cdk deploy` land in another region than the bootstrap check and outputs.
if [[ -z "$REGION" ]]; then
  REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-$(aws configure get region 2>/dev/null || true)}}"
fi
if [[ -z "$REGION" ]]; then
  echo "Error: no AWS region set. Pass --region <region>, export AWS_REGION, or run: aws configure set region <region>"
  exit 1
fi
export AWS_REGION="$REGION"
export CDK_DEFAULT_REGION="$REGION"
echo "Deploying to region: $REGION"

# Validate SSO configuration if enabled
if [[ "$SSO_ENABLED" == "true" ]]; then
  echo "SSO integration enabled"
  
  if [[ -z "$SSO_METADATA_URL" ]]; then
    echo "Error: SSO_METADATA_URL environment variable is required when SSO is enabled"
    echo "Please set: export SSO_METADATA_URL=https://your-idp.com/metadata.xml"
    exit 1
  fi
  
  echo "SSO Metadata URL: $SSO_METADATA_URL"
  echo "SSO Provider Name: ${SSO_PROVIDER_NAME:-CustomerSSO}"
  echo "Cognito Domain Prefix: ${COGNITO_DOMAIN_PREFIX:-auto-generated}"
  
  export SSO_ENABLED=true
else
  echo "SSO integration disabled - using Cognito User Pool only"
  export SSO_ENABLED=false
fi

# The CDK CLI comes from the project's devDependencies (installed below) and
# runs through npx: aws-cdk-lib emits a cloud-assembly schema an older global
# `cdk` cannot read.
if ! command -v npx &> /dev/null; then
  echo "Error: npx (Node.js) is not installed"
  exit 1
fi

# Check if we're in the right directory
if [[ ! -f "cdk.json" ]]; then
  echo "Error: cdk.json not found. Please run this script from the infrastructure directory"
  exit 1
fi

# Install dependencies
echo "Installing dependencies..."
npm install

# Build the project
echo "Building CDK project..."
npm run build

# Portal_Identity enforcement (portal-authorization-and-iam-scoping, D7-A).
# The Auth stack never reads portalRegistryEnforced: the context is passed only
# so the app synthesizes, because the CDK CLI synthesizes the whole app
# (bin/app.ts) even for this one stack, and so does `cdk bootstrap` run from
# this directory (it reads the app's environments). The app refuses without a
# recognized value. The value is resolved like the other deploy scripts do
# (scripts/portal-registry-enforcement.sh): unset keeps the deployed value,
# PORTAL_REGISTRY_ENFORCED=true|false is passed as requested, a new install
# (no portal in the region yet) gets true, and a failed lookup stops the
# deploy. The bootstrap and the deploy below both pass this one
# ENFORCEMENT_CONTEXT.
. "$SCRIPT_DIR/../scripts/portal-registry-enforcement.sh"
if ! ENFORCED=$(portal_registry_enforced_for_deploy "$REGION"); then
  exit 1
fi
if [[ -n "$ENFORCED" ]]; then
  ENFORCEMENT_CONTEXT=(-c "portalRegistryEnforced=$ENFORCED")
  if [[ -n "${PORTAL_REGISTRY_ENFORCED:-}" ]]; then
    echo "Portal_Identity enforcement: $ENFORCED (requested)"
  else
    echo "Portal_Identity enforcement: $ENFORCED (kept from deployed)"
  fi
else
  ENFORCED=true
  ENFORCEMENT_CONTEXT=(-c "portalRegistryEnforced=$ENFORCED")
  echo "Portal_Identity enforcement: $ENFORCED (new install)"
fi

# Bootstrap CDK if needed (only for first-time deployment)
echo "Checking CDK bootstrap status..."
if ! aws cloudformation describe-stacks --stack-name CDKToolkit --region "$REGION" &>/dev/null; then
  # A plain `cdk bootstrap` gives the CloudFormation execution role
  # AdministratorAccess: run one only when the operator opts in. Otherwise an
  # administrator bootstraps with the DDA execution policies
  # (iam/setup-account.sh).
  case "$(printf '%s' "${DDA_ALLOW_ADMIN_BOOTSTRAP:-}" | tr '[:upper:]' '[:lower:]')" in
    1|true|yes|on) ;;
    *)
      echo "❌ CDK is not bootstrapped in $REGION, and this script does not run a plain cdk bootstrap," >&2
      echo "   which would give the CloudFormation execution role AdministratorAccess." >&2
      echo "   Ask an administrator to run: edge-cv-portal/iam/setup-account.sh portal --installer-principal <principal-arn>" >&2
      echo "   To bootstrap with AdministratorAccess anyway, re-run with DDA_ALLOW_ADMIN_BOOTSTRAP=1." >&2
      exit 1
      ;;
  esac
  echo "CDK not bootstrapped in this region. Bootstrapping..."
  echo "⚠️  DDA_ALLOW_ADMIN_BOOTSTRAP is set: the bootstrap gives the CloudFormation execution role AdministratorAccess"
  npx cdk bootstrap --region "$REGION" "${ENFORCEMENT_CONTEXT[@]}"
else
  echo "CDK already bootstrapped in this region"
fi

# The DDA permissions boundary the account was bootstrapped with: every role
# the app creates must carry it. See scripts/portal-permissions-boundary.sh.
. "$SCRIPT_DIR/../scripts/portal-permissions-boundary.sh"
if ! BOUNDARY=$(portal_permissions_boundary "$REGION"); then
  exit 1
fi
if [ -n "$BOUNDARY" ]; then ENFORCEMENT_CONTEXT+=(-c "ddaPermissionsBoundary=$BOUNDARY"); fi

# Deploy the auth stack
echo "Deploying EdgeCVPortalAuthStack..."
npx cdk deploy EdgeCVPortalAuthStack --require-approval never "${ENFORCEMENT_CONTEXT[@]}"

# Display outputs
echo ""
echo "Deployment completed successfully!"
echo ""
echo "Auth Stack Outputs:"
aws cloudformation describe-stacks \
  --stack-name EdgeCVPortalAuthStack \
  --region "$REGION" \
  --query 'Stacks[0].Outputs[*].[OutputKey,OutputValue]' \
  --output table

echo ""
if [[ "$SSO_ENABLED" == "true" ]]; then
  echo "Next steps for SSO configuration:"
  echo "1. Configure your identity provider with the Cognito SAML endpoint"
  echo "2. Set up attribute mappings as documented in SSO_SETUP.md"
  echo "3. Test the authentication flow"
  echo "4. Deploy the remaining infrastructure stacks"
else
  echo "Next steps:"
  echo "1. Deploy the remaining infrastructure stacks"
  echo "2. Create the first PortalAdmin: its account and its row in the dda-portal-user-roles table (README.md, 3.2 Create Portal Admin User)"
  echo "3. Create every other account, and assign roles and use cases, in the portal's User Manager"
fi

echo ""
echo "For detailed SSO setup instructions, see: SSO_SETUP.md"