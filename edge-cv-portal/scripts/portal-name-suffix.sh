#!/usr/bin/env bash
#
# The suffix of the portal's account-wide resource names for a portal deploy.
#
# IAM role and instance profile names are unique in an account, and S3 bucket
# names in every account, whatever the region. The portal app creates four
# such names: the role DDAStationProvisioningRole (EdgeCVPortalComputeStack),
# the role and instance profile dda-build-role (EdgeCVPortalBuildFleetStack)
# and the bucket dda-portal-frontend-<account> (EdgeCVPortalFrontendStack). A
# portal deployed in a second region of the same account cannot create them
# again: CloudFormation stops with "already exists". With the CDK context
# value `nameSuffix` (lib/context-helpers.ts nameSuffix) each of the four names
# ends in the suffix. Sourced by the scripts that deploy those stacks
# (deploy-portal.sh, deploy-infrastructure.sh, deploy-frontend.sh,
# infrastructure/deploy_portal_fixes.sh), which ask it for the value:
#
#   1. DDA_NAME_SUFFIX set and non-empty -> that suffix, or no suffix for
#      "none". Refused when the portal deployed in this region uses another
#      one: CloudFormation would replace the four resources, and a running
#      build server would lose its instance profile.
#   2. Otherwise -> the suffix of the portal deployed in this region: the
#      NameSuffix output of EdgeCVPortalComputeStack, no suffix without one
#      (every portal deployed before the suffix existed).
#   3. Otherwise, when this region has no portal yet -> no suffix while the
#      four names are free, and -<region> when one of them is taken (a portal
#      in another region of this account, or what is left of one).
#
# If a lookup fails (credentials, permissions, throttling), the helper fails
# rather than guess: without the suffix a second region fails on create, and a
# wrong one replaces the resources of a deployed portal. A hand-run
# `cdk deploy` or `cdk diff` in a region whose portal uses a suffix must pass
# `-c nameSuffix=<suffix>` itself.
#
# Safe under `set -euo pipefail` and bash 3.2 (macOS).

PORTAL_NAME_SUFFIX_STACK="EdgeCVPortalComputeStack"
PORTAL_NAME_SUFFIX_OUTPUT="NameSuffix"
# The longest suffix (context-helpers.ts NAME_SUFFIX_MAX_LENGTH): it ends the
# 63-character bucket name dda-portal-frontend-<12-digit account><suffix>.
PORTAL_NAME_SUFFIX_MAX_LENGTH=31

# _portal_name_suffix_trim <value> -> the value without leading and trailing
# whitespace. Inner whitespace stays, so that validation refuses it.
_portal_name_suffix_trim() {
  local value="${1:-}"
  value="${value#"${value%%[![:space:]]*}"}"
  value="${value%"${value##*[![:space:]]}"}"
  printf '%s' "$value"
}

# portal_name_suffix_valid <suffix>
#   Succeeds for a suffix context-helpers.ts nameSuffix accepts: a hyphen,
#   then lowercase letters and digits in groups joined by single hyphens, at
#   most PORTAL_NAME_SUFFIX_MAX_LENGTH characters.
portal_name_suffix_valid() {
  local value="${1:-}"
  [ -n "$value" ] || return 1
  [ "${#value}" -le "$PORTAL_NAME_SUFFIX_MAX_LENGTH" ] || return 1
  # Only ASCII lowercase letters, digits and hyphens (spelled out: a range
  # like a-z can match other letters in some locales), so no whitespace or
  # second line can slip past the per-line grep below.
  case "$value" in
    *[!abcdefghijklmnopqrstuvwxyz0123456789-]*) return 1 ;;
  esac
  printf '%s' "$value" | grep -Eq '^-[a-z0-9]+(-[a-z0-9]+)*$'
}

# portal_name_suffix_deployed [region]
#   The suffix of the portal deployed in the region: prints it (nothing for
#   no suffix) and returns 0. Returns 3 when the region has no portal, that
#   is when EdgeCVPortalComputeStack does not exist or its first create never
#   completed (CREATE_FAILED, ROLLBACK_IN_PROGRESS, ROLLBACK_COMPLETE,
#   ROLLBACK_FAILED, REVIEW_IN_PROGRESS: such a stack has no outputs, and the
#   next deploy creates it from scratch). Returns 1 when the stack cannot be
#   read or its output is not a valid suffix.
portal_name_suffix_deployed() {
  local region="${1:-}" err out status rc
  err="$(mktemp "${TMPDIR:-/tmp}/portal-name-suffix.XXXXXX")" || return 1
  status="$(aws cloudformation describe-stacks --stack-name "$PORTAL_NAME_SUFFIX_STACK" \
    ${region:+--region "$region"} \
    --query 'Stacks[0].StackStatus' --output text 2>"$err")" && rc=0 || rc=$?
  if [ "$rc" -ne 0 ]; then
    if grep -q "does not exist" "$err"; then
      rm -f "$err"
      return 3
    fi
    rm -f "$err"
    return 1
  fi
  case "$(printf '%s' "$status" | tr -d '[:space:]')" in
    CREATE_FAILED|ROLLBACK_IN_PROGRESS|ROLLBACK_COMPLETE|ROLLBACK_FAILED|REVIEW_IN_PROGRESS)
      rm -f "$err"
      return 3
      ;;
  esac
  out="$(aws cloudformation describe-stacks --stack-name "$PORTAL_NAME_SUFFIX_STACK" \
    ${region:+--region "$region"} \
    --query "Stacks[0].Outputs[?OutputKey=='$PORTAL_NAME_SUFFIX_OUTPUT'].OutputValue" \
    --output text 2>"$err")" && rc=0 || rc=$?
  rm -f "$err"
  [ "$rc" -eq 0 ] || return 1
  out="$(_portal_name_suffix_trim "$out")"
  case "$out" in
    ""|None) return 0 ;;
  esac
  portal_name_suffix_valid "$out" || return 1
  printf '%s\n' "$out"
}

# _portal_name_in_use <kind> <name> [region] [account]
#   Whether the account-wide name is taken: 0 when it exists (a bucket also
#   when another account owns it), 1 when it is free, 2 when the lookup
#   failed, its error on stderr. <kind> is role, instance-profile or bucket.
#   A bucket is checked with --expected-bucket-owner <account>, as every S3
#   call against a predictable bucket name is: a bucket another account owns
#   then answers 403 rather than looking like ours.
_portal_name_in_use() {
  local kind="$1" name="$2" region="${3:-}" account="${4:-}" err rc
  err="$(mktemp "${TMPDIR:-/tmp}/portal-name-suffix.XXXXXX")" || return 2
  case "$kind" in
    role)
      aws iam get-role --role-name "$name" >/dev/null 2>"$err" && rc=0 || rc=$?
      ;;
    instance-profile)
      aws iam get-instance-profile --instance-profile-name "$name" >/dev/null 2>"$err" && rc=0 || rc=$?
      ;;
    bucket)
      aws s3api head-bucket --bucket "$name" ${account:+--expected-bucket-owner "$account"} \
        ${region:+--region "$region"} >/dev/null 2>"$err" && rc=0 || rc=$?
      ;;
    *)
      rm -f "$err"
      return 2
      ;;
  esac
  if [ "$rc" -eq 0 ]; then
    rm -f "$err"
    return 0
  fi
  if grep -q "NoSuchEntity" "$err" \
      || { [ "$kind" = bucket ] && grep -Eq '\(404\)|Not Found|NoSuchBucket' "$err"; }; then
    rm -f "$err"
    return 1
  fi
  # head-bucket answers 403 for a bucket that another account owns: the
  # name is taken all the same.
  if [ "$kind" = bucket ] && grep -Eq '\(403\)|Forbidden' "$err"; then
    rm -f "$err"
    return 0
  fi
  sed -n '/./{s/^aws: \[ERROR\]: //;p;q;}' "$err" >&2
  rm -f "$err"
  return 2
}

# portal_name_suffix_for_deploy [region] [account]
#   Prints the value to pass as `-c nameSuffix=<suffix>`, or nothing for no
#   suffix. Explains the decision on stderr. Returns 1 when it cannot decide,
#   or when DDA_NAME_SUFFIX is malformed or differs from the deployed suffix.
#   [account] names the frontend bucket; without it the helper asks sts.
portal_name_suffix_for_deploy() {
  local region="${1:-}" account="${2:-}"
  local requested deployed="" state=0 wanted
  requested="$(_portal_name_suffix_trim "${DDA_NAME_SUFFIX:-}")"

  deployed="$(portal_name_suffix_deployed "$region")" || state=$?

  if [ -n "$requested" ]; then
    if [ "$requested" = "none" ]; then
      wanted=""
    elif portal_name_suffix_valid "$requested"; then
      wanted="$requested"
    else
      echo "❌ DDA_NAME_SUFFIX=$requested is not a name suffix: a hyphen followed by lowercase letters, digits and single hyphens, at most $PORTAL_NAME_SUFFIX_MAX_LENGTH characters (for example -${region:-us-west-2}), or none." >&2
      return 1
    fi
    if [ "$state" -eq 0 ] && [ "$deployed" != "$wanted" ]; then
      echo "❌ DDA_NAME_SUFFIX=$requested, but the portal deployed in ${region:-this region} uses ${deployed:-no suffix} (the $PORTAL_NAME_SUFFIX_OUTPUT output of $PORTAL_NAME_SUFFIX_STACK)." >&2
      echo "   Changing it would replace DDAStationProvisioningRole${deployed}, the dda-build-role${deployed} role and instance profile and the dda-portal-frontend-<account>${deployed} bucket." >&2
      echo "   Unset DDA_NAME_SUFFIX to keep ${deployed:-no suffix}, and re-run." >&2
      return 1
    fi
    if [ "$state" -eq 1 ]; then
      echo "⚠️  Could not read the name suffix of the portal deployed in ${region:-this region} (aws cloudformation describe-stacks --stack-name $PORTAL_NAME_SUFFIX_STACK failed); using DDA_NAME_SUFFIX as given." >&2
    fi
    echo "Name suffix: ${wanted:-none} (DDA_NAME_SUFFIX=$requested)" >&2
    [ -z "$wanted" ] || printf '%s\n' "$wanted"
    return 0
  fi

  case "$state" in
    0)
      if [ -n "$deployed" ]; then
        echo "Name suffix: keeping the deployed value $deployed (the $PORTAL_NAME_SUFFIX_OUTPUT output of $PORTAL_NAME_SUFFIX_STACK)." >&2
        printf '%s\n' "$deployed"
      else
        echo "Name suffix: none (the portal deployed in ${region:-this region} has none)." >&2
      fi
      return 0
      ;;
    3) : ;;
    *)
      echo "❌ Could not read the name suffix of the portal deployed in ${region:-this region} (aws cloudformation describe-stacks --stack-name $PORTAL_NAME_SUFFIX_STACK failed)." >&2
      echo "   Set DDA_NAME_SUFFIX=<suffix> (or =none) explicitly and re-run." >&2
      return 1
      ;;
  esac

  # A first deploy in this region: use a suffix only when the account-wide
  # names are taken.
  if [ -z "$region" ]; then
    echo "❌ No region to name the portal's account-wide resources after. Set DDA_NAME_SUFFIX=<suffix> (or =none) explicitly and re-run." >&2
    return 1
  fi
  if [ -z "$account" ]; then
    account="$(aws sts get-caller-identity --query Account --output text 2>/dev/null || true)"
  fi
  if ! printf '%s' "$account" | grep -Eq '^[0-9]{12}$'; then
    echo "❌ Could not resolve the AWS account to check the portal's account-wide names (aws sts get-caller-identity). Set DDA_NAME_SUFFIX=<suffix> (or =none) explicitly and re-run." >&2
    return 1
  fi
  local entry kind name taken="" unknown="" rc
  for entry in "role DDAStationProvisioningRole" "role dda-build-role" \
               "instance-profile dda-build-role" "bucket dda-portal-frontend-$account"; do
    kind="${entry%% *}"
    name="${entry#* }"
    _portal_name_in_use "$kind" "$name" "$region" "$account" && rc=0 || rc=$?
    case "$rc" in
      0) taken="$kind $name"; break ;;
      1) : ;;
      *) unknown="${unknown:+$unknown, }$kind $name" ;;
    esac
  done
  if [ -n "$taken" ]; then
    echo "Name suffix: -$region (the $taken already exists in account $account, so this region's portal names its account-wide resources DDAStationProvisioningRole-$region, dda-build-role-$region and dda-portal-frontend-$account-$region)." >&2
    printf '%s\n' "-$region"
    return 0
  fi
  if [ -n "$unknown" ]; then
    echo "❌ Could not check whether the portal's account-wide names are free in account $account ($unknown)." >&2
    echo "   Set DDA_NAME_SUFFIX=-$region when another region of this account already has a portal, or DDA_NAME_SUFFIX=none when this is the first, and re-run." >&2
    return 1
  fi
  echo "Name suffix: none (the portal's account-wide names are free in account $account)." >&2
  return 0
}
