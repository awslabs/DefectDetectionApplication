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
"""Tests of ``POST /local-auth/logout`` (endpoints/local_auth.py).

Exercised through FastAPI's TestClient against an app that carries both
local-auth routers, so every request to the route passes the real
``authorize_request`` dependency. A real credential file (PBKDF2 verifiers
at a reduced iteration count), the real attempt tracker, the real token
code and a real record of ended sessions run underneath. Only the file
paths and the two sign-in settings are injected, and the record is over
``tmp_path``.

What is held: the route ends the one session whose token the request
carries, on the station and across a restart of the backend; other sessions
of the account go on; and with no sign-in on the station the route answers
204 and neither the route nor the authorization uses the record.
"""
import base64
import hashlib
import json
import logging
import os
import stat
import types

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import endpoints.local_auth as local_auth_endpoints
from local_auth import config as local_login_config
from local_auth import credential_cache, lockout, session_revocations, session_tokens
from local_auth.credential_cache import CredentialCache
from local_auth.lockout import LockoutTracker
from local_auth.session_revocations import SessionRevocations
from utils import auth as auth_module
from utils import utils as station_utils
from utils.auth import authorize_credential

# Reduced PBKDF2 cost so each login verification is fast; the parser only
# requires a positive iteration count.
TEST_ITERATIONS = 1000
ACCOUNT = "made-up-login"
PASSWORD = "made-up-0000"
REMOTE_BEARER = "made-up-opaque-bearer"
AUTH_SETTINGS = {
    "clientId": "made-up-client-id",
    "clientSecret": "made-up-0000",
    "introspectEndpoint": "https://idp.example.com/oauth2/introspect",
}


def make_verifier(password, iterations=TEST_ITERATIONS):
    salt = b"0123456789abcdef"
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return {
        "algorithm": "pbkdf2-sha256",
        "iterations": iterations,
        "salt": base64.b64encode(salt).decode("ascii"),
        "hash": base64.b64encode(digest).decode("ascii"),
    }


class _ClientAddressInjector:
    """ASGI wrapper setting scope['client'] when the test client leaves it
    unset: AccessLogRoute's request logging reads request.client."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not scope.get("client"):
            scope["client"] = ("testclient", 50000)
        await self.app(scope, receive, send)


class _MustNotBeUsed:
    """Stands in for the record of ended sessions where the station must
    not use it: either call fails the request, and with it the test."""

    def revoke(self, token_id, expires_at):
        raise AssertionError("the record of ended sessions was written")

    def is_revoked(self, token_id, now=None):
        raise AssertionError("the record of ended sessions was asked")


@pytest.fixture
def revocations_path(tmp_path):
    return tmp_path / "local_session_revocations.json"


@pytest.fixture
def client(tmp_path, monkeypatch, revocations_path):
    """TestClient over an app with both local-auth routers. The credential
    file, the attempt tracker, the secret path and the record of ended
    sessions are injected; local login is on and token authentication off."""
    cache_path = tmp_path / "local_credential_cache.json"
    cache_path.write_text(
        json.dumps(
            {
                "version": 1,
                "syncId": "test-sync",
                "accounts": {
                    ACCOUNT: {
                        "email": "made-up-login@example.com",
                        "role": "Operator",
                        "enabled": True,
                        "verifier": make_verifier(PASSWORD),
                    }
                },
            }
        )
    )
    monkeypatch.setattr(
        credential_cache, "_default_cache", CredentialCache(str(cache_path))
    )
    monkeypatch.setattr(lockout, "_default_tracker", LockoutTracker())

    secret_path = tmp_path / "local_session_secret"
    real_get_or_create_secret = session_tokens.get_or_create_secret
    monkeypatch.setattr(
        session_tokens,
        "get_or_create_secret",
        lambda path=str(secret_path): real_get_or_create_secret(path),
    )
    monkeypatch.setattr(
        session_revocations,
        "_default_revocations",
        SessionRevocations(str(revocations_path)),
    )

    set_local_login_enabled(monkeypatch, True)
    set_token_authentication_enabled(monkeypatch, False)

    app = FastAPI()
    app.include_router(local_auth_endpoints.router)
    app.include_router(local_auth_endpoints.authenticated_router)
    return TestClient(_ClientAddressInjector(app))


def set_local_login_enabled(monkeypatch, enabled):
    monkeypatch.setattr(
        local_login_config, "is_local_login_enabled", lambda: enabled
    )


def set_token_authentication_enabled(monkeypatch, enabled):
    """The station's other sign-in. When on, the one bearer REMOTE_BEARER
    is the identity provider's active token."""
    monkeypatch.setattr(
        station_utils, "is_authorization_enabled_on_station", lambda: enabled
    )
    monkeypatch.setattr(
        station_utils,
        "get_authorization_settings_from_file",
        lambda: dict(AUTH_SETTINGS),
    )
    monkeypatch.setattr(
        auth_module,
        "validate_remotely",
        lambda token, clientId, clientSecret, introspectEndpoint: types.SimpleNamespace(
            status_code=200,
            json=lambda: {"active": token == REMOTE_BEARER, "username": "remote-user"},
        ),
    )


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def sign_in(client):
    response = client.post(
        "/local-auth/login", json={"username": ACCOUNT, "password": PASSWORD}
    )
    assert response.status_code == 200
    return response.json()["token"]


def whoami(client, token=None):
    return client.get(
        "/local-auth/whoami", headers=bearer(token) if token is not None else {}
    )


def sign_out(client, token=None):
    return client.post(
        "/local-auth/logout", headers=bearer(token) if token is not None else {}
    )


def token_payload(token):
    payload_b64 = token.split(".")[0]
    padding = "=" * (-len(payload_b64) % 4)
    return json.loads(base64.urlsafe_b64decode(payload_b64 + padding))


class _ListHandler(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


@pytest.fixture
def route_log_records():
    """The records of the route module's own logger, INFO included, taken
    at the logger itself so that the root logger's level does not matter."""
    handler = _ListHandler()
    logger = logging.getLogger(local_auth_endpoints.__name__)
    old_level, old_disabled = logger.level, logger.disabled
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    logger.disabled = False
    yield handler.records
    logger.removeHandler(handler)
    logger.setLevel(old_level)
    logger.disabled = old_disabled


class TestSignOut:
    def test_token_is_refused_after_the_sign_out(self, client):
        token = sign_in(client)
        before = whoami(client, token)
        assert before.status_code == 200
        assert before.json()["username"] == ACCOUNT
        assert before.json()["source"] == "local_session"

        response = sign_out(client, token)
        assert response.status_code == 204
        assert response.content == b""

        after = whoami(client, token)
        assert after.status_code == 401
        assert after.headers["WWW-Authenticate"] == "Bearer"

    def test_second_session_of_the_account_goes_on(self, client):
        ended = sign_in(client)
        other = sign_in(client)

        assert sign_out(client, ended).status_code == 204

        assert whoami(client, ended).status_code == 401
        still_valid = whoami(client, other)
        assert still_valid.status_code == 200
        assert still_valid.json()["username"] == ACCOUNT

    def test_account_signs_in_again_after_the_sign_out(self, client):
        assert sign_out(client, sign_in(client)).status_code == 204
        assert whoami(client, sign_in(client)).status_code == 200

    def test_token_in_a_query_parameter_is_refused_after_the_sign_out(self, client):
        # The routes that take the token in the address (pictures, downloads)
        # judge it with authorize_credential.
        token = sign_in(client)
        assert authorize_credential(token).source == "local_session"

        assert sign_out(client, token).status_code == 204

        with pytest.raises(HTTPException) as refused:
            authorize_credential(token)
        assert refused.value.status_code == 401

    def test_record_holds_the_token_id_until_the_expiry_of_the_token(
        self, client, revocations_path
    ):
        token = sign_in(client)
        assert not revocations_path.exists()

        assert sign_out(client, token).status_code == 204

        payload = token_payload(token)
        assert json.loads(revocations_path.read_text()) == {
            "version": 1,
            "revoked": {payload["jti"]: payload["exp"]},
        }
        assert stat.S_IMODE(os.stat(revocations_path).st_mode) == 0o600

    def test_session_stays_ended_for_a_second_record_over_the_same_file(
        self, client, monkeypatch, revocations_path
    ):
        """The backend after a restart: a new record reads the file."""
        ended = sign_in(client)
        other = sign_in(client)
        assert sign_out(client, ended).status_code == 204

        after_restart = SessionRevocations(str(revocations_path))
        assert after_restart.is_revoked(token_payload(ended)["jti"]) is True
        assert after_restart.is_revoked(token_payload(other)["jti"]) is False

        monkeypatch.setattr(session_revocations, "_default_revocations", after_restart)
        assert whoami(client, ended).status_code == 401
        assert whoami(client, other).status_code == 200

    def test_session_ends_when_the_record_cannot_be_written(
        self, client, monkeypatch, tmp_path
    ):
        # The directory does not exist, and the record makes none: the id
        # is kept in memory, and the route answers as for a written record.
        unwritable = tmp_path / "no-such-directory" / "local_session_revocations.json"
        monkeypatch.setattr(
            session_revocations,
            "_default_revocations",
            SessionRevocations(str(unwritable)),
        )
        token = sign_in(client)

        assert sign_out(client, token).status_code == 204

        assert whoami(client, token).status_code == 401
        assert not unwritable.parent.exists()

    def test_second_sign_out_with_the_same_token_is_answered_401(
        self, client, revocations_path
    ):
        token = sign_in(client)
        assert sign_out(client, token).status_code == 204

        again = sign_out(client, token)
        assert again.status_code == 401
        assert list(json.loads(revocations_path.read_text())["revoked"]) == [
            token_payload(token)["jti"]
        ]

    def test_sign_out_is_logged_once_with_the_account_name_and_no_token(
        self, client, route_log_records
    ):
        token = sign_in(client)
        route_log_records.clear()

        assert sign_out(client, token).status_code == 204

        assert [record.levelno for record in route_log_records] == [logging.INFO]
        message = route_log_records[0].getMessage()
        assert ACCOUNT in message
        assert token not in message
        assert token.split(".")[1] not in message


class TestRequestWithoutALocalSession:
    def test_request_without_a_credential_is_answered_401_while_local_login_is_on(
        self, client, revocations_path
    ):
        response = sign_out(client)
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert not revocations_path.exists()

    def test_request_with_a_credential_the_station_does_not_accept_is_answered_401(
        self, client, revocations_path
    ):
        assert sign_out(client, "made-up.token").status_code == 401
        assert sign_out(client, REMOTE_BEARER).status_code == 401
        assert not revocations_path.exists()

    def test_bearer_of_token_authentication_is_answered_204_and_stays_valid(
        self, client, monkeypatch, revocations_path, route_log_records
    ):
        set_token_authentication_enabled(monkeypatch, True)
        assert whoami(client, REMOTE_BEARER).json()["source"] == "existing_token_auth"

        response = sign_out(client, REMOTE_BEARER)
        assert response.status_code == 204
        assert response.content == b""

        assert not revocations_path.exists()
        assert route_log_records == []
        assert whoami(client, REMOTE_BEARER).status_code == 200

    def test_local_session_ends_while_token_authentication_is_on_too(
        self, client, monkeypatch
    ):
        set_token_authentication_enabled(monkeypatch, True)
        token = sign_in(client)
        assert whoami(client, token).json()["source"] == "local_session"

        assert sign_out(client, token).status_code == 204

        assert whoami(client, token).status_code == 401
        assert whoami(client, REMOTE_BEARER).status_code == 200


class TestStationWithoutSignIn:
    """Local login off and token authentication off: the station answers
    every request, and nothing of the sign-out takes part."""

    @pytest.fixture
    def open_client(self, client, monkeypatch):
        token = sign_in(client)
        set_local_login_enabled(monkeypatch, False)
        monkeypatch.setattr(
            session_revocations, "_default_revocations", _MustNotBeUsed()
        )
        return types.SimpleNamespace(client=client, earlier_token=token)

    def test_route_answers_204_and_does_nothing(
        self, open_client, revocations_path, tmp_path, route_log_records
    ):
        files_before = sorted(os.listdir(tmp_path))

        without_credential = sign_out(open_client.client)
        assert without_credential.status_code == 204
        assert without_credential.content == b""
        with_credential = sign_out(open_client.client, open_client.earlier_token)
        assert with_credential.status_code == 204
        assert with_credential.content == b""

        assert not revocations_path.exists()
        assert sorted(os.listdir(tmp_path)) == files_before
        assert route_log_records == []

    def test_authorization_does_not_ask_the_record(self, open_client):
        assert authorize_credential(None) is None
        assert authorize_credential(open_client.earlier_token) is None

        for token in (None, open_client.earlier_token):
            response = whoami(open_client.client, token)
            assert response.status_code == 200
            assert response.json() == {
                "username": "anonymous",
                "role": None,
                "source": "anonymous",
            }

    def test_token_authentication_alone_does_not_ask_the_record(
        self, open_client, monkeypatch
    ):
        set_token_authentication_enabled(monkeypatch, True)

        assert whoami(open_client.client, REMOTE_BEARER).status_code == 200
        assert sign_out(open_client.client, REMOTE_BEARER).status_code == 204
        # A local session's token is not accepted while local login is off:
        # it goes to the identity provider, which does not know it.
        assert sign_out(open_client.client, open_client.earlier_token).status_code == 401
