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
"""The bound on the clip folder (deployed-workflow-clip-playback
Requirement 7; design 4.3).

:class:`ClipRetention` is a housekeeping thread. Every
:data:`SWEEP_INTERVAL_S` it reads the whole clip root and

1. removes every stray, in the root and in the folders, that has been
   unchanged for more than :data:`STRAY_GRACE_S`: a file left by a
   publisher that stopped half way, a record without its media, a link,
   a subdirectory, any other name;
2. keeps at most ``MAX_CLIPS_PER_WORKFLOW`` clips in a folder;
3. removes published clips, the oldest first over all workflows, while
   everything under the root occupies more than the bound. A clip's
   upload state, when it has one, counts and goes with it;
4. removes folders that have been empty for the grace period;
5. remembers the bytes in use for the list route.

The bound is ``workflowClips.retentionBytes`` of the LocalServer
component configuration. :meth:`ClipRetention.on_configuration` is a
listener of the engine's configuration poller, so a change applies at
the next pass, without a restart. A value that is absent or invalid means
the default: no setting switches the bound off.

Nothing here runs in a workflow run. Every removal is contained, and the
thread's loop catches everything else, so a failing pass never stops
LocalServer or the passes after it. Standard library only.
"""
import logging
import math
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from workflow_engine.clips import store as clip_store

logger = logging.getLogger(__name__)

CONFIG_KEY = "workflowClips"
RETENTION_BYTES_KEY = "retentionBytes"
DEFAULT_RETENTION_BYTES = 8 * 1024 ** 3
MIN_RETENTION_BYTES, MAX_RETENTION_BYTES = 64 * 1024 ** 2, 1024 ** 4
SWEEP_INTERVAL_S = 60.0
FIRST_PASS_WAIT_S = 60.0
STRAY_GRACE_S = 900.0

THREAD_NAME = "clip-folder-retention"


def _shown(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= 80 else text[:77] + "..."


def retention_bytes_from(configuration: Any) -> Tuple[int, Optional[str]]:
    """The bound a component configuration asks for, and the text of a
    warning or ``None``.

    The value is ``configuration["workflowClips"]["retentionBytes"]``: an
    ``int``, a ``float`` with a whole value, or a string of 1 to 13
    digits (the nucleus may hand a number back in either form), from
    :data:`MIN_RETENTION_BYTES` to :data:`MAX_RETENTION_BYTES`. An absent
    value is the default without a warning. Anything else is the default
    with a warning that names the value.
    """
    if not isinstance(configuration, Mapping):
        return DEFAULT_RETENTION_BYTES, None
    section = configuration.get(CONFIG_KEY)
    if section is None:
        return DEFAULT_RETENTION_BYTES, None
    if not isinstance(section, Mapping):
        return DEFAULT_RETENTION_BYTES, (
            "{0} in the component configuration is not an object ({1}); the "
            "clip folder keeps its default bound of {2} bytes".format(
                CONFIG_KEY, _shown(section), DEFAULT_RETENTION_BYTES))
    if RETENTION_BYTES_KEY not in section or section[RETENTION_BYTES_KEY] is None:
        return DEFAULT_RETENTION_BYTES, None
    raw = section[RETENTION_BYTES_KEY]
    value: Optional[int] = None
    if isinstance(raw, bool):
        value = None
    elif isinstance(raw, int):
        value = raw
    elif isinstance(raw, float):
        if math.isfinite(raw) and raw.is_integer():
            value = int(raw)
    elif isinstance(raw, str):
        if 1 <= len(raw) <= 13 and all(ch in "0123456789" for ch in raw):
            value = int(raw)
    if value is None or not MIN_RETENTION_BYTES <= value <= MAX_RETENTION_BYTES:
        return DEFAULT_RETENTION_BYTES, (
            "{0}.{1} in the component configuration is {2}, which is not a "
            "whole number from {3} to {4}; the clip folder keeps its default "
            "bound of {5} bytes".format(
                CONFIG_KEY, RETENTION_BYTES_KEY, _shown(raw),
                MIN_RETENTION_BYTES, MAX_RETENTION_BYTES,
                DEFAULT_RETENTION_BYTES))
    return value, None


@dataclass(frozen=True)
class SweepResult:
    """What one pass did: the clips and the strays it removed and their
    bytes, the bytes left under the root, the bound it applied, and how
    many removals failed."""

    removed_clips: int
    removed_strays: int
    removed_bytes: int
    used_bytes: int
    limit_bytes: int
    errors: int


class ClipRetention:
    """The housekeeping of one clip root. ``clock`` gives the time that
    file times are compared with (epoch seconds)."""

    def __init__(
        self,
        store: Optional[clip_store.ClipStore] = None,
        clock: Callable[[], float] = time.time,
        interval_s: float = SWEEP_INTERVAL_S,
        grace_s: float = STRAY_GRACE_S,
    ) -> None:
        self._store = store
        self._clock = clock
        self._interval_s = interval_s
        self._grace_s = grace_s
        self._lock = threading.Lock()
        self._limit_bytes = DEFAULT_RETENTION_BYTES
        self._used_bytes: Optional[int] = None
        self._warned: Optional[str] = None
        self._configured = threading.Event()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------ the setting

    def on_configuration(self, configuration: Any) -> None:
        """Take the bound from the raw component configuration. Called by
        the configuration poller after every good read; the next pass
        applies the value. A value that is refused is reported once per
        distinct value."""
        limit_bytes, warning = retention_bytes_from(configuration)
        with self._lock:
            changed = limit_bytes != self._limit_bytes
            self._limit_bytes = limit_bytes
            report = warning is not None and warning != self._warned
            self._warned = warning
        if report:
            logger.warning("%s", warning)
        if changed:
            logger.info(
                "The clip folder is bounded to %d bytes from the next "
                "housekeeping pass on", limit_bytes)
        self._configured.set()
        self._wake.set()

    def usage(self) -> dict:
        """``{"limitBytes", "usedBytes"}``: the bound in force, and the
        bytes under the root as the last pass counted them (``None``
        before the first pass)."""
        with self._lock:
            return {"limitBytes": self._limit_bytes, "usedBytes": self._used_bytes}

    # --------------------------------------------------------- one pass

    def sweep_once(self) -> SweepResult:
        """One housekeeping pass. A removal that fails with ``OSError``
        is counted, and the pass goes on."""
        store = self._store if self._store is not None else clip_store.get_store()
        with self._lock:
            limit_bytes = self._limit_bytes
        now = self._clock()
        removed_clips = removed_strays = removed_bytes = errors = 0
        first_error: Optional[BaseException] = None

        store.ensure_root()  # recreates a root that was deleted
        root_view = store.root_view()
        views: Dict[str, clip_store.FolderView] = {}
        for name in root_view.folders:
            view = store.view(name)
            if view is not None:
                views[name] = view
        used_bytes = (sum(stray.bytes for stray in root_view.strays)
                      + sum(view.bytes for view in views.values()))

        # 1. Strays that nothing has touched for the grace period.
        old_strays: List[Tuple[Optional[str], clip_store.Stray]] = [
            (None, stray) for stray in root_view.strays]
        for name, view in views.items():
            old_strays.extend((name, stray) for stray in view.strays)
        for workflow_id, stray in old_strays:
            if now - stray.changed_at <= self._grace_s:
                continue
            try:
                freed = store.remove_stray(workflow_id, stray)
            except OSError as error:
                errors += 1
                first_error = first_error or error
                continue
            removed_strays += 1
            removed_bytes += freed
            used_bytes -= stray.bytes  # what the view counted for it

        # 2. The ceiling per workflow, then 3. the bound over all of them:
        # the oldest clip goes first, the lower clip id among equals.
        oldest_first: List[Tuple[int, str, str, clip_store.Clip]] = []
        doomed: List[Tuple[str, clip_store.Clip]] = []
        for name, view in views.items():
            clips = sorted(view.clips, key=lambda clip: (clip.start_ts, clip.clip_id))
            excess = len(clips) - clip_store.MAX_CLIPS_PER_WORKFLOW
            if excess > 0:
                doomed.extend((name, clip) for clip in clips[:excess])
                clips = clips[excess:]
            oldest_first.extend(
                (clip.start_ts, clip.clip_id, name, clip) for clip in clips)
        oldest_first.sort(key=lambda item: item[:3])

        def remove(workflow_id: str, clip: clip_store.Clip) -> None:
            nonlocal removed_clips, removed_bytes, used_bytes, errors, first_error
            try:
                freed = store.remove_clip(workflow_id, clip)
            except OSError as error:
                errors += 1
                first_error = first_error or error
                return
            removed_clips += 1
            removed_bytes += freed
            used_bytes -= clip.bytes  # record, media and upload state

        for workflow_id, clip in doomed:
            remove(workflow_id, clip)
        for _start_ts, _clip_id, workflow_id, clip in oldest_first:
            if used_bytes <= limit_bytes:
                break
            remove(workflow_id, clip)

        # 4. Folders that were already empty, and have been for the grace
        # period. A folder that this pass emptied has just changed.
        for name, view in views.items():
            if view.clips or view.strays or now - view.changed_at <= self._grace_s:
                continue
            try:
                store.remove_folder_if_empty(name)
            except OSError as error:
                errors += 1
                first_error = first_error or error

        used_bytes = max(0, used_bytes)
        with self._lock:
            self._used_bytes = used_bytes
        if removed_clips or removed_strays:
            logger.info(
                "Clip folder housekeeping removed %d clips and %d other "
                "entries, %d bytes in all; %d of %d bytes are in use",
                removed_clips, removed_strays, removed_bytes, used_bytes,
                limit_bytes)
        if errors:
            logger.error(
                "Clip folder housekeeping could not remove %d entries; the "
                "next pass tries again. First error: %s", errors, first_error)
        return SweepResult(
            removed_clips=removed_clips,
            removed_strays=removed_strays,
            removed_bytes=removed_bytes,
            used_bytes=used_bytes,
            limit_bytes=limit_bytes,
            errors=errors,
        )

    # ------------------------------------------------------- the thread

    def start(self, wait_for_configuration: bool = True) -> None:
        """Start the housekeeping thread. Idempotent. With
        ``wait_for_configuration`` the first pass waits for the first
        call of :meth:`on_configuration`, for at most
        :data:`FIRST_PASS_WAIT_S`: after a restart of a device whose
        bound was raised above the default, a pass with the default would
        remove clips that the configured bound keeps."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._wake.clear()
            if self._configured.is_set():
                self._wake.set()
            wait_s = FIRST_PASS_WAIT_S if wait_for_configuration else 0.0
            self._thread = threading.Thread(
                target=self._run, args=(wait_s,), name=THREAD_NAME, daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)
        self._thread = None

    def _run(self, first_pass_wait_s: float) -> None:
        if first_pass_wait_s > 0:
            self._wake.wait(first_pass_wait_s)
        while not self._stop.is_set():
            try:
                self.sweep_once()
            except Exception:  # noqa: BLE001 - the next pass still runs
                logger.exception(
                    "A clip folder housekeeping pass failed; the next pass "
                    "runs in %s s", self._interval_s)
            if self._stop.wait(self._interval_s):
                break
