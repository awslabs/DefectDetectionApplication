"""
Tests for the server-side preparation of the shared IoT policies of Station
Quick Setup (backend/functions/iot_policies.py; quick-setup-iot-thing-policy,
phase 1).

* a missing Thing_Policy is created with the Greengrass installer's document
  plus the Shadow_Statement, and a missing TES_Certificate_Policy with the
  installer's document for the account's role alias;
* an existing Thing_Policy without the Shadow_Statement gets a new default
  version that keeps every statement and appends the Shadow_Statement; at five
  versions the oldest non-default one goes first;
* a Thing_Policy that already grants HTTPS shadow access, and an existing
  TES_Certificate_Policy, are left unchanged;
* a version written concurrently gets one re-read and retry;
* SHADOW_STATEMENT and the predicate are the ones setup_station.sh's helper
  (station_install/iot_policy_shadow_statement.py) uses.

IoT is moto-backed (policies and versions); functions/ is on sys.path through
the tests conftest.
"""
import importlib.util
import json
import pathlib
import time

import pytest
from botocore.exceptions import ClientError

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
STATION_HELPER = REPO_ROOT / "station_install" / "iot_policy_shadow_statement.py"

ACCOUNT_ID = "123456789012"
REGION = "us-west-2"


def _station_helper():
    spec = importlib.util.spec_from_file_location("iot_policy_shadow_statement", STATION_HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def iot():
    from moto import mock_aws
    import boto3
    with mock_aws():
        yield boto3.client("iot", region_name=REGION)


@pytest.fixture
def iot_policies():
    import iot_policies as module
    return module


def _document(iot, name):
    return json.loads(iot.get_policy(policyName=name)["policyDocument"])


def _versions(iot, name):
    return iot.list_policy_versions(policyName=name)["policyVersions"]


# ---------------------------------------------------------------------------
# Pure checks
# ---------------------------------------------------------------------------

def test_shadow_statement_is_the_station_helpers(iot_policies):
    helper = _station_helper()
    assert iot_policies.SHADOW_STATEMENT == helper.SHADOW_STATEMENT
    assert iot_policies.SHADOW_ACTIONS == helper.REQUIRED_ACTIONS


@pytest.mark.parametrize("statement", [
    {"Effect": "Allow", "Action": ["iot:GetThingShadow", "iot:UpdateThingShadow",
                                   "iot:DeleteThingShadow"], "Resource": "arn:aws:iot:*:*:thing/*"},
    {"Effect": "Allow", "Action": "iot:*", "Resource": "*"},
    {"Effect": "Allow", "Action": "*", "Resource": ["arn:aws:iot:us-west-2:1:thing/*"]},
    # Policy variables resolve on MQTT only: no HTTPS grant.
    {"Effect": "Allow", "Action": ["iot:GetThingShadow", "iot:UpdateThingShadow",
                                   "iot:DeleteThingShadow"],
     "Resource": "arn:aws:iot:*:*:thing/${iot:Connection.Thing.ThingName}"},
    {"Effect": "Deny", "Action": "iot:*", "Resource": "*"},
    {"Effect": "Allow", "Action": ["iot:GetThingShadow"], "Resource": "*"},
    {"Effect": "Allow", "Action": ["iot:Publish"], "Resource": ["*"]},
])
def test_shadow_predicate_matches_the_station_helper(iot_policies, statement):
    helper = _station_helper()
    document = {"Version": "2012-10-17", "Statement": [statement]}
    assert iot_policies.has_shadow_statement(document) == helper.has_https_shadow_statement(document)
    assert iot_policies.with_shadow_statement(document) == helper.augment(document)


def test_tes_certificate_policy_names_the_role_alias(iot_policies):
    document = iot_policies.tes_certificate_policy_document(REGION, ACCOUNT_ID)
    assert document["Statement"] == {
        "Effect": "Allow",
        "Action": "iot:AssumeRoleWithCertificate",
        "Resource": f"arn:aws:iot:{REGION}:{ACCOUNT_ID}:rolealias/GreengrassCoreTokenExchangeRoleAlias",
    }
    assert iot_policies.TES_CERTIFICATE_POLICY_NAME == (
        "GreengrassTESCertificatePolicyGreengrassCoreTokenExchangeRoleAlias")


# ---------------------------------------------------------------------------
# prepare, moto-backed
# ---------------------------------------------------------------------------

def test_missing_policies_are_created(iot, iot_policies):
    outcome = iot_policies.prepare(iot, REGION, ACCOUNT_ID)

    assert outcome == {"thing_policy": "created", "tes_certificate_policy": "created"}
    thing = _document(iot, iot_policies.THING_POLICY_NAME)
    assert thing["Statement"] == (iot_policies.INSTALLER_THING_POLICY_DOCUMENT["Statement"]
                                  + [iot_policies.SHADOW_STATEMENT])
    assert _document(iot, iot_policies.TES_CERTIFICATE_POLICY_NAME) == (
        iot_policies.tes_certificate_policy_document(REGION, ACCOUNT_ID))


def test_installer_policy_gets_the_shadow_statement_as_a_new_default_version(iot, iot_policies):
    iot.create_policy(policyName=iot_policies.THING_POLICY_NAME,
                      policyDocument=json.dumps(iot_policies.INSTALLER_THING_POLICY_DOCUMENT))

    outcome = iot_policies.prepare(iot, REGION, ACCOUNT_ID)

    assert outcome["thing_policy"] == "updated"
    versions = _versions(iot, iot_policies.THING_POLICY_NAME)
    assert len(versions) == 2
    thing = _document(iot, iot_policies.THING_POLICY_NAME)
    assert thing["Statement"][:-1] == iot_policies.INSTALLER_THING_POLICY_DOCUMENT["Statement"]
    assert thing["Statement"][-1] == iot_policies.SHADOW_STATEMENT


def test_hand_edited_policy_keeps_every_statement_in_order(iot, iot_policies):
    hand_edited = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": "iot:Connect",
         "Resource": "arn:aws:iot:*:*:client/${iot:Connection.Thing.ThingName}"},
        {"Sid": "VariableScopedShadow", "Effect": "Allow",
         "Action": ["iot:GetThingShadow", "iot:UpdateThingShadow", "iot:DeleteThingShadow"],
         "Resource": "arn:aws:iot:*:*:thing/${iot:Connection.Thing.ThingName}"},
    ]}
    iot.create_policy(policyName=iot_policies.THING_POLICY_NAME,
                      policyDocument=json.dumps(hand_edited))

    iot_policies.prepare(iot, REGION, ACCOUNT_ID)

    thing = _document(iot, iot_policies.THING_POLICY_NAME)
    assert thing["Statement"] == hand_edited["Statement"] + [iot_policies.SHADOW_STATEMENT]


def test_prepared_policies_are_left_unchanged(iot, iot_policies):
    iot_policies.prepare(iot, REGION, ACCOUNT_ID)
    before = _versions(iot, iot_policies.THING_POLICY_NAME)

    outcome = iot_policies.prepare(iot, REGION, ACCOUNT_ID)

    assert outcome == {"thing_policy": "unchanged", "tes_certificate_policy": "unchanged"}
    assert _versions(iot, iot_policies.THING_POLICY_NAME) == before


def test_existing_tes_certificate_policy_is_left_as_it_is(iot, iot_policies):
    custom = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": "iot:AssumeRoleWithCertificate", "Resource": "*"}]}
    iot.create_policy(policyName=iot_policies.TES_CERTIFICATE_POLICY_NAME,
                      policyDocument=json.dumps(custom))

    outcome = iot_policies.prepare(iot, REGION, ACCOUNT_ID)

    assert outcome["tes_certificate_policy"] == "unchanged"
    assert _document(iot, iot_policies.TES_CERTIFICATE_POLICY_NAME) == custom


def test_five_versions_lose_the_oldest_non_default_one(iot, iot_policies):
    name = iot_policies.THING_POLICY_NAME
    iot.create_policy(policyName=name,
                      policyDocument=json.dumps(iot_policies.INSTALLER_THING_POLICY_DOCUMENT))
    for _ in range(4):
        time.sleep(0.01)
        iot.create_policy_version(policyName=name, setAsDefault=True,
                                  policyDocument=json.dumps(iot_policies.INSTALLER_THING_POLICY_DOCUMENT))
    assert len(_versions(iot, name)) == 5
    oldest = min(_versions(iot, name), key=lambda v: v["createDate"])["versionId"]

    outcome = iot_policies.prepare(iot, REGION, ACCOUNT_ID)

    assert outcome["thing_policy"] == "updated"
    versions = _versions(iot, name)
    assert len(versions) == 5
    assert oldest not in {v["versionId"] for v in versions}
    assert iot_policies.has_shadow_statement(_document(iot, name))


class _RacingIot:
    """moto IoT whose first create_policy_version fails as if a concurrent
    exchange had just written one (and had added the statement)."""

    def __init__(self, real, iot_policies):
        self.real = real
        self.iot_policies = iot_policies
        self.raced = False

    def create_policy_version(self, **kwargs):
        if not self.raced:
            self.raced = True
            self.real.create_policy_version(**kwargs)
            raise ClientError({"Error": {"Code": "VersionConflictException",
                                         "Message": "conflict"}}, "CreatePolicyVersion")
        return self.real.create_policy_version(**kwargs)

    def __getattr__(self, name):
        return getattr(self.real, name)


def test_a_concurrent_version_write_gets_one_reread(iot, iot_policies):
    iot.create_policy(policyName=iot_policies.THING_POLICY_NAME,
                      policyDocument=json.dumps(iot_policies.INSTALLER_THING_POLICY_DOCUMENT))
    racing = _RacingIot(iot, iot_policies)

    outcome = iot_policies.prepare(racing, REGION, ACCOUNT_ID)

    # The re-read finds the statement the other exchange wrote.
    assert racing.raced and outcome["thing_policy"] == "unchanged"
    assert len(_versions(iot, iot_policies.THING_POLICY_NAME)) == 2


class _FailingIot:
    def __init__(self, code):
        self.code = code

    def get_policy(self, **kwargs):
        raise ClientError({"Error": {"Code": self.code, "Message": self.code}}, "GetPolicy")


@pytest.mark.parametrize("code", ["AccessDeniedException", "ThrottlingException"])
def test_other_errors_are_raised(iot_policies, code):
    with pytest.raises(ClientError):
        iot_policies.prepare(_FailingIot(code), REGION, ACCOUNT_ID)
