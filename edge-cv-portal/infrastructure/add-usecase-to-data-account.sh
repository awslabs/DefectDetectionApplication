#!/bin/bash
set -e

# Script to add a new UseCase Account to Data Account S3 bucket policy
# This allows incremental onboarding without redeploying the CDK stack

echo "=========================================="
echo "Add UseCase Account to Data Account"
echo "=========================================="
echo ""

# Get Data Account ID
read -p "Enter Data Account ID: " DATA_ACCOUNT_ID

# Get UseCase Account ID to add
read -p "Enter UseCase Account ID to add: " USECASE_ACCOUNT_ID

# Get bucket name(s)
read -p "Enter S3 bucket name(s) in Data Account (comma-separated): " BUCKET_NAMES

# Convert comma-separated buckets to array
IFS=',' read -ra BUCKETS <<< "$BUCKET_NAMES"

echo ""
echo "Configuration:"
echo "  Data Account: $DATA_ACCOUNT_ID"
echo "  UseCase Account: $USECASE_ACCOUNT_ID"
echo "  Buckets: ${BUCKETS[@]}"
echo ""
read -p "Continue? (y/n): " CONFIRM

if [ "$CONFIRM" != "y" ]; then
    echo "Aborted."
    exit 0
fi

# Function to update bucket policy
update_bucket_policy() {
    local BUCKET=$1
    
    echo ""
    echo "Updating bucket policy for: $BUCKET"
    
    # Get current bucket policy.
    #
    # The read ends with an error both for a bucket that has no policy and
    # for a read that failed. Only the first, which the CLI reports as
    # "(NoSuchBucketPolicy)", means that there is no policy to keep. Any
    # other failed read stops the script here. Taken for "no policy", it led
    # to a new policy of one statement that replaced the bucket's own.
    #
    # AWS_CLI_ERROR_FORMAT=legacy asks for that wording on this one call.
    # AWS CLI 2.34 and later word an error as cli_error_format in the config
    # file or that variable in the environment says, and with json, yaml,
    # text or table the code has no brackets: a bucket without a policy
    # would stop the script. An older CLI does not read the variable and
    # words the error with the brackets.
    local POLICY_ERROR_FILE POLICY_ERROR
    POLICY_ERROR_FILE=$(mktemp)
    if CURRENT_POLICY=$(AWS_CLI_ERROR_FORMAT=legacy aws s3api get-bucket-policy --bucket "$BUCKET" --query Policy --output text 2>"$POLICY_ERROR_FILE"); then
        rm -f "$POLICY_ERROR_FILE"
        # A policy is never empty, so an empty answer is no proof that the
        # bucket has none.
        if [ -z "$CURRENT_POLICY" ]; then
            echo ""
            echo "✗ Could not read the bucket policy of $BUCKET: aws s3api get-bucket-policy gave an empty answer."
            echo "  Its policy was not changed, and no bucket after it in the list was processed."
            exit 1
        fi
    else
        POLICY_ERROR=$(cat "$POLICY_ERROR_FILE")
        rm -f "$POLICY_ERROR_FILE"
        if [[ "$POLICY_ERROR" != *"(NoSuchBucketPolicy)"* ]]; then
            echo "$POLICY_ERROR" >&2
            echo ""
            echo "✗ Could not read the bucket policy of $BUCKET (aws s3api get-bucket-policy failed, see its error above)."
            echo "  Its policy was not changed, and no bucket after it in the list was processed."
            exit 1
        fi
        CURRENT_POLICY=""
    fi
    
    if [ -z "$CURRENT_POLICY" ]; then
        echo "No existing policy found. Creating new policy..."
        
        # Create new policy
        NEW_POLICY=$(cat <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "AllowUseCaseAccountAccess",
      "Effect": "Allow",
      "Principal": {
        "AWS": "arn:aws:iam::${USECASE_ACCOUNT_ID}:role/DDASageMakerExecutionRole"
      },
      "Action": [
        "s3:GetObject",
        "s3:GetObjectVersion",
        "s3:GetObjectTagging",
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "s3:PutObject",
        "s3:PutObjectTagging"
      ],
      "Resource": [
        "arn:aws:s3:::${BUCKET}",
        "arn:aws:s3:::${BUCKET}/*"
      ]
    }
  ]
}
EOF
)
    else
        echo "Existing policy found. Updating..."
        
        # Parse existing policy and add new account
        NEW_POLICY=$(echo "$CURRENT_POLICY" | jq --arg account "$USECASE_ACCOUNT_ID" '
          .Statement[] |= 
          if .Sid == "AllowUseCaseAccountAccess" then
            .Principal.AWS |= 
            if type == "string" then
              [., "arn:aws:iam::\($account):role/DDASageMakerExecutionRole"] | unique
            else
              . + ["arn:aws:iam::\($account):role/DDASageMakerExecutionRole"] | unique
            end
          else
            .
          end
        ')
        
        # If statement doesn't exist, add it
        if ! echo "$CURRENT_POLICY" | jq -e '.Statement[] | select(.Sid == "AllowUseCaseAccountAccess")' > /dev/null; then
            NEW_POLICY=$(echo "$CURRENT_POLICY" | jq --arg account "$USECASE_ACCOUNT_ID" --arg bucket "$BUCKET" '
              .Statement += [{
                "Sid": "AllowUseCaseAccountAccess",
                "Effect": "Allow",
                "Principal": {
                  "AWS": "arn:aws:iam::\($account):role/DDASageMakerExecutionRole"
                },
                "Action": [
                  "s3:GetObject",
                  "s3:GetObjectVersion",
                  "s3:GetObjectTagging",
                  "s3:ListBucket",
                  "s3:GetBucketLocation",
                  "s3:PutObject",
                  "s3:PutObjectTagging"
                ],
                "Resource": [
                  "arn:aws:s3:::\($bucket)",
                  "arn:aws:s3:::\($bucket)/*"
                ]
              }]
            ')
        fi
    fi
    
    # Apply the policy
    echo "$NEW_POLICY" > /tmp/bucket-policy.json
    aws s3api put-bucket-policy --bucket "$BUCKET" --policy file:///tmp/bucket-policy.json
    rm /tmp/bucket-policy.json
    
    echo "✓ Bucket policy updated for $BUCKET"
}

# Update policy for each bucket
for BUCKET in "${BUCKETS[@]}"; do
    # Trim whitespace
    BUCKET=$(echo "$BUCKET" | xargs)
    update_bucket_policy "$BUCKET"
done

echo ""
echo "=========================================="
echo "✓ UseCase Account Added Successfully"
echo "=========================================="
echo ""
echo "UseCase Account $USECASE_ACCOUNT_ID now has access to:"
for BUCKET in "${BUCKETS[@]}"; do
    BUCKET=$(echo "$BUCKET" | xargs)
    echo "  - s3://$BUCKET"
done
echo ""
echo "Next steps:"
echo "1. Onboard the usecase in the DDA Portal"
echo "2. Configure the usecase to use Data Account buckets"
echo ""
