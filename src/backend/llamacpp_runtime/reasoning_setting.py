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
"""The device reasoning setting (llamacpp-engine-support).

The reasoning effort of every llama.cpp request on the device that names
no level of its own. An operator changes it in the device's web UI
(``PUT /text-generation/settings/reasoning-effort``), and the change
applies to the next request, without a restart and without a new model
component.

The setting is one row of the configuration database's ``device_settings``
table, as the trigger switch of the deployed workflows is
(``workflow_engine/trigger_switch.py``): key
``textGeneration.reasoningEffort``, value ``{"level": <level>, "updatedBy":
<account name or null>}``, and the row's ``updated_at`` as the time of the
change in epoch milliseconds. The row survives a backend restart and a
LocalServer upgrade. An absent row means ``high``, and so does a row whose
value is not an object with a ``level`` that is exactly one of the four
levels.

Reads never touch the database. The row is read once
(:meth:`ReasoningEffortSetting.ensure_loaded`), and a change is committed
to the database before the copy in memory changes. Until the row has been
read, the level is ``high``.

``sqlalchemy``, the DAO layer and the table's model are imported inside the
methods that use them, so this package imports without them.
"""
import logging
import threading
import time
from typing import Any, Callable, Dict, NamedTuple, Optional

from llamacpp_runtime.constants import (
    DEFAULT_REASONING_EFFORT,
    REASONING_EFFORT_LEVELS,
    REASONING_SETTING_KEY,
)

logger = logging.getLogger(__name__)

#: One WARNING per this many seconds while the row cannot be read.
LOAD_FAILURE_WARNING_INTERVAL_SECONDS = 60.0


class ReasoningSettingUnavailable(RuntimeError):
    """The setting could not be read or written (database failure)."""


class _Stored(NamedTuple):
    """The setting in memory: the level in effect, and when (epoch
    milliseconds) and by which account it was changed. Both are ``None``
    while no change is stored."""

    level: str
    updated_at: Optional[int]
    updated_by: Optional[str]


_DEFAULT = _Stored(DEFAULT_REASONING_EFFORT, None, None)


def _is_level(value: Any) -> bool:
    """Whether ``value`` is exactly one of the four level strings."""
    return isinstance(value, str) and value in REASONING_EFFORT_LEVELS


def _levels_text() -> str:
    return ", ".join(REASONING_EFFORT_LEVELS)


def _by(actor: Optional[str]) -> str:
    """The account of a change for its log line. A request under open
    access has none."""
    return " by {0}".format(actor) if actor else " (no account)"


class ReasoningEffortSetting:
    """The device's reasoning effort level (module docstring).

    ``session_factory`` (default: the configuration database's
    ``SessionLocal``, imported lazily), ``clock`` (epoch seconds) and
    ``monotonic`` are injectable for tests. Thread-safe: a load and a
    change are serialized by one lock, which is held during their database
    I/O. :meth:`current` and :meth:`status` take no lock and read the copy
    in memory, which is replaced, never mutated.
    """

    def __init__(
        self,
        session_factory: Optional[Callable[[], Any]] = None,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._stored = _DEFAULT
        self._loaded = False
        self._last_load_warning: Optional[float] = None

    # ------------------------------------------------------------------
    # Reads (in memory)
    # ------------------------------------------------------------------
    @property
    def loaded(self) -> bool:
        """True once the stored row has been read."""
        return self._loaded

    def current(self) -> str:
        """The level in effect: the stored one, and ``high`` when none is
        stored or the row has not been read. Never touches the database,
        so no request waits on it."""
        return self._stored.level

    def status(self) -> Dict[str, Any]:
        """The document the settings routes answer with."""
        return self._document(self._stored)

    @staticmethod
    def _document(stored: _Stored) -> Dict[str, Any]:
        return {
            "reasoningEffort": {
                "level": stored.level,
                "default": DEFAULT_REASONING_EFFORT,
                "levels": list(REASONING_EFFORT_LEVELS),
                "updatedAt": stored.updated_at,
                "updatedBy": stored.updated_by,
            },
        }

    # ------------------------------------------------------------------
    # Load and change (database)
    # ------------------------------------------------------------------
    def ensure_loaded(self) -> bool:
        """Read the stored row unless it has been read; True once it has.
        A failed read leaves ``high`` in effect, logs one WARNING a minute
        and is tried again by the next call."""
        if self._loaded:
            return True
        with self._lock:
            if self._loaded:
                return True
            try:
                value, updated_at, found = self._read_row()
            except Exception as error:  # noqa: BLE001 - the next call retries
                now = self._monotonic()
                if (self._last_load_warning is None
                        or now - self._last_load_warning
                        >= LOAD_FAILURE_WARNING_INTERVAL_SECONDS):
                    self._last_load_warning = now
                    logger.warning(
                        "The device reasoning setting could not be read "
                        "(%s: %s); requests use the reasoning effort %s "
                        "until it can be read", type(error).__name__, error,
                        DEFAULT_REASONING_EFFORT,
                    )
                return False
            stored = _DEFAULT
            level = value.get("level") if isinstance(value, dict) else None
            if _is_level(level):
                stored = _Stored(
                    level, _epoch_ms(updated_at),
                    _account(value.get("updatedBy")))
                logger.info(
                    "Device reasoning setting read: the reasoning effort "
                    "is %s", level)
            elif found:
                # Counts as an absent row.
                logger.warning(
                    "The stored device reasoning setting %.100r is not an "
                    "object with a level among %s; requests use the "
                    "reasoning effort %s until a level is chosen in the "
                    "device UI", value, _levels_text(),
                    DEFAULT_REASONING_EFFORT,
                )
            self._stored = stored
            self._loaded = True
            return True

    def set(self, level: Any, actor: Optional[str] = None) -> Dict[str, Any]:
        """Store ``level`` as the device's reasoning effort and return the
        document of the stored setting (:meth:`status`).

        Raises ``ValueError`` for a value that is not exactly one of the
        four level strings. Raises :class:`ReasoningSettingUnavailable`
        when the row cannot be read or written. Either way nothing
        changes: neither the row nor the level in effect.

        A change to ``high`` is stored like any other, so the row records
        who chose it.
        """
        if not _is_level(level):
            raise ValueError(
                "level must be one of {0}".format(_levels_text()))
        actor = _account(actor)
        with self._lock:
            stored = _Stored(level, int(self._clock() * 1000), actor)
            try:
                if not self._loaded:
                    # The row is replaced below. It is read first all the
                    # same, as a load reads it, so that a database that
                    # cannot be read refuses the change.
                    self._read_row()
                self._write_row(stored)
            except Exception as error:  # noqa: BLE001 - reported to the caller
                logger.error(
                    "The reasoning effort %s could not be stored (%s: %s); "
                    "the reasoning effort in effect stays %s", level,
                    type(error).__name__, error, self._stored.level)
                raise ReasoningSettingUnavailable(
                    "The reasoning effort {0} could not be stored "
                    "({1})".format(level, type(error).__name__)
                ) from error
            self._stored = stored
            self._loaded = True
            logger.info(
                "Device reasoning effort set to %s%s", level, _by(actor))
            return self._document(stored)

    # ------------------------------------------------------------------
    # The row
    # ------------------------------------------------------------------
    def _sessions(self):
        if self._session_factory is None:
            from dao.sqlite_db.sqlite_db_operations import SessionLocal
            self._session_factory = SessionLocal
        return self._session_factory()

    def _read_row(self):
        """``(value, updated_at, found)`` of the stored row."""
        from stream_ingest.models import DeviceSetting
        with self._sessions() as db:
            row = db.get(DeviceSetting, REASONING_SETTING_KEY)
            if row is None:
                return None, None, False
            return row.value, row.updated_at, True

    def _write_row(self, stored: _Stored) -> None:
        from stream_ingest.models import DeviceSetting
        value = {"level": stored.level, "updatedBy": stored.updated_by}
        with self._sessions() as db:
            row = db.get(DeviceSetting, REASONING_SETTING_KEY)
            if row is None:
                db.add(DeviceSetting(
                    key=REASONING_SETTING_KEY, value=value,
                    updated_at=stored.updated_at))
            else:
                row.value, row.updated_at = value, stored.updated_at
            db.commit()


def _account(value: Any) -> Optional[str]:
    """An account name, or ``None`` for anything that is not one."""
    return value if isinstance(value, str) and value else None


def _epoch_ms(value: Any) -> Optional[int]:
    """A stored time, or ``None`` for anything that is not an integer."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value
