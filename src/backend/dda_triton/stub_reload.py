#  Copyright 2026 Amazon Web Services, Inc.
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
"""Loading a model again after its stub process was ended
(triton-python-stub-clock-step-crash, design "Loading a model again").

Triton's Python backend, with the patches of that spec, ends the stub
process of a model instance that it reports as not healthy, and refuses
every later request for that instance: ``Stub process '<instance>' is not
healthy. It was ended when it stopped answering; the model has to be loaded
again.`` Triton keeps the model ``READY`` meanwhile. This module does what
the text asks for: it unloads the model and loads it again, through the
calls that the LocalServer's own stop and start of a model use.

* **The signal.** A failed model call reaches Python only as a trace of the
  EdgeML SDK: ``triton_cpu_request.cpp`` traces ``Error in triton server:
  (<code>) <Triton's text>`` for the error of an inference response, and
  ``utils.edgemlsdk_trace_listener`` hands every Error trace to
  :func:`note_trace`. :func:`stub_report` takes the report of a stub and
  the refusal, in the wording of both patched backends (python_backend
  r24.04 and r25.11): ``Stub process '<instance>' is not healthy``,
  ``Stub process is not healthy`` and ``Failed to obtain the health
  mutex``. The error of a model's own code is traced from the same line,
  so the words ``is not healthy`` alone are no report. A load error with
  the words of a report is traced from ``triton_server.cpp`` and is not
  taken.
* **A report that names no model instance** starts no reload. r25.11
  writes ``Failed to obtain the health mutex.`` without one. The stub is
  ended all the same and Triton keeps the model ``READY``, so the next
  request is refused with the instance named, and that starts the reload.
  Without the name the reloader would not know which step of an ensemble
  Triton 2.63.0 keeps ``UNLOADING`` (below).
* **The hand-over.** The SDK's tracer holds its lock while it calls a
  listener. :func:`note_trace` therefore only parses, queues and returns:
  it calls nothing of the SDK and never raises.
* **The thread** ``triton-stub-reload`` (a daemon, started at the first
  report) does the rest in :meth:`StubReloader.tick`, once a second while
  it has work: it unloads a model that a report names, waits until the
  model and its ``base_`` and ``marshal_`` steps have left ``READY`` and
  ``UNLOADING``, requests the load, and waits for ``READY``.
* **The unload is requested inside** ``TRITON_NATIVE_LOCK``
  (``dda_triton.native_calls``). Both pipeline starts hold that lock while
  the SDK's GStreamer element reads the model's state and then creates its
  request, and the SDK ends the process when a request is created for a
  model that is unloading. The reload asks for its unload just after a run
  has failed, which is when a workflow starts its next one.
* **The model whose stub was ended** is not waited for longer than
  :data:`ENDED_STUB_UNLOAD_GRACE_S`. Triton 2.45.0 shows it ``UNAVAILABLE``
  within a second. Triton 2.63.0 does not finish its unload, shows it
  ``UNLOADING`` from then on, and loads it again all the same; its stub
  process is gone by then, so nothing of it is left to wait for.
* **The conditions before the unload.** No self-heal restart is under way
  (``utils.run_activity``), the model was loaded again fewer than
  :data:`MAX_RELOADS_PER_WINDOW` times in the last :data:`RELOAD_WINDOW_S`,
  the index has the model ``READY``, and the model's lock
  (``dda_triton.model_locks``) can be taken shared at once. The lock is
  held until the load is requested, so a component's Shutdown cannot remove
  the model's repository entries in between.

The reloader restarts nothing and writes no record. Its load is a load like
any other: tracked (``dda_triton.load_tracker``), locked, and watched by the
load watchdog.

Backend-only. Imports no ``panorama``; importing this module has no side
effect.
"""
import collections
import logging
import os
import re
import threading
import time
from typing import Any, Callable, Deque, Dict, Iterable, List, NamedTuple, Optional, Tuple

from dda_triton import model_locks
from dda_triton.native_calls import TRITON_NATIVE_LOCK
from utils import run_activity

logger = logging.getLogger(__name__)

#: The SDK source file that traces the error of an inference response.
TRACE_FILE = "triton_cpu_request.cpp"
#: What the Python backend says of a stub that it reports, or has ended:
#: ``Stub process '<instance>' is not healthy.``, which is also how the
#: refusal begins, ``Stub process is not healthy.`` and ``Failed to obtain
#: the health mutex.`` Nothing wider: the text of a model's own error
#: reaches the same trace line.
REPORT = re.compile(r"Stub process (?:'[^']*' )?is not healthy|Failed to obtain the health mutex")

MAX_RELOADS_PER_WINDOW = 3
RELOAD_WINDOW_S = 3600.0
UNLOAD_TIMEOUT_S = 120.0
#: How long the model whose stub was ended may stay UNLOADING before the
#: load is requested without it (see the module's description).
ENDED_STUB_UNLOAD_GRACE_S = 5.0
LOAD_TIMEOUT_S = 600.0
POLL_S = 1.0
#: How many reports with different names wait for the thread at most.
PENDING_MAX = 64
TEXT_MAX = 300

STATE_READY = "READY"
STATE_LOADING = "LOADING"
STATE_UNKNOWN = "UNKNOWN"
STATE_UNAVAILABLE = "UNAVAILABLE"
STATE_UNLOADING = "UNLOADING"

_STEP_PREFIXES = ("base_", "marshal_")
_ENSEMBLE = re.compile(r"in ensemble '([^']+)'")
_INSTANCE = re.compile(r"(?:model instance|Stub process) '([^']+)'")
#: What Triton appends to a model's name for an instance: ``_0`` or ``_0_0``.
_INSTANCE_SUFFIX = re.compile(r"(?:_\d+){1,2}")

_UNLOADING = "unloading"
_LOADING = "loading"

WHAT_TO_DO = ("Stop and start the model in the LocalServer, or restart the LocalServer "
              "backend.")

#: Injectable (tests replace it).
_sleep = time.sleep


class StubReport(NamedTuple):
    """What a trace says of an ended stub: the ensemble that the request
    was for, the model instance whose stub it is, and Triton's text."""

    ensemble: Optional[str]
    instance: Optional[str]
    text: str


def stub_report(message_file: Any, message: Any) -> Optional[StubReport]:
    """The report in an SDK Error trace, or None when the trace is none.

    ``message_file`` is the trace's source file as the native side reports
    it, a base name or a path.
    """
    if os.path.basename(str(message_file or "")) != TRACE_FILE:
        return None
    text = str(message or "").strip()
    if REPORT.search(text) is None:
        return None
    ensemble = _ENSEMBLE.search(text)
    instance = _INSTANCE.search(text)
    return StubReport(ensemble.group(1) if ensemble else None,
                      instance.group(1) if instance else None, text)


def stub_model(report: StubReport, index_names: Iterable[str]) -> Optional[str]:
    """The model of Triton's index whose stub ``report`` names, or None.

    An instance name is a model name followed by ``_<digits>`` once or
    twice; the longest model name of the index that fits is the model.
    """
    instance = report.instance or ""
    owner = None
    for name in index_names:
        if (instance.startswith(name) and _INSTANCE_SUFFIX.fullmatch(instance[len(name):])
                and (owner is None or len(name) > len(owner))):
            owner = name
    return owner


def component_for(report: StubReport, index_names: Iterable[str]) -> Optional[str]:
    """The model to load again for ``report``, or None when the report names
    no model of Triton's index.

    The ensemble is the model that the workflow asked for, which is the
    component. Without one, it is the model of the stub
    (:func:`stub_model`), with one leading ``base_`` or ``marshal_`` removed.
    """
    names = set(index_names)
    if report.ensemble and report.ensemble in names:
        return report.ensemble
    owner = stub_model(report, names)
    if owner is None:
        return None
    try:
        component = model_locks.lock_key(owner)
    except ValueError:
        return None
    return component if component in names else None


def _default_client():
    # Imported here: dda_triton.triton_edge_client imports panorama.
    from dda_triton.triton_edge_client import TritonEdgeClient
    return TritonEdgeClient.get_instance()


def _state(states: Dict[str, Tuple[Any, Any]], name: str) -> Tuple[str, Optional[str]]:
    state, reason = states.get(name) or (STATE_UNKNOWN, None)
    return str(state or STATE_UNKNOWN).strip().upper(), reason


def _cut(text: Any) -> str:
    text = str(text)
    return text if len(text) <= TEXT_MAX else text[:TEXT_MAX - 3] + "..."


class _Reload:
    """One reload under way."""

    __slots__ = ("component", "ended", "phase", "noted_at", "phase_started", "handle",
                 "left_ready")

    def __init__(self, component: str, ended: Optional[str], noted_at: float, now: float,
                 handle):
        self.component = component
        #: The model whose stub was ended: the one of Triton's index that
        #: the report's instance belongs to, or None when it fits none.
        self.ended = ended
        self.phase = _UNLOADING
        self.noted_at = noted_at
        self.phase_started = now
        self.handle = handle
        #: The index has shown the model in another state than READY since
        #: the unload was requested.
        self.left_ready = False


class StubReloader:
    """The reports that wait, the reloads under way, and their history.

    ``client`` returns the process's ``TritonEdgeClient`` (``index_states``,
    ``stop_triton_model``, ``start_triton_model``, ``model_dir``), ``clock``
    is monotonic, and ``activity`` returns the state of ``utils.run_activity``.
    """

    def __init__(self, client: Optional[Callable[[], Any]] = None,
                 clock: Optional[Callable[[], float]] = None,
                 activity: Optional[Callable[[], str]] = None):
        self._client = client or _default_client
        self._clock = clock or time.monotonic
        self._activity = activity or run_activity.state
        self._lock = threading.Lock()
        self._wake = threading.Event()
        #: (ensemble, instance) -> (report, when it was first noted).
        self._pending: Dict[Tuple[Optional[str], Optional[str]], Tuple[StubReport, float]] = {}
        self._active: Dict[str, _Reload] = {}
        #: component -> when each of its reloads of the last hour began.
        self._history: Dict[str, Deque[float]] = {}
        #: component -> why its latest report started no reload, as logged.
        self._held_back: Dict[str, str] = {}

    # ------------------------------------------------------------ the hand-over

    def request(self, report: StubReport) -> None:
        """Queue ``report`` for the thread. Called inside the SDK's tracer:
        it takes this object's lock only, and calls nothing of the SDK."""
        key = (report.ensemble, report.instance)
        with self._lock:
            if key not in self._pending and len(self._pending) >= PENDING_MAX:
                return
            # The first report of a name keeps its time.
            self._pending.setdefault(key, (report, self._clock()))
        self._wake.set()
        ensure_thread()

    def wait_for_work(self) -> None:
        self._wake.wait()
        self._wake.clear()

    # ------------------------------------------------------------------ a pass

    def tick(self) -> bool:
        """One pass over the reports that wait and the reloads under way,
        with one read of Triton's index. True while there is work left."""
        with self._lock:
            reports = list(self._pending.items())
            self._pending.clear()
        if not reports and not self._active:
            return False
        now = self._clock()
        try:
            states = self._client().index_states()
        except Exception:  # noqa: BLE001 - read again at the next pass
            logger.debug("Triton index read for the stub reloader failed", exc_info=True)
            states = None
        if states is None:
            self._keep(reports)
        else:
            for key, (report, noted_at) in reports:
                self._consider(key, report, noted_at, states, now)
        for reload in list(self._active.values()):
            self._advance(reload, states, now)
        with self._lock:
            return bool(self._active or self._pending)

    def contained_tick(self) -> bool:
        """:meth:`tick` for the thread: an unexpected error gives up the
        reloads under way, with one ERROR, instead of ending the thread."""
        try:
            return self.tick()
        except Exception:  # noqa: BLE001 - the thread goes on
            logger.error(
                "The automatic reload of Triton models after an ended stub failed in an "
                "unexpected way; the reloads under way are given up. If a model's runs keep "
                "failing: %s", WHAT_TO_DO, exc_info=True)
            self._give_up_all()
            return False

    def _keep(self, reports) -> None:
        with self._lock:
            for key, value in reports:
                self._pending.setdefault(key, value)

    # ------------------------------------------------------------- a new report

    def _consider(self, key, report: StubReport, noted_at: float,
                  states: Dict[str, Tuple[Any, Any]], now: float) -> None:
        if report.instance is None:
            # The stub is ended all the same, and the refusal of the next
            # request names it (see the module's description).
            logger.debug("A stub report names no model instance, so it starts no reload: %s",
                         _cut(report.text))
            return
        component = component_for(report, states)
        if component is None:
            logger.debug("A stub report names no model of Triton's index: %s", _cut(report.text))
            return
        if component in self._active:
            return  # its reload is under way
        activity = self._activity()
        if activity == run_activity.STATE_RESTARTING:
            self._hold_back(
                component, "restarting", logging.INFO,
                "Triton model %s is not loaded again after its stub was ended: the LocalServer "
                "backend is restarting, and every model is loaded anew after that", component)
            return
        if activity != run_activity.STATE_IDLE:
            self._keep([(key, (report, noted_at))])  # self-heal decides first
            return
        history = self._history.setdefault(component, collections.deque())
        while history and now - history[0] >= RELOAD_WINDOW_S:
            history.popleft()
        if len(history) >= MAX_RELOADS_PER_WINDOW:
            self._hold_back(
                component, "limit", logging.ERROR,
                "The stub process of Triton model %s was ended again (%s). The model was "
                "loaded again %d times in the last hour and is not loaded again by itself "
                "until one of those reloads is an hour old. %s",
                component, _cut(report.text), len(history), WHAT_TO_DO)
            return
        state, _reason = _state(states, component)
        if state != STATE_READY:
            logger.debug("Triton model %s is %s: no reload for a stub report", component, state)
            return
        try:
            handle = model_locks.acquire(component, exclusive=False, timeout_s=0,
                                         lock_dir=self._lock_dir())
        except model_locks.LockTimeout:
            self._hold_back(
                component, "release", logging.INFO,
                "Triton model %s is not loaded again after its stub was ended: its repository "
                "entries are being removed or replaced, and its component loads it when it "
                "starts", component)
            return
        except model_locks.LockUnavailable:
            handle = None  # as the load path does (dda_triton.load_tracker)
        except ValueError:
            logger.debug("No lock key for Triton model %s", component, exc_info=True)
            return
        self._held_back.pop(component, None)
        history.append(now)
        logger.warning(
            "Triton model %s: the stub process of instance %s was ended (%s). Loading the "
            "model again: automatic reload %d of at most %d in an hour",
            component, report.instance, _cut(report.text), len(history), MAX_RELOADS_PER_WINDOW)
        reload = _Reload(component, stub_model(report, states), noted_at, now, handle)
        try:
            # Not between the state read and the request of a pipeline that
            # starts (see the module's description). The native unload does
            # not wait for the model.
            with TRITON_NATIVE_LOCK:
                self._client().stop_triton_model(component)
        except Exception as exc:  # noqa: BLE001 - the next report tries again
            self._release(reload)
            logger.error(
                "Triton model %s could not be unloaded to load it again after its stub was "
                "ended (%s). %s", component, _cut(exc), WHAT_TO_DO)
            return
        self._active[component] = reload

    def _hold_back(self, component: str, why: str, level: int, text: str, *args) -> None:
        """Log why a report starts no reload, once for each reason until
        the model's next reload begins."""
        if self._held_back.get(component) == why:
            return
        self._held_back[component] = why
        logger.log(level, text, *args)

    def _lock_dir(self) -> Optional[str]:
        model_dir = getattr(self._client(), "model_dir", None)
        return model_locks.lock_dir_for(model_dir) if model_dir else None

    # ------------------------------------------------------ a reload under way

    def _advance(self, reload: _Reload, states: Optional[Dict[str, Tuple[Any, Any]]],
                 now: float) -> None:
        component = reload.component
        waited = now - reload.phase_started
        if reload.phase == _UNLOADING:
            busy: List[str] = []
            if states is not None:
                state, _reason = _state(states, component)
                if state != STATE_READY:
                    reload.left_ready = True
                busy = self._still_loaded(reload, states, waited)
                if reload.left_ready and state in (STATE_LOADING, STATE_READY):
                    # Another request loads it: the continuous workflow's
                    # model gate, or the model's component.
                    logger.info(
                        "Triton model %s was unloaded after its stub was ended, and another "
                        "request loads it", component)
                    self._to_loading(reload, now)
                    return
                if not busy:
                    self._request_load(reload, states, now)
                    return
            if waited >= UNLOAD_TIMEOUT_S:
                self._finish(reload)
                logger.error(
                    "Triton model %s did not unload within %ds after its stub was ended%s, so "
                    "it is not loaded again. Restart the LocalServer backend.", component,
                    int(UNLOAD_TIMEOUT_S),
                    " (still READY or UNLOADING: {0})".format(", ".join(busy)) if busy else "")
            return
        if states is not None:
            state, reason = _state(states, component)
            if state == STATE_READY:
                self._finish(reload)
                logger.info("Triton model %s is READY again %.1fs after its stub was ended",
                            component, now - reload.noted_at)
                return
            # After a load request the index can show the state of before
            # until the SDK starts the load (dda_triton.load_tracker): only
            # a reason says that this load failed.
            if state == STATE_UNAVAILABLE and reason:
                self._finish(reload)
                logger.error(
                    "Triton model %s did not load again after its stub was ended: %s. Start "
                    "the model in the LocalServer, or restart the LocalServer backend.",
                    component, _cut(reason))
                return
        if waited >= LOAD_TIMEOUT_S:
            self._finish(reload)
            logger.warning(
                "Triton model %s is not READY %ds after its load was requested, which followed "
                "the end of its stub; the reloader no longer waits for it. The load watchdog "
                "reports a load that stalls.", component, int(LOAD_TIMEOUT_S))

    def _still_loaded(self, reload: _Reload, states: Dict[str, Tuple[Any, Any]],
                      waited: float) -> List[str]:
        """The model and its steps that the load has to wait for: READY, or
        UNLOADING unless it is the model whose stub was ended and
        :data:`ENDED_STUB_UNLOAD_GRACE_S` has passed."""
        busy = []
        for name in (reload.component,) + tuple(p + reload.component for p in _STEP_PREFIXES):
            state = _state(states, name)[0]
            if state == STATE_READY or (state == STATE_UNLOADING and not (
                    name == reload.ended and waited >= ENDED_STUB_UNLOAD_GRACE_S)):
                busy.append(name)
        return busy

    def _request_load(self, reload: _Reload, states: Dict[str, Tuple[Any, Any]],
                      now: float) -> None:
        component = reload.component
        try:
            self._client().start_triton_model(component)
        except Exception as exc:  # noqa: BLE001 - also ModelReleaseInProgress
            self._finish(reload)
            logger.error(
                "Triton model %s was unloaded after its stub was ended, and its load could not "
                "be requested (%s). Start the model in the LocalServer, or restart the "
                "LocalServer backend.", component, _cut(exc))
            return
        unloading = (reload.ended is not None
                     and _state(states, reload.ended)[0] == STATE_UNLOADING)
        logger.info(
            "Triton model %s is unloaded after its stub was ended%s; its load is requested",
            component,
            " ({0} still shows UNLOADING, and its stub process is gone)".format(reload.ended)
            if unloading else "")
        self._to_loading(reload, now)

    def _to_loading(self, reload: _Reload, now: float) -> None:
        # The load holds the model's lock from here on (load_tracker).
        self._release(reload)
        reload.phase = _LOADING
        reload.phase_started = now

    def _release(self, reload: _Reload) -> None:
        handle, reload.handle = reload.handle, None
        if handle is not None:
            handle.release()

    def _finish(self, reload: _Reload) -> None:
        self._release(reload)
        self._active.pop(reload.component, None)

    def _give_up_all(self) -> None:
        for reload in list(self._active.values()):
            self._finish(reload)
        with self._lock:
            self._pending.clear()

    def _reset(self) -> None:
        self._give_up_all()
        self._history.clear()
        self._held_back.clear()
        self._wake.clear()


_reloader = StubReloader()

_thread_lock = threading.Lock()
_thread: Optional[threading.Thread] = None


def note_trace(message_file: Any, message: Any) -> None:
    """Take the report of an ended stub from an SDK Error trace, if it is
    one, and leave the reload to the thread. Never raises."""
    try:
        report = stub_report(message_file, message)
        if report is not None:
            _reloader.request(report)
    except Exception:  # noqa: BLE001 - the caller is the SDK's tracer
        logger.debug("Could not take a stub report from an SDK trace", exc_info=True)


def _run() -> None:
    while True:
        _reloader.wait_for_work()
        while _reloader.contained_tick():
            _sleep(POLL_S)


def ensure_thread() -> threading.Thread:
    """Start the reload thread unless one is alive."""
    global _thread
    with _thread_lock:
        if _thread is not None and _thread.is_alive():
            return _thread
        thread = threading.Thread(target=_run, name="triton-stub-reload", daemon=True)
        thread.start()
        _thread = thread
        return thread


def _reset_for_tests() -> None:
    """Release every lock and forget every report and reload (tests only)."""
    _reloader._reset()
