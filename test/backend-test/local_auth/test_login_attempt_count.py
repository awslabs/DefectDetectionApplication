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
"""How local login counts an account's sign-in attempts.

The tests call the route function ``endpoints.local_auth.local_login``
directly, over a real ``LockoutTracker`` and a real ``CredentialCache`` on a
temporary file with one account (a PBKDF2 verifier at a reduced iteration
count). They cover two rules:

- the attempts for an account are counted under one form of its name, so
  spellings that differ in case alone share one count and one lock;
- the lock check, the password check and the count are one step for a name,
  so of the attempts for one name that arrive together no more passwords
  are checked than the limit allows.

The account name and the passwords are made-up values.
"""
import base64
import hashlib
import json
import threading
import time

import pytest
from fastapi import HTTPException

from local_auth import config as local_login_config
from local_auth import credential_cache, lockout, session_tokens
from local_auth.credential_cache import CredentialCache
from local_auth.lockout import MAX_CONSECUTIVE_FAILURES, LockoutTracker

import endpoints.local_auth as local_auth_endpoints

# Reduced PBKDF2 cost so each password check is fast; the parser only
# requires a positive iteration count.
TEST_ITERATIONS = 1000

NAME = "made-up-login"
OTHER_SPELLINGS = ("Made-Up-Login", "MADE-UP-LOGIN", "mAde-uP-loGin")
OTHER_NAME = "made-up-other"
RIGHT_PASSWORD = "made-up-0000"

TOGETHER = 30
#: Upper bound for every wait on a thread, so that a test fails instead of
#: hanging.
WAIT_SECONDS = 30
#: The attempts sent together count as started once no further password
#: check has begun for this long.
SETTLE_SECONDS = 0.5

TOKEN = "token"
REFUSED = (401, "invalid username or password")


def wrong_password(index):
    return "made-up-%04d" % (index + 1)


def make_verifier(password, iterations=TEST_ITERATIONS):
    salt = b"0123456789abcdef"
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return {
        "algorithm": "pbkdf2-sha256",
        "iterations": iterations,
        "salt": base64.b64encode(salt).decode("ascii"),
        "hash": base64.b64encode(digest).decode("ascii"),
    }


class PasswordCheck:
    """Stand-in for ``credential_cache.verify_credentials``.

    Notes every password it is asked to check, in the order of the checks,
    and answers from the real credential file. While ``hold_name`` is set,
    a check for that name (in any spelling) answers only after
    ``release`` is set.
    """

    def __init__(self, cache, hold_name=None):
        self._cache = cache
        self._guard = threading.Lock()
        self._checked = []
        self.hold_name = hold_name
        self.release = threading.Event()

    def __call__(self, username, password):
        with self._guard:
            self._checked.append(password)
        if self.hold_name is not None and username.lower() == self.hold_name:
            self.release.wait(timeout=WAIT_SECONDS)
        return self._cache.verify_credentials(username, password)

    def checked(self):
        with self._guard:
            return list(self._checked)

    def wait_until_started(self, total):
        """Return once ``total`` checks have begun, or once no further
        check has begun for ``SETTLE_SECONDS``."""
        seen = 0
        last_growth = time.monotonic()
        while True:
            count = len(self.checked())
            if count >= total:
                return
            if count > seen:
                seen, last_growth = count, time.monotonic()
            elif time.monotonic() - last_growth >= SETTLE_SECONDS:
                return
            time.sleep(0.01)


class Station:
    def __init__(self, tracker, check):
        self.tracker = tracker
        self.check = check

    def sign_in(self, username, password):
        """``TOKEN`` and the response, or the refusal's status and detail."""
        try:
            response = local_auth_endpoints.local_login(
                local_auth_endpoints.LocalLoginRequest(
                    username=username, password=password
                )
            )
        except HTTPException as refusal:
            return (refusal.status_code, refusal.detail), None
        return TOKEN, response

    def answer(self, username, password):
        return self.sign_in(username, password)[0]

    def send_together(self, attempts):
        """Start one thread per ``(username, password)``, in order, with the
        password checks for ``NAME`` held; release them once every thread
        has got as far as it can, and return the answers in order."""
        self.check.hold_name = NAME
        answers = [None] * len(attempts)

        def run(index, username, password):
            answers[index] = self.answer(username, password)

        threads = [
            threading.Thread(target=run, args=(index, username, password))
            for index, (username, password) in enumerate(attempts)
        ]
        for thread in threads:
            thread.start()
        self.check.wait_until_started(len(attempts))
        self.check.release.set()
        for thread in threads:
            thread.join(timeout=WAIT_SECONDS)
        assert not any(thread.is_alive() for thread in threads)
        return answers


@pytest.fixture
def station(tmp_path, monkeypatch):
    """Local login on, over a credential file with the one account ``NAME``."""
    cache_path = tmp_path / "local_credential_cache.json"
    cache_path.write_text(
        json.dumps(
            {
                "version": 1,
                "syncId": "test-sync",
                "accounts": {
                    NAME: {
                        "email": "made-up-login@example.com",
                        "role": "Operator",
                        "enabled": True,
                        "verifier": make_verifier(RIGHT_PASSWORD),
                    }
                },
            }
        )
    )
    tracker = LockoutTracker()
    check = PasswordCheck(CredentialCache(str(cache_path)))
    monkeypatch.setattr(local_login_config, "is_local_login_enabled", lambda: True)
    monkeypatch.setattr(lockout, "get_default_tracker", lambda: tracker)
    monkeypatch.setattr(credential_cache, "verify_credentials", check)
    monkeypatch.setattr(session_tokens, "get_or_create_secret", lambda: b"\x01" * 32)
    return Station(tracker, check)


def longest_run_of_wrong_passwords(checked):
    longest = run = 0
    for password in checked:
        run = 0 if password == RIGHT_PASSWORD else run + 1
        longest = max(longest, run)
    return longest


class TestOneCountForEverySpelling:
    def test_spellings_of_one_name_share_one_count(self, station):
        for index in range(MAX_CONSECUTIVE_FAILURES):
            assert station.answer(NAME, wrong_password(index)) == REFUSED
        assert station.answer(OTHER_SPELLINGS[0], wrong_password(5)) == REFUSED
        assert station.answer(OTHER_SPELLINGS[1], wrong_password(6)) == REFUSED

        # The name is locked in every spelling, so the right password is
        # answered like any other refusal and is not checked.
        assert station.answer(OTHER_SPELLINGS[2], RIGHT_PASSWORD) == REFUSED
        assert len(station.check.checked()) == MAX_CONSECUTIVE_FAILURES
        assert list(station.tracker._states) == [NAME]

    def test_sign_in_under_another_spelling_resets_the_count(self, station):
        for index in range(MAX_CONSECUTIVE_FAILURES - 1):
            assert station.answer(NAME, wrong_password(index)) == REFUSED

        answer, response = station.sign_in(OTHER_SPELLINGS[1], RIGHT_PASSWORD)
        assert answer == TOKEN
        assert response.username == NAME
        assert response.role == "Operator"
        assert station.tracker._states == {}

        for index in range(MAX_CONSECUTIVE_FAILURES - 1):
            assert station.answer(NAME, wrong_password(index)) == REFUSED
        assert station.answer(NAME, RIGHT_PASSWORD) == TOKEN


class TestAttemptsSentTogether:
    def test_attempts_sent_together_stop_at_the_limit(self, station):
        attempts = [(NAME, wrong_password(index)) for index in range(TOGETHER)]

        answers = station.send_together(attempts)

        assert len(station.check.checked()) == MAX_CONSECUTIVE_FAILURES
        assert answers == [REFUSED] * TOGETHER
        # The name is locked now: the right password is refused unchecked.
        assert station.answer(NAME, RIGHT_PASSWORD) == REFUSED
        assert len(station.check.checked()) == MAX_CONSECUTIVE_FAILURES

    def test_attempts_sent_together_under_several_spellings_stop_at_the_limit(
        self, station
    ):
        spellings = (NAME,) + OTHER_SPELLINGS
        attempts = [
            (spellings[index % len(spellings)], wrong_password(index))
            for index in range(TOGETHER)
        ]

        answers = station.send_together(attempts)

        assert len(station.check.checked()) == MAX_CONSECUTIVE_FAILURES
        assert answers == [REFUSED] * TOGETHER
        assert list(station.tracker._states) == [NAME]

    def test_right_password_among_attempts_sent_together_is_within_the_limit(
        self, station
    ):
        attempts = [(NAME, wrong_password(index)) for index in range(TOGETHER - 1)]
        attempts.append((NAME, RIGHT_PASSWORD))

        answers = station.send_together(attempts)

        checked = station.check.checked()
        # No sixth wrong password is checked unless the right one was
        # checked before it, and the right one resets the count once.
        assert longest_run_of_wrong_passwords(checked) <= MAX_CONSECUTIVE_FAILURES
        assert len(checked) < TOGETHER
        assert len(checked) <= 2 * MAX_CONSECUTIVE_FAILURES + 1
        # A token is issued for the right password exactly when it was
        # checked, which is when its turn came before the name was locked.
        assert answers[:-1] == [REFUSED] * (TOGETHER - 1)
        assert (answers[-1] == TOKEN) == (RIGHT_PASSWORD in checked)
        if RIGHT_PASSWORD not in checked:
            assert len(checked) == MAX_CONSECUTIVE_FAILURES

    def test_attempts_for_another_name_finish_while_a_check_is_held(self, station):
        station.check.hold_name = NAME
        held = threading.Thread(
            target=station.answer, args=(NAME, wrong_password(0))
        )
        held.start()
        try:
            station.check.wait_until_started(1)
            assert station.check.checked() == [wrong_password(0)]

            answers = []
            other = threading.Thread(
                target=lambda: answers.append(
                    station.answer(OTHER_NAME, wrong_password(1))
                )
            )
            other.start()
            other.join(timeout=WAIT_SECONDS)

            assert not other.is_alive()
            assert answers == [REFUSED]
            assert held.is_alive()
        finally:
            station.check.release.set()
            held.join(timeout=WAIT_SECONDS)
        assert not held.is_alive()


class TestLocalLoginOff:
    def test_route_refuses_and_counts_nothing(self, station, monkeypatch):
        monkeypatch.setattr(
            local_login_config, "is_local_login_enabled", lambda: False
        )

        for password in (wrong_password(0), RIGHT_PASSWORD):
            assert station.answer(NAME, password) == (403, "local login is disabled")

        assert station.check.checked() == []
        assert station.tracker._states == {}
