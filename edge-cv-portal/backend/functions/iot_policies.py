"""Server-side preparation of the shared IoT policies for Station Quick Setup
(quick-setup-iot-thing-policy, phase 1).

Every Greengrass core device certificate in an account and region carries two
IoT policies that the Greengrass installer (``--provision true``) creates when
they are missing:

- the Thing_Policy ``GreengrassV2IoTThingPolicy`` (setup_station.sh passes
  ``--thing-policy-name``), whose installer document grants MQTT and
  ``greengrass:*`` only;
- the TES_Certificate_Policy ``GreengrassTESCertificatePolicy<role alias>``,
  which lets a certificate call ``iot:AssumeRoleWithCertificate`` on the token
  exchange role alias.

aws.greengrass.ShadowManager syncs the portal's named shadows over the IoT data
plane on HTTPS, authorized by the certificate's IoT policy, so the Thing_Policy
also needs the Shadow_Statement (``ShadowManagerHttpsDataPlaneSync``, no
policy variables). setup_station.sh adds it on a manual install. Under Quick
Setup the station could not: its session lacks ``iot:GetPolicyVersion``, so the
check ended inconclusive and shadow sync failed with 403 (camera sync, user
accounts, camera bindings, model status). And the policy write it needed would
let any setup token rewrite what every device in the account may do.

So the quick_setup Lambda prepares both policies itself, in the Preparation
Session it already uses for the token exchange role
(session_policy.build_tes_preparation_policy); those credentials never leave
the Lambda, and the station's own session holds no IoT policy write.

The documents are the installer's, so a device set up through Quick Setup gets
the same policies as a device installed by hand; the Thing_Policy gets the
Shadow_Statement that setup_station.sh appends. ``SHADOW_STATEMENT`` and the
predicate below mirror station_install/iot_policy_shadow_statement.py, and a
test parses both so they cannot drift.
"""
import copy
import json
import logging

from botocore.exceptions import ClientError

from token_exchange_role import TES_ROLE_ALIAS_NAME, tes_role_alias_arn

logger = logging.getLogger(__name__)

# The name setup_station.sh passes to the installer (--thing-policy-name).
THING_POLICY_NAME = "GreengrassV2IoTThingPolicy"

# The installer names its certificate policy with this prefix followed by the
# role alias name (aws-greengrass-nucleus DeviceProvisioningHelper).
TES_CERTIFICATE_POLICY_NAME = "GreengrassTESCertificatePolicy" + TES_ROLE_ALIAS_NAME

# The installer's default Thing_Policy document (aws-greengrass-nucleus
# DeviceProvisioningHelper), as read back from an account the installer
# provisioned.
INSTALLER_THING_POLICY_DOCUMENT = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Action": [
                "iot:Connect",
                "iot:Publish",
                "iot:Subscribe",
                "iot:Receive",
                "greengrass:*",
            ],
            "Resource": "*",
        }
    ],
}

# The statement setup_station.sh appends (iot_policy_shadow_statement.py).
SHADOW_STATEMENT = {
    "Sid": "ShadowManagerHttpsDataPlaneSync",
    "Effect": "Allow",
    "Action": [
        "iot:GetThingShadow",
        "iot:UpdateThingShadow",
        "iot:DeleteThingShadow",
    ],
    "Resource": "arn:aws:iot:*:*:thing/*",
}

SHADOW_ACTIONS = frozenset(SHADOW_STATEMENT["Action"])

# IoT keeps at most five versions of a policy.
MAX_POLICY_VERSIONS = 5

_NOT_FOUND = ("ResourceNotFoundException",)
_ALREADY_EXISTS = ("ResourceAlreadyExistsException",)
# A concurrent exchange created a version between the read and the write.
_VERSION_RACE = ("VersionsLimitExceededException", "VersionConflictException")


def thing_policy_arn(region, account_id):
    return f"arn:aws:iot:{region}:{account_id}:policy/{THING_POLICY_NAME}"


def tes_certificate_policy_arn(region, account_id):
    return f"arn:aws:iot:{region}:{account_id}:policy/{TES_CERTIFICATE_POLICY_NAME}"


def tes_certificate_policy_document(region, account_id):
    """The installer's TES_Certificate_Policy document for the account's
    token exchange role alias."""
    return {
        "Version": "2012-10-17",
        "Statement": {
            "Effect": "Allow",
            "Action": "iot:AssumeRoleWithCertificate",
            "Resource": tes_role_alias_arn(region, account_id),
        },
    }


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _https_compatible_resource(resource):
    """A string without policy variables that is ``*`` or an IoT ARN ending in
    ``thing/*`` (policy variables resolve on MQTT connections only)."""
    if not isinstance(resource, str) or "${" in resource:
        return False
    return resource == "*" or (
        resource.startswith("arn:aws:iot:") and resource.split(":")[-1] == "thing/*")


def statement_grants_https_shadow(statement):
    """An Allow statement covering the three shadow actions on at least one
    HTTPS-compatible resource."""
    if not isinstance(statement, dict) or statement.get("Effect") != "Allow":
        return False
    actions = _as_list(statement.get("Action"))
    for required in SHADOW_ACTIONS:
        if not any(entry in (required, "iot:*", "*") for entry in actions):
            return False
    return any(_https_compatible_resource(r) for r in _as_list(statement.get("Resource")))


def has_shadow_statement(document):
    return any(statement_grants_https_shadow(s)
               for s in _as_list(document.get("Statement")))


def with_shadow_statement(document):
    """A copy of ``document`` with ``Statement`` as a list and, unless a
    statement already grants HTTPS shadow access, the Shadow_Statement
    appended. Every existing statement is kept, in order."""
    result = copy.deepcopy(document)
    result["Statement"] = _as_list(result.get("Statement"))
    if not has_shadow_statement(result):
        result["Statement"].append(copy.deepcopy(SHADOW_STATEMENT))
    return result


def _error_code(exc):
    return exc.response.get("Error", {}).get("Code", "")


def _prune_oldest_version(iot):
    """Delete the oldest non-default version when the policy has five."""
    versions = iot.list_policy_versions(policyName=THING_POLICY_NAME).get("policyVersions", [])
    if len(versions) < MAX_POLICY_VERSIONS:
        return
    candidates = [v for v in versions if not v.get("isDefaultVersion")]
    if not candidates:
        return
    oldest = min(candidates, key=lambda v: v.get("createDate") or 0)
    iot.delete_policy_version(policyName=THING_POLICY_NAME,
                              policyVersionId=oldest["versionId"])


def _ensure_thing_policy(iot):
    """Create the Thing_Policy with the installer document plus the
    Shadow_Statement, or add the Shadow_Statement to its default version.

    Returns 'created', 'updated' or 'unchanged'. A concurrent exchange that
    wins a create or a version write gets one re-read and retry."""
    for attempt in range(2):
        last = attempt == 1
        try:
            default_version = iot.get_policy(policyName=THING_POLICY_NAME)["defaultVersionId"]
        except ClientError as exc:
            if _error_code(exc) not in _NOT_FOUND:
                raise
            try:
                iot.create_policy(
                    policyName=THING_POLICY_NAME,
                    policyDocument=json.dumps(
                        with_shadow_statement(INSTALLER_THING_POLICY_DOCUMENT)),
                )
                return "created"
            except ClientError as create_exc:
                if _error_code(create_exc) in _ALREADY_EXISTS and not last:
                    continue
                raise
        document = json.loads(iot.get_policy_version(
            policyName=THING_POLICY_NAME, policyVersionId=default_version)["policyDocument"])
        if has_shadow_statement(document):
            return "unchanged"
        try:
            _prune_oldest_version(iot)
            iot.create_policy_version(
                policyName=THING_POLICY_NAME,
                policyDocument=json.dumps(with_shadow_statement(document)),
                setAsDefault=True,
            )
            return "updated"
        except ClientError as exc:
            if _error_code(exc) in _VERSION_RACE and not last:
                continue
            raise
    raise RuntimeError("unreachable")  # pragma: no cover


def _ensure_tes_certificate_policy(iot, region, account_id):
    """Create the TES_Certificate_Policy when it is missing. An existing one
    is left as it is, as the installer does. Returns 'created' or
    'unchanged'."""
    try:
        iot.get_policy(policyName=TES_CERTIFICATE_POLICY_NAME)
        return "unchanged"
    except ClientError as exc:
        if _error_code(exc) not in _NOT_FOUND:
            raise
    try:
        iot.create_policy(
            policyName=TES_CERTIFICATE_POLICY_NAME,
            policyDocument=json.dumps(tes_certificate_policy_document(region, account_id)),
        )
        return "created"
    except ClientError as exc:
        if _error_code(exc) in _ALREADY_EXISTS:
            return "unchanged"
        raise


def prepare(iot, region, account_id):
    """Prepare both shared IoT policies for one Quick Setup exchange.

    Args:
        iot: IoT client for the use case account and region, from the
            Preparation Session.
        region: The use case region (IoT policies are regional).
        account_id: The use case account id.

    Returns:
        ``{"thing_policy": ..., "tes_certificate_policy": ...}``, each
        'created', 'updated' or 'unchanged'.

    Raises:
        botocore ClientError for any failure. Every step is idempotent, so
        the station can retry the exchange.
    """
    outcome = {
        "thing_policy": _ensure_thing_policy(iot),
        "tes_certificate_policy": _ensure_tes_certificate_policy(iot, region, account_id),
    }
    logger.info("IoT policies prepared in %s: %s", region, outcome)
    return outcome
