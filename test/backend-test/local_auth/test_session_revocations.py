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
"""Unit tests for local_auth.session_revocations.

The record of the local login sessions that a sign-out ended: an id is
refused from its ``revoke`` until its expiry; the record is kept in a file,
so a second instance over the same path (the backend after a restart)
refuses the id too; and a file that is missing, does not load or cannot be
written leaves the record usable.

Every record here is over ``tmp_path`` and takes an injected clock. Paths
that do not open or cannot be written are built from the directory
structure, not from file permissions, so the tests behave the same for
every user.
"""
import json
import logging
import os
import stat
import threading

import pytest

from local_auth import session_revocations
from local_auth.session_revocations import (
    DEFAULT_REVOCATIONS_PATH,
    SessionRevocations,
    get_default_revocations,
)

NOW = 1_700_000_000
EXPIRES_AT = NOW + 43_200
TOKEN_ID = "0123456789abcdef0123456789abcdef"
OTHER_TOKEN_ID = "fedcba9876543210fedcba9876543210"


class _Clock:
    """A clock the test moves by hand."""

    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def path(tmp_path):
    return tmp_path / "local_session_revocations.json"


@pytest.fixture
def clock():
    return _Clock()


@pytest.fixture
def revocations(path, clock):
    return SessionRevocations(str(path), clock=clock)


class _ListHandler(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


@pytest.fixture
def log_records():
    """The records of the module's own logger, taken at the logger itself so
    that neither the root logger's level nor its handlers matter."""
    handler = _ListHandler()
    logger = logging.getLogger(session_revocations.__name__)
    old_level, old_disabled = logger.level, logger.disabled
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    logger.disabled = False
    yield handler.records
    logger.removeHandler(handler)
    logger.setLevel(old_level)
    logger.disabled = old_disabled


def warnings(records):
    return [record for record in records if record.levelno == logging.WARNING]


def read_record(path):
    return json.loads(path.read_text())


class TestRevoke:
    def test_id_is_refused_after_revoke_and_not_before(self, revocations):
        assert revocations.is_revoked(TOKEN_ID) is False
        revocations.revoke(TOKEN_ID, EXPIRES_AT)
        assert revocations.is_revoked(TOKEN_ID) is True

    def test_another_id_is_not_refused(self, revocations):
        revocations.revoke(TOKEN_ID, EXPIRES_AT)
        assert revocations.is_revoked(OTHER_TOKEN_ID) is False

    def test_id_is_refused_until_its_expiry(self, revocations):
        revocations.revoke(TOKEN_ID, EXPIRES_AT)
        assert revocations.is_revoked(TOKEN_ID, now=EXPIRES_AT - 1) is True
        assert revocations.is_revoked(TOKEN_ID, now=EXPIRES_AT) is False

    def test_clock_gives_the_time_when_none_is_passed(self, revocations, clock):
        revocations.revoke(TOKEN_ID, EXPIRES_AT)
        clock.now = EXPIRES_AT - 1
        assert revocations.is_revoked(TOKEN_ID) is True
        clock.now = EXPIRES_AT
        assert revocations.is_revoked(TOKEN_ID) is False

    def test_revoking_an_id_again_keeps_it_refused(self, revocations, path):
        revocations.revoke(TOKEN_ID, EXPIRES_AT)
        revocations.revoke(TOKEN_ID, EXPIRES_AT)
        assert revocations.is_revoked(TOKEN_ID) is True
        assert read_record(path)["revoked"] == {TOKEN_ID: EXPIRES_AT}

    def test_ids_revoked_from_several_threads_are_all_recorded(
        self, revocations, path
    ):
        token_ids = ["{:032x}".format(number) for number in range(16)]
        threads = [
            threading.Thread(target=revocations.revoke, args=(token_id, EXPIRES_AT))
            for token_id in token_ids
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert all(revocations.is_revoked(token_id) for token_id in token_ids)
        assert read_record(path)["revoked"] == {
            token_id: EXPIRES_AT for token_id in token_ids
        }


class TestRecordFile:
    def test_revoke_writes_the_ids_with_their_expiry(self, revocations, path):
        revocations.revoke(TOKEN_ID, EXPIRES_AT)
        revocations.revoke(OTHER_TOKEN_ID, EXPIRES_AT + 60)
        assert read_record(path) == {
            "version": 1,
            "revoked": {TOKEN_ID: EXPIRES_AT, OTHER_TOKEN_ID: EXPIRES_AT + 60},
        }

    def test_file_mode_is_0600(self, revocations, path):
        revocations.revoke(TOKEN_ID, EXPIRES_AT)
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600

    def test_no_temporary_file_is_left_beside_the_record(
        self, revocations, path, tmp_path
    ):
        revocations.revoke(TOKEN_ID, EXPIRES_AT)
        revocations.revoke(OTHER_TOKEN_ID, EXPIRES_AT)
        assert os.listdir(tmp_path) == [path.name]

    def test_second_instance_over_the_same_file_refuses_the_id(
        self, revocations, path, clock
    ):
        revocations.revoke(TOKEN_ID, EXPIRES_AT)

        after_restart = SessionRevocations(str(path), clock=clock)
        assert after_restart.is_revoked(TOKEN_ID) is True
        assert after_restart.is_revoked(OTHER_TOKEN_ID) is False

    def test_second_instance_keeps_the_ids_of_the_file_when_it_writes(
        self, revocations, path, clock
    ):
        revocations.revoke(TOKEN_ID, EXPIRES_AT)

        after_restart = SessionRevocations(str(path), clock=clock)
        after_restart.revoke(OTHER_TOKEN_ID, EXPIRES_AT)
        assert read_record(path)["revoked"] == {
            TOKEN_ID: EXPIRES_AT,
            OTHER_TOKEN_ID: EXPIRES_AT,
        }

    def test_file_is_read_once(self, revocations, path):
        assert revocations.is_revoked(TOKEN_ID) is False
        path.write_text(json.dumps({"version": 1, "revoked": {TOKEN_ID: EXPIRES_AT}}))
        assert revocations.is_revoked(TOKEN_ID) is False

    def test_expired_entry_is_dropped_at_the_read(self, path, clock):
        path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "revoked": {TOKEN_ID: NOW, OTHER_TOKEN_ID: NOW + 1},
                }
            )
        )
        revocations = SessionRevocations(str(path), clock=clock)

        # The time passed in is before both expiries: only the entry that
        # the read kept can answer.
        assert revocations.is_revoked(OTHER_TOKEN_ID, now=NOW - 60) is True
        assert revocations.is_revoked(TOKEN_ID, now=NOW - 60) is False

    def test_expired_entry_is_dropped_before_a_write(self, revocations, path, clock):
        revocations.revoke(TOKEN_ID, NOW + 10)
        clock.now = NOW + 10
        revocations.revoke(OTHER_TOKEN_ID, EXPIRES_AT)
        assert read_record(path)["revoked"] == {OTHER_TOKEN_ID: EXPIRES_AT}

    def test_entries_without_an_integer_expiry_are_left_out(self, path, clock):
        path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "revoked": {
                        TOKEN_ID: EXPIRES_AT,
                        "text-expiry": "soon",
                        "true-expiry": True,
                        "no-expiry": None,
                        "": EXPIRES_AT,
                    },
                }
            )
        )
        revocations = SessionRevocations(str(path), clock=clock)
        assert revocations.is_revoked(TOKEN_ID) is True
        for token_id in ("text-expiry", "true-expiry", "no-expiry", ""):
            assert revocations.is_revoked(token_id) is False


class TestMissingFile:
    def test_missing_file_gives_an_empty_record_and_no_log_line(
        self, revocations, log_records
    ):
        assert revocations.is_revoked(TOKEN_ID) is False
        assert log_records == []

    def test_no_file_is_made_before_the_first_revoke(
        self, revocations, path, tmp_path
    ):
        revocations.is_revoked(TOKEN_ID)
        revocations.is_revoked(OTHER_TOKEN_ID, now=NOW)
        assert not path.exists()
        assert os.listdir(tmp_path) == []

    def test_instance_alone_touches_no_file(self, path, tmp_path, clock):
        SessionRevocations(str(path), clock=clock)
        assert os.listdir(tmp_path) == []


class TestUnusableFile:
    @pytest.mark.parametrize(
        "content",
        [
            "",
            "not json",
            '{"version": 1, "revoked": {',
            "[]",
            '"text"',
            "null",
            '{"version": 1}',
            '{"version": 1, "revoked": []}',
            "[" * 100_000,
        ],
        ids=[
            "empty",
            "not-json",
            "cut-off",
            "list",
            "text",
            "null",
            "no-revoked",
            "revoked-is-a-list",
            "nested-too-deeply",
        ],
    )
    def test_file_that_cannot_be_parsed_gives_an_empty_record_and_one_warning(
        self, content, revocations, path, log_records
    ):
        path.write_text(content)

        assert revocations.is_revoked(TOKEN_ID) is False
        assert revocations.is_revoked(OTHER_TOKEN_ID) is False
        assert len(warnings(log_records)) == 1
        assert str(path) in warnings(log_records)[0].getMessage()

    def test_path_that_is_not_a_file_gives_an_empty_record_and_one_warning(
        self, revocations, path, log_records
    ):
        # A directory where the file belongs: the open fails for every user.
        path.mkdir()

        assert revocations.is_revoked(TOKEN_ID) is False
        assert revocations.is_revoked(OTHER_TOKEN_ID) is False
        assert len(warnings(log_records)) == 1
        assert str(path) in warnings(log_records)[0].getMessage()

    def test_next_revoke_writes_a_usable_file_over_an_unusable_one(
        self, revocations, path, clock
    ):
        path.write_text("not json")
        revocations.revoke(TOKEN_ID, EXPIRES_AT)

        assert read_record(path) == {"version": 1, "revoked": {TOKEN_ID: EXPIRES_AT}}
        assert SessionRevocations(str(path), clock=clock).is_revoked(TOKEN_ID) is True


class TestWriteThatFails:
    @pytest.fixture
    def unwritable_path(self, tmp_path):
        # The directory does not exist, and the record makes none.
        return tmp_path / "no-such-directory" / "local_session_revocations.json"

    def test_id_stays_recorded_in_memory(self, unwritable_path, clock):
        revocations = SessionRevocations(str(unwritable_path), clock=clock)
        revocations.revoke(TOKEN_ID, EXPIRES_AT)

        assert revocations.is_revoked(TOKEN_ID) is True
        assert revocations.is_revoked(OTHER_TOKEN_ID) is False

    def test_failure_is_logged_as_one_warning(
        self, unwritable_path, clock, log_records
    ):
        revocations = SessionRevocations(str(unwritable_path), clock=clock)
        revocations.revoke(TOKEN_ID, EXPIRES_AT)

        assert len(warnings(log_records)) == 1
        message = warnings(log_records)[0].getMessage()
        assert str(unwritable_path) in message
        assert TOKEN_ID not in message

    def test_no_directory_is_made(self, unwritable_path, clock, tmp_path):
        revocations = SessionRevocations(str(unwritable_path), clock=clock)
        revocations.revoke(TOKEN_ID, EXPIRES_AT)

        assert not unwritable_path.parent.exists()
        assert os.listdir(tmp_path) == []

    def test_later_write_that_succeeds_holds_every_id_of_the_memory(
        self, unwritable_path, clock
    ):
        revocations = SessionRevocations(str(unwritable_path), clock=clock)
        revocations.revoke(TOKEN_ID, EXPIRES_AT)

        unwritable_path.parent.mkdir()
        revocations.revoke(OTHER_TOKEN_ID, EXPIRES_AT)
        assert read_record(unwritable_path)["revoked"] == {
            TOKEN_ID: EXPIRES_AT,
            OTHER_TOKEN_ID: EXPIRES_AT,
        }


class TestDefaultRecord:
    def test_default_record_is_over_the_station_path(self):
        # Only the path is read here: asking the default record would open
        # a file of the station.
        assert DEFAULT_REVOCATIONS_PATH == "/aws_dda/local_session_revocations.json"
        assert get_default_revocations().path == DEFAULT_REVOCATIONS_PATH

    def test_default_record_is_one_shared_instance(self):
        assert get_default_revocations() is get_default_revocations()
