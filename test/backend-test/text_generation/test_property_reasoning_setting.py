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
"""The device reasoning setting on a database (llamacpp-engine-support).

``ReasoningEffortSetting`` over a sqlite database of its own, with the
``device_settings`` table of the configuration database.

The property runs sequences of operations on one database: changes to a
level and to other values, changes while the database cannot be written or
read, loads, restarts, and a stored value that is no setting. After every
operation the level in effect, the status document and the stored row are
what the property says.

The examples cover what the property leaves out: the row's shape, the
warnings and the log line of a change, reads that never touch the
database, the default session factory, and changes from several threads.

Needs SQLAlchemy and the backend's DAO layer, so it runs in the backend
image.

**Validates: Requirements 4.7, 4.16, 4.18, 4.19, 17.8**
"""
import os

# The DAO layer builds its database paths from COMPONENT_WORK_PATH when it
# is imported, and the image does not set the variable. Its own engine is
# never used here: every session comes from a database of this file.
os.environ.setdefault("COMPONENT_WORK_PATH", "/tmp")

import logging  # noqa: E402
import sqlite3  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402

import pytest  # noqa: E402
from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from dao.sqlite_db import sqlite_db_operations  # noqa: E402
from dao.sqlite_db.sqlite_db_operations import Base  # noqa: E402
from llamacpp_runtime import reasoning_setting  # noqa: E402
from llamacpp_runtime.reasoning_setting import (  # noqa: E402
    ReasoningEffortSetting,
    ReasoningSettingUnavailable,
)
from stream_ingest.models import DeviceSetting  # noqa: E402

LOGGER = "llamacpp_runtime.reasoning_setting"
KEY = "textGeneration.reasoningEffort"
LEVELS = ["off", "low", "high", "xhigh"]
DEFAULT = ("high", None, None)
NOW_S = 1_796_860_800.0

ACCOUNTS = [None, "", "op1", "admin@example.com"]

#: Values that are not exactly one of the four level strings.
OTHER_VALUES = [
    None, "", "medium", " LOW ", "low ", "HIGH", "Off", "none", "default",
    0, 1, 3, 2.5, True, False, b"low", ["low"], {"level": "low"},
]

#: Stored values that are not an object with a level among the four.
INVALID_ROW_VALUES = [
    None, "low", 3, [], ["low"], {}, {"level": None}, {"level": "medium"},
    {"level": " LOW "}, {"level": "LOW"}, {"level": 3}, {"level": ["low"]},
    {"Level": "low"}, {"updatedBy": "op1"},
]


class Database:
    """A sqlite database of its own with the tables of the configuration
    database, and ``sessions``, the session factory a setting is given.

    A test takes the database away through ``readable`` and ``writable``.
    An unreadable database opens no session. An unwritable one gives
    sessions over a read-only connection, in which sqlite refuses the
    write. ``failures`` makes the next sessions fail to open, one each.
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
        self.readable = True
        self.writable = True
        self.failures = 0
        self.opened = 0

    def sessions(self):
        self.opened += 1
        if self.failures:
            self.failures -= 1
            raise sqlite3.OperationalError("unable to open database file")
        if not self.readable:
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

    def keys(self):
        with self._sessions() as db:
            return sorted(row.key for row in db.query(DeviceSetting).all())

    def store(self, value, updated_at):
        """Put a row for the setting into the table, valid or not."""
        with self._sessions() as db:
            row = db.get(DeviceSetting, KEY)
            if row is None:
                db.add(DeviceSetting(
                    key=KEY, value=value, updated_at=updated_at))
            else:
                row.value, row.updated_at = value, updated_at
            db.commit()

    def close(self):
        self._engine.dispose()
        self._read_only_engine.dispose()


@pytest.fixture
def database(tmp_path):
    database = Database(tmp_path)
    yield database
    database.close()


class Clock:
    """Epoch seconds that advance only when a test says so."""

    def __init__(self, now=NOW_S):
        self.now = now

    def __call__(self):
        return self.now

    def milliseconds(self):
        return int(self.now * 1000)


def document(level, updated_at=None, updated_by=None):
    return {"reasoningEffort": {
        "level": level, "default": "high",
        "levels": ["off", "low", "high", "xhigh"],
        "updatedAt": updated_at, "updatedBy": updated_by}}


def messages(caplog, level):
    return [record.getMessage() for record in caplog.records
            if record.name == LOGGER and record.levelno == level]


# ---------------------------------------------------------------------------
# Property 21
# ---------------------------------------------------------------------------

_levels = st.sampled_from(LEVELS)
_accounts = st.sampled_from(ACCOUNTS)

_operations = st.lists(st.one_of(
    st.tuples(st.just("change"), _levels, _accounts),
    st.tuples(st.just("change to another value"),
              st.sampled_from(OTHER_VALUES)
              | st.text(max_size=8).filter(lambda text: text not in LEVELS),
              _accounts),
    st.tuples(st.just("change while unwritable"), _levels, _accounts),
    st.tuples(st.just("change while unreadable"), _levels, _accounts),
    st.tuples(st.just("load")),
    st.tuples(st.just("load while unreadable")),
    st.tuples(st.just("restart")),
    st.tuples(st.just("restart while unreadable")),
    st.tuples(st.just("stored value made invalid"),
              st.sampled_from(INVALID_ROW_VALUES)),
), max_size=14)


class Expected:
    """What the property says the database and a setting hold."""

    def __init__(self):
        #: The row as ``(value, updated_at)``, or ``None``.
        self.row = None
        #: ``(level, updated_at, updated_by)`` of the setting in memory.
        self.in_effect = DEFAULT
        self.read = False

    def stored(self):
        """What a read of the row gives: the stored change, or the default
        for no row and for a value that is no setting."""
        if self.row is not None:
            value, updated_at = self.row
            if isinstance(value, dict) and value.get("level") in LEVELS:
                return value["level"], updated_at, value.get("updatedBy")
        return DEFAULT


def assert_follows(setting, database, expected):
    level, updated_at, updated_by = expected.in_effect
    assert setting.current() == level
    assert setting.status() == document(level, updated_at, updated_by)
    assert setting.loaded is expected.read
    assert database.row() == expected.row


@settings(deadline=None)
@given(operations=_operations)
def test_the_setting_follows_the_changes_that_were_stored(operations):
    """**Feature: llamacpp-engine-support, Property 21: Device reasoning
    setting**

    For any sequence of operations on one configuration database, each of
    them a change to one of the four levels, a change to any other value,
    a change while the database cannot be written, a load while it cannot
    be read, or a restart, ``current()`` returns the level of the last
    change that was stored, and ``high`` when none was stored, when the
    stored value is not exactly one of the four levels, or while the row
    has not been read. A change to another value raises ``ValueError``
    and one that cannot be written raises ``ReasoningSettingUnavailable``;
    both leave ``current()`` and the stored row as they were. After a
    restart ``current()`` equals the stored level. ``status()`` reports
    the level of ``current()`` with the time and the account of the last
    stored change, or null for both.

    **Validates: Requirements 4.7, 4.16, 4.18, 4.19**
    """
    with tempfile.TemporaryDirectory() as directory:
        database = Database(directory)
        try:
            clock = Clock()
            setting = ReasoningEffortSetting(database.sessions, clock=clock)
            expected = Expected()
            assert_follows(setting, database, expected)

            for operation in operations:
                kind = operation[0]
                clock.now += 1.25

                if kind == "change":
                    _, level, actor = operation
                    answer = setting.set(level, actor)
                    stored = (level, clock.milliseconds(), actor or None)
                    expected.row = (
                        {"level": level, "updatedBy": actor or None},
                        clock.milliseconds())
                    expected.in_effect, expected.read = stored, True
                    assert answer == document(*stored)
                    assert setting.current() == level

                elif kind == "change to another value":
                    _, value, actor = operation
                    with pytest.raises(ValueError):
                        setting.set(value, actor)

                elif kind == "change while unwritable":
                    _, level, actor = operation
                    database.writable = False
                    with pytest.raises(ReasoningSettingUnavailable):
                        setting.set(level, actor)
                    database.writable = True

                elif kind == "change while unreadable":
                    _, level, actor = operation
                    database.readable = False
                    with pytest.raises(ReasoningSettingUnavailable):
                        setting.set(level, actor)
                    database.readable = True

                elif kind == "load":
                    assert setting.ensure_loaded() is True
                    if not expected.read:
                        expected.in_effect = expected.stored()
                        expected.read = True

                elif kind == "load while unreadable":
                    database.readable = False
                    # A setting that has been read needs no database.
                    assert setting.ensure_loaded() is expected.read
                    database.readable = True

                elif kind == "restart":
                    setting = ReasoningEffortSetting(
                        database.sessions, clock=clock)
                    expected.in_effect, expected.read = DEFAULT, False
                    assert_follows(setting, database, expected)
                    assert setting.ensure_loaded() is True
                    expected.in_effect = expected.stored()
                    expected.read = True
                    assert setting.current() == expected.stored()[0]

                elif kind == "restart while unreadable":
                    setting = ReasoningEffortSetting(
                        database.sessions, clock=clock)
                    database.readable = False
                    assert setting.ensure_loaded() is False
                    database.readable = True
                    expected.in_effect, expected.read = DEFAULT, False

                else:
                    _, value = operation
                    assert kind == "stored value made invalid"
                    database.store(value, clock.milliseconds())
                    expected.row = (value, clock.milliseconds())

                assert_follows(setting, database, expected)
        finally:
            database.close()


# ---------------------------------------------------------------------------
# The row
# ---------------------------------------------------------------------------


def test_a_change_writes_one_row_with_the_level_the_account_and_the_time(
        database):
    setting = ReasoningEffortSetting(database.sessions, clock=Clock())

    assert setting.set("low", "op1") == document(
        "low", int(NOW_S * 1000), "op1")

    assert database.keys() == [KEY]
    assert database.row() == (
        {"level": "low", "updatedBy": "op1"}, int(NOW_S * 1000))
    assert KEY == reasoning_setting.REASONING_SETTING_KEY


def test_a_change_to_the_default_level_is_stored_like_any_other(database):
    setting = ReasoningEffortSetting(database.sessions, clock=Clock())

    setting.set("high", "op1")

    assert database.row() == (
        {"level": "high", "updatedBy": "op1"}, int(NOW_S * 1000))
    assert setting.status() == document("high", int(NOW_S * 1000), "op1")


def test_a_second_change_replaces_the_row(database):
    clock = Clock()
    setting = ReasoningEffortSetting(database.sessions, clock=clock)
    setting.set("low", "op1")
    clock.now += 60

    setting.set("xhigh", None)

    assert database.keys() == [KEY]
    assert database.row() == (
        {"level": "xhigh", "updatedBy": None}, clock.milliseconds())


@pytest.mark.parametrize("value, account", [
    ({"level": "xhigh"}, None),
    ({"level": "off", "updatedBy": None}, None),
    ({"level": "low", "updatedBy": 7}, None),
    ({"level": "low", "updatedBy": ""}, None),
    ({"level": "low", "updatedBy": "op1", "note": "kept"}, "op1"),
])
def test_a_stored_level_is_read_whatever_else_the_value_holds(
        database, value, account):
    database.store(value, 1_796_000_000_000)
    setting = ReasoningEffortSetting(database.sessions)

    assert setting.ensure_loaded() is True

    assert setting.status() == document(
        value["level"], 1_796_000_000_000, account)


# ---------------------------------------------------------------------------
# Warnings and the log line of a change
# ---------------------------------------------------------------------------


def test_a_read_that_fails_warns_once_a_minute_and_is_tried_again(
        database, caplog):
    database.store({"level": "low", "updatedBy": "op1"}, 1_796_000_000_000)
    now = [100.0]
    setting = ReasoningEffortSetting(
        database.sessions, monotonic=lambda: now[0])
    database.readable = False

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        for seconds in (0.0, 1.0, 30.0, 59.9, 60.0, 61.0, 119.9, 120.0):
            now[0] = 100.0 + seconds
            assert setting.ensure_loaded() is False
            assert setting.current() == "high"

    warnings = messages(caplog, logging.WARNING)
    assert len(warnings) == 3
    assert all("could not be read" in line and "high" in line
               for line in warnings)
    assert "OperationalError" in warnings[0]
    # Every call tried the database again, and the next one that can read
    # it gets the stored level.
    assert database.opened == 8
    database.readable = True
    assert setting.ensure_loaded() is True
    assert setting.status() == document("low", 1_796_000_000_000, "op1")


@pytest.mark.parametrize("value", INVALID_ROW_VALUES)
def test_a_stored_value_that_is_no_setting_counts_as_absent_with_one_warning(
        database, caplog, value):
    database.store(value, 1_796_000_000_000)
    setting = ReasoningEffortSetting(database.sessions)

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert setting.ensure_loaded() is True
        assert setting.ensure_loaded() is True

    assert setting.status() == document("high")
    [warning] = messages(caplog, logging.WARNING)
    assert "is not an object with a level among off, low, high, xhigh" in (
        warning)
    # The value stays until an operator chooses a level.
    assert database.row() == (value, 1_796_000_000_000)


def test_an_absent_row_is_the_default_without_a_warning(database, caplog):
    setting = ReasoningEffortSetting(database.sessions)

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        assert setting.ensure_loaded() is True

    assert setting.status() == document("high")
    assert [record for record in caplog.records
            if record.name == LOGGER] == []


@pytest.mark.parametrize("actor, line", [
    ("op1", "Device reasoning effort set to low by op1"),
    (None, "Device reasoning effort set to low (no account)"),
])
def test_a_change_is_logged_with_the_level_and_the_account(
        database, caplog, actor, line):
    setting = ReasoningEffortSetting(database.sessions)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        setting.set("low", actor)

    assert messages(caplog, logging.INFO) == [line]


def test_a_change_that_cannot_be_stored_is_logged_and_names_no_path(
        database, caplog):
    setting = ReasoningEffortSetting(database.sessions)
    assert setting.ensure_loaded() is True
    database.writable = False

    with caplog.at_level(logging.INFO, logger=LOGGER):
        with pytest.raises(ReasoningSettingUnavailable) as raised:
            setting.set("low", "op1")

    assert str(raised.value) == (
        "The reasoning effort low could not be stored (OperationalError)")
    [error] = messages(caplog, logging.ERROR)
    assert "could not be stored" in error and "stays high" in error
    assert messages(caplog, logging.INFO) == []


@pytest.mark.parametrize("value", OTHER_VALUES)
def test_another_value_is_refused_before_the_database_is_asked(
        database, value):
    setting = ReasoningEffortSetting(database.sessions)

    with pytest.raises(ValueError) as raised:
        setting.set(value, "op1")

    assert str(raised.value) == "level must be one of off, low, high, xhigh"
    assert database.opened == 0
    assert database.row() is None


# ---------------------------------------------------------------------------
# Reads, the default session factory and concurrent changes
# ---------------------------------------------------------------------------


def test_reads_never_touch_the_database(database):
    database.store({"level": "low", "updatedBy": "op1"}, 1_796_000_000_000)
    setting = ReasoningEffortSetting(database.sessions)

    assert setting.current() == "high" and setting.status() == document("high")
    assert database.opened == 0

    assert setting.ensure_loaded() is True
    assert database.opened == 1
    database.readable = False
    for _ in range(3):
        assert setting.ensure_loaded() is True
        assert setting.current() == "low"
        assert setting.status() == document("low", 1_796_000_000_000, "op1")
    assert database.opened == 1


def test_without_a_session_factory_the_configuration_database_is_used(
        database, monkeypatch):
    monkeypatch.setattr(sqlite_db_operations, "SessionLocal", database.sessions)

    setting = ReasoningEffortSetting()
    setting.set("xhigh", "op1")

    assert database.row()[0] == {"level": "xhigh", "updatedBy": "op1"}
    restarted = ReasoningEffortSetting()
    assert restarted.ensure_loaded() is True
    assert restarted.current() == "xhigh"


def test_changes_from_several_threads_leave_the_last_one_stored(database):
    clock = Clock()
    setting = ReasoningEffortSetting(database.sessions, clock=clock)
    answers = []

    def change(number):
        answers.append(setting.set(LEVELS[number % 4], "op{0}".format(number)))

    threads = [threading.Thread(target=change, args=(number,))
               for number in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert len(answers) == 12
    value, updated_at = database.row()
    # The copy in memory is the row, and it is one of the changes that
    # were answered.
    assert setting.status() == document(
        value["level"], updated_at, value["updatedBy"])
    assert setting.status() in answers
