"""
Data Account list: the fields GET /data-accounts returns, by role.

Every authenticated user may list the registered Data Accounts. A
PortalAdmin gets each record as stored. A caller of any other role gets
the display fields of each record: data_account_id, name, description,
region, status, created_at, updated_at, last_tested_at and the status of
the last connection test. role_arn, external_id and every other attribute
of a record are in the PortalAdmin response only.

These tests cover:

1. Every role other than PortalAdmin gets exactly the display fields.
2. A PortalAdmin gets each record as stored.
3. The role is the caller's Effective_Role: with PORTAL_REGISTRY_ENFORCED
   on it is read from the Portal_Identity registry, not from the token's
   custom:role claim.
4. A registry that cannot be read answers 500 and returns no record.
5. The count and the order are the same for every role.

Runs against the shared moto stack from conftest.py. The module fixture
sets os.environ['DATA_ACCOUNTS_TABLE'] for the re-import and puts the
previous value back at teardown.

Run from edge-cv-portal/backend:
    python -m pytest tests/test_data_accounts_list.py -q -p no:cacheprovider
"""
import json
import os
import sys
import uuid
from types import SimpleNamespace

import pytest

from conftest import REGION


DATA_ACCOUNTS_TABLE_NAME = "test-data-accounts-list"

OTHER_ROLES = ["Viewer", "Operator", "DataScientist", "UseCaseAdmin",
               "DataLabeler"]

# Made-up records. The account ids are the ones AWS documentation uses in
# its examples.
ACCOUNT_A = "111122223333"
ACCOUNT_B = "444455556666"
ACCOUNT_C = "777788889999"


def role_arn(account_id):
    return f"arn:aws:iam::{account_id}:role/DDAPortalDataAccessRole"


EXTERNAL_IDS = {
    ACCOUNT_A: "made-up-external-id-a",
    ACCOUNT_B: "made-up-external-id-b",
    ACCOUNT_C: "made-up-external-id-c",
}

# A: tested, and the test succeeded.
RECORD_A = {
    "data_account_id": ACCOUNT_A,
    "name": "Made-up data account A",
    "description": "The oldest record",
    "role_arn": role_arn(ACCOUNT_A),
    "external_id": EXTERNAL_IDS[ACCOUNT_A],
    "region": "us-east-1",
    "status": "active",
    "created_at": 1000,
    "created_by": "made-up-admin-a",
    "updated_at": 1500,
    "tags": {"team": "made-up-team"},
    "connection_test": {
        "status": "success",
        "message": "Successfully connected to Data Account",
    },
    "last_tested_at": 1600,
}

# B: tested, and the test failed with texts that name the role.
RECORD_B = {
    "data_account_id": ACCOUNT_B,
    "name": "Made-up data account B",
    "description": "The record in the middle",
    "role_arn": role_arn(ACCOUNT_B),
    "external_id": EXTERNAL_IDS[ACCOUNT_B],
    "region": "us-west-2",
    "status": "active",
    "created_at": 2000,
    "created_by": "made-up-admin-b",
    "updated_at": 2500,
    "tags": {},
    "connection_test": {
        "status": "failed",
        "error": "Access denied. Check role ARN and external ID.",
        "details": ("The caller is not authorized to perform: sts:AssumeRole "
                    f"on resource: {role_arn(ACCOUNT_B)}"),
    },
    "last_tested_at": 2600,
}

# C: never tested.
RECORD_C = {
    "data_account_id": ACCOUNT_C,
    "name": "Made-up data account C",
    "description": "",
    "role_arn": role_arn(ACCOUNT_C),
    "external_id": EXTERNAL_IDS[ACCOUNT_C],
    "region": "eu-west-1",
    "status": "active",
    "created_at": 3000,
    "created_by": "made-up-admin-c",
    "updated_at": 3000,
    "tags": {},
}

# The list is sorted by created_at, newest first.
STORED_NEWEST_FIRST = [RECORD_C, RECORD_B, RECORD_A]

DISPLAY_NEWEST_FIRST = [
    {
        "data_account_id": ACCOUNT_C,
        "name": "Made-up data account C",
        "description": "",
        "region": "eu-west-1",
        "status": "active",
        "created_at": 3000,
        "updated_at": 3000,
    },
    {
        "data_account_id": ACCOUNT_B,
        "name": "Made-up data account B",
        "description": "The record in the middle",
        "region": "us-west-2",
        "status": "active",
        "created_at": 2000,
        "updated_at": 2500,
        "connection_test": {"status": "failed"},
        "last_tested_at": 2600,
    },
    {
        "data_account_id": ACCOUNT_A,
        "name": "Made-up data account A",
        "description": "The oldest record",
        "region": "us-east-1",
        "status": "active",
        "created_at": 1000,
        "updated_at": 1500,
        "connection_test": {"status": "success"},
        "last_tested_at": 1600,
    },
]


@pytest.fixture(scope="module")
def accounts_env(aws_stack):
    """The Data Accounts table with the three records, and a freshly
    imported data_accounts module inside moto (conftest re-import
    pattern) bound to DATA_ACCOUNTS_TABLE_NAME."""
    import boto3

    previous = os.environ.get("DATA_ACCOUNTS_TABLE")
    os.environ["DATA_ACCOUNTS_TABLE"] = DATA_ACCOUNTS_TABLE_NAME

    client = boto3.client("dynamodb", region_name=REGION)
    client.create_table(
        TableName=DATA_ACCOUNTS_TABLE_NAME,
        KeySchema=[{"AttributeName": "data_account_id", "KeyType": "HASH"}],
        AttributeDefinitions=[
            {"AttributeName": "data_account_id", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    table = boto3.resource("dynamodb", region_name=REGION).Table(
        DATA_ACCOUNTS_TABLE_NAME)
    for record in (RECORD_A, RECORD_B, RECORD_C):
        table.put_item(Item=record)

    sys.modules.pop("data_accounts", None)
    import data_accounts
    import shared_utils

    try:
        yield SimpleNamespace(
            data_accounts=data_accounts,
            shared=shared_utils,
            registry=aws_stack.tables.user_roles,
        )
    finally:
        # The next module that needs data_accounts imports it again.
        sys.modules.pop("data_accounts", None)
        if previous is None:
            os.environ.pop("DATA_ACCOUNTS_TABLE", None)
        else:
            os.environ["DATA_ACCOUNTS_TABLE"] = previous


@pytest.fixture
def enforcement_on(accounts_env, monkeypatch):
    monkeypatch.setenv(accounts_env.shared.PORTAL_REGISTRY_ENFORCED_ENV,
                       "true")


def make_user(role):
    user_id = f"user-{uuid.uuid4()}"
    return {"user_id": user_id, "email": f"{user_id}@example.com",
            "username": user_id, "role": role}


def list_response(accounts_env, user):
    """GET /data-accounts as `user`: the handler's response."""
    event = {
        "httpMethod": "GET",
        "resource": "/data-accounts",
        "path": "/data-accounts",
        "pathParameters": None,
        "body": None,
        "requestContext": {
            "authorizer": {
                "claims": {
                    "sub": user["user_id"],
                    "email": user["email"],
                    "cognito:username": user["username"],
                    "custom:role": user["role"],
                }
            }
        },
    }
    return accounts_env.data_accounts.handler(event, None)


def list_accounts(accounts_env, user):
    response = list_response(accounts_env, user)
    return response["statusCode"], json.loads(response["body"])


def connection_values():
    """Every role ARN and external id of the three records."""
    return ([record["role_arn"] for record in STORED_NEWEST_FIRST]
            + list(EXTERNAL_IDS.values()))


# ===========================================================================
# 1. Roles other than PortalAdmin: the display fields
# ===========================================================================

class TestListForOtherRoles:

    @pytest.mark.parametrize("role", OTHER_ROLES)
    def test_each_record_has_exactly_the_display_fields(self, accounts_env,
                                                        role):
        status, payload = list_accounts(accounts_env, make_user(role))

        assert status == 200
        assert payload["data_accounts"] == DISPLAY_NEWEST_FIRST

    @pytest.mark.parametrize("role", OTHER_ROLES)
    def test_response_holds_no_role_arn_and_no_external_id(self,
                                                           accounts_env,
                                                           role):
        """Neither value is anywhere in the response body, the texts of
        the connection test included."""
        response = list_response(accounts_env, make_user(role))

        assert response["statusCode"] == 200
        for value in connection_values():
            assert value not in response["body"]

    @pytest.mark.parametrize("role", OTHER_ROLES)
    def test_connection_test_is_its_status(self, accounts_env, role):
        """The status of the last connection test is returned without the
        test's message, error and details; a record that was never tested
        has no connection_test."""
        _, payload = list_accounts(accounts_env, make_user(role))

        tests = {account["data_account_id"]: account.get("connection_test")
                 for account in payload["data_accounts"]}
        assert tests == {
            ACCOUNT_A: {"status": "success"},
            ACCOUNT_B: {"status": "failed"},
            ACCOUNT_C: None,
        }


# ===========================================================================
# 2. PortalAdmin: each record as stored
# ===========================================================================

class TestListForPortalAdmin:

    def test_each_record_is_returned_as_stored(self, accounts_env):
        status, payload = list_accounts(accounts_env,
                                        make_user("PortalAdmin"))

        assert status == 200
        assert payload["data_accounts"] == STORED_NEWEST_FIRST


# ===========================================================================
# 3. The role is the Effective_Role
# ===========================================================================

class TestRoleResolution:

    def test_claim_without_registry_row_gets_the_display_fields(
            self, accounts_env, enforcement_on):
        """With enforcement on, a custom:role claim of PortalAdmin with no
        Portal_Identity row is not the PortalAdmin role."""
        status, payload = list_accounts(accounts_env,
                                        make_user("PortalAdmin"))

        assert status == 200
        assert payload["data_accounts"] == DISPLAY_NEWEST_FIRST

    def test_registry_portal_admin_gets_the_stored_records(
            self, accounts_env, enforcement_on):
        """With enforcement on, a global PortalAdmin row in the registry is
        the PortalAdmin role, whatever the claim says."""
        user = make_user("Viewer")
        accounts_env.registry.put_item(Item={
            "user_id": user["user_id"], "usecase_id": "global",
            "role": "PortalAdmin", "status": "enabled",
            "assigned_by": "test", "assigned_at": 1,
        })

        status, payload = list_accounts(accounts_env, user)

        assert status == 200
        assert payload["data_accounts"] == STORED_NEWEST_FIRST

    def test_unreadable_registry_answers_500_without_records(
            self, accounts_env, enforcement_on, monkeypatch):
        """A registry that cannot be read is an error of the request, and
        is not taken for a role."""
        def unavailable(*_args, **_kwargs):
            raise accounts_env.shared.RegistryUnavailable("registry is down")

        monkeypatch.setattr(accounts_env.shared.rbac_manager,
                            "is_portal_admin", unavailable)

        response = list_response(accounts_env, make_user("PortalAdmin"))

        assert response["statusCode"] == 500
        assert "data_accounts" not in json.loads(response["body"])
        for value in connection_values():
            assert value not in response["body"]


# ===========================================================================
# 4. Count and order
# ===========================================================================

class TestCountAndOrder:

    @pytest.mark.parametrize("role", OTHER_ROLES + ["PortalAdmin"])
    def test_count_and_order_are_the_same_for_every_role(self, accounts_env,
                                                         role):
        _, payload = list_accounts(accounts_env, make_user(role))

        assert payload["count"] == 3
        assert [account["data_account_id"]
                for account in payload["data_accounts"]] == [
                    ACCOUNT_C, ACCOUNT_B, ACCOUNT_A]
