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
"""Unit tests for local_auth.lockout.

Feature: portal-user-manager (Requirement 8.10).
"""
import logging

import pytest

from local_auth import lockout
from local_auth.lockout import (
    LOCKOUT_DURATION_SECONDS,
    MAX_CONSECUTIVE_FAILURES,
    LockoutTracker,
    get_default_tracker,
)

NOW = 1_700_000_000.0
USER = "operator1"


def make_tracker():
    return LockoutTracker(clock=lambda: NOW)


def fail_times(tracker, count, now=NOW, username=USER):
    for _ in range(count):
        tracker.record_failure(username, now=now)


class TestLockThreshold:
    def test_constants_match_requirement(self):
        assert MAX_CONSECUTIVE_FAILURES == 5
        assert LOCKOUT_DURATION_SECONDS == 15 * 60

    def test_not_locked_with_no_attempts(self):
        assert not make_tracker().is_locked(USER, now=NOW)

    def test_four_failures_not_locked(self):
        tracker = make_tracker()
        fail_times(tracker, 4)
        assert not tracker.is_locked(USER, now=NOW)

    def test_fifth_consecutive_failure_locks(self):
        tracker = make_tracker()
        fail_times(tracker, 5)
        assert tracker.is_locked(USER, now=NOW)

    def test_injected_clock_used_when_now_omitted(self):
        tracker = make_tracker()
        for _ in range(5):
            tracker.record_failure(USER)
        assert tracker.is_locked(USER)


class TestLockWindow:
    def test_locked_just_before_window_ends(self):
        tracker = make_tracker()
        fail_times(tracker, 5)
        assert tracker.is_locked(USER, now=NOW + LOCKOUT_DURATION_SECONDS - 1)

    def test_unlocked_at_window_end(self):
        tracker = make_tracker()
        fail_times(tracker, 5)
        assert not tracker.is_locked(USER, now=NOW + LOCKOUT_DURATION_SECONDS)

    def test_failures_while_locked_do_not_extend_window(self):
        tracker = make_tracker()
        fail_times(tracker, 5)
        # Hammer the account halfway through the window; the lock must
        # still end exactly 15 minutes after the 5th original failure.
        fail_times(tracker, 10, now=NOW + LOCKOUT_DURATION_SECONDS / 2)
        assert not tracker.is_locked(USER, now=NOW + LOCKOUT_DURATION_SECONDS)

    def test_success_while_locked_does_not_clear_lock(self):
        tracker = make_tracker()
        fail_times(tracker, 5)
        tracker.record_success(USER, now=NOW + 60)
        assert tracker.is_locked(USER, now=NOW + 61)

    def test_counter_resets_after_window_elapses(self):
        tracker = make_tracker()
        fail_times(tracker, 5)
        after = NOW + LOCKOUT_DURATION_SECONDS
        # A fresh streak of 5 failures is required to lock again.
        fail_times(tracker, 4, now=after)
        assert not tracker.is_locked(USER, now=after)
        tracker.record_failure(USER, now=after)
        assert tracker.is_locked(USER, now=after)


class TestSuccessReset:
    def test_success_resets_consecutive_failure_count(self):
        tracker = make_tracker()
        fail_times(tracker, 4)
        tracker.record_success(USER, now=NOW)
        fail_times(tracker, 4)
        assert not tracker.is_locked(USER, now=NOW)
        tracker.record_failure(USER, now=NOW)
        assert tracker.is_locked(USER, now=NOW)


class TestPerAccountIsolation:
    def test_lock_applies_only_to_the_failing_account(self):
        tracker = make_tracker()
        fail_times(tracker, 5, username="alice")
        assert tracker.is_locked("alice", now=NOW)
        assert not tracker.is_locked("bob", now=NOW)


class TestDefaultTracker:
    def test_default_tracker_is_shared_singleton(self):
        assert get_default_tracker() is get_default_tracker()
        assert isinstance(get_default_tracker(), LockoutTracker)


class TestNameForm:
    def test_normalized_name_is_the_lower_case_form(self):
        assert lockout.normalize_username("Operator1") == "operator1"
        assert lockout.normalize_username("operator1") == "operator1"

    def test_names_that_differ_in_case_share_one_count_and_one_lock(self):
        tracker = make_tracker()
        fail_times(tracker, 2, username="operator1")
        fail_times(tracker, 2, username="Operator1")
        assert not tracker.is_locked("OPERATOR1", now=NOW)
        tracker.record_failure("OPERATOR1", now=NOW)
        for spelling in ("operator1", "Operator1", "OPERATOR1", "oPerator1"):
            assert tracker.is_locked(spelling, now=NOW)
        assert list(tracker._states) == ["operator1"]

    def test_success_under_another_spelling_resets_the_count(self):
        tracker = make_tracker()
        fail_times(tracker, 4, username="operator1")
        tracker.record_success("OPERATOR1", now=NOW)
        assert tracker._states == {}
        fail_times(tracker, 4, username="Operator1")
        assert not tracker.is_locked("operator1", now=NOW)

    def test_lock_warning_names_the_normalized_name(self):
        records = []
        handler = logging.Handler(level=logging.WARNING)
        handler.emit = records.append
        lockout.logger.addHandler(handler)
        try:
            fail_times(make_tracker(), 5, username="Operator1")
        finally:
            lockout.logger.removeHandler(handler)
        assert len(records) == 1
        assert "account operator1 locked" in records[0].getMessage()


class TestAttempt:
    def test_result_of_verify_is_returned_and_resets_the_count(self):
        tracker = make_tracker()
        fail_times(tracker, 4)
        account = object()
        assert tracker.attempt(USER, lambda: account, now=NOW) is account
        assert tracker._states == {}

    def test_none_is_returned_and_counted(self):
        tracker = make_tracker()
        for _ in range(4):
            assert tracker.attempt(USER, lambda: None, now=NOW) is None
        assert not tracker.is_locked(USER, now=NOW)
        assert tracker.attempt(USER, lambda: None, now=NOW) is None
        assert tracker.is_locked(USER, now=NOW)

    def test_locked_name_returns_locked_without_calling_verify(self):
        tracker = make_tracker()
        fail_times(tracker, 5)
        calls = []
        outcome = tracker.attempt("OPERATOR1", lambda: calls.append(1), now=NOW)
        assert outcome is lockout.LOCKED
        assert calls == []
        assert repr(lockout.LOCKED) == "LOCKED"

    def test_verify_runs_again_once_the_window_has_elapsed(self):
        tracker = make_tracker()
        for _ in range(5):
            tracker.attempt(USER, lambda: None, now=NOW)
        before_end = NOW + LOCKOUT_DURATION_SECONDS - 1
        assert tracker.attempt(USER, lambda: "account", now=before_end) is lockout.LOCKED
        at_end = NOW + LOCKOUT_DURATION_SECONDS
        assert tracker.attempt(USER, lambda: "account", now=at_end) == "account"

    def test_injected_clock_used_when_now_omitted(self):
        tracker = make_tracker()
        for _ in range(5):
            tracker.attempt(USER, lambda: None)
        assert tracker.is_locked(USER, now=NOW + LOCKOUT_DURATION_SECONDS - 1)
        assert not tracker.is_locked(USER, now=NOW + LOCKOUT_DURATION_SECONDS)

    def test_exception_of_verify_counts_nothing_and_frees_the_turn(self):
        tracker = make_tracker()

        def verify():
            raise RuntimeError("stand-in: the check could not run")

        with pytest.raises(RuntimeError):
            tracker.attempt(USER, verify, now=NOW)
        assert tracker._states == {}
        assert tracker._turns == {}
        # The turn is free: the next attempt for the name runs at once.
        assert tracker.attempt(USER, lambda: "account", now=NOW) == "account"

    def test_turn_table_is_empty_afterwards(self):
        tracker = make_tracker()
        seen = []
        tracker.attempt("Operator1", lambda: seen.append(dict(tracker._turns)), now=NOW)
        assert list(seen[0]) == ["operator1"]
        tracker.attempt("alice", lambda: "account", now=NOW)
        fail_times(tracker, 5, username="bob")
        tracker.attempt("bob", lambda: "account", now=NOW)
        assert tracker._turns == {}

    def test_trackers_own_lock_is_free_while_verify_runs(self):
        tracker = make_tracker()
        free = []

        def verify():
            free.append(tracker._lock.acquire(blocking=False))
            if free[-1]:
                tracker._lock.release()
            return None

        tracker.attempt(USER, verify, now=NOW)
        assert free == [True]
