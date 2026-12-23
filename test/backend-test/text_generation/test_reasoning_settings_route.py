# Copyright 2026 Amazon Web Services, Inc.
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
"""The routes of the device reasoning setting (llamacpp-engine-support).

``GET /text-generation/settings`` and ``PUT
/text-generation/settings/reasoning-effort`` under FastAPI's ``TestClient``,
on an app that registers the two exception handlers ``app.py`` registers
for every route, with a ``ReasoningEffortSetting`` over a sqlite database
of its own, installed through ``set_reasoning_setting``.

* The default document, each level, and the stored document after a
  change and after a restart.
* What the ``PUT`` refuses: a body without a valid ``level`` and a body
  that is no JSON object answer 422 with a finding on ``level``; a
  non-empty body that is sent as JSON, or with no content type, and is no
  JSON answers 400 from the app's handler. Nothing is stored either way.
* The 422 is one fixed text, ``INVALID_LEVEL_REASON``, for every refused
  value. It holds nothing of the request and nothing of the text of the
  error that the setting raised, and it names the runtime's four levels.
* A read that failed is tried again by the next request, and a write that
  fails answers 503 with the level unchanged.
* The account of the request's credential is stored with a change. With
  local login switched on, a request without a credential gets 401.
* Without an installed setting both routes answer 503.
* ``_body_from_bytes``, the rule that makes a body sent with no content
  type answer alike under the FastAPI versions of the images.

Needs the backend application, so it runs in the backend image.

**Validates: Requirements 4.16, 4.18, 4.19, 17.8**
"""
import ast
import inspect
import os

# The DAO layer builds its database paths from COMPONENT_WORK_PATH when it
# is imported, and the image does not set the variable. Its own engine is
# never used here: every session comes from a database of this file.
os.environ.setdefault("COMPONENT_WORK_PATH", "/tmp")

import sqlite3  # noqa: E402

import pytest  # noqa: E402
from fastapi import FastAPI, HTTPException, Request  # noqa: E402
from fastapi.exceptions import RequestValidationError  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from dao.sqlite_db.sqlite_db_operations import Base  # noqa: E402
from endpoints import text_generation_settings  # noqa: E402
from endpoints.text_generation_settings import (  # noqa: E402
    INVALID_LEVEL_REASON,
    _body_from_bytes,
)
from exceptions.handlers.exception_handlers import (  # noqa: E402
    http_exception_handler,
    request_validation_exception_handler,
)
from llamacpp_runtime.constants import REASONING_EFFORT_LEVELS  # noqa: E402
from llamacpp_runtime.reasoning_setting import (  # noqa: E402
    ReasoningEffortSetting,
    ReasoningSettingUnavailable,
)
from local_auth import config as local_login_config  # noqa: E402
from stream_ingest.models import DeviceSetting  # noqa: E402
from utils import utils as backend_utils  # noqa: E402
from utils.auth import (  # noqa: E402
    ANONYMOUS_DECISION,
    AuthDecision,
    authorize_request,
)

SETTINGS = "/text-generation/settings"
REASONING_EFFORT = "/text-generation/settings/reasoning-effort"
KEY = "textGeneration.reasoningEffort"
LEVELS = ["off", "low", "high", "xhigh"]
NOW_S = 1_796_860_800.0
NOW_MS = int(NOW_S * 1000)
EARLIER_MS = NOW_MS - 86_400_000

JSON = {"content-type": "application/json"}
REFUSAL = "level must be one of off, low, high, xhigh"
NOT_INSTALLED = (
    "The reasoning effort setting is not available on this device: the "
    "llama.cpp runtime did not start.")


class Database:
    """A sqlite database of its own with the tables of the configuration
    database, and ``sessions``, the session factory a setting is given.

    An unwritable database gives sessions over a read-only connection, in
    which sqlite refuses the write. ``failures`` makes the next sessions
    fail to open, one each.
    """

    def __init__(self, directory):
        path = os.path.join(str(directory), "configuration.db")
        self._engine = create_engine(
            "sqlite:///" + path,
            connect_args={"check_same_thread": False, "timeout": 30})
        self._read_only_engine = create_engine(
            "sqlite:///file:{0}?mode=ro&uri=true".format(path),
            connect_args={"check_same_thread": False, "timeout": 30})
        Base.metadata.create_all(self._engine)
        self._sessions = sessionmaker(bind=self._engine)
        self._read_only_sessions = sessionmaker(bind=self._read_only_engine)
        self.writable = True
        self.failures = 0
        self.opened = 0

    def sessions(self):
        self.opened += 1
        if self.failures:
            self.failures -= 1
            raise sqlite3.OperationalError("unable to open database file")
        if not self.writable:
            return self._read_only_sessions()
        return self._sessions()

    def row(self):
        """The stored row of the setting as ``(value, updated_at)``, or
        ``None`` without one."""
        with self._sessions() as db:
            row = db.get(DeviceSetting, KEY)
            return None if row is None else (row.value, row.updated_at)

    def store(self, value, updated_at):
        with self._sessions() as db:
            db.add(DeviceSetting(key=KEY, value=value, updated_at=updated_at))
            db.commit()

    def close(self):
        self._engine.dispose()
        self._read_only_engine.dispose()


def document(level, updated_at=None, updated_by=None):
    return {"reasoningEffort": {
        "level": level, "default": "high",
        "levels": ["off", "low", "high", "xhigh"],
        "updatedAt": updated_at, "updatedBy": updated_by}}


@pytest.fixture
def database(tmp_path):
    database = Database(tmp_path)
    yield database
    database.close()


@pytest.fixture(autouse=True)
def open_access(monkeypatch):
    """A device without local login and without token authorization,
    whatever the image holds: its routes are open."""
    monkeypatch.setattr(
        local_login_config, "is_local_login_enabled", lambda: False)
    monkeypatch.setattr(
        backend_utils, "is_authorization_enabled_on_station", lambda: False)


@pytest.fixture
def install():
    """Installs a setting in the router, as ``app.py`` does, and restores
    what was installed before."""
    earlier = text_generation_settings._reasoning_setting
    yield text_generation_settings.set_reasoning_setting
    text_generation_settings.set_reasoning_setting(earlier)


@pytest.fixture
def setting(database, install):
    setting = ReasoningEffortSetting(database.sessions, clock=lambda: NOW_S)
    install(setting)
    return setting


@pytest.fixture
def app():
    """The router on an app with the two exception handlers of the
    LocalServer app."""
    app = FastAPI()
    app.add_exception_handler(
        RequestValidationError, request_validation_exception_handler)
    app.add_exception_handler(HTTPException, http_exception_handler)
    app.include_router(text_generation_settings.router)
    return app


@pytest.fixture
def client(app, setting):
    return TestClient(app)


def as_account(decision):
    """An authorization that accepts every request with this decision."""
    def authorize(request: Request):
        request.state.auth_decision = decision
    return authorize


def assert_refused(response, client, database):
    """422 with the finding on ``level``, and nothing changed."""
    assert response.status_code == 422, response.text
    assert response.json() == {
        "message": INVALID_LEVEL_REASON,
        "findings": [{"field": "level", "reason": INVALID_LEVEL_REASON}],
    }
    assert database.row() is None
    assert client.get(SETTINGS).json() == document("high")


def assert_malformed(response, client, database):
    """400 from the app's handler, and nothing changed."""
    assert response.status_code == 400, response.text
    body = response.json()
    assert set(body) == {"message", "request_id"}
    assert "json_invalid" in body["message"]
    assert database.row() is None
    assert client.get(SETTINGS).json() == document("high")


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------


def test_the_default_document(client, database):
    response = client.get(SETTINGS)

    assert response.status_code == 200, response.text
    assert response.json() == document("high")
    assert database.row() is None


@pytest.mark.parametrize("level", LEVELS)
def test_a_put_of_a_level_stores_it_and_answers_with_the_document(
        client, database, level):
    response = client.put(REASONING_EFFORT, json={"level": level})

    assert response.status_code == 200, response.text
    assert response.json() == document(level, NOW_MS, None)
    assert database.row() == ({"level": level, "updatedBy": None}, NOW_MS)
    assert client.get(SETTINGS).json() == document(level, NOW_MS, None)


def test_a_change_applies_to_the_next_read_of_the_level(client, setting):
    assert setting.current() == "high"

    client.put(REASONING_EFFORT, json={"level": "off"})

    assert setting.current() == "off"


def test_other_members_of_the_body_are_ignored(client, database):
    response = client.put(REASONING_EFFORT, json={
        "level": "low", "updatedBy": "someone", "default": "off"})

    assert response.status_code == 200, response.text
    assert response.json() == document("low", NOW_MS, None)
    assert database.row() == ({"level": "low", "updatedBy": None}, NOW_MS)


def test_a_second_setting_over_the_database_has_the_stored_level(
        client, database, install):
    client.put(REASONING_EFFORT, json={"level": "xhigh"})

    # A backend restart: a new setting over the same database.
    restarted = ReasoningEffortSetting(database.sessions)
    assert restarted.current() == "high"
    assert restarted.ensure_loaded() is True
    assert restarted.current() == "xhigh"
    install(restarted)
    assert client.get(SETTINGS).json() == document("xhigh", NOW_MS, None)


# ---------------------------------------------------------------------------
# What the PUT refuses
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("body", [
    {},
    {"level": "medium"},
    {"level": " LOW "},
    {"level": 3},
    {"level": None},
    {"level": ["low"]},
    {"level": {"level": "low"}},
    {"Level": "low"},
], ids=["no-level", "medium", "padded-upper-case", "number", "null", "list",
        "object", "other-key"])
def test_a_body_without_a_valid_level_answers_422(client, database, body):
    assert_refused(client.put(REASONING_EFFORT, json=body), client, database)


@pytest.mark.parametrize("content", [
    b'["low"]', b'"low"', b"null", b"3", b"true"],
    ids=["array", "string", "null", "number", "true"])
def test_a_body_that_is_no_json_object_answers_422(client, database, content):
    response = client.put(REASONING_EFFORT, content=content, headers=JSON)

    assert_refused(response, client, database)


@pytest.mark.parametrize("headers", [JSON, {}],
                         ids=["as-json", "no-content-type"])
def test_an_empty_body_answers_422(client, database, headers):
    response = client.put(REASONING_EFFORT, content=b"", headers=headers)

    assert_refused(response, client, database)


def test_a_body_sent_as_json_that_is_no_json_answers_400(client, database):
    response = client.put(
        REASONING_EFFORT, content=b'{"level": ', headers=JSON)

    assert_malformed(response, client, database)


@pytest.mark.parametrize("content", [b"level=low", b'{"level": '],
                         ids=["form", "cut-off"])
def test_a_body_with_no_content_type_that_is_no_json_answers_400(
        client, database, content):
    response = client.put(REASONING_EFFORT, content=content)

    assert "content-type" not in response.request.headers
    assert_malformed(response, client, database)


@pytest.mark.parametrize("headers", [JSON, {}],
                         ids=["as-json", "no-content-type"])
def test_a_body_that_is_not_utf_8_answers_400_and_nothing_is_stored(
        client, database, headers):
    """The body of this 400 depends on who finds the bytes. FastAPI
    answers a body it parses itself and cannot decode with a 400 of its
    own, on every route. Bytes that reach the handler, which a body with
    no content type does under FastAPI 0.162.5, get the answer of a body
    that is no JSON."""
    response = client.put(
        REASONING_EFFORT, content=b'{"level": "\xff"}', headers=headers)

    assert response.status_code == 400, response.text
    assert database.row() is None
    assert client.get(SETTINGS).json() == document("high")


def test_a_json_object_with_no_content_type_is_stored(client, database):
    response = client.put(REASONING_EFFORT, content=b'{"level": "low"}')

    assert "content-type" not in response.request.headers
    assert response.status_code == 200, response.text
    assert response.json() == document("low", NOW_MS, None)
    assert database.row() == ({"level": "low", "updatedBy": None}, NOW_MS)


def test_a_json_array_with_no_content_type_answers_422(client, database):
    response = client.put(REASONING_EFFORT, content=b'["low"]')

    assert_refused(response, client, database)


@pytest.mark.parametrize("content_type", [
    "text/plain", "application/x-www-form-urlencoded",
    "application/octet-stream"])
def test_a_body_of_another_content_type_answers_422(
        client, database, content_type):
    response = client.put(
        REASONING_EFFORT, content=b'{"level": "low"}',
        headers={"content-type": content_type})

    assert_refused(response, client, database)


@pytest.mark.parametrize("content_type", [
    "application/json; charset=utf-8", "application/merge-patch+json"])
def test_a_body_of_a_json_content_type_is_stored(
        client, database, content_type):
    response = client.put(
        REASONING_EFFORT, content=b'{"level": "low"}',
        headers={"content-type": content_type})

    assert response.status_code == 200, response.text
    assert database.row() == ({"level": "low", "updatedBy": None}, NOW_MS)


def test_a_refused_put_leaves_the_stored_level(client, database):
    client.put(REASONING_EFFORT, json={"level": "low"})

    refused = client.put(REASONING_EFFORT, json={"level": "medium"})
    malformed = client.put(REASONING_EFFORT, content=b"level=off")

    assert (refused.status_code, malformed.status_code) == (422, 400)
    assert database.row() == ({"level": "low", "updatedBy": None}, NOW_MS)
    assert client.get(SETTINGS).json() == document("low", NOW_MS, None)


# ---------------------------------------------------------------------------
# The fixed text of the 422
# ---------------------------------------------------------------------------


class SettingDouble:
    """Stands in for the installed setting: ``set()`` raises ``error``."""

    def __init__(self, error):
        self.error = error
        self.calls = []

    def ensure_loaded(self):
        return True

    def set(self, level, actor=None):
        self.calls.append((level, actor))
        raise self.error


def test_the_refusal_is_one_fixed_text_that_names_the_runtimes_levels():
    """The route's module holds the sentence as a literal, because it
    imports nothing of the runtime when it is imported. The levels are
    the runtime's all the same."""
    assert INVALID_LEVEL_REASON == REFUSAL
    assert INVALID_LEVEL_REASON == (
        "level must be one of " + ", ".join(REASONING_EFFORT_LEVELS))
    assert list(REASONING_EFFORT_LEVELS) == LEVELS


@pytest.mark.parametrize("content", [
    b'{"level": "medium-4711"}',
    b'{"level": 4711}',
    b'{"level": ["value-4711"]}',
    b'{"level": {"value-4711": 4711}}',
    b'{"level": null}',
    b'{"other-4711": "low"}',
    b'["value-4711"]',
    b"",
], ids=["string", "number", "list", "object", "null", "no-level",
        "no-object", "empty"])
def test_every_refused_value_gets_the_same_body_with_nothing_of_the_request(
        client, database, content):
    response = client.put(REASONING_EFFORT, content=content, headers=JSON)

    assert response.status_code == 422, response.text
    assert response.json() == {
        "message": INVALID_LEVEL_REASON,
        "findings": [{"field": "level", "reason": INVALID_LEVEL_REASON}],
    }
    assert response.json() == {
        "message": "level must be one of off, low, high, xhigh",
        "findings": [{
            "field": "level",
            "reason": "level must be one of off, low, high, xhigh"}],
    }
    assert "4711" not in response.text
    assert database.row() is None


def test_a_refusal_holds_nothing_of_the_text_of_the_settings_error(
        app, install):
    """The setting decides whether a level is valid. The route answers
    its ``ValueError`` and reads nothing from it."""
    setting = SettingDouble(ValueError(
        "another text 4711: /aws_dda/configuration.db, line 12"))
    install(setting)

    response = TestClient(app).put(REASONING_EFFORT, json={"level": "low"})

    assert setting.calls == [("low", None)]
    assert response.status_code == 422, response.text
    assert response.json() == {
        "message": INVALID_LEVEL_REASON,
        "findings": [{"field": "level", "reason": INVALID_LEVEL_REASON}],
    }
    for part in ("another", "4711", "aws_dda", "line 12"):
        assert part not in response.text


def test_the_handler_binds_no_name_to_the_value_error():
    """Nothing can be read from an error that has no name."""
    tree = ast.parse(inspect.getsource(text_generation_settings))
    [handler] = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and node.name == "put_reasoning_effort"]
    clauses = [
        node for node in ast.walk(handler)
        if isinstance(node, ast.ExceptHandler)
        and isinstance(node.type, ast.Name) and node.type.id == "ValueError"]

    assert len(clauses) == 1
    assert clauses[0].name is None


def test_the_503_carries_the_sentence_of_the_settings_error_as_before(
        app, install):
    setting = SettingDouble(ReasoningSettingUnavailable(
        "The reasoning effort low could not be stored (OperationalError)"))
    install(setting)

    response = TestClient(app).put(REASONING_EFFORT, json={"level": "low"})

    assert response.status_code == 503, response.text
    body = response.json()
    assert set(body) == {"message", "request_id"}
    assert body["message"] == (
        "The reasoning effort low could not be stored (OperationalError)")


# ---------------------------------------------------------------------------
# A database that cannot be read or written
# ---------------------------------------------------------------------------


def test_a_get_after_a_failed_read_reads_the_row_again(
        app, database, install):
    database.store({"level": "low", "updatedBy": "op1"}, EARLIER_MS)
    database.failures = 1
    setting = ReasoningEffortSetting(database.sessions)
    # The read when the backend starts fails.
    assert setting.ensure_loaded() is False
    assert setting.current() == "high"
    install(setting)

    response = TestClient(app).get(SETTINGS)

    assert response.status_code == 200, response.text
    assert response.json() == document("low", EARLIER_MS, "op1")
    assert setting.current() == "low"


def test_a_get_answers_with_the_default_until_a_read_succeeds(
        app, database, install):
    database.store({"level": "low", "updatedBy": "op1"}, EARLIER_MS)
    database.failures = 3
    setting = ReasoningEffortSetting(database.sessions)
    assert setting.ensure_loaded() is False
    install(setting)
    client = TestClient(app)

    answers = [client.get(SETTINGS) for _ in range(4)]

    assert [response.status_code for response in answers] == [200] * 4
    assert [response.json() for response in answers] == [
        document("high"), document("high"),
        document("low", EARLIER_MS, "op1"),
        document("low", EARLIER_MS, "op1")]
    # One read by each request until one succeeded, and none after that.
    assert database.opened == 4


def test_a_put_after_a_failed_read_reads_the_row_and_stores_the_level(
        app, database, install):
    database.store({"level": "low", "updatedBy": "op1"}, EARLIER_MS)
    database.failures = 1
    setting = ReasoningEffortSetting(database.sessions, clock=lambda: NOW_S)
    assert setting.ensure_loaded() is False
    install(setting)

    response = TestClient(app).put(REASONING_EFFORT, json={"level": "off"})

    assert response.status_code == 200, response.text
    assert response.json() == document("off", NOW_MS, None)
    assert database.row() == ({"level": "off", "updatedBy": None}, NOW_MS)


def test_a_write_that_fails_answers_503_and_the_level_stays(
        client, database, setting):
    client.put(REASONING_EFFORT, json={"level": "low"})
    database.writable = False

    response = client.put(REASONING_EFFORT, json={"level": "xhigh"})

    assert response.status_code == 503, response.text
    body = response.json()
    assert set(body) == {"message", "request_id"}
    assert body["message"] == (
        "The reasoning effort xhigh could not be stored (OperationalError)")
    assert setting.current() == "low"
    assert client.get(SETTINGS).json() == document("low", NOW_MS, None)
    database.writable = True
    assert database.row() == ({"level": "low", "updatedBy": None}, NOW_MS)


def test_a_put_while_the_database_cannot_be_read_answers_503(
        app, database, install):
    database.failures = 10
    setting = ReasoningEffortSetting(database.sessions)
    install(setting)

    response = TestClient(app).put(REASONING_EFFORT, json={"level": "low"})

    assert response.status_code == 503, response.text
    assert response.json()["message"] == (
        "The reasoning effort low could not be stored (OperationalError)")
    assert setting.current() == "high"
    database.failures = 0
    assert database.row() is None


# ---------------------------------------------------------------------------
# Accounts and authorization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("decision, account", [
    (AuthDecision("local_session", "op1@example.com", "Operator", None),
     "op1@example.com"),
    (AuthDecision("existing_token_auth", "station-admin", None, 1796864400),
     "station-admin"),
    (ANONYMOUS_DECISION, None),
    (AuthDecision("local_session", "", "Operator", None), None),
], ids=["local-session", "token", "anonymous", "no-name"])
def test_the_account_of_the_request_is_stored_with_the_change(
        app, client, database, decision, account):
    app.dependency_overrides[authorize_request] = as_account(decision)

    response = client.put(REASONING_EFFORT, json={"level": "low"})

    assert response.status_code == 200, response.text
    assert response.json() == document("low", NOW_MS, account)
    assert database.row() == ({"level": "low", "updatedBy": account}, NOW_MS)
    assert client.get(SETTINGS).json() == document("low", NOW_MS, account)


def test_open_access_stores_no_account(client, database):
    # No override: the real authorization, on a device with open access.
    response = client.put(REASONING_EFFORT, json={"level": "low"})

    assert response.json()["reasoningEffort"]["updatedBy"] is None
    assert database.row()[0]["updatedBy"] is None


def test_with_local_login_a_request_without_a_credential_gets_401(
        client, database, setting, monkeypatch):
    monkeypatch.setattr(
        local_login_config, "is_local_login_enabled", lambda: True)

    read = client.get(SETTINGS)
    change = client.put(REASONING_EFFORT, json={"level": "low"})

    for response in (read, change):
        assert response.status_code == 401, response.text
        assert response.json()["message"] == "Not authenticated"
        assert "reasoningEffort" not in response.json()
    assert database.row() is None
    assert setting.current() == "high"
    # The refused requests did not reach the setting.
    assert database.opened == 0


# ---------------------------------------------------------------------------
# No setting installed
# ---------------------------------------------------------------------------


def test_without_an_installed_setting_both_routes_answer_503(app, install):
    install(None)
    client = TestClient(app)

    read = client.get(SETTINGS)
    change = client.put(REASONING_EFFORT, json={"level": "low"})

    for response in (read, change):
        assert response.status_code == 503, response.text
        body = response.json()
        assert set(body) == {"message", "request_id"}
        assert body["message"] == NOT_INSTALLED


# ---------------------------------------------------------------------------
# _body_from_bytes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("content, value", [
    (b'{"level": "low"}', {"level": "low"}),
    (b' {"level": "xhigh", "note": [1, 2]} ', {
        "level": "xhigh", "note": [1, 2]}),
    (b'["low"]', ["low"]),
    (b'"low"', "low"),
    (b"null", None),
    (b"3", 3),
    ('{"level": "low"}'.encode("utf-16"), {"level": "low"}),
])
@pytest.mark.parametrize("content_type", ["", None])
def test_bytes_with_no_content_type_are_parsed_as_json(
        content, value, content_type):
    assert _body_from_bytes(content, content_type) == value


@pytest.mark.parametrize("content, position, message", [
    (b'{"level": ', 10, "Expecting value"),
    (b"level=low", 0, "Expecting value"),
    (b'{"level": "low"} trailing', 17, "Extra data"),
])
def test_bytes_that_do_not_parse_raise_the_error_of_a_malformed_body(
        content, position, message):
    with pytest.raises(RequestValidationError) as raised:
        _body_from_bytes(content, "")

    assert raised.value.errors() == [{
        "type": "json_invalid",
        "loc": ("body", position),
        "msg": "JSON decode error",
        "input": {},
        "ctx": {"error": message},
    }]
    assert raised.value.body == content.decode("utf-8")


def test_bytes_that_are_not_utf_8_raise_the_error_of_a_malformed_body():
    content = b'{"level": "\xff"}'

    with pytest.raises(RequestValidationError) as raised:
        _body_from_bytes(content, None)

    [error] = raised.value.errors()
    assert error["type"] == "json_invalid"
    assert error["loc"] == ("body", 11)
    assert error["msg"] == "JSON decode error"
    assert error["input"] == {}
    assert "utf-8" in error["ctx"]["error"]
    assert raised.value.body == content


@pytest.mark.parametrize("content_type", ["", None, "application/json",
                                          "text/plain"])
def test_an_empty_bytes_body_is_none(content_type):
    assert _body_from_bytes(b"", content_type) is None


@pytest.mark.parametrize("content_type", [
    "text/plain", "application/octet-stream",
    "application/x-www-form-urlencoded", "application/json"])
def test_bytes_with_a_content_type_are_returned_unchanged(content_type):
    content = b'{"level": "low"}'

    assert _body_from_bytes(content, content_type) is content


@pytest.mark.parametrize("body", [
    {"level": "low"}, {}, ["low"], "low", "", 3, 0, True, None])
@pytest.mark.parametrize("content_type", ["", None, "application/json"])
def test_a_body_that_is_not_bytes_is_returned_unchanged(body, content_type):
    assert _body_from_bytes(body, content_type) is body
