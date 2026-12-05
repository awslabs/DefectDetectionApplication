#
#  Copyright 2025 Amazon Web Services, Inc.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
#   Unless required by applicable law or agreed to in writing, software
#   distributed under the License is distributed on an "AS IS" BASIS,
#   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
"""The device's trigger switch for deployed workflows.

An operator switches the MQTT and OPC UA triggers of a deployed workflow
off on the device (LocalServer UI, or ``POST /workflows/registrations/
{registration_id}/triggers/disable``) and back on (``.../triggers/enable``)
without a deployment. While a workflow's triggers are off, the trigger
runtime discards every firing of that workflow before it starts a run, and
an activation queued before the switch-off is discarded when it reaches the
dispatcher (``trigger_runtime.WorkflowActivationCore``). The run in flight
finishes, the trigger subscriptions stay open, and manual runs are not
affected.

The switch belongs to the Portal workflow id (``WorkflowRegistration.
workflow_id``, the same for every version), so a new version of a
switched-off workflow arrives switched off. It is kept in the
configuration database's ``device_settings`` table, one row per
switched-off workflow keyed ``workflowTriggers.disabled.<workflow id>``, so
it survives LocalServer restarts and needs no schema change. An absent row
means on.

Reads never touch the database: the rows are read once
(:meth:`TriggerSwitch.ensure_loaded`, which the trigger manager calls before
every reconcile until it succeeds) and every change is committed to the
database before the in-memory snapshot changes. Until the rows have been
read, every workflow counts as on, the state of every workflow before this
feature; a change made meanwhile reads the rows first, or fails with
:class:`TriggerSwitchUnavailable`.

The ``WorkflowDisabled`` component configuration
(``config_overrides``) switches workflows off independently of this
switch: either one keeps a workflow's triggers from starting runs.
"""
import logging
import threading
import time
from typing import Any, Callable, Dict, NamedTuple, Optional

logger = logging.getLogger(__name__)

#: The ``device_settings`` key prefix of a switched-off workflow; the rest
#: of the key is the Portal workflow id.
KEY_PREFIX = "workflowTriggers.disabled."

#: One WARNING per this many seconds while the rows cannot be read.
LOAD_FAILURE_WARNING_INTERVAL_SECONDS = 60.0


class SwitchedOff(NamedTuple):
    """When (epoch milliseconds) and by whom a workflow's triggers were
    switched off; either is None when unknown."""

    disabled_at: Optional[int]
    disabled_by: Optional[str]


class TriggerSwitchUnavailable(RuntimeError):
    """The switch could not be read or written (database failure)."""


def _state_from_value(value: Any) -> SwitchedOff:
    """The stored row value as a :class:`SwitchedOff`. A row means off
    whatever its value holds; only the details are read leniently."""
    if not isinstance(value, dict):
        return SwitchedOff(None, None)
    disabled_at = value.get("disabledAt")
    if isinstance(disabled_at, bool) or not isinstance(disabled_at, int):
        disabled_at = None
    disabled_by = value.get("disabledBy")
    if not isinstance(disabled_by, str) or not disabled_by:
        disabled_by = None
    return SwitchedOff(disabled_at, disabled_by)


def status_document(
    workflow_id: Optional[str],
    state: Optional[SwitchedOff],
    configuration_disabled: bool,
) -> Dict[str, Any]:
    """The wire form of a workflow's trigger switch (the ``triggerSwitch``
    field of a registration and the body of the enable/disable routes).
    ``enabled`` is this device's switch; ``configurationDisabled`` is the
    ``WorkflowDisabled`` component configuration. The triggers start runs
    only while ``enabled`` is true and ``configurationDisabled`` is false."""
    return {
        "workflowId": workflow_id,
        "enabled": state is None,
        "disabledAt": state.disabled_at if state is not None else None,
        "disabledBy": state.disabled_by if state is not None else None,
        "configurationDisabled": bool(configuration_disabled),
    }


class TriggerSwitch:
    """The switched-off workflows of this device (module docstring).

    ``session_factory`` (default: the configuration database's
    ``SessionLocal``, imported lazily) and ``clock`` (epoch seconds) are
    injectable for tests. Thread-safe: loads and changes are serialized by
    one lock that is held during their database I/O; reads take no lock
    and see the latest snapshot, which is replaced, never mutated.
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
        self._snapshot: Dict[str, SwitchedOff] = {}
        self._loaded = False
        self._last_load_warning: Optional[float] = None

    # ------------------------------------------------------------------
    # Reads (in-memory)
    # ------------------------------------------------------------------
    @property
    def loaded(self) -> bool:
        """True once the stored rows have been read."""
        return self._loaded

    def is_off(self, workflow_id: Optional[str]) -> bool:
        """True while this workflow's triggers are switched off."""
        return workflow_id is not None and workflow_id in self._snapshot

    def state(self, workflow_id: Optional[str]) -> Optional[SwitchedOff]:
        """The switch-off of this workflow, or None while it is on."""
        if workflow_id is None:
            return None
        return self._snapshot.get(workflow_id)

    # ------------------------------------------------------------------
    # Load and change (database)
    # ------------------------------------------------------------------
    def ensure_loaded(self) -> bool:
        """Read the stored rows unless they have been read; True once
        they have. A failed read keeps every workflow on, logs one WARNING
        per minute and is retried by the next call."""
        if self._loaded:
            return True
        with self._lock:
            if self._loaded:
                return True
            try:
                self._snapshot = self._read_rows()
            except Exception as error:  # noqa: BLE001 - the next call retries
                now = self._monotonic()
                if (self._last_load_warning is None
                        or now - self._last_load_warning
                        >= LOAD_FAILURE_WARNING_INTERVAL_SECONDS):
                    self._last_load_warning = now
                    logger.warning(
                        "The workflow trigger switch could not be read (%s: "
                        "%s); every workflow's triggers stay on until it can "
                        "be read", type(error).__name__, error,
                    )
                return False
            self._loaded = True
            if self._snapshot:
                logger.info(
                    "Workflow trigger switch read: the triggers of %s are "
                    "switched off on this device",
                    ", ".join(sorted(self._snapshot)),
                )
            return True

    def set_enabled(
        self,
        workflow_id: str,
        enabled: bool,
        actor: Optional[str] = None,
    ) -> Optional[SwitchedOff]:
        """Switch this workflow's triggers on (``enabled``) or off and
        return the new state (None = on). Switching off an already
        switched-off workflow keeps its original time and actor; switching
        on a workflow that is on changes nothing. Raises
        :class:`TriggerSwitchUnavailable` when the database cannot be read
        or written; the switch is then unchanged."""
        if not isinstance(workflow_id, str) or not workflow_id:
            raise ValueError("a workflow id is required")
        with self._lock:
            if not self._loaded:
                try:
                    self._snapshot = self._read_rows()
                except Exception as error:  # noqa: BLE001 - reported to the caller
                    raise TriggerSwitchUnavailable(
                        "The workflow trigger switch could not be read "
                        "({0})".format(type(error).__name__)
                    ) from error
                self._loaded = True
            current = self._snapshot.get(workflow_id)
            if enabled:
                if current is None:
                    return None
                try:
                    self._delete_row(workflow_id)
                except Exception as error:  # noqa: BLE001 - reported to the caller
                    raise TriggerSwitchUnavailable(
                        "The triggers of workflow {0} could not be switched "
                        "on ({1})".format(workflow_id, type(error).__name__)
                    ) from error
                snapshot = dict(self._snapshot)
                snapshot.pop(workflow_id, None)
                self._snapshot = snapshot
                logger.info(
                    "Triggers of workflow %s switched on on this device%s",
                    workflow_id, _by(actor),
                )
                return None
            if current is not None:
                return current
            state = SwitchedOff(int(self._clock() * 1000), actor or None)
            try:
                self._write_row(workflow_id, state)
            except Exception as error:  # noqa: BLE001 - reported to the caller
                raise TriggerSwitchUnavailable(
                    "The triggers of workflow {0} could not be switched off "
                    "({1})".format(workflow_id, type(error).__name__)
                ) from error
            snapshot = dict(self._snapshot)
            snapshot[workflow_id] = state
            self._snapshot = snapshot
            logger.info(
                "Triggers of workflow %s switched off on this device%s; its "
                "trigger firings are discarded until they are switched on",
                workflow_id, _by(actor),
            )
            return state

    # ------------------------------------------------------------------
    # Rows
    # ------------------------------------------------------------------
    def _sessions(self):
        if self._session_factory is None:
            from dao.sqlite_db.sqlite_db_operations import SessionLocal
            self._session_factory = SessionLocal
        return self._session_factory()

    def _read_rows(self) -> Dict[str, SwitchedOff]:
        from stream_ingest.models import DeviceSetting
        with self._sessions() as db:
            rows = (
                db.query(DeviceSetting)
                .filter(DeviceSetting.key.startswith(KEY_PREFIX, autoescape=True))
                .all()
            )
            snapshot: Dict[str, SwitchedOff] = {}
            for row in rows:
                # SQLite's LIKE ignores case; the prefix must match exactly.
                if row.key.startswith(KEY_PREFIX) and len(row.key) > len(KEY_PREFIX):
                    snapshot[row.key[len(KEY_PREFIX):]] = _state_from_value(row.value)
            return snapshot

    def _write_row(self, workflow_id: str, state: SwitchedOff) -> None:
        from stream_ingest.models import DeviceSetting
        key = KEY_PREFIX + workflow_id
        value = {"disabledAt": state.disabled_at, "disabledBy": state.disabled_by}
        now_ms = int(self._clock() * 1000)
        with self._sessions() as db:
            row = db.get(DeviceSetting, key)
            if row is None:
                db.add(DeviceSetting(key=key, value=value, updated_at=now_ms))
            else:
                row.value, row.updated_at = value, now_ms
            db.commit()

    def _delete_row(self, workflow_id: str) -> None:
        from stream_ingest.models import DeviceSetting
        with self._sessions() as db:
            row = db.get(DeviceSetting, KEY_PREFIX + workflow_id)
            if row is not None:
                db.delete(row)
                db.commit()


def _by(actor: Optional[str]) -> str:
    return " by {0}".format(actor) if actor else ""
