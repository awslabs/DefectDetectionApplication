#!/usr/bin/env bash
#
# Portal_Identity enforcement value for a portal deploy
# (portal-jwt-role-privilege-escalation, design Decision 4).
#
# Sourced by the scripts that deploy portal stacks: deploy-infrastructure.sh,
# deploy-frontend.sh (its ComputeStack redeploy),
# infrastructure/deploy_portal_fixes.sh and infrastructure/deploy-auth.sh.
#
# PORTAL_REGISTRY_ENFORCED reaches every portal handler's Lambda environment
# through the CDK context value `portalRegistryEnforced`, which the CDK
# resolves default-OFF (lib/context-helpers.ts). A deploy that omits it
# therefore switches enforcement off for every stack it touches, which is how
# a routine deploy turned production enforcement off on 2026-09-26. Each
# deploy script now asks this helper for the value to pass:
#
#   1. PORTAL_REGISTRY_ENFORCED set and non-empty -> that value, unchanged
#      (the CDK normalizes it; anything but 1/true/yes/on/enabled means off).
#      This is how an operator changes it: =true turns enforcement on, =false
#      turns it off.
#   2. Otherwise -> the value the deployed portal handlers carry now: 'true'
#      when any EdgeCVPortal* handler has it on (a mixed state is the
#      signature of this very bug, so it resolves to on), 'false' when they
#      all have it off.
#   3. Otherwise, when no handler carries a value and a portal is deployed in
#      the region (EdgeCVPortalComputeStack exists and its first create
#      completed) -> 'false'. Such a portal was deployed before the value
#      existed and resolves roles as it always did; its registry has to be
#      backfilled before enforcement is turned on.
#   4. Otherwise -> no value: the region has no portal yet. The deploy scripts
#      deploy such a new install with enforcement on (they pass 'true'). Its
#      first PortalAdmin is created with a registry row (README.md, 3.2), so
#      nothing has to be backfilled.
#
# If the deployed state cannot be read (credentials, permissions, throttling),
# the helper fails rather than guess: guessing "off" is the bug, and guessing
# "on" would deny every user of a portal whose registry is not backfilled.
#
# Safe under `set -euo pipefail` and bash 3.2 (macOS).

# The stack whose completed first create marks a region as holding a portal.
PORTAL_REGISTRY_COMPUTE_STACK="EdgeCVPortalComputeStack"

# The CLI truthy set, identical to context-helpers.portalRegistryEnforced and
# shared_utils._ENFORCEMENT_TRUE_VALUES.
_portal_registry_value_is_on() {
  case "$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
    1|true|yes|on|enabled) return 0 ;;
    *) return 1 ;;
  esac
}

# portal_registry_deployed_values [region]
#   The PORTAL_REGISTRY_ENFORCED values the deployed EdgeCVPortal* handlers
#   carry, one per line. Succeeds with no output when none is deployed;
#   fails when the lookup itself fails.
portal_registry_deployed_values() {
  local query out
  query="Functions[?starts_with(FunctionName, 'EdgeCVPortal')].Environment.Variables.PORTAL_REGISTRY_ENFORCED"
  if [ -n "${1:-}" ]; then
    out=$(aws lambda list-functions --region "$1" --query "$query" --output text) || return 1
  else
    out=$(aws lambda list-functions --query "$query" --output text) || return 1
  fi
  printf '%s\n' "$out" | tr '\t' '\n' | sed -e '/^[[:space:]]*$/d' -e '/^None$/d'
}

# portal_registry_region_has_portal [region]
#   Returns 0 when a portal is deployed in the region and 3 when none is:
#   EdgeCVPortalComputeStack does not exist, or its first create never
#   completed (CREATE_FAILED, ROLLBACK_IN_PROGRESS, ROLLBACK_COMPLETE,
#   ROLLBACK_FAILED, REVIEW_IN_PROGRESS), the rule of
#   scripts/portal-name-suffix.sh. Returns 1 when the stack cannot be read.
portal_registry_region_has_portal() {
  local region="${1:-}" err status rc
  err="$(mktemp "${TMPDIR:-/tmp}/portal-registry.XXXXXX")" || return 1
  status="$(aws cloudformation describe-stacks --stack-name "$PORTAL_REGISTRY_COMPUTE_STACK" \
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
  rm -f "$err"
  case "$(printf '%s' "$status" | tr -d '[:space:]')" in
    CREATE_FAILED|ROLLBACK_IN_PROGRESS|ROLLBACK_COMPLETE|ROLLBACK_FAILED|REVIEW_IN_PROGRESS)
      return 3
      ;;
  esac
  return 0
}

# portal_registry_enforced_for_deploy [region]
#   Prints the value to pass as `-c portalRegistryEnforced=<value>`, or
#   nothing for a new install (no portal in the region yet), which the deploy
#   scripts deploy with enforcement on. Explains the decision on stderr.
#   Returns 1 when the deployed state is needed but cannot be read.
portal_registry_enforced_for_deploy() {
  local region="${1:-}" requested="${PORTAL_REGISTRY_ENFORCED:-}"
  local values="" value on=0 off=0 deployed=""

  if values=$(portal_registry_deployed_values "$region"); then
    while IFS= read -r value; do
      [ -z "$value" ] && continue
      if _portal_registry_value_is_on "$value"; then
        on=$((on + 1))
      else
        off=$((off + 1))
      fi
    done <<< "$values"
    if [ "$on" -gt 0 ]; then
      deployed=true
    elif [ "$off" -gt 0 ]; then
      deployed=false
    fi
  elif [ -z "$requested" ]; then
    echo "❌ Could not read the deployed Portal_Identity enforcement value (aws lambda list-functions failed)." >&2
    echo "   Set PORTAL_REGISTRY_ENFORCED=true or PORTAL_REGISTRY_ENFORCED=false explicitly and re-run." >&2
    return 1
  fi

  if [ -n "$requested" ]; then
    local wanted=false
    _portal_registry_value_is_on "$requested" && wanted=true
    echo "🔐 Portal_Identity enforcement requested: PORTAL_REGISTRY_ENFORCED=$requested" >&2
    if [ -n "$deployed" ] && [ "$deployed" != "$wanted" ]; then
      echo "   This changes enforcement from '$deployed' (deployed now) to '$wanted'." >&2
    fi
    printf '%s\n' "$requested"
    return 0
  fi

  if [ -z "$deployed" ]; then
    # No handler carries a value: either this region has no portal yet, or
    # its portal was deployed before the value existed.
    local state=0
    portal_registry_region_has_portal "$region" || state=$?
    case "$state" in
      3)
        echo "🔐 Portal_Identity enforcement: no portal is deployed in this region yet; a new install starts with enforcement on." >&2
        echo "   Its first PortalAdmin needs a row in the dda-portal-user-roles table (README.md, 3.2 Create Portal Admin User)." >&2
        return 0
        ;;
      0)
        echo "🔐 Portal_Identity enforcement: the deployed portal's handlers carry no enforcement value; keeping enforcement off." >&2
        echo "   Set PORTAL_REGISTRY_ENFORCED=true to turn it on, after the role of each account in the plan of backfill_portal_registry.py has been reviewed and the plan applied (ADMIN_GUIDE.md, \"Backfilling the registry\")." >&2
        printf 'false\n'
        return 0
        ;;
      *)
        echo "❌ Could not read whether a portal is deployed in this region (aws cloudformation describe-stacks failed)." >&2
        echo "   Set PORTAL_REGISTRY_ENFORCED=true or PORTAL_REGISTRY_ENFORCED=false explicitly and re-run." >&2
        return 1
        ;;
    esac
  fi

  echo "🔐 Portal_Identity enforcement: keeping the deployed value '$deployed' ($on handler(s) on, $off off)." >&2
  echo "   Set PORTAL_REGISTRY_ENFORCED=true or =false to change it." >&2
  printf '%s\n' "$deployed"
}
