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
"""Unit tests for local_auth.session_tokens.

Feature: portal-user-manager (Requirements 8.2, 8.5, 8.6, 8.7).
"""
import base64
import hashlib
import hmac
import json
import os
import stat

import pytest

from local_auth.session_revocations import SessionRevocations
from local_auth.session_tokens import (
    SECRET_NUM_BYTES,
    TOKEN_LIFETIME_SECONDS,
    AuthError,
    get_or_create_secret,
    issue_token,
    token_id_and_expiry,
    validate_token,
)

SECRET = b"\x01" * 32
OTHER_SECRET = b"\x02" * 32
NOW = 1_700_000_000


def make_cache(enabled=True, username="operator1"):
    return {
        "accounts": {
            username: {"email": "op1@example.com", "role": "Operator", "enabled": enabled}
        }
    }


def decode_payload(token):
    payload_b64 = token.split(".")[0]
    padding = "=" * (-len(payload_b64) % 4)
    return json.loads(base64.urlsafe_b64decode(payload_b64 + padding))


class TestIssueToken:
    def test_payload_fields_and_12_hour_expiry(self):
        token = issue_token(SECRET, "operator1", "Operator", NOW)
        payload = decode_payload(token)
        assert payload["sub"] == "operator1"
        assert payload["role"] == "Operator"
        assert payload["iat"] == NOW
        assert payload["exp"] == NOW + 43_200
        assert TOKEN_LIFETIME_SECONDS == 43_200
        assert payload["jti"]

    def test_token_structure_is_two_base64url_segments(self):
        token = issue_token(SECRET, "operator1", "Operator", NOW)
        segments = token.split(".")
        assert len(segments) == 2
        allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
        assert all(set(segment) <= allowed for segment in segments)

    def test_jti_unique_per_token(self):
        first = issue_token(SECRET, "operator1", "Operator", NOW)
        second = issue_token(SECRET, "operator1", "Operator", NOW)
        assert decode_payload(first)["jti"] != decode_payload(second)["jti"]


class TestValidateToken:
    def test_round_trip_returns_account(self):
        cache = make_cache()
        token = issue_token(SECRET, "operator1", "Operator", NOW)
        account = validate_token(SECRET, token, NOW + 100, cache)
        assert account == cache["accounts"]["operator1"]

    def test_expired_at_exact_boundary_rejected(self):
        token = issue_token(SECRET, "operator1", "Operator", NOW)
        result = validate_token(SECRET, token, NOW + 43_200, make_cache())
        assert isinstance(result, AuthError)

    def test_valid_one_second_before_expiry(self):
        token = issue_token(SECRET, "operator1", "Operator", NOW)
        result = validate_token(SECRET, token, NOW + 43_199, make_cache())
        assert not isinstance(result, AuthError)

    def test_wrong_secret_rejected(self):
        token = issue_token(OTHER_SECRET, "operator1", "Operator", NOW)
        result = validate_token(SECRET, token, NOW, make_cache())
        assert isinstance(result, AuthError)

    def test_tampered_payload_rejected(self):
        token = issue_token(SECRET, "operator1", "Operator", NOW)
        payload_b64, signature_b64 = token.split(".")
        forged_payload = dict(decode_payload(token), role="PortalAdmin")
        forged_b64 = (
            base64.urlsafe_b64encode(
                json.dumps(forged_payload, separators=(",", ":"), sort_keys=True).encode()
            )
            .rstrip(b"=")
            .decode()
        )
        result = validate_token(SECRET, forged_b64 + "." + signature_b64, NOW, make_cache())
        assert isinstance(result, AuthError)

    def test_malformed_structures_rejected(self):
        cache = make_cache()
        for bad in ["", "onesegment", "a.b.c", ".", "x.", ".y", "not base64!.sig"]:
            assert isinstance(validate_token(SECRET, bad, NOW, cache), AuthError)

    def test_account_absent_from_cache_rejected(self):
        token = issue_token(SECRET, "ghost", "Operator", NOW)
        result = validate_token(SECRET, token, NOW, make_cache())
        assert isinstance(result, AuthError)

    def test_disabled_account_rejected_revocation_on_disable(self):
        # D6: a token issued while enabled is rejected once the account is
        # marked disabled in the credential cache (Requirement 8.6).
        token = issue_token(SECRET, "operator1", "Operator", NOW)
        assert not isinstance(validate_token(SECRET, token, NOW, make_cache(enabled=True)), AuthError)
        assert isinstance(validate_token(SECRET, token, NOW, make_cache(enabled=False)), AuthError)

    def test_empty_cache_rejected(self):
        token = issue_token(SECRET, "operator1", "Operator", NOW)
        assert isinstance(validate_token(SECRET, token, NOW, {}), AuthError)

    def test_get_account_style_cache_supported(self):
        class Store:
            def __init__(self, accounts):
                self._accounts = accounts

            def get_account(self, username):
                return self._accounts.get(username)

        token = issue_token(SECRET, "operator1", "Operator", NOW)
        store = Store({"operator1": {"role": "Operator", "enabled": True}})
        assert not isinstance(validate_token(SECRET, token, NOW, store), AuthError)
        assert isinstance(validate_token(SECRET, token, NOW, Store({})), AuthError)


ACCOUNT = "made-up-login"


def encode_segment(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def encode_payload(payload):
    return encode_segment(json.dumps(payload).encode("utf-8"))


def sign_payload(secret, payload_b64):
    """A token over ``payload_b64`` in the format ``issue_token`` documents."""
    signature = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
    return payload_b64 + "." + encode_segment(signature)


class _MustNotBeAsked:
    """Stands in for the record of ended sessions where validation must
    have decided before it comes to the record."""

    def is_revoked(self, token_id, now=None):
        raise AssertionError("the record of ended sessions was asked")


class _RecordingRevocations:
    """Stands in for the record of ended sessions and notes what it is
    asked."""

    def __init__(self):
        self.asked = []

    def is_revoked(self, token_id, now=None):
        self.asked.append((token_id, now))
        return False


class TestValidateTokenOfAnEndedSession:
    @pytest.fixture
    def revocations(self, tmp_path):
        return SessionRevocations(
            str(tmp_path / "local_session_revocations.json"), clock=lambda: NOW
        )

    def test_token_whose_id_is_recorded_is_refused(self, revocations):
        cache = make_cache(username=ACCOUNT)
        token = issue_token(SECRET, ACCOUNT, "Operator", NOW)
        valid = validate_token(SECRET, token, NOW + 100, cache, revocations=revocations)
        assert valid == cache["accounts"][ACCOUNT]

        revocations.revoke(*token_id_and_expiry(token))
        result = validate_token(SECRET, token, NOW + 100, cache, revocations=revocations)
        assert isinstance(result, AuthError)
        assert result.reason == "session ended"

    def test_another_token_of_the_same_account_is_not_refused(self, revocations):
        cache = make_cache(username=ACCOUNT)
        ended = issue_token(SECRET, ACCOUNT, "Operator", NOW)
        other = issue_token(SECRET, ACCOUNT, "Operator", NOW)
        revocations.revoke(*token_id_and_expiry(ended))

        result = validate_token(SECRET, other, NOW + 100, cache, revocations=revocations)
        assert result == cache["accounts"][ACCOUNT]

    def test_without_a_record_the_result_is_what_it_was(self, revocations):
        cache = make_cache(username=ACCOUNT)
        token = issue_token(SECRET, ACCOUNT, "Operator", NOW)
        revocations.revoke(*token_id_and_expiry(token))

        account = cache["accounts"][ACCOUNT]
        assert validate_token(SECRET, token, NOW + 100, cache) == account
        assert validate_token(SECRET, token, NOW + 100, cache, revocations=None) == account

    def test_record_is_asked_for_the_token_id_at_the_given_time(self):
        revocations = _RecordingRevocations()
        token = issue_token(SECRET, ACCOUNT, "Operator", NOW)
        validate_token(
            SECRET, token, NOW + 100, make_cache(username=ACCOUNT), revocations=revocations
        )
        assert revocations.asked == [(decode_payload(token)["jti"], NOW + 100)]

    def test_expired_token_is_refused_as_expired_without_asking_the_record(self):
        token = issue_token(SECRET, ACCOUNT, "Operator", NOW)
        result = validate_token(
            SECRET,
            token,
            NOW + TOKEN_LIFETIME_SECONDS,
            make_cache(username=ACCOUNT),
            revocations=_MustNotBeAsked(),
        )
        assert result == AuthError("token expired")

    def test_token_of_another_secret_is_refused_without_asking_the_record(self):
        token = issue_token(OTHER_SECRET, ACCOUNT, "Operator", NOW)
        result = validate_token(
            SECRET, token, NOW, make_cache(username=ACCOUNT), revocations=_MustNotBeAsked()
        )
        assert result == AuthError("invalid signature")

    def test_ended_session_is_refused_before_the_account_is_looked_up(self, revocations):
        class _MustNotBeRead:
            def get_account(self, username):
                raise AssertionError("the account was looked up")

        token = issue_token(SECRET, ACCOUNT, "Operator", NOW)
        revocations.revoke(*token_id_and_expiry(token))
        result = validate_token(
            SECRET, token, NOW + 100, _MustNotBeRead(), revocations=revocations
        )
        assert result == AuthError("session ended")

    def test_token_without_an_id_is_valid_as_before(self):
        payload = {"sub": ACCOUNT, "role": "Operator", "iat": NOW, "exp": NOW + 60}
        token = sign_payload(SECRET, encode_payload(payload))
        cache = make_cache(username=ACCOUNT)

        result = validate_token(SECRET, token, NOW, cache, revocations=_MustNotBeAsked())
        assert result == cache["accounts"][ACCOUNT]


class TestTokenIdAndExpiry:
    def test_gives_the_id_and_the_expiry_of_an_issued_token(self):
        token = issue_token(SECRET, ACCOUNT, "Operator", NOW)
        payload = decode_payload(token)
        assert token_id_and_expiry(token) == (payload["jti"], NOW + TOKEN_LIFETIME_SECONDS)

    def test_reads_the_payload_and_leaves_the_signature_to_the_caller(self):
        token = issue_token(SECRET, ACCOUNT, "Operator", NOW)
        payload_b64 = token.split(".")[0]
        payload = decode_payload(token)
        assert token_id_and_expiry(payload_b64 + ".c2lnbmF0dXJl") == (
            payload["jti"],
            payload["exp"],
        )

    @pytest.mark.parametrize(
        "token",
        [None, 17, b"a.b", "", "onesegment", "a.b.c", ".", "x.", ".y", "not base64!.sig"],
    )
    def test_gives_none_for_a_token_without_the_two_segments_or_a_payload(self, token):
        assert token_id_and_expiry(token) is None

    @pytest.mark.parametrize(
        "payload",
        [
            [],
            "text",
            7,
            None,
            {},
            {"exp": NOW + 60},
            {"jti": "", "exp": NOW + 60},
            {"jti": 7, "exp": NOW + 60},
            {"jti": "0123456789abcdef"},
            {"jti": "0123456789abcdef", "exp": "soon"},
            {"jti": "0123456789abcdef", "exp": True},
            {"jti": "0123456789abcdef", "exp": 1.5},
        ],
        ids=[
            "list",
            "text",
            "number",
            "null",
            "empty-object",
            "no-id",
            "empty-id",
            "id-is-a-number",
            "no-expiry",
            "expiry-is-text",
            "expiry-is-true",
            "expiry-is-a-fraction",
        ],
    )
    def test_gives_none_for_a_payload_without_a_text_id_and_an_integer_expiry(
        self, payload
    ):
        assert token_id_and_expiry(encode_payload(payload) + ".c2lnbmF0dXJl") is None


class TestGetOrCreateSecret:
    def test_creates_32_bytes_with_0600_mode(self, tmp_path):
        path = str(tmp_path / "local_session_secret")
        secret = get_or_create_secret(path)
        assert len(secret) == SECRET_NUM_BYTES
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600

    def test_returns_same_secret_on_subsequent_calls(self, tmp_path):
        path = str(tmp_path / "local_session_secret")
        assert get_or_create_secret(path) == get_or_create_secret(path)

    def test_regenerates_wrong_size_file(self, tmp_path):
        path = str(tmp_path / "local_session_secret")
        with open(path, "wb") as handle:
            handle.write(b"short")
        secret = get_or_create_secret(path)
        assert len(secret) == SECRET_NUM_BYTES
        with open(path, "rb") as handle:
            assert handle.read() == secret
