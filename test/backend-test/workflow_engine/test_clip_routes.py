# Copyright 2025 Amazon Web Services, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""The two clip routes (deployed-workflow-clip-playback Requirements 3,
4.7, 4.11, 5.1, 5.4, 6.1, 6.2, 10.4 and 18.2).

The list route is tested in an application that holds the workflow
engine's router, as ``test_workflow_engine_api.py`` builds it.

``endpoints/download_file.py`` imports the device-only stack, so it cannot
be imported on a development host. As ``test_overlay_image_serving.py``
does, this module lifts the shipped ``load_workflow_clip_media`` and
``validate_token_in_query_param`` out of that file with ``ast`` and
compiles them against the real ``utils.auth``, the real clip modules and
the real ``WorkflowRegistration``. The route under test is the shipped
code, byte for byte.
"""
import ast
import contextlib
import hashlib
import json
import logging
import os
import pathlib
import stat
import tempfile
import time
from unittest import mock
from urllib.parse import quote

import pytest
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import event
from sqlalchemy.orm import Session
from starlette.status import HTTP_404_NOT_FOUND

from workflow_engine_test_utils import make_session_factory

from local_auth import session_tokens
from utils.auth import authorize_credential, authorize_request
from workflow_engine import api as workflow_engine_api
from workflow_engine import runtime
from workflow_engine.clips import media as clip_media
from workflow_engine.clips import retention as clip_retention
from workflow_engine.clips import store as clip_store
from workflow_engine.clips.store import ClipStore, is_clip_id
from workflow_engine.clips.uploader import ClipUploadReconciler
from workflow_engine.models import WorkflowRegistration

_DOWNLOAD_FILE = (
    pathlib.Path(__file__).resolve().parents[3]
    / "src" / "backend" / "endpoints" / "download_file.py"
)
_MEDIA_FUNCTION = "load_workflow_clip_media"
_MEDIA_PATH = "/workflows/registrations/{registration_id}/clips/{clip_id}/media"
_LIST_PATH = "/workflows/registrations/{registration_id}/clips"

WORKFLOW_ID = "wf-people"
REGISTRATION_ID = "wf-people:3"
OTHER_WORKFLOW_ID = "wf-other"
OTHER_REGISTRATION_ID = "wf-other:1"
BASE_TS = 1797026710000

SECRET = b"\x07" * 32


def _production_functions():
    tree = ast.parse(_DOWNLOAD_FILE.read_text(), filename=str(_DOWNLOAD_FILE))
    return {
        node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
    }


def _load_production_media_route():
    """Compile the shipped media route and its token check into a namespace
    of the real collaborators, without the router decorator."""
    functions = _production_functions()
    route = functions[_MEDIA_FUNCTION]
    route.decorator_list = []
    module = ast.Module(
        body=[functions["validate_token_in_query_param"], route], type_ignores=[]
    )
    namespace = {
        "authorize_credential": authorize_credential,
        "clip_media": clip_media,
        "WorkflowRegistration": WorkflowRegistration,
        "HTTPException": HTTPException,
        "HTTP_404_NOT_FOUND": HTTP_404_NOT_FOUND,
        "Request": Request,
        "Session": Session,
        "Depends": Depends,
        "get_db": workflow_engine_api.get_db,
    }
    exec(compile(module, str(_DOWNLOAD_FILE), "exec"), namespace)
    return namespace[_MEDIA_FUNCTION]


def publish(root, clip_id, media=b"media-bytes", workflow_id=WORKFLOW_ID,
            start_ts=BASE_TS, **fields):
    folder = os.path.join(str(root), workflow_id)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, clip_id + ".mp4"), "wb") as handle:
        handle.write(media)
    record = {
        "schema": "dda.clip.v1",
        "clipId": clip_id,
        "workflowId": workflow_id,
        "startTs": start_ts,
        "endTs": start_ts + 5000,
        "durationS": 5.0,
        "file": {
            "name": clip_id + ".mp4",
            "bytes": len(media),
            "sha256": hashlib.sha256(media).hexdigest(),
        },
    }
    record.update(fields)
    with open(os.path.join(folder, clip_id + ".json"), "w") as handle:
        json.dump(record, handle)
    return record


def seed_registration(session_factory, registration_id, status="registered"):
    workflow_id, version = registration_id.rsplit(":", 1)
    session = session_factory()
    try:
        session.add(WorkflowRegistration(
            id=registration_id,
            workflow_id=workflow_id,
            version=version,
            arch="arm64_jp6",
            artifact_path="/aws_dda/workflows/{0}/{1}".format(workflow_id, version),
            status=status,
            registered_at=int(time.time()),
        ))
        session.commit()
    finally:
        session.close()


@contextlib.contextmanager
def sign_in_on():
    """Local login on, token introspection not configured: a valid
    Local_Session_Token is required (the decision matrix of
    ``utils.auth.authorize_credential``)."""
    cache = {"accounts": {"operator1": {"role": "Operator", "enabled": True}}}
    with mock.patch(
        "local_auth.config.is_local_login_enabled", return_value=True
    ), mock.patch(
        "utils.utils.is_authorization_enabled_on_station", return_value=False
    ), mock.patch(
        "local_auth.session_tokens.get_or_create_secret", return_value=SECRET
    ), mock.patch(
        "local_auth.credential_cache.get_default_cache", return_value=cache
    ):
        yield


def valid_token():
    return session_tokens.issue_token(SECRET, "operator1", "Operator", int(time.time()))


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A clip root as the process-wide store, and no housekeeping left
    over from a test that started the engine."""
    path = tmp_path / "clips"
    path.mkdir()
    monkeypatch.setattr(runtime, "_clip_retention", None)
    monkeypatch.setattr(runtime, "_clip_upload_reconciler", None)
    clip_store.set_store(ClipStore(str(path)))
    yield path
    clip_store.set_store(None)


UPLOAD_BUCKET = "clips-of-the-use-case"
UPLOAD_PREFIX = "dda-telemetry/clips/uc-1/"


class InertUploader:
    """Stands in for the upload worker: the uploader is configured, and
    nothing is sent."""

    def __init__(self, config):
        self.config = config

    def start(self):
        pass

    def stop(self, timeout=None):
        pass


def configured_uploader(monkeypatch, **upload):
    """Install a clip uploader that is configured, as the engine's start
    installs it and a read of the configuration switches it on."""
    reconciler = ClipUploadReconciler(
        thing_name="station-7",
        uploader_factory=lambda config, thing_name, **kwargs: InertUploader(config))
    settings_ = {"enabled": True, "bucket": UPLOAD_BUCKET, "prefix": UPLOAD_PREFIX}
    settings_.update(upload)
    reconciler.on_configuration({"workflowClips": {"upload": settings_}})
    assert reconciler.config is not None
    monkeypatch.setattr(runtime, "_clip_upload_reconciler", reconciler)
    return reconciler


@pytest.fixture
def session_factory():
    factory = make_session_factory()
    seed_registration(factory, REGISTRATION_ID)
    seed_registration(factory, "wf-people:2", status="superseded")
    seed_registration(factory, OTHER_REGISTRATION_ID)
    return factory


@pytest.fixture
def client(root, session_factory):
    """The engine's router and the shipped media route, as ``app.py``
    mounts them: the engine's router first."""
    app = FastAPI()
    app.include_router(workflow_engine_api.router)
    media_router = APIRouter()
    media_router.get(_MEDIA_PATH)(_load_production_media_route())
    app.include_router(media_router)

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[workflow_engine_api.get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides = {}


def list_clips(client, registration_id=REGISTRATION_ID, **params):
    return client.get(_LIST_PATH.format(registration_id=registration_id), params=params)


def get_media(client, clip_id, registration_id=REGISTRATION_ID, headers=None, **params):
    return client.get(
        "/workflows/registrations/{0}/clips/{1}/media".format(
            quote(registration_id, safe=""), quote(clip_id, safe="")),
        headers=headers or {}, params=params)


class TestListRoute:
    def test_the_route_is_on_the_engines_router_with_its_authentication(self):
        """Requirements 3.8 and 6.1."""
        routes = [route for route in workflow_engine_api.router.routes
                  if route.path == _LIST_PATH]
        assert len(routes) == 1
        assert routes[0].methods == {"GET"}
        assert routes[0].endpoint is workflow_engine_api.list_registration_clips
        dependencies = [dependency.dependency
                        for dependency in workflow_engine_api.router.dependencies]
        assert authorize_request in dependencies

    def test_an_unknown_registration_is_404_with_the_engines_message(self, client):
        response = list_clips(client, "nope:1")
        assert response.status_code == 404
        assert response.json()["detail"] == "Workflow registration 'nope:1' was not found"

    def test_a_workflow_without_a_clip_folder(self, client):
        response = list_clips(client)
        assert response.status_code == 200
        assert response.json() == {
            "workflowId": WORKFLOW_ID,
            "total": 0,
            "clips": [],
            "skipped": 0,
            "storage": {"limitBytes": 8 * 1024 ** 3, "usedBytes": None},
        }

    def test_an_entry_is_the_record_without_schema_and_workflow_and_with_published_at(
            self, client, root):
        record = publish(
            root, "clip-1", media=b"0123456789",
            registrationId=WORKFLOW_ID + ":2", kind="source-rate", title="Pass 1",
            faceBlur=True, events={"count": 2, "labels": ["crawling", "lying"]},
            attributes=[{"label": "Speed unit", "value": "px/s"}],
            producer={"name": "example-producer", "version": "1.0.0"},
        )
        record["file"].update({"width": 1920, "height": 1080, "codec": "h264", "fps": 59.94})
        record["notInTheSchema"] = {"path": "/etc/passwd"}
        record_path = os.path.join(str(root), WORKFLOW_ID, "clip-1.json")
        with open(record_path, "w") as handle:
            json.dump(record, handle)
        body = list_clips(client).json()
        assert body["workflowId"] == WORKFLOW_ID
        assert (body["total"], body["skipped"]) == (1, 0)
        (entry,) = body["clips"]
        expected = {key: value for key, value in record.items()
                    if key not in ("schema", "workflowId", "notInTheSchema")}
        expected["publishedAt"] = os.stat(record_path).st_mtime_ns // 1000000
        assert entry == expected
        assert set(entry) == {
            "clipId", "startTs", "endTs", "durationS", "file", "registrationId",
            "kind", "title", "faceBlur", "events", "attributes", "producer",
            "publishedAt"}

    def test_newest_first_then_by_clip_id_descending(self, client, root):
        publish(root, "b", start_ts=BASE_TS + 10)
        publish(root, "a", start_ts=BASE_TS + 10)
        publish(root, "old", start_ts=BASE_TS)
        publish(root, "new", start_ts=BASE_TS + 20)
        body = list_clips(client).json()
        assert [clip["clipId"] for clip in body["clips"]] == ["new", "b", "a", "old"]
        assert body["total"] == 4

    def test_every_version_of_a_workflow_lists_the_same_clips(self, client, root):
        """D-1: clips belong to the workflow, and each names the
        registration that made it."""
        publish(root, "by-2", registrationId="wf-people:2")
        publish(root, "by-3", registrationId="wf-people:3", start_ts=BASE_TS + 1)
        publish(root, "theirs", workflow_id=OTHER_WORKFLOW_ID)
        current = list_clips(client, REGISTRATION_ID).json()
        superseded = list_clips(client, "wf-people:2").json()
        assert current == superseded
        assert [(clip["clipId"], clip["registrationId"]) for clip in current["clips"]] == [
            ("by-3", "wf-people:3"), ("by-2", "wf-people:2")]
        other = list_clips(client, OTHER_REGISTRATION_ID).json()
        assert other["workflowId"] == OTHER_WORKFLOW_ID
        assert [clip["clipId"] for clip in other["clips"]] == ["theirs"]

    def test_records_that_break_a_rule_are_counted_not_listed(self, client, root):
        publish(root, "good")
        folder = os.path.join(str(root), WORKFLOW_ID)
        with open(os.path.join(folder, "broken.json"), "w") as handle:
            handle.write("{")
        publish(root, "short", media=b"media-bytes")
        with open(os.path.join(folder, "short.mp4"), "wb") as handle:
            handle.write(b"media")
        with open(os.path.join(folder, ".being-written.json"), "w") as handle:
            handle.write("{}")
        body = list_clips(client).json()
        assert [clip["clipId"] for clip in body["clips"]] == ["good"]
        assert (body["total"], body["skipped"]) == (1, 2)

    @pytest.mark.parametrize("limit, expected", [
        (None, 5), (2000, 5), (5000, 5), (3, 3), (1, 1), (0, 1), (-7, 1),
    ])
    def test_limit_is_clamped_and_returns_the_newest(self, client, root, limit, expected):
        for index in range(5):
            publish(root, "clip-%d" % index, start_ts=BASE_TS + index)
        params = {} if limit is None else {"limit": limit}
        body = list_clips(client, **params).json()
        assert body["total"] == 5
        assert [clip["clipId"] for clip in body["clips"]] == [
            "clip-%d" % index for index in range(4, 4 - expected, -1)]

    def test_the_limits(self):
        assert workflow_engine_api.CLIPS_LIMIT_MIN == 1
        assert workflow_engine_api.CLIPS_LIMIT_MAX == 2000
        assert workflow_engine_api.CLIPS_LIMIT_DEFAULT == 2000

    def test_a_limit_that_is_not_a_whole_number_is_refused_by_validation(self, client):
        assert list_clips(client, limit="many").status_code == 422
        assert list_clips(client, limit="2.5").status_code == 422

    def test_a_clip_published_before_the_request_is_in_the_answer(self, client, root):
        """Requirement 3.6."""
        for index in range(20):
            publish(root, "clip-%02d" % index, start_ts=BASE_TS + index)
            body = list_clips(client).json()
            assert body["clips"][0]["clipId"] == "clip-%02d" % index
            assert body["total"] == index + 1

    @pytest.mark.parametrize("fields, expected", [
        ({"faceBlur": True}, True), ({"faceBlur": False}, False),
        ({"faceBlur": None}, None), ({}, "absent"),
    ])
    def test_face_blur_passes_through_unchanged(self, client, root, fields, expected):
        """Requirement 10.4."""
        publish(root, "clip-1", **fields)
        (entry,) = list_clips(client).json()["clips"]
        assert entry.get("faceBlur", "absent") is expected

    def test_storage_is_the_bound_and_the_usage_of_the_housekeeping(self, client, root, monkeypatch):
        """Requirement 3.4."""
        publish(root, "clip-1")
        retention = clip_retention.ClipRetention(clock=lambda: time.time())
        retention.on_configuration({"workflowClips": {"retentionBytes": 67108864}})
        monkeypatch.setattr(runtime, "_clip_retention", retention)
        assert list_clips(client).json()["storage"] == {
            "limitBytes": 67108864, "usedBytes": None}
        retention.sweep_once()
        used = sum(os.path.getsize(os.path.join(str(root), WORKFLOW_ID, name))
                   for name in os.listdir(os.path.join(str(root), WORKFLOW_ID)))
        assert list_clips(client).json()["storage"] == {
            "limitBytes": 67108864, "usedBytes": used}

    def test_an_entry_has_no_upload_while_the_uploader_is_not_configured(
            self, client, root, monkeypatch):
        """Requirement 18.2: only while it is configured."""
        publish(root, "clip-1")
        clip_store.get_store().write_upload_state(
            WORKFLOW_ID, "clip-1",
            clip_store.upload_state("uploaded", BASE_TS + 1, uploaded_at_ms=BASE_TS + 1))
        (entry,) = list_clips(client).json()["clips"]     # no uploader at all
        assert "upload" not in entry
        reconciler = ClipUploadReconciler(thing_name="station-7")
        monkeypatch.setattr(runtime, "_clip_upload_reconciler", reconciler)
        for configuration in ({}, {"workflowClips": {"upload": {"enabled": False}}},
                              {"workflowClips": {"upload": {"enabled": True}}}):
            reconciler.on_configuration(configuration)
            (entry,) = list_clips(client).json()["clips"]
            assert "upload" not in entry
        # The state file is part of the clip, not a record that is skipped.
        assert list_clips(client).json()["skipped"] == 0

    def test_every_entry_carries_its_upload_while_the_uploader_is_configured(
            self, client, root, monkeypatch):
        """Requirement 18.2."""
        now_ms = int(time.time() * 1000)
        publish(root, "uploaded", start_ts=now_ms - 4000, faceBlur=True)
        publish(root, "waiting", start_ts=now_ms - 3000, faceBlur=True)
        publish(root, "retrying", start_ts=now_ms - 2000, faceBlur=True)
        publish(root, "not-blurred", start_ts=now_ms - 1000, faceBlur=False)
        publish(root, "old", start_ts=now_ms - 25 * 3600 * 1000, faceBlur=True)
        store = clip_store.get_store()
        store.write_upload_state(WORKFLOW_ID, "uploaded", clip_store.upload_state(
            "uploaded", now_ms, attempts=2, uploaded_at_ms=now_ms - 500))
        store.write_upload_state(WORKFLOW_ID, "retrying", clip_store.upload_state(
            "pending", now_ms, reason="AccessDenied (PutObject)", attempts=3))
        configured_uploader(monkeypatch, requireFaceBlur=True)
        response = list_clips(client)
        assert response.status_code == 200
        body = response.json()
        assert (body["total"], body["skipped"]) == (5, 0)
        uploads = {entry["clipId"]: entry["upload"] for entry in body["clips"]}
        assert uploads == {
            "uploaded": {"state": "uploaded", "uploadedAt": now_ms - 500},
            "waiting": {"state": "pending", "uploadedAt": None},
            "retrying": {"state": "pending", "reason": "AccessDenied (PutObject)",
                         "uploadedAt": None},
            "not-blurred": {"state": "skipped", "reason": "face_blur", "uploadedAt": None},
            "old": {"state": "skipped", "reason": "too_old", "uploadedAt": None},
        }
        # Neither the bucket nor a key, and nothing of the state but these.
        assert UPLOAD_BUCKET not in response.text
        assert UPLOAD_PREFIX not in response.text and "station-7" not in response.text
        for entry in body["clips"]:
            assert set(entry["upload"]) <= {"state", "reason", "uploadedAt"}
            assert "attempts" not in response.text and "updatedAt" not in response.text

    def test_the_upload_is_asked_for_the_listed_clips_only(self, client, root, monkeypatch):
        for index in range(5):
            publish(root, "clip-%d" % index, start_ts=BASE_TS + index)
        reconciler = configured_uploader(monkeypatch)
        asked = []
        real_describe = reconciler.describe

        def recording_describe(clips, now_ms=None):
            asked.append([clip.clip_id for clip in clips])
            return real_describe(clips, now_ms)

        reconciler.describe = recording_describe
        body = list_clips(client, limit=2).json()
        assert asked == [["clip-4", "clip-3"]]
        assert [entry["clipId"] for entry in body["clips"]] == ["clip-4", "clip-3"]
        assert all("upload" in entry for entry in body["clips"])

    @pytest.mark.parametrize("answer", [
        RuntimeError("the uploader fails"), [], [{"state": "pending"}] * 3, "pending", 7,
        ({"state": "pending"}, {"state": "pending"}),
    ])
    def test_an_uploader_that_fails_leaves_the_list_as_it_is_without_one(
            self, client, root, monkeypatch, answer):
        """Requirement 15.3."""
        publish(root, "clip-1")
        publish(root, "clip-2", start_ts=BASE_TS + 1)
        without = list_clips(client).json()
        reconciler = configured_uploader(monkeypatch)

        def describe(clips, now_ms=None):
            if isinstance(answer, Exception):
                raise answer
            return answer

        reconciler.describe = describe
        response = list_clips(client)
        assert response.status_code == 200
        assert response.json() == without

    def test_nothing_in_a_folder_makes_the_route_fail(self, client, root, tmp_path):
        """Requirement 3.5."""
        publish(root, "good")
        folder = os.path.join(str(root), WORKFLOW_ID)
        os.symlink("/etc/hostname", os.path.join(folder, "link.json"))
        os.symlink("/nonexistent", os.path.join(folder, "dangling.mp4"))
        os.mkfifo(os.path.join(folder, "fifo.json"))
        os.makedirs(os.path.join(folder, "directory.json", "inside"))
        with open(os.path.join(folder, "huge.json"), "wb") as handle:
            handle.write(b"[" * 200000)
        with open(os.path.join(folder, "binary.json"), "wb") as handle:
            handle.write(os.urandom(512))
        with open(os.path.join(folder, "nested.json"), "wb") as handle:
            handle.write(b"[" * 5000)
        with open(os.path.join(folder, b"name-\xff\xfe.json".decode("utf-8", "surrogateescape")), "wb") as handle:
            handle.write(b"{}")
        publish(root, "surrogate", title="\ud800")
        response = list_clips(client)
        assert response.status_code == 200
        body = response.json()
        assert [clip["clipId"] for clip in body["clips"]] == ["good"]
        assert body["skipped"] == 7

    def test_a_folder_that_is_a_link_lists_nothing(self, client, root, tmp_path):
        elsewhere = tmp_path / "elsewhere"
        publish(elsewhere, "clip-1", workflow_id="real")
        os.symlink(str(elsewhere / "real"), os.path.join(str(root), WORKFLOW_ID))
        body = list_clips(client).json()
        assert (body["total"], body["clips"], body["skipped"]) == (0, [], 0)

    def test_sign_in_is_required_while_it_is_on(self, client, root):
        """Requirement 6.1: what every route of the engine's router
        requires."""
        publish(root, "clip-1")
        with sign_in_on():
            assert list_clips(client).status_code == 401
            refused = client.get(_LIST_PATH.format(registration_id=REGISTRATION_ID),
                                 headers={"Authorization": "Bearer not-a-token"})
            assert refused.status_code == 401
            allowed = client.get(_LIST_PATH.format(registration_id=REGISTRATION_ID),
                                 headers={"Authorization": "Bearer " + valid_token()})
            assert allowed.status_code == 200
            assert allowed.json()["total"] == 1


class TestMediaRoute:
    def test_the_route_is_on_the_download_router_at_the_documented_path(self):
        route = _production_functions()[_MEDIA_FUNCTION]
        decorators = [
            (ast.unparse(decorator.func),
             [ast.literal_eval(argument) for argument in decorator.args],
             decorator.keywords)
            for decorator in route.decorator_list
            if isinstance(decorator, ast.Call)
        ]
        assert decorators == [("unauthenticated_router.get", [_MEDIA_PATH], [])]

    def test_the_route_checks_the_token_before_anything_else(self):
        route = _production_functions()[_MEDIA_FUNCTION]
        assert isinstance(route.body[0].value, ast.Constant)  # the docstring
        assert ast.unparse(route.body[1]) == "validate_token_in_query_param(token)"

    def test_the_workflow_id_comes_from_the_database_row(self):
        """Requirement 5.1: no value of the request names the folder."""
        route = _production_functions()[_MEDIA_FUNCTION]
        calls = [node for node in ast.walk(route)
                 if isinstance(node, ast.Call)
                 and ast.unparse(node.func) == "clip_media.media_response"]
        assert len(calls) == 1
        assert [ast.unparse(argument) for argument in calls[0].args] == [
            "workflow_id", "clip_id",
            "request.headers.get('range')", "request.headers.get('if-range')"]
        assert [(keyword.arg, ast.unparse(keyword.value))
                for keyword in calls[0].keywords] == [("download", "download")]
        assignments = [ast.unparse(node) for node in ast.walk(route)
                       if isinstance(node, ast.Assign)
                       and ast.unparse(node.targets[0]) in ("registration", "workflow_id")]
        assert assignments == [
            "registration = db.get(WorkflowRegistration, registration_id)",
            "workflow_id = registration.workflow_id if registration is not None else None"]

    def test_an_answer_in_flight_holds_no_database_connection(self, root, session_factory):
        """A browser holds the answer for as long as it plays or pauses
        the clip. The framework of the JetPack 6 image ends the database
        dependency only when the response has been sent, so the route
        gives the connection back itself, before the answer starts."""
        publish(root, "clip-1", media=b"0123456789")
        route = _load_production_media_route()
        pool = session_factory.kw["bind"].pool
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
        assert pool.checkedout() == 0
        sessions = [session_factory() for _ in range(3)]
        responses = []
        try:
            for session in sessions:
                responses.append(route(
                    REGISTRATION_ID, "clip-1", request, download=False, token=None, db=session))
            assert [response.status_code for response in responses] == [200, 200, 200]
            assert clip_media.active_streams() == 3   # three answers, not yet sent
            assert pool.checkedout() == 0             # and no connection held
            with pytest.raises(HTTPException) as refused:
                route("nope:1", "clip-1", request, download=False, token=None, db=session_factory())
            assert refused.value.status_code == 404
            assert pool.checkedout() == 0
        finally:
            del responses
            for session in sessions:
                session.close()
        assert clip_media.active_streams() == 0

    def test_a_whole_read_has_the_sha256_of_the_record(self, client, root):
        media = os.urandom(300000)
        record = publish(root, "clip-1", media=media)
        response = get_media(client, "clip-1")
        assert response.status_code == 200
        assert response.headers["content-type"] == "video/mp4"
        assert response.headers["accept-ranges"] == "bytes"
        assert response.headers["content-disposition"] == "inline"
        assert int(response.headers["content-length"]) == len(media)
        assert hashlib.sha256(response.content).hexdigest() == record["file"]["sha256"]

    def test_parts_of_a_clip_joined_equal_the_file(self, client, root):
        media = os.urandom(300000)
        publish(root, "clip-1", media=media)
        parts = []
        for header in ("bytes=0-0", "bytes=1-99999", "bytes=100000-262143",
                       "bytes=262144-262144", "bytes=262145-"):
            response = get_media(client, "clip-1", headers={"Range": header})
            assert response.status_code == 206
            parts.append(response.content)
        assert b"".join(parts) == media
        tail = get_media(client, "clip-1", headers={"Range": "bytes=-1000"})
        assert tail.status_code == 206
        assert tail.headers["content-range"] == "bytes 299000-299999/300000"
        assert tail.content == media[-1000:]

    def test_a_range_outside_the_file_is_416(self, client, root):
        publish(root, "clip-1", media=b"0123456789")
        response = get_media(client, "clip-1", headers={"Range": "bytes=10-"})
        assert response.status_code == 416
        assert response.headers["content-range"] == "bytes */10"

    def test_if_range(self, client, root):
        publish(root, "clip-1", media=b"0123456789")
        etag = get_media(client, "clip-1").headers["etag"]
        same = get_media(client, "clip-1", headers={"Range": "bytes=2-4", "If-Range": etag})
        assert (same.status_code, same.content) == (206, b"234")
        other = get_media(client, "clip-1", headers={"Range": "bytes=2-4", "If-Range": '"x"'})
        assert (other.status_code, other.content) == (200, b"0123456789")

    def test_download(self, client, root):
        publish(root, "clip-1", media=b"0123456789")
        for flag in ("true", "1"):
            response = get_media(client, "clip-1", download=flag)
            assert response.status_code == 200
            assert response.headers["content-disposition"] == 'attachment; filename="clip-1.mp4"'
        assert get_media(client, "clip-1", download="false").headers[
            "content-disposition"] == "inline"
        assert get_media(client, "clip-1", download="perhaps").status_code == 422

    def test_one_message_for_everything_that_is_not_a_published_clip(self, client, root):
        """Requirement 4.7."""
        publish(root, "clip-1")
        publish(root, "theirs", workflow_id=OTHER_WORKFLOW_ID)
        folder = os.path.join(str(root), WORKFLOW_ID)
        with open(os.path.join(folder, "orphan.mp4"), "wb") as handle:
            handle.write(b"media without a record")
        cases = [
            ("clip-1", "nope:1"),              # an unknown registration
            ("clip-1", "wf-people"),           # a workflow id is not a registration id
            ("unknown", REGISTRATION_ID),      # no such clip
            ("orphan", REGISTRATION_ID),       # not published
            ("theirs", REGISTRATION_ID),       # another workflow's clip
            ("clip-1.mp4", REGISTRATION_ID),   # not a clip id
            ("clip-1.json", REGISTRATION_ID),
            (".clip-1", REGISTRATION_ID),
            ("clip 1", REGISTRATION_ID),
            ("c" * 129, REGISTRATION_ID),
        ]
        for clip_id, registration_id in cases:
            response = get_media(client, clip_id, registration_id)
            assert response.status_code == 404, (clip_id, registration_id)
            assert response.json() == {"detail": "Clip not found"}, (clip_id, registration_id)

    def test_a_clip_is_served_for_every_registration_of_its_workflow(self, client, root):
        publish(root, "clip-1", media=b"0123456789")
        assert get_media(client, "clip-1", "wf-people:2").content == b"0123456789"
        assert get_media(client, "clip-1", REGISTRATION_ID).content == b"0123456789"

    @pytest.mark.parametrize("method", ["post", "put", "delete", "patch", "head", "options"])
    def test_only_get_is_answered(self, client, root, method):
        """Requirement 4.11."""
        publish(root, "clip-1")
        path = _MEDIA_PATH.format(registration_id=REGISTRATION_ID, clip_id="clip-1")
        assert getattr(client, method)(path).status_code == 405
        assert sorted(os.listdir(os.path.join(str(root), WORKFLOW_ID))) == [
            "clip-1.json", "clip-1.mp4"]

    def test_open_access_while_no_sign_in_mechanism_is_on(self, client, root):
        """Requirement 6.2, the first row of the decision matrix."""
        publish(root, "clip-1", media=b"0123456789")
        assert get_media(client, "clip-1").status_code == 200
        assert get_media(client, "clip-1", token="anything").status_code == 200

    def test_sign_in_on_without_a_valid_token_is_401_before_the_database_or_a_file(
            self, client, root, session_factory, monkeypatch):
        publish(root, "clip-1", media=b"0123456789")
        opened = []
        statements = []
        real_open = os.open

        def recording_open(path, flags, mode=0o777, *, dir_fd=None):
            opened.append(path)
            return real_open(path, flags, mode, dir_fd=dir_fd)

        def recording_execute(connection, cursor, statement, *rest):
            statements.append(statement)

        monkeypatch.setattr(os, "open", recording_open)
        event.listen(session_factory.kw["bind"], "before_cursor_execute", recording_execute)
        with sign_in_on():
            for params in ({}, {"token": ""}, {"token": "not-a-token"},
                           {"token": "aaaa.bbbb"},
                           {"token": session_tokens.issue_token(
                               b"\x08" * 32, "operator1", "Operator", int(time.time()))}):
                for clip_id in ("clip-1", "unknown", "not a clip id"):
                    response = get_media(client, clip_id, **params)
                    assert response.status_code == 401, params
                    assert response.headers["www-authenticate"] == "Bearer"
            # The same requests with a valid token do read both.
            assert get_media(client, "clip-1", token=valid_token()).status_code == 200
            assert len(statements) == 1 and len(opened) == 4
            del statements[:], opened[:]
            assert get_media(client, "clip-1", token="not-a-token").status_code == 401
        event.remove(session_factory.kw["bind"], "before_cursor_execute", recording_execute)
        assert statements == []
        assert opened == []

    def test_sign_in_on_with_a_valid_token(self, client, root, caplog):
        media = os.urandom(5000)
        publish(root, "clip-1", media=media)
        token = valid_token()
        with sign_in_on(), caplog.at_level(logging.DEBUG):
            whole = get_media(client, "clip-1", token=token)
            ranged = get_media(client, "clip-1", headers={"Range": "bytes=100-199"}, token=token)
            saved = get_media(client, "clip-1", token=token, download="true")
            missing = get_media(client, "unknown", token=token)
            refused = get_media(client, "clip-1", token=token + "x")
        assert (whole.status_code, whole.content) == (200, media)
        assert (ranged.status_code, ranged.content) == (206, media[100:200])
        assert saved.headers["content-disposition"] == 'attachment; filename="clip-1.mp4"'
        assert missing.status_code == 404
        assert refused.status_code == 401
        # Requirement 6.3: no token in a log. The test client's own request
        # log, which is not LocalServer's, is left out.
        for record in caplog.records:
            if not record.name.startswith(("httpx", "httpcore")):
                assert token not in record.getMessage(), record.name


class _Recorder:
    """Every ``os.open``, and every descriptor that was read from, while
    it is installed."""

    def __init__(self, monkeypatch):
        self.opens = []
        self.reads = []
        real_open, real_read, real_pread = os.open, os.read, os.pread

        def recording_open(path, flags, mode=0o777, *, dir_fd=None):
            parent = None if dir_fd is None else os.fstat(dir_fd)
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            self.opens.append((path, flags, parent, os.fstat(fd)))
            return fd

        def recording_read(fd, length):
            self.reads.append(os.fstat(fd))
            return real_read(fd, length)

        def recording_pread(fd, length, offset):
            self.reads.append(os.fstat(fd))
            return real_pread(fd, length, offset)

        monkeypatch.setattr(os, "open", recording_open)
        monkeypatch.setattr(os, "read", recording_read)
        monkeypatch.setattr(os, "pread", recording_pread)


def _identity(status):
    return (status.st_dev, status.st_ino)


def assert_contained(recorder, root, workflow_id):
    """Every open is the root, the workflow's folder inside the root, or a
    name directly inside that folder, never through a link; and every
    descriptor that was read is a regular file with one link directly
    inside that folder."""
    root_identity = _identity(os.stat(str(root)))
    folder_path = os.path.join(str(root), workflow_id) if workflow_id else None
    folder_identity = None
    inside = set()
    if folder_path is not None and os.path.isdir(folder_path) and not os.path.islink(folder_path):
        folder_identity = _identity(os.stat(folder_path))
        inside = {_identity(os.lstat(os.path.join(folder_path, name)))
                  for name in os.listdir(folder_path)}
    for path, flags, parent, opened in recorder.opens:
        assert flags & os.O_NOFOLLOW, path
        if parent is None:
            assert path == str(root)
            assert _identity(opened) == root_identity
        elif _identity(parent) == root_identity:
            assert folder_identity is not None and path == workflow_id
            assert _identity(opened) == folder_identity
        else:
            assert _identity(parent) == folder_identity, path
            assert "/" not in path
            stem, _dot, suffix = path.rpartition(".")
            assert suffix in ("json", "mp4") and is_clip_id(stem), path
            assert _identity(opened) in inside
            assert not stat.S_ISLNK(opened.st_mode)
    for status in recorder.reads:
        assert stat.S_ISREG(status.st_mode) and status.st_nlink == 1
        assert _identity(status) in inside


_TRAVERSALS = [
    "..", ".", "../wf-other/theirs", "..%2Fwf-other%2Ftheirs", "%2e%2e",
    "/etc/passwd", "//etc/passwd", "theirs", "wf-other/theirs", "clip-1/..",
    "clip-1\x00", "clip-1\x00.mp4", "\x00", "clip-1.mp4", "clip-1.json",
    "linked", "hard", "fifo", "directory", "..\\..\\etc", "clip-1%00",
    "%252e%252e", "....//", "clip-1 ", " clip-1", "CLIP-1", "clip-1\n",
]


class TestContainment:
    """Requirement 5.4."""

    @pytest.fixture
    def folders(self, root, tmp_path):
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "secret").write_bytes(b"a file that is not a clip")
        publish(root, "clip-1", media=b"the media of clip-1")
        publish(root, "theirs", media=b"the media of another workflow",
                workflow_id=OTHER_WORKFLOW_ID)
        folder = os.path.join(str(root), WORKFLOW_ID)
        # A record with a link as its media, with a hard link as its media,
        # with a FIFO and with a directory.
        for clip_id, size in (("linked", 25), ("hard", 25), ("fifo", 5), ("directory", 5)):
            publish(root, clip_id, media=b"x" * size)
            os.unlink(os.path.join(folder, clip_id + ".mp4"))
        os.symlink(str(outside / "secret"), os.path.join(folder, "linked.mp4"))
        os.link(str(outside / "secret"), os.path.join(folder, "hard.mp4"))
        os.mkfifo(os.path.join(folder, "fifo.mp4"))
        os.mkdir(os.path.join(folder, "directory.mp4"))
        return root

    @pytest.mark.parametrize("clip_id", _TRAVERSALS)
    def test_a_request_for_what_is_not_the_workflows_clip_opens_nothing_outside(
            self, client, folders, monkeypatch, clip_id):
        recorder = _Recorder(monkeypatch)
        response = get_media(client, clip_id)
        assert response.status_code == 404
        assert b"not a clip" not in response.content
        assert b"another workflow" not in response.content
        assert_contained(recorder, folders, WORKFLOW_ID)
        assert recorder.reads == [] or all(
            status.st_size < 8193 for status in recorder.reads)  # records only

    @pytest.mark.parametrize("path", [
        "/workflows/registrations/wf-people:3/clips/../../../wf-other/theirs.mp4/media",
        "/workflows/registrations/wf-people:3/clips/..%2f..%2fwf-other%2ftheirs/media",
        "/workflows/registrations/wf-people:3/clips/%2e%2e/media",
        "/workflows/registrations/wf-people:3/clips//media",
        "/workflows/registrations/..%2f..:3/clips/clip-1/media",
        "/workflows/registrations/%2e%2e/clips/clip-1/media",
    ])
    def test_a_path_that_is_written_to_escape(self, client, folders, monkeypatch, path):
        recorder = _Recorder(monkeypatch)
        response = client.get(path)
        assert response.status_code == 404
        assert_contained(recorder, folders, WORKFLOW_ID)
        assert all(os.path.basename(str(entry[0])) != "theirs.mp4" for entry in recorder.opens)

    def test_the_clip_itself_is_served_from_inside_the_folder(self, client, folders, monkeypatch):
        recorder = _Recorder(monkeypatch)
        response = get_media(client, "clip-1")
        assert (response.status_code, response.content) == (200, b"the media of clip-1")
        assert_contained(recorder, folders, WORKFLOW_ID)
        assert [entry[0] for entry in recorder.opens] == [
            str(folders), WORKFLOW_ID, "clip-1.json", "clip-1.mp4"]

    def test_the_list_route_is_contained_too(self, client, folders, monkeypatch):
        recorder = _Recorder(monkeypatch)
        body = list_clips(client).json()
        assert [clip["clipId"] for clip in body["clips"]] == ["clip-1"]
        assert body["skipped"] == 4
        assert_contained(recorder, folders, WORKFLOW_ID)


_names = st.one_of(
    st.sampled_from(_TRAVERSALS),
    st.sampled_from(["clip-1", "theirs", "linked", "hard", "unknown"]),
    st.text(max_size=12),
    st.text(alphabet="./\\%:-_abc12\x00", max_size=12),
)
_registrations = st.one_of(
    st.sampled_from([REGISTRATION_ID, "wf-people:2", OTHER_REGISTRATION_ID, "nope:1",
                     "wf-people", "..:3", "../wf-other:1", "wf-other/..:1"]),
    st.text(max_size=12),
)


class TestContainmentProperty:
    """**Feature: deployed-workflow-clip-playback, Property 3:
    Containment**

    For any registration id and clip id strings, every file the routes
    open is a regular file with one link directly inside the
    registration's clip folder, or no file is opened and the answer is
    404.

    **Validates: Requirements 5.1, 5.2, 5.3, 5.4**
    """

    @settings(deadline=None)
    @given(registration_id=_registrations, clip_id=_names)
    def test_any_registration_id_and_clip_id(self, registration_id, clip_id):
        with tempfile.TemporaryDirectory() as base, pytest.MonkeyPatch.context() as monkeypatch:
            root = os.path.join(base, "clips")
            outside = os.path.join(base, "outside")
            os.makedirs(outside)
            with open(os.path.join(outside, "secret"), "wb") as handle:
                handle.write(b"a file that is not a clip")
            mine = b"the media of clip-1"
            theirs = b"the media of another workflow"
            publish(root, "clip-1", media=mine)
            publish(root, "theirs", media=theirs, workflow_id=OTHER_WORKFLOW_ID)
            folder = os.path.join(root, WORKFLOW_ID)
            for name in ("linked", "hard"):
                publish(root, name, media=b"x" * 25)
                os.unlink(os.path.join(folder, name + ".mp4"))
            os.symlink(os.path.join(outside, "secret"), os.path.join(folder, "linked.mp4"))
            os.link(os.path.join(outside, "secret"), os.path.join(folder, "hard.mp4"))

            factory = make_session_factory()
            for known in (REGISTRATION_ID, "wf-people:2", OTHER_REGISTRATION_ID):
                seed_registration(factory, known)
            workflow_of = {REGISTRATION_ID: WORKFLOW_ID, "wf-people:2": WORKFLOW_ID,
                           OTHER_REGISTRATION_ID: OTHER_WORKFLOW_ID}
            app = FastAPI()
            app.include_router(workflow_engine_api.router)
            media_router = APIRouter()
            media_router.get(_MEDIA_PATH)(_load_production_media_route())
            app.include_router(media_router)

            def override_get_db():
                db = factory()
                try:
                    yield db
                finally:
                    db.close()

            app.dependency_overrides[workflow_engine_api.get_db] = override_get_db
            clip_store.set_store(ClipStore(root))
            try:
                with TestClient(app) as test_client:
                    recorder = _Recorder(monkeypatch)
                    media = get_media(test_client, clip_id, registration_id)
                    listing = test_client.get("/workflows/registrations/{0}/clips".format(
                        quote(registration_id, safe="")))
            finally:
                clip_store.set_store(None)

            workflow_id = workflow_of.get(registration_id)
            assert_contained(recorder, root, workflow_id)
            published = {(WORKFLOW_ID, "clip-1"): mine, (OTHER_WORKFLOW_ID, "theirs"): theirs}
            if (workflow_id, clip_id) in published:
                assert media.status_code == 200
                assert media.content == published[(workflow_id, clip_id)]
            else:
                assert media.status_code == 404
                assert b"media of" not in media.content
                assert b"not a clip" not in media.content
            if workflow_id is None:
                assert listing.status_code == 404
                assert recorder.opens == []
            else:
                assert listing.status_code == 200
                expected = ["clip-1"] if workflow_id == WORKFLOW_ID else ["theirs"]
                assert [clip["clipId"] for clip in listing.json()["clips"]] == expected


class TestValidationHandler:
    """With the application's own handler for request validation, a query
    value of the wrong type answers 400 (design, section 8)."""

    def test_the_applications_handler_answers_400(self, root, session_factory):
        handlers = pytest.importorskip("exceptions.handlers.exception_handlers")
        app = FastAPI()
        app.add_exception_handler(
            RequestValidationError, handlers.request_validation_exception_handler)
        app.include_router(workflow_engine_api.router)
        media_router = APIRouter()
        media_router.get(_MEDIA_PATH)(_load_production_media_route())
        app.include_router(media_router)

        def override_get_db():
            db = session_factory()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[workflow_engine_api.get_db] = override_get_db
        publish(root, "clip-1")
        with TestClient(app) as test_client:
            assert list_clips(test_client, limit="many").status_code == 400
            refused = get_media(test_client, "clip-1", download="perhaps", token="secret-token")
            assert refused.status_code == 400
            assert "secret-token" not in refused.text
