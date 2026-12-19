#!/bin/bash

# Deploy cross-account role for UseCase or Data Account access
# Creates IAM role that allows Portal Account to access UseCase/Data Account resources

set -e

# Disable AWS CLI pager to prevent scrolling through JSON output
export AWS_PAGER=""

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# require_admin_bootstrap_opt_in <portal|usecase|data>: a plain `cdk bootstrap`
# gives the CloudFormation execution role AdministratorAccess, so it runs only
# when the operator opts in with DDA_ALLOW_ADMIN_BOOTSTRAP. Otherwise stop and
# name the administrator setup, which bootstraps with the DDA execution
# policies (iam/setup-account.sh).
require_admin_bootstrap_opt_in() {
    case "$(printf '%s' "${DDA_ALLOW_ADMIN_BOOTSTRAP:-}" | tr '[:upper:]' '[:lower:]')" in
        1|true|yes|on)
            echo -e "${YELLOW}⚠ DDA_ALLOW_ADMIN_BOOTSTRAP is set: the bootstrap gives the CloudFormation execution role AdministratorAccess${NC}"
            return 0
            ;;
    esac
    echo -e "${RED}✗ CDK is not bootstrapped here (or is below version 21), and this script does not run a plain cdk bootstrap.${NC}"
    echo "   A plain cdk bootstrap gives the CloudFormation execution role AdministratorAccess."
    echo "   Ask an administrator to run the one-time setup for this account and region:"
    echo "     edge-cv-portal/iam/setup-account.sh $1 --installer-principal <principal-arn>"
    echo "   To bootstrap with AdministratorAccess anyway, re-run with DDA_ALLOW_ADMIN_BOOTSTRAP=1."
    exit 1
}

# Check AWS CLI is available
if ! command -v aws &> /dev/null; then
    echo -e "${RED}✗ AWS CLI is not installed or not in PATH${NC}"
    echo "Please install AWS CLI: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html"
    exit 1
fi

# Check AWS credentials are configured
if ! aws sts get-caller-identity &> /dev/null; then
    echo -e "${RED}✗ AWS credentials are not configured${NC}"
    echo "Please configure AWS credentials using: aws configure"
    exit 1
fi

# Region for every call below: an exported AWS_REGION / AWS_DEFAULT_REGION wins
# (the AWS CLI's own order; deploy-portal.sh exports the region it resolved),
# else the profile's configured region. `aws configure get region` reads only
# the config file and exits 1 when none is set, hence `|| true` (a failing
# substitution would end the script here under set -e). Exported so the SSM
# bootstrap check and cdk bootstrap/deploy use the same region as the
# Greengrass calls and the SageMaker Ground Truth account lookup.
CURRENT_REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-$(aws configure get region 2>/dev/null || true)}}"
if [ -z "$CURRENT_REGION" ]; then
    echo -e "${RED}❌ ERROR: No AWS region set.${NC}"
    echo "   Run: export AWS_REGION=<your-region>"
    echo "   Or:  aws configure set region <your-region>"
    exit 1
fi
export AWS_REGION="$CURRENT_REGION"

echo "=========================================="
echo "DDA Portal - Account Role Deployment"
echo "=========================================="
echo ""
echo -e "${BLUE}ℹ Current AWS Account: $(aws sts get-caller-identity --query 'Account' --output text)${NC}"
echo -e "${BLUE}ℹ Region: ${CURRENT_REGION}${NC}"
echo ""

# Show menu if no arguments provided
if [ $# -eq 0 ]; then
    echo "Select deployment type:"
    echo ""
    echo "1) Single Account (for single-account setup in this account)"
    echo "2) UseCase Account (for training/compilation in separate account)"
    echo "3) Data Account (for data storage in separate account)"
    echo ""
    read -p "Enter option (1, 2, or 3): " OPTION
    
    case $OPTION in
        1)
            DEPLOYMENT_TYPE="single-account"
            ;;
        2)
            DEPLOYMENT_TYPE="usecase"
            ;;
        3)
            DEPLOYMENT_TYPE="data"
            ;;
        *)
            echo -e "${RED}Invalid option${NC}"
            exit 1
            ;;
    esac
else
    # Support legacy command line arguments
    DEPLOYMENT_TYPE=${1:-}
    if [ "$DEPLOYMENT_TYPE" != "single-account" ] && [ "$DEPLOYMENT_TYPE" != "usecase" ] && [ "$DEPLOYMENT_TYPE" != "data" ]; then
        echo "Usage: $0 [single-account|usecase|data]"
        echo "Or run without arguments for interactive menu"
        exit 1
    fi
fi

echo ""
echo "Deployment Type: $DEPLOYMENT_TYPE"
echo ""

if [ "$DEPLOYMENT_TYPE" = "single-account" ]; then
    echo "=========================================="
    echo "Single-Account Setup - SageMaker Role"
    echo "=========================================="
    echo ""
    echo "This creates the DDASageMakerExecutionRole in your current account."
    echo "This role is used by SageMaker for training, compilation, and labeling jobs."
    echo ""
    
    CURRENT_ACCOUNT=$(aws sts get-caller-identity --query 'Account' --output text)
    echo "Creating role in account: $CURRENT_ACCOUNT"
    echo ""
    
    # Create trust policy for SageMaker
    
    # Map regions to SageMaker Ground Truth account IDs
    # https://docs.aws.amazon.com/sagemaker/latest/dg/sms-workforce-create-private-oidc.html
    case $CURRENT_REGION in
        us-east-1)
            SAGEMAKER_ACCOUNT="432418664414"
            ;;
        us-east-2)
            SAGEMAKER_ACCOUNT="266458841044"
            ;;
        us-west-1)
            SAGEMAKER_ACCOUNT="632365934929"
            ;;
        us-west-2)
            SAGEMAKER_ACCOUNT="246618743249"
            ;;
        eu-west-1)
            SAGEMAKER_ACCOUNT="685385470294"
            ;;
        eu-central-1)
            SAGEMAKER_ACCOUNT="492215442770"
            ;;
        ap-northeast-1)
            SAGEMAKER_ACCOUNT="501404014126"
            ;;
        ap-southeast-1)
            SAGEMAKER_ACCOUNT="114774131450"
            ;;
        ap-southeast-2)
            SAGEMAKER_ACCOUNT="783357319266"
            ;;
        *)
            echo -e "${RED}❌ ERROR: Region $CURRENT_REGION is not supported for SageMaker Ground Truth.${NC}"
            echo "   Supported regions: us-east-1, us-east-2, us-west-1, us-west-2, eu-west-1, eu-central-1, ap-northeast-1, ap-southeast-1, ap-southeast-2"
            exit 1
            ;;
    esac
    
    TRUST_POLICY=$(cat <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": {
        "Service": "sagemaker.amazonaws.com"
      },
      "Action": "sts:AssumeRole"
    },
    {
      "Effect": "Allow",
      "Principal": {
        "AWS": "arn:aws:iam::$SAGEMAKER_ACCOUNT:root"
      },
      "Action": "sts:AssumeRole"
    }
  ]
}
EOF
)
    
    # Permissions boundary (iam/sagemaker-execution-boundary-policy.json). The
    # installer policy lets the installer create this role and write its
    # inline policies only while the role carries this boundary, so whatever
    # an inline policy says, the role can do no more than the boundary
    # allows. An administrator creates the boundary once
    # (iam/setup-account.sh); an administrator running this script creates
    # it here when it is missing.
    SAGEMAKER_BOUNDARY_NAME="dda-sagemaker-execution-boundary"
    SAGEMAKER_BOUNDARY_ARN="arn:aws:iam::${CURRENT_ACCOUNT}:policy/${SAGEMAKER_BOUNDARY_NAME}"
    SAGEMAKER_BOUNDARY_FILE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/iam/sagemaker-execution-boundary-policy.json"
    # json_documents_match <current-json> <desired-json>: true when the two
    # JSON documents are equal.
    json_documents_match() {
        python3 - "$1" "$2" <<'PY' 2>/dev/null
import json, sys
try:
    sys.exit(0 if json.loads(sys.argv[1]) == json.loads(sys.argv[2]) else 1)
except ValueError:
    sys.exit(1)
PY
    }
    if aws iam get-policy --policy-arn "$SAGEMAKER_BOUNDARY_ARN" >/dev/null 2>&1; then
        echo -e "${GREEN}✓${NC} Permissions boundary ${SAGEMAKER_BOUNDARY_NAME} exists"
        # A boundary created by an earlier install may lack statements the
        # file has since gained (the PortalManagedBuckets statement that lets
        # SageMaker jobs reach buckets the portal created or attached). Make
        # the file its new default version when the documents differ. An
        # administrator can; the installer policy cannot, and then
        # iam/setup-account.sh brings the boundary up to date.
        BOUNDARY_DOC=$(mktemp)
        BOUNDARY_VERSION=$(aws iam get-policy --policy-arn "$SAGEMAKER_BOUNDARY_ARN" \
            --query 'Policy.DefaultVersionId' --output text 2>/dev/null || echo "")
        CURRENT_BOUNDARY_DOC=""
        if [ -n "$BOUNDARY_VERSION" ] && [ "$BOUNDARY_VERSION" != "None" ]; then
            CURRENT_BOUNDARY_DOC=$(aws iam get-policy-version --policy-arn "$SAGEMAKER_BOUNDARY_ARN" \
                --version-id "$BOUNDARY_VERSION" --query 'PolicyVersion.Document' --output json 2>/dev/null || echo "")
        fi
        if [ ! -f "$SAGEMAKER_BOUNDARY_FILE" ] \
            || ! sed -e "s/ACCOUNT_ID/${CURRENT_ACCOUNT}/g" "$SAGEMAKER_BOUNDARY_FILE" > "$BOUNDARY_DOC"; then
            echo -e "${YELLOW}⚠${NC} Could not read ${SAGEMAKER_BOUNDARY_FILE}; the boundary was not checked"
        elif [ -z "$CURRENT_BOUNDARY_DOC" ]; then
            # An installer policy from before this check lacks
            # iam:GetPolicyVersion on the boundary; the boundary is then as
            # old, because iam/setup-account.sh updates both together.
            echo -e "${YELLOW}⚠${NC} This identity cannot read the document of ${SAGEMAKER_BOUNDARY_NAME}, so it was not checked."
            echo "   Until an administrator has run edge-cv-portal/iam/setup-account.sh portal --installer-principal <principal-arn>"
            echo "   from this release, SageMaker jobs may reach only dda-* and sagemaker-* buckets."
        elif json_documents_match "$CURRENT_BOUNDARY_DOC" "$(cat "$BOUNDARY_DOC")"; then
            echo -e "${GREEN}✓${NC} Permissions boundary ${SAGEMAKER_BOUNDARY_NAME} is up to date"
        else
            # IAM keeps at most five versions: the oldest non-default goes first.
            BOUNDARY_VERSIONS=$(aws iam list-policy-versions --policy-arn "$SAGEMAKER_BOUNDARY_ARN" \
                --query 'length(Versions)' --output text 2>/dev/null || echo "0")
            if [ "${BOUNDARY_VERSIONS:-0}" -ge 5 ] 2>/dev/null; then
                OLDEST_BOUNDARY_VERSION=$(aws iam list-policy-versions --policy-arn "$SAGEMAKER_BOUNDARY_ARN" \
                    --query 'sort_by(Versions[?IsDefaultVersion==`false`], &CreateDate)[0].VersionId' \
                    --output text 2>/dev/null || echo "")
                if [ -n "$OLDEST_BOUNDARY_VERSION" ] && [ "$OLDEST_BOUNDARY_VERSION" != "None" ]; then
                    aws iam delete-policy-version --policy-arn "$SAGEMAKER_BOUNDARY_ARN" \
                        --version-id "$OLDEST_BOUNDARY_VERSION" >/dev/null 2>&1 || true
                fi
            fi
            if aws iam create-policy-version --policy-arn "$SAGEMAKER_BOUNDARY_ARN" \
                --policy-document "file://$BOUNDARY_DOC" --set-as-default >/dev/null 2>&1; then
                echo -e "${GREEN}✓${NC} Updated permissions boundary ${SAGEMAKER_BOUNDARY_NAME}"
            else
                echo -e "${YELLOW}⚠${NC} ${SAGEMAKER_BOUNDARY_NAME} is older than ${SAGEMAKER_BOUNDARY_FILE}, and this identity cannot update it."
                echo "   Until it is updated, SageMaker jobs reach only dda-* and sagemaker-* buckets. An administrator runs:"
                echo "   edge-cv-portal/iam/setup-account.sh portal --installer-principal <principal-arn>"
            fi
        fi
        rm -f "$BOUNDARY_DOC"
    else
        BOUNDARY_DOC=$(mktemp)
        if [ -f "$SAGEMAKER_BOUNDARY_FILE" ] \
            && sed -e "s/ACCOUNT_ID/${CURRENT_ACCOUNT}/g" "$SAGEMAKER_BOUNDARY_FILE" > "$BOUNDARY_DOC" \
            && aws iam create-policy --policy-name "$SAGEMAKER_BOUNDARY_NAME" \
                --description "Permissions boundary of DDASageMakerExecutionRole" \
                --policy-document "file://$BOUNDARY_DOC" >/dev/null; then
            echo -e "${GREEN}✓${NC} Created permissions boundary ${SAGEMAKER_BOUNDARY_NAME}"
            rm -f "$BOUNDARY_DOC"
        else
            rm -f "$BOUNDARY_DOC"
            echo -e "${RED}✗ The permissions boundary ${SAGEMAKER_BOUNDARY_NAME} does not exist, and this identity cannot create it.${NC}"
            echo "   An administrator creates it once: edge-cv-portal/iam/setup-account.sh portal --installer-principal <principal-arn>"
            exit 1
        fi
    fi

    # trust_policies_match <current-json> <desired-json>: true when the two
    # trust policies are the same document.
    trust_policies_match() {
        json_documents_match "$1" "$2"
    }

    # Create role
    if aws iam create-role \
        --role-name DDASageMakerExecutionRole \
        --assume-role-policy-document "$TRUST_POLICY" \
        --permissions-boundary "$SAGEMAKER_BOUNDARY_ARN" 2>/dev/null; then
        echo -e "${GREEN}✓${NC} Created DDASageMakerExecutionRole"
    else
        ROLE_EXISTS=$(aws iam get-role --role-name DDASageMakerExecutionRole 2>/dev/null || echo "")
        if [ -n "$ROLE_EXISTS" ]; then
            echo -e "${YELLOW}⚠${NC} DDASageMakerExecutionRole already exists"
            # A role created before the boundary existed has none. Only an
            # administrator can add it, and the installer cannot write the
            # inline policies below until it is there.
            CURRENT_BOUNDARY=$(aws iam get-role --role-name DDASageMakerExecutionRole \
                --query 'Role.PermissionsBoundary.PermissionsBoundaryArn' --output text 2>/dev/null || echo "")
            if [ "$CURRENT_BOUNDARY" != "$SAGEMAKER_BOUNDARY_ARN" ]; then
                if aws iam put-role-permissions-boundary --role-name DDASageMakerExecutionRole \
                    --permissions-boundary "$SAGEMAKER_BOUNDARY_ARN" 2>/dev/null; then
                    echo -e "${GREEN}✓${NC} Set the ${SAGEMAKER_BOUNDARY_NAME} permissions boundary on DDASageMakerExecutionRole"
                else
                    echo -e "${RED}✗ DDASageMakerExecutionRole has no ${SAGEMAKER_BOUNDARY_NAME} permissions boundary, and this identity cannot add it.${NC}"
                    echo "   An administrator adds it once:"
                    echo "   aws iam put-role-permissions-boundary --role-name DDASageMakerExecutionRole --permissions-boundary $SAGEMAKER_BOUNDARY_ARN"
                    exit 1
                fi
            fi
            # The trust policy names the region's Ground Truth account. Update it
            # only when it differs: the installer policy does not allow
            # iam:UpdateAssumeRolePolicy, so after a region change an
            # administrator runs this step.
            CURRENT_TRUST=$(aws iam get-role --role-name DDASageMakerExecutionRole \
                --query 'Role.AssumeRolePolicyDocument' --output json 2>/dev/null || echo "")
            if trust_policies_match "$CURRENT_TRUST" "$TRUST_POLICY"; then
                echo -e "${GREEN}✓${NC} Trust policy is up to date"
            else
                echo "Updating trust policy with region-aware SageMaker account..."
                TEMP_POLICY=$(mktemp)
                printf '%s\n' "$TRUST_POLICY" > "$TEMP_POLICY"
                if aws iam update-assume-role-policy \
                    --role-name DDASageMakerExecutionRole \
                    --policy-document file://"$TEMP_POLICY"; then
                    echo -e "${GREEN}✓${NC} Trust policy updated"
                else
                    echo -e "${RED}✗ Failed to update trust policy${NC} (an administrator can; the installer role cannot)"
                fi
                rm -f "$TEMP_POLICY"
            fi
        else
            echo -e "${RED}✗ Failed to create role. Check IAM permissions.${NC}"
            exit 1
        fi
    fi
    
    # Attach inline policies
    echo "Attaching policies..."
    
    # S3 Policy
    # Scope: DDA-managed buckets follow the committed naming conventions
    # (dda-* prefix for portal-managed buckets); SageMaker's own managed
    # buckets use the sagemaker-* prefix. The first statement is narrowed to
    # the union of dda-* and sagemaker-* at both the bucket and object levels
    # so this execution role can only touch DDA/SageMaker resources, not every
    # bucket in the account. The second statement (sagemaker-* read allowlist)
    # remains unchanged.
    S3_POLICY=$(cat <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "s3:GetObject",
        "s3:PutObject",
        "s3:DeleteObject",
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "s3:GetBucketCors",
        "s3:PutBucketCors"
      ],
      "Resource": [
        "arn:aws:s3:::dda-*",
        "arn:aws:s3:::dda-*/*",
        "arn:aws:s3:::sagemaker-*",
        "arn:aws:s3:::sagemaker-*/*"
      ]
    },
    {
      "Effect": "Allow",
      "Action": [
        "s3:GetObject",
        "s3:ListBucket",
        "s3:GetBucketVersioning",
        "s3:GetBucketLocation"
      ],
      "Resource": [
        "arn:aws:s3:::sagemaker-*",
        "arn:aws:s3:::sagemaker-*/*"
      ]
    }
  ]
}
EOF
)
    
    aws iam put-role-policy \
        --role-name DDASageMakerExecutionRole \
        --policy-name S3Access \
        --policy-document "$S3_POLICY" 2>/dev/null && echo -e "${GREEN}✓${NC} S3 policy attached" || echo -e "${YELLOW}⚠${NC} Could not attach S3 policy"
    # Portal-managed buckets. The portal creates buckets with any name the
    # user picks (Data Management, use case onboarding) and attaches existing
    # ones, tagging each dda-portal:managed=true and enabling ABAC on it, so a
    # training, compilation or labeling job's inputs and outputs can sit in a
    # bucket outside dda-*. The tag condition grants this role those buckets
    # and no other, as DDASageMakerExecutionRole in usecase-account-stack.ts
    # does for a multi-account install. S3 evaluates the condition only on a
    # bucket whose ABAC is enabled.
    MANAGED_BUCKET_POLICY=$(cat <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "PortalManagedBuckets",
      "Effect": "Allow",
      "Action": [
        "s3:GetObject",
        "s3:PutObject",
        "s3:DeleteObject",
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "s3:GetBucketCors",
        "s3:PutBucketCors"
      ],
      "Resource": [
        "arn:aws:s3:::*",
        "arn:aws:s3:::*/*"
      ],
      "Condition": {
        "StringEquals": {
          "aws:ResourceTag/dda-portal:managed": "true"
        }
      }
    }
  ]
}
EOF
)
    aws iam put-role-policy \
        --role-name DDASageMakerExecutionRole \
        --policy-name PortalManagedBucketAccess \
        --policy-document "$MANAGED_BUCKET_POLICY" 2>/dev/null && echo -e "${GREEN}✓${NC} Portal-managed bucket policy attached" || echo -e "${YELLOW}⚠${NC} Could not attach the portal-managed bucket policy"
    
    # CloudWatch Logs Policy
    LOGS_POLICY=$(cat <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "cloudwatch:PutMetricData",
        "logs:CreateLogGroup",
        "logs:CreateLogStream",
        "logs:PutLogEvents",
        "logs:DescribeLogStreams"
      ],
      "Resource": "*"
    }
  ]
}
EOF
)
    
    aws iam put-role-policy \
        --role-name DDASageMakerExecutionRole \
        --policy-name CloudWatchLogs \
        --policy-document "$LOGS_POLICY" 2>/dev/null && echo -e "${GREEN}✓${NC} CloudWatch Logs policy attached" || echo -e "${YELLOW}⚠${NC} Could not attach CloudWatch Logs policy"
    
    # SageMaker Policy
    SAGEMAKER_POLICY=$(cat <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "sagemaker:CreateTrainingJob",
        "sagemaker:DescribeTrainingJob",
        "sagemaker:StopTrainingJob",
        "sagemaker:ListTrainingJobs",
        "sagemaker:CreateCompilationJob",
        "sagemaker:DescribeCompilationJob",
        "sagemaker:StopCompilationJob",
        "sagemaker:ListCompilationJobs",
        "sagemaker:CreateLabelingJob",
        "sagemaker:DescribeLabelingJob",
        "sagemaker:ListLabelingJobs",
        "sagemaker:CreateModel",
        "sagemaker:DescribeModel",
        "sagemaker:DeleteModel",
        "sagemaker:ListModels"
      ],
      "Resource": [
        "arn:aws:sagemaker:*:${CURRENT_ACCOUNT}:training-job/dda-*",
        "arn:aws:sagemaker:*:${CURRENT_ACCOUNT}:compilation-job/dda-*",
        "arn:aws:sagemaker:*:${CURRENT_ACCOUNT}:labeling-job/dda-*",
        "arn:aws:sagemaker:*:${CURRENT_ACCOUNT}:model/dda-*"
      ]
    },
    {
      "Effect": "Allow",
      "Action": [
        "iam:PassRole",
        "iam:GetRole"
      ],
      "Resource": "arn:aws:iam::*:role/DDASageMakerExecutionRole"
    }
  ]
}
EOF
)
    
    aws iam put-role-policy \
        --role-name DDASageMakerExecutionRole \
        --policy-name SageMakerAccess \
        --policy-document "$SAGEMAKER_POLICY" 2>/dev/null && echo -e "${GREEN}✓${NC} SageMaker policy attached" || echo -e "${YELLOW}⚠${NC} Could not attach SageMaker policy"
    
    # PassRole Policy - allows role to be passed to SageMaker service
    PASS_ROLE_POLICY=$(cat <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "iam:PassRole",
      "Resource": "arn:aws:iam::$CURRENT_ACCOUNT:role/DDASageMakerExecutionRole",
      "Condition": {
        "StringEquals": {
          "iam:PassedToService": "sagemaker.amazonaws.com"
        }
      }
    }
  ]
}
EOF
)
    
    aws iam put-role-policy \
        --role-name DDASageMakerExecutionRole \
        --policy-name SageMakerPassRole \
        --policy-document "$PASS_ROLE_POLICY" 2>/dev/null && echo -e "${GREEN}✓${NC} PassRole policy attached" || echo -e "${YELLOW}⚠${NC} Could not attach PassRole policy"
    
    # ECR Policy
    ECR_POLICY=$(cat <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "ecr:GetAuthorizationToken",
        "ecr:BatchCheckLayerAvailability",
        "ecr:GetDownloadUrlForLayer",
        "ecr:BatchGetImage"
      ],
      "Resource": "*"
    }
  ]
}
EOF
)
    
    aws iam put-role-policy \
        --role-name DDASageMakerExecutionRole \
        --policy-name ECRAccess \
        --policy-document "$ECR_POLICY" 2>/dev/null && echo -e "${GREEN}✓${NC} ECR policy attached" || echo -e "${YELLOW}⚠${NC} Could not attach ECR policy"
    
    # Create managed policy for Greengrass devices to access component artifacts
    echo ""
    echo "Creating managed policy for Greengrass devices..."
    
    # AllowBedrockInference: the workflow engine's bedrock_inference nodes invoke
    # Bedrock from the device under the token exchange role. Foundation-model ARNs
    # are account-less; "us."-prefixed model ids route through account inference
    # profiles. Mirrors the live policy update already applied to the account
    # (policy version v3, 2026-08-04).
    GREENGRASS_POLICY=$(cat <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "AllowPortalComponentBucketAccess",
      "Effect": "Allow",
      "Action": [
        "s3:GetObject",
        "s3:GetBucketLocation"
      ],
      "Resource": [
        "arn:aws:s3:::dda-component-*",
        "arn:aws:s3:::dda-component-*/*"
      ]
    },
    {
      "Sid": "AllowDDABucketPatternAccess",
      "Effect": "Allow",
      "Action": [
        "s3:GetObject",
        "s3:GetBucketLocation",
        "s3:HeadObject"
      ],
      "Resource": [
        "arn:aws:s3:::dda-*",
        "arn:aws:s3:::dda-*/*"
      ]
    },
    {
      "Sid": "AllowInferenceResultsUpload",
      "Effect": "Allow",
      "Action": [
        "s3:PutObject",
        "s3:PutObjectTagging",
        "s3:GetObject",
        "s3:GetBucketLocation"
      ],
      "Resource": [
        "arn:aws:s3:::dda-inference-results-*",
        "arn:aws:s3:::dda-inference-results-*/*"
      ]
    },
    {
      "Sid": "AllowEcrAuthToken",
      "Effect": "Allow",
      "Action": [
        "ecr:GetAuthorizationToken"
      ],
      "Resource": "*"
    },
    {
      "Sid": "AllowEcrImagePull",
      "Effect": "Allow",
      "Action": [
        "ecr:BatchGetImage",
        "ecr:GetDownloadUrlForLayer",
        "ecr:BatchCheckLayerAvailability"
      ],
      "Resource": [
        "arn:aws:ecr:*:${CURRENT_ACCOUNT}:repository/dda/*"
      ]
    },
    {
      "Sid": "AllowBedrockInference",
      "Effect": "Allow",
      "Action": ["bedrock:InvokeModel"],
      "Resource": [
        "arn:aws:bedrock:*::foundation-model/*",
        "arn:aws:bedrock:*:${CURRENT_ACCOUNT}:inference-profile/*"
      ]
    }
  ]
}
EOF
)
    
    if aws iam create-policy \
        --policy-name DDAPortalComponentAccessPolicy \
        --policy-document "$GREENGRASS_POLICY" 2>/dev/null; then
        echo -e "${GREEN}✓${NC} Created DDAPortalComponentAccessPolicy managed policy"
    else
        POLICY_EXISTS=$(aws iam get-policy --policy-arn "arn:aws:iam::$(aws sts get-caller-identity --query 'Account' --output text):policy/DDAPortalComponentAccessPolicy" 2>/dev/null || echo "")
        if [ -n "$POLICY_EXISTS" ]; then
            echo -e "${YELLOW}⚠${NC} DDAPortalComponentAccessPolicy already exists"
        else
            echo -e "${RED}✗ Failed to create managed policy. Check IAM permissions.${NC}"
        fi
    fi
    
    # Associate Greengrass service role with this account
    # This is required for Greengrass CreateDeployment to interact with IoT Core
    # (e.g., creating IoT Jobs when deploying to individual things)
    echo ""
    echo "Setting up Greengrass service role..."
    
    # Check if a Greengrass service role is already associated
    EXISTING_GG_ROLE=$(aws greengrassv2 get-service-role-for-account --region "$CURRENT_REGION" 2>/dev/null || echo "")
    
    if echo "$EXISTING_GG_ROLE" | grep -q "roleArn"; then
        echo -e "${GREEN}✓${NC} Greengrass service role already associated"
        echo "  $(echo "$EXISTING_GG_ROLE" | grep -o '"roleArn": "[^"]*"')"
    else
        # Check if the Greengrass_ServiceRole exists
        if aws iam get-role --role-name Greengrass_ServiceRole 2>/dev/null > /dev/null; then
            echo -e "${YELLOW}⚠${NC} Greengrass_ServiceRole exists but is not associated"
        else
            echo "Creating Greengrass_ServiceRole..."
            GG_TRUST_POLICY=$(cat <<GGEOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": {
        "Service": "greengrass.amazonaws.com"
      },
      "Action": "sts:AssumeRole",
      "Condition": {
        "StringEquals": {
          "aws:SourceAccount": "$CURRENT_ACCOUNT"
        }
      }
    }
  ]
}
GGEOF
)
            if aws iam create-role \
                --role-name Greengrass_ServiceRole \
                --assume-role-policy-document "$GG_TRUST_POLICY" 2>/dev/null; then
                echo -e "${GREEN}✓${NC} Created Greengrass_ServiceRole"
            else
                echo -e "${RED}✗ Failed to create Greengrass_ServiceRole${NC}"
            fi
        fi
        
        # Attach the managed policy
        aws iam attach-role-policy \
            --role-name Greengrass_ServiceRole \
            --policy-arn arn:aws:iam::aws:policy/service-role/AWSGreengrassResourceAccessRolePolicy 2>/dev/null \
            && echo -e "${GREEN}✓${NC} Attached AWSGreengrassResourceAccessRolePolicy" \
            || echo -e "${YELLOW}⚠${NC} Policy may already be attached"
        
        # Wait for role propagation
        echo "Waiting for IAM role propagation..."
        sleep 10
        
        # Associate the role with the account
        GG_ROLE_ARN="arn:aws:iam::${CURRENT_ACCOUNT}:role/Greengrass_ServiceRole"
        if aws greengrassv2 associate-service-role-to-account \
            --role-arn "$GG_ROLE_ARN" \
            --region "$CURRENT_REGION" 2>/dev/null; then
            echo -e "${GREEN}✓${NC} Associated Greengrass service role with account in $CURRENT_REGION"
        else
            echo -e "${RED}✗ Failed to associate Greengrass service role${NC}"
            echo "  You may need to do this manually:"
            echo "  aws greengrassv2 associate-service-role-to-account --role-arn $GG_ROLE_ARN --region $CURRENT_REGION"
        fi
    fi
    
    echo ""
    echo -e "${GREEN}=========================================="
    echo "Single-Account Role Created Successfully!"
    echo "==========================================${NC}"
    echo ""
    echo "The following have been created:"
    echo "  • DDASageMakerExecutionRole - for SageMaker training/compilation/labeling"
    echo "  • DDAPortalComponentAccessPolicy - for Greengrass device access to model artifacts (S3) and Docker component images (ECR)"
    echo "  • Greengrass_ServiceRole - for Greengrass to access IoT Core services"
    echo ""
    echo "Next steps:"
    echo "1. Attach the managed policy to your Greengrass device role:"
    echo "   aws iam attach-role-policy \\"
    echo "     --role-name GreengrassV2TokenExchangeRole \\"
    echo "     --policy-arn arn:aws:iam::$(aws sts get-caller-identity --query 'Account' --output text):policy/DDAPortalComponentAccessPolicy"
    echo ""
    echo "2. You can now create UseCases in the Portal."
    echo ""

elif [ "$DEPLOYMENT_TYPE" = "usecase" ]; then
    echo "=========================================="
    echo "UseCase Account Setup (CDK)"
    echo "=========================================="
    echo ""
    echo "This deploys the DDA UseCase Account stack using AWS CDK."
    echo "It creates: IAM cross-account role, SageMaker execution role,"
    echo "Greengrass device policy, and inference results S3 bucket."
    echo ""
    
    # Get Portal Account ID
    read -p "Enter Portal Account ID: " PORTAL_ACCOUNT_ID
    
    if [ -z "$PORTAL_ACCOUNT_ID" ]; then
        echo -e "${RED}✗ Portal Account ID is required${NC}"
        exit 1
    fi
    
    # Generate or get External ID
    # Check for existing config file to reuse external ID on re-deploys
    CURRENT_ACCOUNT=$(aws sts get-caller-identity --query 'Account' --output text)
    EXISTING_CONFIG="usecase-account-${CURRENT_ACCOUNT}-config.txt"
    EXISTING_EXTERNAL_ID=""
    if [ -f "$EXISTING_CONFIG" ]; then
        EXISTING_EXTERNAL_ID=$(grep '^EXTERNAL_ID=' "$EXISTING_CONFIG" | cut -d'=' -f2)
    fi
    
    if [ -n "$EXISTING_EXTERNAL_ID" ]; then
        echo -e "${YELLOW}⚠ Found existing config: $EXISTING_CONFIG${NC}"
        echo -e "${YELLOW}  Existing External ID: ${EXISTING_EXTERNAL_ID:0:8}...${EXISTING_EXTERNAL_ID: -4}${NC}"
        read -p "Reuse existing External ID? (Y/n): " REUSE_ID
        if [ "$REUSE_ID" != "n" ] && [ "$REUSE_ID" != "N" ]; then
            EXTERNAL_ID="$EXISTING_EXTERNAL_ID"
            echo -e "${GREEN}✓ Reusing existing External ID${NC}"
        else
            read -p "Enter new External ID (leave blank to generate one): " EXTERNAL_ID
            if [ -z "$EXTERNAL_ID" ]; then
                EXTERNAL_ID=$(uuidgen 2>/dev/null || python3 -c "import uuid; print(uuid.uuid4())" 2>/dev/null || cat /proc/sys/kernel/random/uuid 2>/dev/null || echo "dda-$(date +%s)")
                echo -e "${BLUE}Generated new External ID: $EXTERNAL_ID${NC}"
                echo -e "${RED}⚠ WARNING: If you already registered this account in the portal, you MUST update the External ID there too!${NC}"
            fi
        fi
    else
        read -p "Enter External ID (leave blank to generate one): " EXTERNAL_ID
        if [ -z "$EXTERNAL_ID" ]; then
            EXTERNAL_ID=$(uuidgen 2>/dev/null || python3 -c "import uuid; print(uuid.uuid4())" 2>/dev/null || cat /proc/sys/kernel/random/uuid 2>/dev/null || echo "dda-$(date +%s)")
            echo -e "${BLUE}Generated External ID: $EXTERNAL_ID${NC}"
        fi
    fi
    
    echo ""
    echo "Deploying UseCase Account stack..."
    echo "Portal Account: $PORTAL_ACCOUNT_ID"
    echo "External ID: ${EXTERNAL_ID:0:8}...${EXTERNAL_ID: -4}"
    echo ""
    
    # Install the CDK app's dependencies (aws-cdk-lib, the project's CDK CLI)
    # from the lockfile, as deploy-infrastructure.sh does: a fresh checkout has
    # no infrastructure/node_modules, and only the single-account steps used to
    # install it. npm ci rebuilds node_modules on every run, so re-runs are safe.
    echo "Installing CDK dependencies..."
    (cd infrastructure && npm ci)

    # Check CDK bootstrap
    BOOTSTRAP_VERSION=$(aws ssm get-parameter --name /cdk-bootstrap/hnb659fds/version --query 'Parameter.Value' --output text 2>/dev/null || echo "0")

    # Build CDK context args
    CDK_CONTEXT="-c portalAccountId=$PORTAL_ACCOUNT_ID -c externalId=$EXTERNAL_ID"
    if [ "$BOOTSTRAP_VERSION" = "0" ] || [ "$BOOTSTRAP_VERSION" -lt 21 ]; then
        echo -e "${YELLOW}⚠ CDK bootstrap is missing or outdated (version: $BOOTSTRAP_VERSION, need: 21+)${NC}"
        require_admin_bootstrap_opt_in usecase
        echo "Running cdk bootstrap..."
        cd infrastructure
        # Bootstrap through this account's own app: a bare `cdk bootstrap`
        # here synthesizes the portal app in cdk.json, which refuses to synth
        # without trustedUseCaseAccountIds (never set in a UseCase account)
        # and without the enforcement context. This names the app deployed
        # below, with the same context, and the account/region explicitly.
        npx cdk bootstrap "aws://${CURRENT_ACCOUNT}/${CURRENT_REGION}" \
            -a "npx ts-node bin/usecase-account-app.ts" \
            $CDK_CONTEXT
        cd ..
    fi
    
    # Build CDK context args
    CDK_CONTEXT="-c portalAccountId=$PORTAL_ACCOUNT_ID -c externalId=$EXTERNAL_ID"
    
    # Deploy the stack
    cd infrastructure
    npx cdk deploy DDAPortalUseCaseAccountStack \
        -a "npx ts-node bin/usecase-account-app.ts" \
        $CDK_CONTEXT \
        --require-approval never
    cd ..
    
    # Get outputs
    CURRENT_ACCOUNT=$(aws sts get-caller-identity --query 'Account' --output text)
    ROLE_ARN="arn:aws:iam::${CURRENT_ACCOUNT}:role/DDAPortalAccessRole"
    
    # Associate Greengrass service role with this account
    # Required for Greengrass CreateDeployment to call IoT Core services
    # (e.g., creating IoT Jobs when deploying to individual things)
    echo ""
    echo "Setting up Greengrass service role..."
    
    EXISTING_GG_ROLE=$(aws greengrassv2 get-service-role-for-account --region "$CURRENT_REGION" 2>/dev/null || echo "")
    
    if echo "$EXISTING_GG_ROLE" | grep -q "roleArn"; then
        echo -e "${GREEN}✓${NC} Greengrass service role already associated"
        echo "  $(echo "$EXISTING_GG_ROLE" | grep -o '"roleArn": "[^"]*"')"
    else
        if aws iam get-role --role-name Greengrass_ServiceRole 2>/dev/null > /dev/null; then
            echo -e "${YELLOW}⚠${NC} Greengrass_ServiceRole exists but is not associated"
        else
            echo "Creating Greengrass_ServiceRole..."
            GG_TRUST_POLICY=$(cat <<GGEOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": {
        "Service": "greengrass.amazonaws.com"
      },
      "Action": "sts:AssumeRole",
      "Condition": {
        "StringEquals": {
          "aws:SourceAccount": "$CURRENT_ACCOUNT"
        }
      }
    }
  ]
}
GGEOF
)
            if aws iam create-role \
                --role-name Greengrass_ServiceRole \
                --assume-role-policy-document "$GG_TRUST_POLICY" 2>/dev/null; then
                echo -e "${GREEN}✓${NC} Created Greengrass_ServiceRole"
            else
                echo -e "${RED}✗ Failed to create Greengrass_ServiceRole${NC}"
            fi
        fi
        
        aws iam attach-role-policy \
            --role-name Greengrass_ServiceRole \
            --policy-arn arn:aws:iam::aws:policy/service-role/AWSGreengrassResourceAccessRolePolicy 2>/dev/null \
            && echo -e "${GREEN}✓${NC} Attached AWSGreengrassResourceAccessRolePolicy" \
            || echo -e "${YELLOW}⚠${NC} Policy may already be attached"
        
        echo "Waiting for IAM role propagation..."
        sleep 10
        
        GG_ROLE_ARN="arn:aws:iam::${CURRENT_ACCOUNT}:role/Greengrass_ServiceRole"
        if aws greengrassv2 associate-service-role-to-account \
            --role-arn "$GG_ROLE_ARN" \
            --region "$CURRENT_REGION" 2>/dev/null; then
            echo -e "${GREEN}✓${NC} Associated Greengrass service role with account in $CURRENT_REGION"
        else
            echo -e "${RED}✗ Failed to associate Greengrass service role${NC}"
            echo "  You may need to do this manually:"
            echo "  aws greengrassv2 associate-service-role-to-account --role-arn $GG_ROLE_ARN --region $CURRENT_REGION"
        fi
    fi
    
    # Save configuration
    CONFIG_FILE="usecase-account-${CURRENT_ACCOUNT}-config.txt"
    cat > "$CONFIG_FILE" << EOF
# DDA Portal - UseCase Account Configuration
# Generated: $(date)
# Deployed via: CDK Stack (DDAPortalUseCaseAccountStack)

PORTAL_ACCOUNT_ID=$PORTAL_ACCOUNT_ID
USECASE_ACCOUNT_ID=$CURRENT_ACCOUNT
ROLE_ARN=$ROLE_ARN
EXTERNAL_ID=$EXTERNAL_ID
SAGEMAKER_ROLE_ARN=arn:aws:iam::${CURRENT_ACCOUNT}:role/DDASageMakerExecutionRole

# Resources created:
# - DDAPortalAccessRole (cross-account access)
# - DDASageMakerExecutionRole (training/compilation)
# - DDAPortalComponentAccessPolicy (Greengrass device access)
# - dda-inference-results-${CURRENT_ACCOUNT} (inference results bucket)
EOF
    
    echo ""
    echo -e "${GREEN}=========================================="
    echo "UseCase Account Stack Deployed Successfully!"
    echo "==========================================${NC}"
    echo ""
    echo "Configuration saved to: $CONFIG_FILE"
    echo ""
    echo "Next steps:"
    echo "1. In the Portal, go to Settings → UseCases"
    echo "2. Click 'Add UseCase' and fill in:"
    echo "   - Account ID: $CURRENT_ACCOUNT"
    echo "   - Role ARN: $ROLE_ARN"
    echo "   - External ID: $EXTERNAL_ID"
    echo "   - SageMaker Role ARN: arn:aws:iam::${CURRENT_ACCOUNT}:role/DDASageMakerExecutionRole"
    echo ""
    
elif [ "$DEPLOYMENT_TYPE" = "data" ]; then
    echo "=========================================="
    echo "Data Account Setup (CDK)"
    echo "=========================================="
    echo ""
    echo "This deploys the DDA Data Account stack using AWS CDK."
    echo "It creates: IAM cross-account role for Portal and UseCase accounts"
    echo "to access S3 buckets for training data storage."
    echo ""
    
    # Get Portal Account ID
    read -p "Enter Portal Account ID: " PORTAL_ACCOUNT_ID
    
    if [ -z "$PORTAL_ACCOUNT_ID" ]; then
        echo -e "${RED}✗ Portal Account ID is required${NC}"
        exit 1
    fi
    
    # Generate or get External ID
    # Check for existing config file to reuse external ID on re-deploys
    CURRENT_ACCOUNT=$(aws sts get-caller-identity --query 'Account' --output text)
    EXISTING_CONFIG="data-account-${CURRENT_ACCOUNT}-config.txt"
    EXISTING_EXTERNAL_ID=""
    if [ -f "$EXISTING_CONFIG" ]; then
        EXISTING_EXTERNAL_ID=$(grep '^EXTERNAL_ID=' "$EXISTING_CONFIG" | cut -d'=' -f2)
    fi
    
    if [ -n "$EXISTING_EXTERNAL_ID" ]; then
        echo -e "${YELLOW}⚠ Found existing config: $EXISTING_CONFIG${NC}"
        echo -e "${YELLOW}  Existing External ID: ${EXISTING_EXTERNAL_ID:0:8}...${EXISTING_EXTERNAL_ID: -4}${NC}"
        read -p "Reuse existing External ID? (Y/n): " REUSE_ID
        if [ "$REUSE_ID" != "n" ] && [ "$REUSE_ID" != "N" ]; then
            EXTERNAL_ID="$EXISTING_EXTERNAL_ID"
            echo -e "${GREEN}✓ Reusing existing External ID${NC}"
        else
            read -p "Enter new External ID (leave blank to generate one): " EXTERNAL_ID
            if [ -z "$EXTERNAL_ID" ]; then
                EXTERNAL_ID=$(uuidgen 2>/dev/null || python3 -c "import uuid; print(uuid.uuid4())" 2>/dev/null || cat /proc/sys/kernel/random/uuid 2>/dev/null || echo "dda-$(date +%s)")
                echo -e "${BLUE}Generated new External ID: $EXTERNAL_ID${NC}"
                echo -e "${RED}⚠ WARNING: If you already registered this account in the portal, you MUST update the External ID there too!${NC}"
            fi
        fi
    else
        read -p "Enter External ID (leave blank to generate one): " EXTERNAL_ID
        if [ -z "$EXTERNAL_ID" ]; then
            EXTERNAL_ID=$(uuidgen 2>/dev/null || python3 -c "import uuid; print(uuid.uuid4())" 2>/dev/null || cat /proc/sys/kernel/random/uuid 2>/dev/null || echo "dda-$(date +%s)")
            echo -e "${BLUE}Generated External ID: $EXTERNAL_ID${NC}"
        fi
    fi
    
    # Optional: data bucket names
    read -p "Enter data bucket names (comma-separated, leave blank for auto-config): " DATA_BUCKETS
    
    echo ""
    echo "Deploying Data Account stack..."
    echo "Portal Account: $PORTAL_ACCOUNT_ID"
    echo "External ID: ${EXTERNAL_ID:0:8}...${EXTERNAL_ID: -4}"
    echo ""
    
    # Install the CDK app's dependencies (aws-cdk-lib, the project's CDK CLI)
    # from the lockfile, as deploy-infrastructure.sh does: a fresh checkout has
    # no infrastructure/node_modules, and only the single-account steps used to
    # install it. npm ci rebuilds node_modules on every run, so re-runs are safe.
    echo "Installing CDK dependencies..."
    (cd infrastructure && npm ci)

    # Build CDK context args
    CDK_CONTEXT="-c portalAccountId=$PORTAL_ACCOUNT_ID -c externalId=$EXTERNAL_ID"
    if [ -n "$DATA_BUCKETS" ]; then
        CDK_CONTEXT="$CDK_CONTEXT -c dataBucketNames=$DATA_BUCKETS"
    fi
    
    # Check CDK bootstrap
    BOOTSTRAP_VERSION=$(aws ssm get-parameter --name /cdk-bootstrap/hnb659fds/version --query 'Parameter.Value' --output text 2>/dev/null || echo "0")
    if [ "$BOOTSTRAP_VERSION" = "0" ] || [ "$BOOTSTRAP_VERSION" -lt 21 ]; then
        echo -e "${YELLOW}⚠ CDK bootstrap is missing or outdated (version: $BOOTSTRAP_VERSION, need: 21+)${NC}"
        require_admin_bootstrap_opt_in data
        echo "Running cdk bootstrap..."
        cd infrastructure
        # Bootstrap through this account's own app (the data app exits 1
        # without its context): a bare `cdk bootstrap` here synthesizes the
        # portal app in cdk.json, which refuses to synth without
        # trustedUseCaseAccountIds (never set in a Data account) and without
        # the enforcement context. This names the app deployed below, with
        # the same context, and the account/region explicitly.
        npx cdk bootstrap "aws://${CURRENT_ACCOUNT}/${CURRENT_REGION}" \
            -a "npx ts-node bin/data-account-app.ts" \
            $CDK_CONTEXT
        cd ..
    fi
    
    # Deploy the stack
    cd infrastructure
    npx cdk deploy DDAPortalDataAccountStack \
        -a "npx ts-node bin/data-account-app.ts" \
        $CDK_CONTEXT \
        --require-approval never
    cd ..
    
    # Get outputs
    CURRENT_ACCOUNT=$(aws sts get-caller-identity --query 'Account' --output text)
    ROLE_ARN="arn:aws:iam::${CURRENT_ACCOUNT}:role/DDAPortalDataAccessRole"
    
    # Save configuration
    CONFIG_FILE="data-account-${CURRENT_ACCOUNT}-config.txt"
    cat > "$CONFIG_FILE" << EOF
# DDA Portal - Data Account Configuration
# Generated: $(date)
# Deployed via: CDK Stack (DDAPortalDataAccountStack)

PORTAL_ACCOUNT_ID=$PORTAL_ACCOUNT_ID
DATA_ACCOUNT_ID=$CURRENT_ACCOUNT
ROLE_ARN=$ROLE_ARN
EXTERNAL_ID=$EXTERNAL_ID
EOF
    
    echo ""
    echo -e "${GREEN}=========================================="
    echo "Data Account Stack Deployed Successfully!"
    echo "==========================================${NC}"
    echo ""
    echo "Configuration saved to: $CONFIG_FILE"
    echo ""
    echo "Next steps:"
    echo "1. In the Portal, go to Settings → Data Accounts"
    echo "2. Click 'Add Data Account' and fill in:"
    echo "   - Account ID: $CURRENT_ACCOUNT"
    echo "   - Role ARN: $ROLE_ARN"
    echo "   - External ID: $EXTERNAL_ID"
    echo ""
fi
