"""PUT /devices/{id}: the use case of a device record (devices.update_device_flags).

A device record names the device's use case. The route updates a record that
names the request's use case. It changes a record that names another use case
only for a caller who holds node-designer:manage in both use cases. A device
without a record gets one in a use case whose account holds the device's AWS
IoT thing. A record that changed between the route's read and its write is
left as it is.

Harness: the established devices.py pattern (test_device_delete): the module
is imported inside the moto-backed ``aws_stack`` session fixture, and DynamoDB
is moto. A use case here has an AWS account of its own unless a test puts two
into one. ``assume_cross_account_role`` and ``create_boto3_client`` are
replaced by fakes that hand out an IoT client for the account of the use
case's role, with the things the test put into that account.

Every case runs with registry enforcement on and off.
"""
import json
import sys
import uuid

import pytest
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError

REGION = "us-east-1"


def _client_error(code, operation):
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


@pytest.fixture(scope="module")
def devices(aws_stack):
    """devices.py imported inside the moto mock (module-level boto3
    resources)."""
    for module_name in ("devices", "deployments", "workflow_guards"):
        sys.modules.pop(module_name, None)
    import devices
    return devices


class FakeIot:
    """The AWS IoT client of one account: the things the test put there."""

    def __init__(self, env, account_id):
        self._env = env
        self._account_id = account_id

    def describe_thing(self, thingName):
        self._env.lookups.append((self._account_id, thingName))
        if self._env.lookup_error is not None:
            raise self._env.lookup_error
        if thingName not in self._env.things[self._account_id]:
            raise _client_error("ResourceNotFoundException", "DescribeThing")
        return {"thingName": thingName}


class Env:
    def __init__(self, devices, aws_stack):
        self.devices = devices
        self.tables = aws_stack.tables
        self.things = {}
        self.lookups = []
        self.lookup_error = None
        self._account_numbers = iter(range(1, 100))

    # ---- the fakes installed on the module
    def assume_role(self, role_arn, external_id, session_name=None):
        return {"account_id": role_arn.split(":")[4]}

    def client_factory(self, service, credentials=None, region=None):
        assert service == "iot", service
        assert region == REGION, region
        return FakeIot(self, credentials["account_id"])

    # ---- setup
    def usecase(self, account_id=None):
        """A use case, in a new account or in the given one."""
        usecase_id = f"uc-{uuid.uuid4().hex[:8]}"
        if account_id is None:
            account_id = f"{next(self._account_numbers):012d}"
            self.things[account_id] = set()
        self.tables.usecases.put_item(Item={
            "usecase_id": usecase_id, "name": "Device record test",
            "account_id": account_id, "region": REGION,
            "cross_account_role_arn":
                f"arn:aws:iam::{account_id}:role/DDAPortalAccessRole",
            "external_id": "ext-id"})
        return usecase_id, account_id

    def user(self, global_role="Viewer", **usecase_roles):
        """A user with a role in the registry, and roles in use cases."""
        user_id = f"user-{uuid.uuid4().hex[:8]}"
        for scope, role in {"global": global_role, **usecase_roles}.items():
            self.tables.user_roles.put_item(Item={
                "user_id": user_id, "usecase_id": scope, "role": role,
                "status": "enabled", "username": user_id,
                "email": f"{user_id}@example.com", "assigned_at": 0,
                "assigned_by": "test_device_record_update"})
        return {"user_id": user_id, "email": f"{user_id}@example.com",
                "username": user_id, "role": global_role}

    def device(self, *accounts, record=None):
        """A device name, with its thing in the given accounts and, with
        ``record``, its device record."""
        name = f"station-{uuid.uuid4().hex[:8]}"
        for account_id in accounts:
            self.things[account_id].add(name)
        if record is not None:
            self.tables.devices.put_item(Item={"device_id": name, **record})
        return name

    # ---- act and observe
    def put(self, device_id, user, body=None, query=None):
        event = {
            "httpMethod": "PUT", "resource": "/devices/{id}",
            "path": f"/devices/{device_id}",
            "pathParameters": {"id": device_id},
            "queryStringParameters": query,
            "body": json.dumps(body or {}),
            "requestContext": {"authorizer": {"claims": {
                "sub": user["user_id"], "email": user["email"],
                "cognito:username": user["username"],
                "custom:role": user["role"]}}},
        }
        response = self.devices.handler(event, None)
        return response["statusCode"], json.loads(response["body"])

    def record(self, device_id):
        return self.tables.devices.get_item(
            Key={"device_id": device_id}).get("Item")

    def audit_entries(self, device_id, result):
        return self.tables.audit_log.scan(
            FilterExpression=Attr("resource_id").eq(device_id)
            & Attr("action").eq("update_device_flags")
            & Attr("result").eq(result))["Items"]


@pytest.fixture(params=["true", "false"], ids=["registry-on", "registry-off"])
def env(request, devices, aws_stack, monkeypatch):
    monkeypatch.setenv("PORTAL_REGISTRY_ENFORCED", request.param)
    environment = Env(devices, aws_stack)
    monkeypatch.setattr(devices, "assume_cross_account_role",
                        environment.assume_role)
    monkeypatch.setattr(devices, "create_boto3_client",
                        environment.client_factory)
    return environment


RECORD = {"target_architecture": "arm64_jp6", "test_device": False,
          "updated_by": "quick-setup", "updated_at": 1}


# ---------------------------------------------------------------------------
# A device with a record
# ---------------------------------------------------------------------------

def test_record_in_the_request_use_case_is_updated(env):
    uc, account = env.usecase()
    name = env.device(account, record={"usecase_id": uc, **RECORD})
    admin = env.user(**{uc: "UseCaseAdmin"})

    status, body = env.put(name, admin, {"usecase_id": uc, "test_device": True})

    assert status == 200, body
    assert body == {"device_id": name, "usecase_id": uc, "test_device": True,
                    "target_architecture": "arm64_jp6"}
    record = env.record(name)
    assert record["usecase_id"] == uc
    assert record["test_device"] is True
    assert record["updated_by"] == admin["user_id"]
    # A recorded device needs no lookup in the account.
    assert env.lookups == []


@pytest.mark.parametrize("where", ["body", "query"])
@pytest.mark.parametrize("thing_in_request_account", [True, False])
def test_record_in_another_use_case_is_kept_without_the_role_there(
        env, where, thing_in_request_account):
    uc_a, account_a = env.usecase()
    uc_b, account_b = env.usecase()
    accounts = [account_a] + ([account_b] if thing_in_request_account else [])
    before = {"usecase_id": uc_a, **RECORD}
    name = env.device(*accounts, record=before)
    caller = env.user(**{uc_b: "UseCaseAdmin"})

    if where == "body":
        status, body = env.put(name, caller,
                               {"usecase_id": uc_b, "test_device": True})
    else:
        status, body = env.put(name, caller, {"test_device": True},
                               query={"usecase_id": uc_b})

    assert status == 403, body
    assert env.record(name) == {"device_id": name, **before}
    [denied] = env.audit_entries(name, "denied")
    assert denied["user_id"] == caller["user_id"]
    assert denied["details"]["usecase_id"] == uc_b
    assert denied["details"]["recorded_usecase_id"] == uc_a
    assert env.audit_entries(name, "success") == []


def test_record_stays_where_use_cases_share_an_account(env):
    uc_a, account = env.usecase()
    uc_b, _ = env.usecase(account)
    name = env.device(account)
    admin_a = env.user(**{uc_a: "UseCaseAdmin"})
    admin_b = env.user(**{uc_b: "UseCaseAdmin"})

    status, body = env.put(name, admin_a, {"usecase_id": uc_a,
                                           "target_architecture": "arm64_jp6"})
    assert status == 200, body

    status, body = env.put(name, admin_b, {"usecase_id": uc_b,
                                           "target_architecture": "x86_64"})

    assert status == 403, body
    record = env.record(name)
    assert record["usecase_id"] == uc_a
    assert record["target_architecture"] == "arm64_jp6"
    assert record["updated_by"] == admin_a["user_id"]


def test_record_changes_use_case_with_the_role_in_both(env):
    uc_a, account_a = env.usecase()
    uc_b, _ = env.usecase()
    name = env.device(account_a, record={"usecase_id": uc_a, **RECORD})
    caller = env.user(**{uc_a: "UseCaseAdmin", uc_b: "UseCaseAdmin"})

    status, body = env.put(name, caller, {"usecase_id": uc_b,
                                          "target_architecture": "arm64_jp7"})

    assert status == 200, body
    assert body["usecase_id"] == uc_b
    record = env.record(name)
    assert record["usecase_id"] == uc_b
    assert record["target_architecture"] == "arm64_jp7"
    assert record["test_device"] is False
    [entry] = env.audit_entries(name, "success")
    assert entry["details"]["usecase_id"] == uc_b
    assert entry["details"]["previous_usecase_id"] == uc_a
    assert env.lookups == []


def test_portal_admin_changes_the_use_case_of_a_record(env):
    uc_a, account_a = env.usecase()
    uc_b, _ = env.usecase()
    name = env.device(account_a, record={"usecase_id": uc_a, **RECORD})

    status, body = env.put(name, env.user("PortalAdmin"),
                           {"usecase_id": uc_b, "test_device": True})

    assert status == 200, body
    assert env.record(name)["usecase_id"] == uc_b


def test_role_in_the_recorded_use_case_alone_does_not_change_it(env):
    uc_a, account_a = env.usecase()
    uc_b, _ = env.usecase()
    before = {"usecase_id": uc_a, **RECORD}
    name = env.device(account_a, record=before)
    caller = env.user(**{uc_a: "UseCaseAdmin"})

    status, body = env.put(name, caller, {"usecase_id": uc_b, "test_device": True})

    assert status == 403, body
    assert env.record(name) == {"device_id": name, **before}


# ---------------------------------------------------------------------------
# A device without a record
# ---------------------------------------------------------------------------

def test_device_without_a_record_gets_one_where_the_account_holds_it(env):
    uc, account = env.usecase()
    name = env.device(account)
    admin = env.user(**{uc: "UseCaseAdmin"})

    status, body = env.put(name, admin, {"usecase_id": uc,
                                         "target_architecture": "x86_64"})

    assert status == 200, body
    assert body == {"device_id": name, "usecase_id": uc, "test_device": False,
                    "target_architecture": "x86_64"}
    record = env.record(name)
    assert record["usecase_id"] == uc
    assert record["target_architecture"] == "x86_64"
    assert env.lookups == [(account, name)]


def test_device_without_a_record_gets_none_where_the_account_does_not_hold_it(env):
    _, account_a = env.usecase()
    uc_b, account_b = env.usecase()
    name = env.device(account_a)
    caller = env.user(**{uc_b: "UseCaseAdmin"})

    status, body = env.put(name, caller, {"usecase_id": uc_b, "test_device": True})

    assert status == 404, body
    assert env.record(name) is None
    assert env.lookups == [(account_b, name)]
    assert env.audit_entries(name, "success") == []


@pytest.mark.parametrize("held", [True, False])
def test_record_without_a_use_case_is_treated_as_no_record(env, held):
    uc, account = env.usecase()
    before = {"target_architecture": "arm64_jp5"}
    name = env.device(*([account] if held else []), record=before)
    admin = env.user(**{uc: "UseCaseAdmin"})

    status, body = env.put(name, admin, {"usecase_id": uc, "test_device": True})

    if held:
        assert status == 200, body
        record = env.record(name)
        assert record["usecase_id"] == uc
        assert record["target_architecture"] == "arm64_jp5"
        assert record["test_device"] is True
    else:
        assert status == 404, body
        assert env.record(name) == {"device_id": name, **before}


def test_lookup_that_fails_is_answered_502_and_writes_nothing(env):
    uc, account = env.usecase()
    name = env.device(account)
    env.lookup_error = _client_error("AccessDeniedException", "DescribeThing")

    status, body = env.put(name, env.user(**{uc: "UseCaseAdmin"}),
                           {"usecase_id": uc, "test_device": True})

    assert status == 502, body
    assert env.record(name) is None


def test_use_case_that_does_not_exist_is_answered_404(env):
    name = f"station-{uuid.uuid4().hex[:8]}"

    status, body = env.put(name, env.user("PortalAdmin"),
                           {"usecase_id": f"uc-{uuid.uuid4().hex[:8]}",
                            "test_device": True})

    assert status == 404, body
    assert body == {"error": "Use case not found"}
    assert env.record(name) is None


def test_id_that_is_no_thing_name_is_answered_404_without_a_lookup(env):
    uc, _ = env.usecase()

    status, body = env.put("not a thing name", env.user(**{uc: "UseCaseAdmin"}),
                           {"usecase_id": uc, "test_device": True})

    assert status == 404, body
    assert env.lookups == []
    assert env.record("not a thing name") is None


# ---------------------------------------------------------------------------
# A record that changes between the read and the write
# ---------------------------------------------------------------------------

class _TableWithWriterAfterRead:
    """The Devices table, with another writer acting right after a read."""

    def __init__(self, table, writer):
        self._table = table
        self._writer = writer

    def __getattr__(self, name):
        return getattr(self._table, name)

    def get_item(self, **kwargs):
        response = self._table.get_item(**kwargs)
        writer, self._writer = self._writer, None
        if writer is not None:
            writer()
        return response


@pytest.mark.parametrize("recorded", [False, True], ids=["no-record", "record"])
def test_record_that_changes_during_the_update_is_answered_409(
        env, monkeypatch, recorded):
    uc, account = env.usecase()
    other, _ = env.usecase()
    name = env.device(
        account, record={"usecase_id": uc, **RECORD} if recorded else None)
    after = {"device_id": name, "usecase_id": other,
             "target_architecture": "x86_64"}
    devices_table_name = env.tables.devices.name
    real_table = env.devices.dynamodb.Table

    def table(table_name):
        real = real_table(table_name)
        if table_name != devices_table_name:
            return real
        return _TableWithWriterAfterRead(
            real, lambda: env.tables.devices.put_item(Item=after))

    monkeypatch.setattr(env.devices.dynamodb, "Table", table)

    status, body = env.put(name, env.user(**{uc: "UseCaseAdmin"}),
                           {"usecase_id": uc, "test_device": True})

    assert status == 409, body
    assert env.record(name) == after
