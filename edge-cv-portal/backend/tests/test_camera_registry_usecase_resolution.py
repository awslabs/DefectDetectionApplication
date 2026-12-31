"""
Use-case resolution of the Camera_Registry routes.

The camera, conflict, re-apply and refresh routes of camera_registry.py
take a device's Use_Case from Portal-side records only, as the pin routes
do (``resolve_pin_usecase_id``): the devices table first, the device's
own registry items second. A ``usecase_id`` in the query string or in the
body is not read, and a device with no Portal record is answered 404
before any side effect.

Every test of this module runs once for each of these routes:

    GET    /devices/{id}/cameras
    GET    /devices/{id}/cameras/conflicts
    POST   /devices/{id}/cameras
    PUT    /devices/{id}/cameras/{csid}
    DELETE /devices/{id}/cameras/{csid}
    POST   /devices/{id}/cameras/conflicts/{cid}/reapply
    POST   /devices/{id}/cameras/refresh

The examples run against the moto-backed stack of pin_route_helpers, with
a recording stand-in for the iot-data client of the Sync_Channel. A user
holds the Operator role in exactly one Use_Case, by a role assignment;
the role of the token, DataLabeler, holds neither device permission. So
the answer of a route shows which Use_Case it authorized against.

Requirements: camera-registry-sync 1.4, 1.5, 12.1, 12.2
"""
import io
import json
import uuid

import pytest
from boto3.dynamodb.conditions import Key

from pin_route_helpers import (  # noqa: F401 — pin_env fixture import
    audit_events, create_usecase, make_user, pin_env, register_device,
)

CAMERA_ID = "portal-cam-1"
CONFLICT_ID = "6f1d2c1e-0000-4000-8000-000000000001"
REPORTED_CAMERA_ID = "cfg-reported"
CAMERA_BODY = {"name": "Line camera", "type": "Camera",
               "params": {"devicePath": "/dev/video1"}}

# Route id -> (method, path below /devices/{id}/cameras, path parameters
# beyond the device id, body).
ROUTES = {
    "list": ("GET", "", {}, None),
    "conflicts": ("GET", "/conflicts", {}, None),
    "create": ("POST", "", {}, CAMERA_BODY),
    "update": ("PUT", f"/{CAMERA_ID}", {"csid": CAMERA_ID}, CAMERA_BODY),
    "delete": ("DELETE", f"/{CAMERA_ID}", {"csid": CAMERA_ID}, None),
    "reapply": ("POST", f"/conflicts/{CONFLICT_ID}/reapply",
                {"cid": CONFLICT_ID}, None),
    "refresh": ("POST", "/refresh", {}, None),
}
ROUTE_IDS = sorted(ROUTES)

# The answer of an authorized request, by route: for a device with no
# registry items, where an update, a delete and a re-apply find nothing
# to act on, and for a device that holds the camera and the conflict of
# ``seed_registry``.
STATUS_WITHOUT_ITEMS = {"list": 200, "conflicts": 200, "create": 201,
                        "update": 404, "delete": 404, "reapply": 404,
                        "refresh": 200}
STATUS_WITH_ITEMS = {"list": 200, "conflicts": 200, "create": 201,
                     "update": 200, "delete": 200, "reapply": 200,
                     "refresh": 200}


class RecordingIotDataClient:
    """Records the Sync_Channel calls of a route and serves one report."""

    def __init__(self):
        self.updates = []
        self.reads = []

    def update_thing_shadow(self, thingName, shadowName, payload):
        self.updates.append({"thing_name": thingName,
                             "shadow_name": shadowName,
                             "payload": json.loads(payload)})
        return {}

    def get_thing_shadow(self, thingName, shadowName):
        self.reads.append({"thing_name": thingName,
                           "shadow_name": shadowName})
        document = {"state": {"reported": {
            "schemaVersion": 1,
            "reportedAt": 1_700_000_000_000,
            "cameras": {REPORTED_CAMERA_ID: {
                "version": 2, "name": "Reported camera", "type": "Camera",
                "origin": "edge-configured",
                "params": {"devicePath": "/dev/video0"},
                "capabilities": {}, "absent": False,
            }},
        }}}
        return {"payload": io.BytesIO(json.dumps(document).encode())}


@pytest.fixture
def shadow(pin_env):
    """A fresh recording client behind the module's iot_data_client seam."""
    client = RecordingIotDataClient()
    pin_env.shadow_holder["client"] = client
    return client


@pytest.fixture(scope="module")
def usecases(pin_env):
    return {"device": create_usecase(pin_env, "Device Use Case"),
            "other": create_usecase(pin_env, "Other Use Case")}


def operator_in(env, usecase_id):
    """A user whose only device permissions are Operator in one Use_Case."""
    user = make_user("DataLabeler")
    env.user_roles.put_item(Item={
        "user_id": user["user_id"], "usecase_id": usecase_id,
        "role": "Operator"})
    return user


def unrecorded_device_id():
    """A device id with no devices-table record and no registry items."""
    return f"thing-norecord-{uuid.uuid4().hex[:12]}"


def call(env, route, device_id, user, named=None):
    """Invoke one route. ``named`` is the ``usecase_id`` the request
    carries, in the query string and, where the route takes a body, in
    the body as well; None sends neither."""
    method, sub_path, path_parameters, body = ROUTES[route]
    if body is not None and named is not None:
        body = {**body, "usecase_id": named}
    event = {
        "httpMethod": method,
        "path": f"/devices/{device_id}/cameras{sub_path}",
        "pathParameters": {"id": device_id, **path_parameters},
        "queryStringParameters": ({"usecase_id": named}
                                  if named is not None else None),
        "body": json.dumps(body) if body is not None else None,
        "requestContext": {"authorizer": {"claims": {
            "sub": user["user_id"],
            "email": user["email"],
            "cognito:username": user["username"],
            "custom:role": user["role"],
        }}},
    }
    response = env.module.handler(event, None)
    return response["statusCode"], json.loads(response["body"])


def registry_items(env, device_id):
    """Every registry item of one device, keyed by its sort key."""
    items = {}
    kwargs = {"KeyConditionExpression": Key("device_id").eq(device_id)}
    while True:
        response = env.registry.query(**kwargs)
        items.update({item["sk"]: item for item in response["Items"]})
        if not response.get("LastEvaluatedKey"):
            return items
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def seed_registry(env, device_id, usecase_id):
    """A portal-created camera and a conflict event of it, both carrying
    ``usecase_id``: the items an update, a delete and a re-apply act on."""
    env.registry.put_item(Item={
        "device_id": device_id, "sk": f"CAMERA#{CAMERA_ID}",
        "camera_source_id": CAMERA_ID, "usecase_id": usecase_id,
        "name": "Line camera", "type": "Camera",
        "params": {"devicePath": "/dev/video0"}, "capabilities": {},
        "origin": "portal-created", "version": 1, "sync_status": "synced",
        "absent": False,
    })
    env.registry.put_item(Item={
        "device_id": device_id, "sk": f"CONFLICT#100#{CONFLICT_ID}",
        "usecase_id": usecase_id, "camera_source_id": CAMERA_ID,
        "edge_version": {"name": "Edge name"},
        "portal_version": {"op": "update", **CAMERA_BODY},
        "resolution": "edge-retained", "created_at": 100,
    })


def assert_denied_for(env, device_id, usecase_id, status, body):
    """A 403 whose one audit event names ``usecase_id`` as the Use_Case
    the request was evaluated against."""
    assert status == 403, body
    events = audit_events(env, device_id, action="unauthorized_access")
    assert len(events) == 1
    assert events[0]["details"]["usecase_id"] == usecase_id


def assert_nothing_done(env, device_id, shadow, items_before):
    """No Sync_Channel call and no change to the device's registry items."""
    assert shadow.updates == []
    assert shadow.reads == []
    assert registry_items(env, device_id) == items_before


@pytest.mark.parametrize("route", ROUTE_IDS)
def test_use_case_comes_from_the_devices_table_not_from_the_request(
        pin_env, usecases, shadow, route):
    """The devices-table record of a device names its Use_Case. A request
    that carries another ``usecase_id``, from a user who holds Operator
    there and no role in the device's Use_Case, is answered 403 against
    the device's Use_Case, and nothing is read or written."""
    device_id = register_device(pin_env, usecases["device"],
                                prefix="thing-recorded")
    user = operator_in(pin_env, usecases["other"])

    status, body = call(pin_env, route, device_id, user,
                        named=usecases["other"])

    assert_denied_for(pin_env, device_id, usecases["device"], status, body)
    assert_nothing_done(pin_env, device_id, shadow, items_before={})


@pytest.mark.parametrize("route", ROUTE_IDS)
def test_device_without_portal_record_is_not_registered(
        pin_env, usecases, shadow, route):
    """A device with neither a devices-table record nor registry items is
    answered 404 "not registered", whatever ``usecase_id`` the request
    carries and whatever role the user holds there, and nothing is read
    or written."""
    device_id = unrecorded_device_id()
    user = operator_in(pin_env, usecases["other"])

    status, body = call(pin_env, route, device_id, user,
                        named=usecases["other"])

    assert status == 404, body
    assert "not registered" in body["error"]
    assert_nothing_done(pin_env, device_id, shadow, items_before={})


@pytest.mark.parametrize("named", ["other", "unknown", None],
                         ids=["other-use-case", "unknown-use-case",
                              "no-use-case"])
@pytest.mark.parametrize("route", ROUTE_IDS)
def test_request_use_case_does_not_change_an_authorized_answer(
        pin_env, usecases, shadow, route, named):
    """An Operator of the device's Use_Case is served whether the request
    carries another Use_Case, an unknown one or none, also for a device
    that has no registry items yet. What a route writes carries the
    device's Use_Case."""
    device_id = register_device(pin_env, usecases["device"],
                                prefix="thing-recorded")
    user = operator_in(pin_env, usecases["device"])
    named_usecase = {"other": usecases["other"],
                     "unknown": "uc-unknown-000", None: None}[named]

    status, body = call(pin_env, route, device_id, user,
                        named=named_usecase)

    assert status == STATUS_WITHOUT_ITEMS[route], body
    assert audit_events(pin_env, device_id,
                        action="unauthorized_access") == []
    items = registry_items(pin_env, device_id)
    if route in ("list", "conflicts"):
        assert body["usecase_id"] == usecases["device"]
        assert items == {}
    elif route == "create":
        created = items[f"CAMERA#{body['camera_source_id']}"]
        assert created["usecase_id"] == usecases["device"]
        assert [update["thing_name"] for update in shadow.updates] \
            == [device_id]
    elif route == "refresh":
        assert body["usecase_id"] == usecases["device"]
        assert set(items) == {"META", f"CAMERA#{REPORTED_CAMERA_ID}"}
        assert {item["usecase_id"] for item in items.values()} \
            == {usecases["device"]}
        assert [read["thing_name"] for read in shadow.reads] == [device_id]
    else:
        # update, delete, re-apply: authorized, and nothing to act on.
        assert "not found" in body["error"]
        assert items == {}
        assert shadow.updates == []


@pytest.mark.parametrize("route", ROUTE_IDS)
def test_devices_table_record_takes_precedence_over_registry_items(
        pin_env, usecases, shadow, route):
    """Where the devices-table record of a device names one Use_Case and
    its registry items carry another, the record decides: an Operator of
    the record's Use_Case is served, an Operator of the other one is
    answered 403, and what a route writes carries the record's
    Use_Case."""
    device_id = register_device(pin_env, usecases["device"],
                                prefix="thing-recorded")
    seed_registry(pin_env, device_id, usecases["other"])
    seeded = registry_items(pin_env, device_id)

    status, body = call(pin_env, route, device_id,
                        operator_in(pin_env, usecases["other"]),
                        named=usecases["other"])

    assert_denied_for(pin_env, device_id, usecases["device"], status, body)
    assert_nothing_done(pin_env, device_id, shadow, items_before=seeded)

    status, body = call(pin_env, route, device_id,
                        operator_in(pin_env, usecases["device"]),
                        named=usecases["other"])

    assert status == STATUS_WITH_ITEMS[route], body
    items = registry_items(pin_env, device_id)
    if route in ("list", "conflicts"):
        assert body["usecase_id"] == usecases["device"]
        assert items == seeded
    elif route == "create":
        created = items[f"CAMERA#{body['camera_source_id']}"]
        assert created["usecase_id"] == usecases["device"]
    elif route == "refresh":
        assert body["usecase_id"] == usecases["device"]
        assert items["META"]["usecase_id"] == usecases["device"]
        assert items[f"CAMERA#{REPORTED_CAMERA_ID}"]["usecase_id"] \
            == usecases["device"]
    else:
        # update, delete, re-apply: the camera is pending under the
        # record's Use_Case.
        camera = items[f"CAMERA#{CAMERA_ID}"]
        assert camera["sync_status"] == "pending"
        assert camera["portal_change_id"] == body["portal_change_id"]
        assert camera["usecase_id"] == usecases["device"]
        assert [update["thing_name"] for update in shadow.updates] \
            == [device_id]
