"""
The use case under which the deploy-time binding context serves a target
device's Camera_Registry entries (functions/deployments.py,
GET /deployments?view=binding-context).

The route checks workflow:deploy in the use case the request names, which
is the workflow's. The registry entries of each target device are then
served under the use case the Portal records for that device: its
Devices-table record first, its registry items second. A target recorded in
another use case is served only to a caller who holds workflow:deploy in
that use case too; otherwise the request is answered 403
DEVICE_NOT_IN_USECASE and carries no registry entry. A target with no
recorded use case is served as before.

Each case runs with PORTAL_REGISTRY_ENFORCED off and on, through the real
handler and role resolution on the moto-backed stack from conftest.py.
"""
import json
import sys
import uuid

import boto3
import pytest

from conftest import REGION
from test_camera_binding_context import BindingEnv, camera_node

REGISTRY_TABLE = "test-camera-registry-binding-device-usecase"


@pytest.fixture(scope="module")
def binding_stack(aws_stack):
    import os
    client = boto3.client("dynamodb", region_name=REGION)
    client.create_table(
        TableName=REGISTRY_TABLE,
        KeySchema=[{"AttributeName": "device_id", "KeyType": "HASH"},
                   {"AttributeName": "sk", "KeyType": "RANGE"}],
        AttributeDefinitions=[
            {"AttributeName": "device_id", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    os.environ["CAMERA_REGISTRY_TABLE"] = REGISTRY_TABLE
    for module_name in ("deployments", "workflow_guards"):
        sys.modules.pop(module_name, None)
    import deployments
    resource = boto3.resource("dynamodb", region_name=REGION)
    yield {"deployments": deployments,
           "registry": resource.Table(REGISTRY_TABLE)}


@pytest.fixture(params=["legacy", "enforced"])
def registry_mode(request, monkeypatch):
    if request.param == "enforced":
        monkeypatch.setenv("PORTAL_REGISTRY_ENFORCED", "true")
    else:
        monkeypatch.delenv("PORTAL_REGISTRY_ENFORCED", raising=False)
    return request.param


class DeviceUsecaseEnv(BindingEnv):
    """BindingEnv with a second use case, device records, and callers that
    hold an account-level Viewer role and Operator in named use cases."""

    def __init__(self, env, binding_stack, monkeypatch):
        super().__init__(env, binding_stack, monkeypatch)
        self.other = env.create_usecase()
        self.user = self.operator(self.usecase_id)
        self.seed_workflow([camera_node()])

    def grant(self, user, usecase_id, role):
        self.env.stack.tables.user_roles.put_item(Item={
            "user_id": user["user_id"], "usecase_id": usecase_id,
            "role": role, "username": user["username"],
            "email": user["email"], "status": "enabled",
            "assigned_by": "test", "assigned_at": 1})

    def operator(self, *usecase_ids):
        user = self.env.make_user(role="Viewer")
        self.grant(user, "global", "Viewer")
        for usecase_id in usecase_ids:
            self.grant(user, usecase_id, "Operator")
        return user

    def thing(self):
        return f"thing-{uuid.uuid4().hex[:10]}"

    def record(self, thing_name, usecase_id):
        self.env.stack.tables.devices.put_item(Item={
            "device_id": thing_name, "usecase_id": usecase_id})

    def registry_of(self, thing_name, usecase_id, cameras=("cam-1",)):
        """Registry items of a device, stamped with `usecase_id`."""
        self.seed_registry(thing_name, {csid: {} for csid in cameras})
        for sk in ["META"] + [f"CAMERA#{csid}" for csid in cameras]:
            self.registry.update_item(
                Key={"device_id": thing_name, "sk": sk},
                UpdateExpression="SET usecase_id = :u",
                ExpressionAttributeValues={":u": usecase_id})

    def denials(self, user):
        return [item for item in
                self.env.stack.tables.audit_log.scan()["Items"]
                if item.get("user_id") == user["user_id"]
                and item.get("action") == "unauthorized_access"]


@pytest.fixture
def fleet(env, binding_stack, monkeypatch, registry_mode):
    return DeviceUsecaseEnv(env, binding_stack, monkeypatch)


def assert_refused(status, payload, devices, usecase_id):
    assert status == 403, payload
    error = payload["error"]
    assert error["code"] == "DEVICE_NOT_IN_USECASE"
    assert error["details"] == {"devices": sorted(devices),
                                "usecase_id": usecase_id}
    assert "targets" not in payload and "cam-1" not in str(payload)


class TestDeviceRecordedInAnotherUseCase:

    def test_device_record_names_another_use_case(self, fleet):
        thing = fleet.thing()
        fleet.record(thing, fleet.other)
        fleet.registry_of(thing, fleet.other)

        status, payload = fleet.binding_context([thing])

        assert_refused(status, payload, [thing], fleet.usecase_id)
        [denial] = fleet.denials(fleet.user)
        assert denial["result"] == "denied"
        assert denial["details"]["devices"] == [thing]
        assert denial["details"]["device_usecases"] == [fleet.other]
        assert denial["details"]["operation"] == "camera_binding_context"

    def test_registry_items_decide_for_a_device_without_a_record(self, fleet):
        thing = fleet.thing()
        fleet.registry_of(thing, fleet.other)
        status, payload = fleet.binding_context([thing])
        assert_refused(status, payload, [thing], fleet.usecase_id)

    def test_device_record_takes_precedence_over_registry_items(self, fleet):
        mine, theirs = fleet.thing(), fleet.thing()
        fleet.record(mine, fleet.usecase_id)
        fleet.registry_of(mine, fleet.other)
        fleet.record(theirs, fleet.other)
        fleet.registry_of(theirs, fleet.usecase_id)

        status, payload = fleet.binding_context([mine])
        assert status == 200, payload
        assert [c["camera_source_id"]
                for c in payload["targets"][mine]["cameras"]] == ["cam-1"]

        status, payload = fleet.binding_context([theirs])
        assert_refused(status, payload, [theirs], fleet.usecase_id)

    def test_one_refused_target_refuses_the_request(self, fleet):
        mine, theirs = fleet.thing(), fleet.thing()
        fleet.record(mine, fleet.usecase_id)
        fleet.registry_of(mine, fleet.usecase_id)
        fleet.record(theirs, fleet.other)
        fleet.registry_of(theirs, fleet.other)
        status, payload = fleet.binding_context([mine, theirs, theirs])
        assert_refused(status, payload, [theirs], fleet.usecase_id)

    def test_each_recorded_use_case_is_checked(self, fleet):
        """Targets recorded in two other use cases, the caller holds the
        permission in one of them: the target of the other one is the
        refused one."""
        third = fleet.env.create_usecase()
        fleet.user = fleet.operator(fleet.usecase_id, fleet.other)
        served, refused = fleet.thing(), fleet.thing()
        fleet.record(served, fleet.other)
        fleet.registry_of(served, fleet.other)
        fleet.record(refused, third)
        fleet.registry_of(refused, third)

        status, payload = fleet.binding_context([served, refused])

        assert_refused(status, payload, [refused], fleet.usecase_id)
        [denial] = fleet.denials(fleet.user)
        assert denial["details"]["device_usecases"] == [third]

    def test_thing_group_members_are_checked_the_same(self, fleet, monkeypatch):
        mine, theirs = fleet.thing(), fleet.thing()
        fleet.record(mine, fleet.usecase_id)
        fleet.record(theirs, fleet.other)
        fleet.registry_of(theirs, fleet.other)

        class FakeIot:
            def get_paginator(self, operation):
                assert operation == "list_things_in_thing_group"

                class _Paginator:
                    def paginate(self, **_):
                        return iter([{"things": [mine, theirs]}])
                return _Paginator()

        monkeypatch.setattr(fleet.deployments, "get_usecase_client",
                            lambda service, usecase, **_: FakeIot())
        query = {"view": "binding-context", "usecase_id": fleet.usecase_id,
                 "workflow_id": fleet.workflow_id,
                 "target_thing_group": "line-group"}
        event = fleet.env.event("GET", "/deployments", fleet.user, query=query)
        response = fleet.deployments.handler(event, None)
        assert_refused(response["statusCode"], json.loads(response["body"]),
                       [theirs], fleet.usecase_id)


class TestServedTargets:

    def test_caller_with_the_permission_in_the_devices_use_case(self, fleet):
        thing = fleet.thing()
        fleet.record(thing, fleet.other)
        fleet.registry_of(thing, fleet.other)

        fleet.user = fleet.operator(fleet.usecase_id, fleet.other)
        status, payload = fleet.binding_context([thing])
        assert status == 200, payload
        assert payload["targets"][thing]["state"] == "synced"
        assert [c["camera_source_id"]
                for c in payload["targets"][thing]["cameras"]] == ["cam-1"]

    def test_portal_admin(self, fleet):
        thing = fleet.thing()
        fleet.record(thing, fleet.other)
        fleet.registry_of(thing, fleet.other)
        admin = fleet.env.make_user(role="PortalAdmin")
        fleet.grant(admin, "global", "PortalAdmin")
        fleet.user = admin
        status, payload = fleet.binding_context([thing])
        assert status == 200, payload
        assert len(payload["targets"][thing]["cameras"]) == 1

    def test_device_of_the_named_use_case(self, fleet):
        recorded, registry_only = fleet.thing(), fleet.thing()
        fleet.record(recorded, fleet.usecase_id)
        fleet.registry_of(recorded, fleet.usecase_id)
        fleet.registry_of(registry_only, fleet.usecase_id)
        status, payload = fleet.binding_context([recorded, registry_only])
        assert status == 200, payload
        for thing in (recorded, registry_only):
            assert len(payload["targets"][thing]["cameras"]) == 1

    def test_device_without_a_recorded_use_case_is_served_as_before(self, fleet):
        unknown, unstamped = fleet.thing(), fleet.thing()
        fleet.seed_registry(unstamped, {"cam-1": {}})
        for sk in ("META", "CAMERA#cam-1"):
            fleet.registry.update_item(
                Key={"device_id": unstamped, "sk": sk},
                UpdateExpression="REMOVE usecase_id")
        status, payload = fleet.binding_context([unknown, unstamped])
        assert status == 200, payload
        assert payload["targets"][unknown] == {
            "state": "never-synced", "cameras": [], "preselected": {}}
        assert len(payload["targets"][unstamped]["cameras"]) == 1


class TestDeviceRecordCannotBeRead:

    def test_answered_as_registry_unavailable(self, fleet, monkeypatch):
        thing = fleet.thing()
        fleet.registry_of(thing, fleet.usecase_id)
        monkeypatch.setattr(fleet.deployments, "DEVICES_TABLE",
                            f"missing-{uuid.uuid4().hex[:8]}")
        status, payload = fleet.binding_context([thing])
        assert status == 503, payload
        assert payload["error"]["code"] == "REGISTRY_UNAVAILABLE"
        assert "targets" not in payload
