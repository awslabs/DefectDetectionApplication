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
"""The manager of the llama.cpp models of a device (llamacpp-engine-support).

:class:`LlamaCppRuntimeManager` owns the model table. It keeps the names
and the meanings of the vLLM manager's methods that the device API and the
status surfaces call, and reuses that runtime's states and errors, so both
engines look alike to them.

**States.** A name the manager does not track reports from disk: ``STAGED``
when ``{model_dir}/{name}/model.json`` exists, ``UNLOADED`` when the unload
marker is there as well, and ``UNKNOWN`` otherwise. A name that is not a
model name reports ``UNKNOWN`` and never becomes part of a path.

The transitions:

* A load is requested for a model that is ``STAGED``, ``FAILED`` or
  ``UNLOADED``. With a valid ``model.json`` the unload marker is removed
  and the model is ``LOADING``. With an invalid one it is ``FAILED`` with
  ``repository-invalid:``, and nothing is queued.
* A load is requested for a model that is ``LOADING`` or ``READY``:
  nothing changes, and ``model.json`` is not read.
* While ``LOADING``: weights that cannot be brought into the weights
  store give ``FAILED`` with ``weights-unavailable:``; a preflight that
  refuses, ``preflight-refused:``; an entry of the runtime's directory
  that the repair of its owners and modes refuses or cannot change, and
  an engine that exits before it is healthy, ``engine-start-failed:``;
  an engine that is not healthy in time, ``engine-start-timeout:``. A
  healthy engine gives ``READY``.
* The engine of a ``READY`` model exits: ``FAILED`` with
  ``engine-exited:``.
* An unload is requested, in any state: the model is no longer tracked,
  the unload marker is written and the engine is stopped.

**An engine that does not exit.** A process can still be running after
``SIGKILL`` and the wait that follows it. Nothing ends such a process, so
the manager reports it and goes on. It keeps the process in a table of
the engines it could not stop, by model name, whenever it lets go of one
that is still running: in an unload, after a start that failed, timed out
or was cancelled, and in the shutdown. An unload first removes the model's
entry, writes the marker and stops the entry's engine. Then it sends
``SIGKILL`` again to the processes that the table held for the name and
waits for all of them against one deadline. Only at its end does it raise
:class:`EngineStopFailed`, when a process of the name is still running, so
an unload never leaves a loaded model behind. While such a process runs
and the name has no entry, the name reports ``UNLOADED`` with a reason
that names the process, whether or not its repository is still staged. A
``FAILED`` reason of a start that left its engine running ends with that
sentence. A process that has exited leaves the table when the table is
read. A load of the name is not refused: the preflight measures what the
old process still holds.

A ``FAILED`` reason starts with exactly one of the six category tokens.
While a model is ``LOADING`` its status reason is a progress phrase, which
holds the byte counts while the model's weights are downloaded.

**Loads** run one at a time on one worker thread. A load request answers at
once: it validates ``model.json``, queues the load and returns ``LOADING``.
Each model has a cancel flag, checked between the steps of its load and in
every wait, so an unload ends a load that is under way.

**The steps of a load.** The repair (``ownership``) sets the owners and
modes of the runtime's directory right: the directory itself, the weights
store with the directories and files of the model, and the state
directory and the CUDA cache directory with what they hold. It follows no
link, and an entry that it must not change ends the load before anything
is downloaded. The weights step (``weights.ensure_files``) verifies the
model's files in the weights store and downloads those that are missing.
The preflight lists the GPUs, reads the allow-list of the LocalServer
configuration and chooses the GPU. With the sizing values of the
repository it chooses among the candidates whose free memory less a
safety margin covers the model's GPU requirement, and the host's available
memory must cover its host requirement (``memory_budget``). Without them
it chooses among all candidates, and one WARNING says that the memory
check ran unverified. Then the engine start begins with a second run of
the repair, for the model's directories and files alone, because the
weights step can have put a file in place since the first. So every file
of the model is examined before an engine is started on it. The engine
runs as a user of its own, ``engine_user``, which the repair gets as
well.

**The reload.** After a backend start, :meth:`~LlamaCppRuntimeManager.
start_reload` starts one thread that waits ``RELOAD_START_DELAY_S`` and
then requests the load of every model that is still ``STAGED``, one at a
time and in name order. A load that the preflight refused is repeated
after 30, 120 and 480 s, at most four attempts for a model, because what
the preflight measures can settle shortly after a restart. A load that
failed for another reason is not repeated, and a model that another
request has loaded, is loading or has unloaded is left as it is.

**Generation** talks to the model's engine process over loopback HTTP with
``httpx``. Every call opens its own client in an ``async with`` block, so a
request that is cancelled, or cut off by the caller's time limit, closes
its connection. The engine abandons a generation only when its connection
closes, which frees its one slot for the next request. The calls are
awaited on the caller's event loop and start no thread. A request is sent
at the reasoning effort it names, and at the device's level when it names
none. A video goes to the engine after the prompt, and the engine decodes
it with the ``ffmpeg`` and ``ffprobe`` programs on its ``PATH``
(:meth:`~LlamaCppRuntimeManager.video_supported`).

The backend never initializes CUDA here: the GPUs are listed by a
subprocess (``gpu.list_gpus``) and used only by the engine processes.
"""
import asyncio
import functools
import json
import logging
import os
import queue
import re
import shutil
import ssl
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import (
    Any,
    AsyncIterator,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Sequence,
    Tuple,
)

import httpx

from llamacpp_runtime import (
    chat,
    constants,
    engine_process,
    gpu,
    localserver_config,
    memory_budget,
    ownership,
    repository,
    weights,
)
from llamacpp_runtime.engine_process import (
    ENGINE_EXITED,
    ENGINE_START_FAILED,
    ENGINE_START_TIMEOUT,
    EngineProcess,
    EngineStartCancelled,
    EngineStartError,
)
from llamacpp_runtime.repository import RepositoryInvalid, RepositorySpec
from vllm_runtime import memory_budget as host_memory
from vllm_runtime.generation_metrics import GenerationPhaseBreakdown
from vllm_runtime.manager import (
    GenerationError,
    ModelState,
    ModelStatus,
    ModelUnavailableError,
)

logger = logging.getLogger(__name__)

#: Category tokens of the failures the manager finds itself. The three
#: others are the engine process's.
REPOSITORY_INVALID = "repository-invalid:"
WEIGHTS_UNAVAILABLE = "weights-unavailable:"
PREFLIGHT_REFUSED = "preflight-refused:"
#: A ``FAILED`` reason starts with exactly one of these.
FAILURE_CATEGORIES = (
    REPOSITORY_INVALID, WEIGHTS_UNAVAILABLE, PREFLIGHT_REFUSED,
    ENGINE_START_FAILED, ENGINE_START_TIMEOUT, ENGINE_EXITED)

#: The status reason of a ``LOADING`` model: where its load is.
PROGRESS_QUEUED = "waiting for the load worker"
PROGRESS_REPAIR = "preparing the runtime's directory"
PROGRESS_WEIGHTS = "locating weights"
#: While the weights step downloads: the bytes of the model's files that
#: the weights store holds, and the bytes of all of them, in GiB.
PROGRESS_DOWNLOAD = "downloading weights {0:.1f} of {1:.1f} GiB"
PROGRESS_PREFLIGHT = "choosing a GPU"
PROGRESS_ENGINE = "starting engine"

GIB = 1024 ** 3

#: The finding of the control-token check.
CONTROL_TOKEN_REASON = (
    "contains text the model's tokenizer reads as a control token")

CHAT_PATH = "/v1/chat/completions"
TOKENIZE_PATH = "/tokenize"

UNKNOWN_STATUS = ModelStatus(ModelState.UNKNOWN)

#: The states in which a model has a load under way or an engine: a load
#: request leaves such a model as it is.
_ACTIVE_STATES = (ModelState.LOADING, ModelState.READY)

#: After a failed connection, how long the engine process has to be seen
#: as exited, and then its exit to be recorded as the model's state. A
#: crash closes the engine's connections a moment before the thread that
#: waits on the process reports the exit.
EXIT_NOTICE_S = 0.25
EXIT_REPORT_S = 2.5
_EXIT_POLL_S = 0.01

#: The longest reason text the manager writes itself. An engine's reason
#: is bounded by the engine process.
_REASON_MAX_CHARS = 2000
_MESSAGE_MAX_CHARS = 300

#: How many of the entries that a repair changed its one line names.
_REPAIR_LOG_ENTRIES = 20

#: The programs an engine runs to decode a video. It looks each up on its
#: own ``PATH``.
_VIDEO_PROGRAMS = ("ffmpeg", "ffprobe")


class GenerationDetails(NamedTuple):
    """What :meth:`LlamaCppRuntimeManager.generate_with_details` returns:
    the answer, the phase and token breakdown of the call, and the
    reasoning text, which is ``None`` unless the engine returned some."""

    text: str
    breakdown: GenerationPhaseBreakdown
    reasoning_text: Optional[str]


@dataclass(eq=False)
class _Model:
    """One tracked model. ``cancel`` ends its load; ``done`` is set when
    the worker has finished with it."""

    name: str
    status: ModelStatus
    spec: Optional[RepositorySpec] = None
    process: Any = None
    cancel: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)


class _Serving(NamedTuple):
    """A ``READY`` model as one request sees it."""

    name: str
    process: Any
    spec: RepositorySpec


class _LoadFailure(Exception):
    """A step of a load failed. ``reason`` starts with the category
    token."""

    def __init__(self, category: str, detail: str):
        self.reason = "{0} {1}".format(category, _clipped(detail))
        super().__init__(self.reason)


class _LoadCancelled(Exception):
    """The load was cancelled between two of its steps."""


class EngineStopFailed(Exception):
    """An unload could not stop every engine process of its model.

    The unload itself stands: the model is no longer tracked and its
    unload marker is written. ``model_name`` is the model, ``pids`` the
    process id of each engine process of that name that is still running,
    and ``reason`` the sentence that names them: the engine was still
    running after ``SIGKILL``, and the memory of its GPU may still be in
    use."""

    def __init__(self, model_name: str, pids: Sequence[int]):
        self.model_name = model_name
        self.pids = tuple(pids)
        self.reason = engine_process.describe_still_running(self.pids)
        super().__init__("llama.cpp model {0}: {1}".format(
            model_name, self.reason))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _is_model_name(name: Any) -> bool:
    return (isinstance(name, str)
            and re.fullmatch(constants.MODEL_NAME_PATTERN, name) is not None)


def _path_under(base: str, *parts: str) -> Optional[str]:
    """``parts`` joined to the directory ``base``, normalized, or ``None``
    when that is not a path below ``base``."""
    path = os.path.normpath(os.path.join(base, *parts))
    if not path.startswith(base.rstrip(os.sep) + os.sep):
        return None
    return path


def _clipped(text: str, limit: int = _REASON_MAX_CHARS) -> str:
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _preflight_refused(status: ModelStatus) -> bool:
    """Whether a model is ``FAILED`` because the preflight refused its
    load."""
    return (status.state is ModelState.FAILED
            and (status.reason or "").startswith(PREFLIGHT_REFUSED))


def _listed(names: Iterable[str]) -> str:
    """Names for a log line, separated by a comma and a space; ``nothing``
    when there is none."""
    return ", ".join(names) or "nothing"


def _error_text(error: BaseException) -> str:
    """An error for a reason: its type and its text. An ``httpx`` error
    can have an empty text."""
    text = str(error)
    name = type(error).__name__
    return "{0}: {1}".format(name, text) if text else name


def _json_body(response: httpx.Response) -> Any:
    """The parsed body of an engine answer, or ``None`` when it is not
    JSON."""
    try:
        return response.json()
    except ValueError:
        return None


def _status_reason(request: str, response: httpx.Response) -> str:
    """The reason for an engine answer with an error status: the status
    and the engine's message, or the start of the body when it holds
    none."""
    payload = _json_body(response)
    error = payload.get("error") if isinstance(payload, dict) else None
    message = error.get("message") if isinstance(error, dict) else error
    if not isinstance(message, str) or not message:
        message = response.text.strip()
    reason = "the engine answered {0} with status {1}".format(
        request, response.status_code)
    if message:
        reason += ": " + _clipped(message, _MESSAGE_MAX_CHARS)
    return reason


_TLS_CONTEXT: Optional[ssl.SSLContext] = None


def _tls_context() -> ssl.SSLContext:
    """One TLS configuration for every client. An engine is reached over
    plain HTTP on loopback, so it is never used for a connection. Without
    it ``httpx`` reads the certificate bundle anew for the client of each
    call, on the event loop."""
    global _TLS_CONTEXT
    if _TLS_CONTEXT is None:
        _TLS_CONTEXT = ssl.create_default_context()
    return _TLS_CONTEXT


# ---------------------------------------------------------------------------
# The manager
# ---------------------------------------------------------------------------


class LlamaCppRuntimeManager:
    """Owns every llama.cpp model of the device (module docstring).

    ``reasoning_setting`` is any object with ``current()``, which returns
    the reasoning effort level of a request that names none. Without one
    such a request uses ``DEFAULT_REASONING_EFFORT``. When the object has
    ``ensure_loaded()``, as the device's
    :class:`~llamacpp_runtime.reasoning_setting.ReasoningEffortSetting`
    has, the load worker calls it before each load, so a stored level that
    could not be read when the backend started is read then.

    Injectable for tests, each with its default in production:
    ``model_dir`` and ``weights_dir`` (the directories of
    :mod:`llamacpp_runtime.constants`); ``list_gpus()`` (``gpu.list_gpus``);
    ``config_reader()``, which returns the LocalServer component
    configuration (the Greengrass reader of ``localserver_config``);
    ``engine_factory(spec, weights_dir, gpu_uuid, on_exit)``
    (:class:`~llamacpp_runtime.engine_process.EngineProcess` with the
    manager's ``engine_user``; a factory that a test passes sets the
    engine's user itself);
    ``ensure_files(spec, weights_dir, progress, cancel)``, the weights
    step of a load, which returns the model's directory in the weights
    store once every file is verified there (``weights.ensure_files``,
    which downloads from ``huggingface.co``);
    ``repair(spec, engine_user, model_files_only=False)``, the repair of
    the runtime's directory, which returns the entries it changed,
    removed or made, and raises ``ownership.RepairRefused`` or an
    ``OSError`` (``ownership.repair_runtime_directory`` on
    ``LLAMACPP_ROOT_DIR``, the manager's ``weights_dir``,
    ``LLAMACPP_STATE_DIR`` and ``LLAMACPP_CUDA_CACHE_DIR``, with the
    paths of the model's files and the user the backend runs as);
    ``engine_user``, the ``(uid, gid)`` that every engine runs as and
    that the repair gives the state directory and the CUDA cache
    directory to (``ENGINE_UID`` and ``ENGINE_GID``);
    ``stop_grace_s``, the one deadline of :meth:`shutdown`
    (``ENGINE_STOP_GRACE_S``); and ``clock``, which must be the clock of
    the engine processes (``time.monotonic``).

    Every method may be called from any thread. The ``async`` ones run on
    the caller's event loop.
    """

    def __init__(
        self,
        model_dir: Optional[str] = None,
        weights_dir: Optional[str] = None,
        reasoning_setting: Any = None,
        *,
        list_gpus: Optional[Callable[[], Sequence[gpu.Gpu]]] = None,
        config_reader: Optional[Callable[[], Any]] = None,
        engine_factory: Optional[Callable[..., Any]] = None,
        ensure_files: Optional[Callable[..., str]] = None,
        repair: Optional[Callable[..., Iterable[Any]]] = None,
        engine_user: Optional[Tuple[int, int]] = None,
        stop_grace_s: Optional[float] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.model_dir = os.path.abspath(
            model_dir or constants.LLAMACPP_MODEL_DIR)
        self.weights_dir = os.path.abspath(
            weights_dir or constants.LLAMACPP_WEIGHTS_DIR)
        self._reasoning_setting = reasoning_setting
        self._list_gpus = list_gpus or gpu.list_gpus
        self._config_reader = config_reader
        #: The one source of the engine's ids: the repair and the engine
        #: get the same.
        self._engine_user: Tuple[int, int] = (
            (engine_user[0], engine_user[1]) if engine_user is not None
            else (constants.ENGINE_UID, constants.ENGINE_GID))
        self._engine_factory = engine_factory or functools.partial(
            EngineProcess, engine_user=self._engine_user)
        self._ensure_files = ensure_files or weights.ensure_files
        self._repair = repair or self._default_repair
        self._stop_grace_s = (
            stop_grace_s if stop_grace_s is not None
            else constants.ENGINE_STOP_GRACE_S)
        self._clock = clock

        self._lock = threading.Lock()
        self._models: Dict[str, _Model] = {}
        self._queue: "queue.Queue[Optional[_Model]]" = queue.Queue()
        self._worker: Optional[threading.Thread] = None
        #: The model whose load the worker is running.
        self._loading: Optional[_Model] = None
        #: The engines the manager could not stop: for a model name, the
        #: processes of that name that were still running when it let go
        #: of them. One that has exited is dropped when the table is read.
        self._unstopped: Dict[str, List[Any]] = {}
        self._closed = False
        #: The thread of the reload, and what ends its waits.
        self._reload_thread: Optional[threading.Thread] = None
        self._reload_stop = threading.Event()

    # ------------------------------------------------------- inspection

    def state(self, model_name: str) -> ModelStatus:
        """The model's status: the tracked one, or ``STAGED``, ``UNLOADED``
        or ``UNKNOWN`` from disk for a name the manager does not track.
        Such a name with an engine process that could not be stopped
        reports ``UNLOADED`` with the process in the reason for as long as
        the process runs, staged or not."""
        if not _is_model_name(model_name):
            return UNKNOWN_STATUS
        with self._lock:
            entry = self._models.get(model_name)
            if entry is not None:
                return entry.status
            left_running = self._left_running(model_name)
        return left_running or self._disk_status(model_name)

    def list_models(self) -> Dict[str, ModelStatus]:
        """Every tracked model, every name with an engine process that
        could not be stopped and every staged repository, with its
        status: the feed of the device's model status surfaces."""
        with self._lock:
            statuses = {name: entry.status
                        for name, entry in self._models.items()}
            for name in list(self._unstopped):
                left_running = self._left_running(name)
                if left_running is not None and name not in statuses:
                    statuses[name] = left_running
        try:
            staged = sorted(os.listdir(self.model_dir))
        except OSError:
            staged = []
        for name in staged:
            if name in statuses or not _is_model_name(name):
                continue
            status = self._disk_status(name)
            if status.state is not ModelState.UNKNOWN:
                statuses[name] = status
        return statuses

    def engine_args(self, model_name: str) -> Dict[str, Any]:
        """The engine settings of a tracked model, with ``max_model_len``
        set to its ``ctx_size``, which is what the device API validates
        ``max_tokens`` against. Empty for any other name."""
        with self._lock:
            entry = self._models.get(model_name)
            spec = entry.spec if entry is not None else None
        if spec is None:
            return {}
        configuration = spec.engine_configuration
        return {
            "ctx_size": configuration.ctx_size,
            "image_min_tokens": configuration.image_min_tokens,
            "image_max_tokens": configuration.image_max_tokens,
            "cache_ram_mib": configuration.cache_ram_mib,
            "target_gpu_memory_mib": configuration.target_gpu_memory_mib,
            "max_model_len": configuration.ctx_size,
        }

    def image_supported(self, model_name: str) -> bool:
        """Whether the model takes image input: it is tracked and has a
        vision projector."""
        with self._lock:
            entry = self._models.get(model_name)
            spec = entry.spec if entry is not None else None
        return spec is not None and spec.mmproj_file is not None

    def video_supported(self, model_name: str) -> bool:
        """Whether the model takes video input: it is tracked and has a
        vision projector, and ``ffmpeg`` and ``ffprobe`` are both on the
        ``PATH`` that an engine process gets
        (``engine_process.child_path`` for the backend's environment),
        which is where the engine looks them up. The answer is false
        when an engine gets no ``PATH``. No process is started for it.
        Whether the engine can decode a given file is the engine's
        answer to the request."""
        if not self.image_supported(model_name):
            return False
        path = engine_process.child_path(os.environ)
        if path is None:
            return False
        return all(shutil.which(program, path=path) is not None
                   for program in _VIDEO_PROGRAMS)

    def reasoning_supported(self, model_name: str) -> bool:
        """Whether a request to the model can name its reasoning effort:
        every model the manager tracks takes one. Whether the model's
        chat template takes the level a request names is decided for
        that request (``chat.reasoning_arguments``)."""
        with self._lock:
            return self._models.get(model_name) is not None

    def _repository_dir(self, model_name: str) -> Optional[str]:
        """The staged directory of a model name, or ``None`` for a name
        that does not stay inside the model directory."""
        return _path_under(self.model_dir, model_name)

    def _staged(self, model_name: str) -> bool:
        directory = self._repository_dir(model_name)
        return directory is not None and os.path.isfile(
            os.path.join(directory, repository.MODEL_JSON_NAME))

    def _disk_status(self, model_name: str) -> ModelStatus:
        if not self._staged(model_name):
            return UNKNOWN_STATUS
        marker = os.path.join(
            self._repository_dir(model_name), constants.UNLOAD_MARKER_NAME)
        if os.path.lexists(marker):
            return ModelStatus(ModelState.UNLOADED)
        return ModelStatus(ModelState.STAGED)

    def _unstopped_pids(self, model_name: str) -> List[int]:
        """The process ids of the engines of this name that the manager
        could not stop and that are still running. This is a read of the
        table: a process that has exited is dropped from it. Call with
        the lock held."""
        running = [process for process in self._unstopped.get(model_name, ())
                   if process.is_running]
        if running:
            self._unstopped[model_name] = running
        else:
            self._unstopped.pop(model_name, None)
        return [process.pid for process in running]

    def _left_running(self, model_name: str) -> Optional[ModelStatus]:
        """What a name without an entry reports while an engine process of
        it that could not be stopped is running: ``UNLOADED``, with the
        sentence that names each such process. ``None`` when there is
        none. Call with the lock held."""
        pids = self._unstopped_pids(model_name)
        if not pids:
            return None
        return ModelStatus(
            ModelState.UNLOADED, engine_process.describe_still_running(pids))

    def _untracked_status(self, model_name: str) -> ModelStatus:
        """What a name without an entry reports (:meth:`state`). Call with
        the lock held."""
        return self._left_running(model_name) or self._disk_status(model_name)

    def _add_unstopped(self, model_name: str, process: Any) -> bool:
        """Put an engine process that is still running into the table of
        the engines the manager could not stop. Returns whether the table
        did not hold it yet. Call with the lock held."""
        kept = self._unstopped.setdefault(model_name, [])
        if any(known is process for known in kept):
            return False
        kept.append(process)
        return True

    def _keep_if_running(self, model_name: str, process: Any) -> bool:
        """Before the manager lets go of an engine process: one that is
        still running goes into the table of the engines it could not
        stop, with one ERROR line. Returns whether it is still running."""
        with self._lock:
            running = process is not None and process.is_running
            added = running and self._add_unstopped(model_name, process)
        if added:
            self._log_kept(model_name, process)
        return running

    @staticmethod
    def _log_kept(model_name: str, process: Any) -> None:
        logger.error(
            "llama.cpp model %s: %s; the manager keeps the process as one "
            "that it could not stop", model_name,
            engine_process.describe_still_running([process.pid]))

    @staticmethod
    def _log_transition(model_name: str, old: ModelStatus,
                        new: ModelStatus) -> None:
        """Every state transition is logged with the model name."""
        if new.state is ModelState.FAILED:
            logger.error("llama.cpp model %s: %s -> FAILED: %s", model_name,
                         old.state.value, new.reason)
        else:
            logger.info("llama.cpp model %s: %s -> %s", model_name,
                        old.state.value, new.state.value)

    # -------------------------------------------------------- lifecycle

    def request_load(self, model_name: str) -> ModelStatus:
        """Ask for the load of a staged model, and answer at once.

        A model that is ``LOADING`` or ``READY`` is left as it is, and
        nothing is read: a ``model.json`` that changed under a running
        model never takes its engine process away. For any other model
        ``model.json`` is validated first. A name that is not staged
        answers ``UNKNOWN``, and the manager keeps no entry for it. An
        invalid repository sets the model ``FAILED`` with
        ``repository-invalid:`` and queues nothing. Otherwise the unload
        marker is removed, the load is queued and the answer is
        ``LOADING``.

        A name with an engine process that could not be stopped is not
        refused. The preflight measures each GPU's free memory, so it
        counts what the old process still holds, and the old process
        stays in the table while the name reports its new entry.
        """
        if not _is_model_name(model_name):
            return UNKNOWN_STATUS
        with self._lock:
            entry = self._models.get(model_name)
            if entry is not None and entry.status.state in _ACTIVE_STATES:
                return entry.status
            closed = self._closed
        if closed:
            logger.warning(
                "llama.cpp model %s: the load request is ignored, because "
                "the runtime has shut down", model_name)
            return self.state(model_name)

        if not self._staged(model_name):
            with self._lock:
                entry = self._models.get(model_name)
                if entry is not None and entry.status.state in _ACTIVE_STATES:
                    return entry.status
                # A model that failed and whose repository is gone.
                dropped = self._models.pop(model_name, None)
            logger.warning(
                "llama.cpp model %s: a load was requested, but no "
                "repository is staged under %s", model_name, self.model_dir)
            if dropped is not None:
                self._log_transition(
                    model_name, dropped.status, UNKNOWN_STATUS)
            return UNKNOWN_STATUS

        failure = None
        spec = None
        try:
            spec = repository.parse_repository(
                self._repository_dir(model_name))
        except RepositoryInvalid as error:
            failure = ModelStatus(
                ModelState.FAILED,
                "{0} {1}".format(REPOSITORY_INVALID, _clipped(str(error))))

        with self._lock:
            entry = self._models.get(model_name)
            if entry is not None and entry.status.state in _ACTIVE_STATES:
                # Another request got there first.
                return entry.status
            previous = (entry.status if entry is not None
                        else self._untracked_status(model_name))
            if self._closed:
                return previous
            if failure is not None:
                self._models[model_name] = _Model(model_name, failure)
                status = failure
            else:
                # With the entry and the marker changed under one lock, a
                # tracked model never has an unload marker.
                self._remove_unload_marker(model_name)
                status = ModelStatus(ModelState.LOADING, PROGRESS_QUEUED)
                entry = _Model(model_name, status, spec=spec)
                self._models[model_name] = entry
                self._queue.put(entry)
                if self._worker is None:
                    self._worker = threading.Thread(
                        target=self._run_loads, name="llamacpp-load",
                        daemon=True)
                    self._worker.start()
        self._log_transition(model_name, previous, status)
        return status

    async def load(self, model_name: str) -> ModelStatus:
        """:meth:`request_load`, for the Control_Server."""
        return self.request_load(model_name)

    def unload(self, model_name: str) -> bool:
        """Forget the model and record the explicit unload, after which
        the name reports ``UNLOADED``; then stop its engine process and
        return once that has exited. A load that is under way ends.
        Returns whether the manager was tracking the model.

        The engine gets the stop grace period after ``SIGTERM`` and is
        killed then. The unload succeeds when the marker cannot be
        written.

        Raises :class:`EngineStopFailed` when an engine process of the
        name is still running at the end: the model's engine, after
        ``SIGKILL`` and the wait that follows it, or a process that an
        earlier stop left running, after it was sent ``SIGKILL`` again.
        The order is fixed, so that an unload never leaves a loaded model
        behind: by then the model is no longer tracked, the marker is
        written and the model's own engine has been stopped or is kept as
        one that could not be. Every later unload of the name raises
        again for as long as such a process runs.
        """
        if not _is_model_name(model_name):
            return False
        with self._lock:
            entry = self._models.pop(model_name, None)
            # The engines of this name that earlier stops left running.
            older = list(self._unstopped.get(model_name, ()))
            process = None
            loading = False
            if entry is not None:
                entry.cancel.set()
                process = entry.process
                loading = self._loading is entry
                previous = entry.status
            else:
                previous = self._untracked_status(model_name)
            # Recorded with the removal of the entry, under the one lock:
            # from here on the name reports UNLOADED, and never STAGED
            # while its engine stops.
            self._write_unload_marker(model_name)
            status = self._untracked_status(model_name)
        if status.state is not previous.state:
            self._log_transition(model_name, previous, status)
        # First the model's own engine.
        if process is not None:
            process.signal_stop()
        if loading:
            # The worker ends this load now, and stops an engine that it
            # was starting at this moment.
            entry.done.wait(
                self._stop_grace_s + engine_process.KILL_WAIT_S + 1.0)
        if process is not None:
            process.wait_stopped()
            with self._lock:
                if process.is_running:
                    self._add_unstopped(model_name, process)
        # Then the engines that the table held before this unload.
        self._kill_again(older)
        # Only now the answer: every engine of the name that is still
        # running.
        with self._lock:
            pids = self._unstopped_pids(model_name)
        if pids:
            failure = EngineStopFailed(model_name, pids)
            logger.error(
                "llama.cpp model %s: the unload is answered with an error: "
                "%s", model_name, failure.reason)
            raise failure
        return entry is not None

    def _kill_again(self, processes: Sequence[Any]) -> None:
        """Send ``SIGKILL`` again to each of these engine processes that
        is still running, and then wait ``KILL_WAIT_S`` once for all of
        them, against one deadline."""
        running = [process for process in processes if process.is_running]
        if not running:
            return
        for process in running:
            process.kill_again()
        deadline = self._clock() + engine_process.KILL_WAIT_S
        for process in running:
            process.wait_exited(deadline)

    def shutdown(self) -> None:
        """Stop every engine process when the backend shuts down: set
        every cancel flag, send ``SIGTERM`` to every engine, and then wait
        for all of them against one deadline, the stop grace period after
        the first signal. An engine that is still running then is killed.

        No unload is recorded, so the models are loaded again after a
        backend start. Afterwards no load is accepted. The reload ends as
        well: its wait at once, and its thread before its next request.

        The engine processes that earlier stops left running are sent
        ``SIGKILL`` again with the signals and waited for against the
        same deadline. The shutdown has no caller to answer, so one ERROR
        line names each process that is still running at its end.
        """
        with self._lock:
            self._closed = True
            entries = list(self._models.values())
            self._models.clear()
            for entry in entries:
                entry.cancel.set()
            loading = self._loading
            worker = self._worker
            reload_thread = self._reload_thread
            # The engines that earlier stops left running.
            older = [(name, process)
                     for name, kept in self._unstopped.items()
                     for process in kept]
        self._reload_stop.set()
        self._queue.put(None)
        processes = [entry.process for entry in entries
                     if entry.process is not None]
        deadline = self._clock() + self._stop_grace_s
        for process in processes:
            process.signal_stop()
        for _, process in older:
            process.kill_again()
        if loading is not None:
            # The worker ends the load it was running, and stops an engine
            # that it was starting at this moment.
            loading.done.wait(max(0.0, deadline - self._clock()))
        for process in processes:
            process.wait_stopped(deadline)
        for _, process in older:
            process.wait_exited(deadline)
        if worker is not None:
            worker.join(max(0.0, deadline - self._clock()))
        if reload_thread is not None:
            reload_thread.join(max(0.0, deadline - self._clock()))
        for entry in entries:
            self._keep_if_running(entry.name, entry.process)
        for name, process in older:
            if process.is_running:
                logger.error(
                    "llama.cpp model %s: %s; the process, which an earlier "
                    "stop left running, is still there at the shutdown",
                    name,
                    engine_process.describe_still_running([process.pid]))
        if entries:
            logger.info(
                "llama.cpp runtime: shut down; stopped the engines of %s",
                ", ".join(sorted(entry.name for entry in entries)))

    def _remove_unload_marker(self, model_name: str) -> None:
        directory = self._repository_dir(model_name)
        if directory is None:
            return
        try:
            os.unlink(os.path.join(directory, constants.UNLOAD_MARKER_NAME))
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning(
                "llama.cpp model %s: the unload marker could not be "
                "removed; the load goes on", model_name, exc_info=True)

    def _write_unload_marker(self, model_name: str) -> None:
        """Record an explicit unload in the staged repository, so that the
        model reports ``UNLOADED`` and is not loaded again after a backend
        start. The content is for a reader; only the file's existence
        counts."""
        if not self._staged(model_name):
            return
        path = os.path.join(
            self._repository_dir(model_name), constants.UNLOAD_MARKER_NAME)
        try:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({
                    "marker": "explicit unload",
                    "unloaded_at_utc": datetime.now(
                        timezone.utc).isoformat()}, handle)
        except OSError:
            logger.warning(
                "llama.cpp model %s: the unload marker could not be "
                "written; the unload succeeds, and the model is loaded "
                "again after a backend start", model_name, exc_info=True)

    # ------------------------------------------------------- the reload

    def start_reload(
        self,
        *,
        wait: Optional[Callable[[float], bool]] = None,
        start_delay_s: Optional[float] = None,
        backoff: Optional[Sequence[float]] = None,
    ) -> None:
        """Start the reload of the staged models after a backend start:
        one daemon thread, ``llamacpp-reload``, which runs when this
        returns. A second call starts no second thread, and a call after
        :meth:`shutdown` starts none.

        The thread first waits ``start_delay_s``. Then it takes one
        snapshot, in name order, of the models that report ``STAGED`` and
        of those that are ``FAILED`` with a ``preflight-refused:`` reason,
        which only a load that a model component requested during the
        wait can have left. Right after the snapshot it writes the
        reload's line at INFO, whether or not the snapshot holds a name::

            llama.cpp reload: to load: <names>; to repeat: <names>; not
            requested: <name>=<STATE>, ...

        The first list holds the ``STAGED`` models, the second the refused
        ones, and the third every other model of :meth:`list_models` with
        its state. A list without a name reads ``nothing``.

        Then it makes up to ``len(backoff) + 1`` passes over the snapshot,
        four on a device, and waits the next value of ``backoff`` before
        every pass but the first. The first pass requests the load of each
        model that is still ``STAGED`` and waits for that load to end
        before it goes on, so the models load one at a time. A later pass
        repeats the load of each model that the preflight refused, and the
        passes end as soon as there is none. A refusal that the snapshot
        found is that model's first attempt, so no model gets more
        attempts than there are passes. A load that failed for another
        reason is not repeated.

        A model whose turn comes and that is ``LOADING``, ``READY`` or
        ``UNLOADED`` by then, or no longer staged, is not requested,
        because a model component or an operator got there first; one INFO
        line names it and its state. A model that the preflight still
        refuses after the last pass stays ``FAILED`` with its reason, and
        one ERROR line says that the automatic retries are used up.

        :meth:`shutdown` ends the wait and the thread. An error in the
        thread is logged and reaches neither the backend nor the
        Control_Server.

        For tests: ``wait(seconds)`` waits and returns whether the
        shutdown ended the wait (on a device, the wait on an event that
        :meth:`shutdown` sets); ``start_delay_s``
        (``RELOAD_START_DELAY_S``); and ``backoff``
        (``RELOAD_RETRY_BACKOFF_SECONDS``).
        """
        if wait is None:
            wait = self._reload_stop.wait
        if start_delay_s is None:
            start_delay_s = constants.RELOAD_START_DELAY_S
        if backoff is None:
            backoff = constants.RELOAD_RETRY_BACKOFF_SECONDS
        with self._lock:
            if self._reload_thread is not None or self._closed:
                return
            self._reload_thread = threading.Thread(
                target=self._run_reload,
                args=(wait, start_delay_s, tuple(backoff)),
                name="llamacpp-reload", daemon=True)
            self._reload_thread.start()

    def _run_reload(self, wait: Callable[[float], bool],
                    start_delay_s: float, backoff: Tuple[float, ...]) -> None:
        """The reload thread. Whatever fails in it ends the reload and
        nothing else."""
        try:
            self._reload(wait, start_delay_s, backoff)
        except Exception:  # noqa: BLE001 - the backend goes on without it
            logger.exception(
                "llama.cpp reload: the reload failed and has ended; it "
                "requests no further load")

    def _reload(self, wait: Callable[[float], bool], start_delay_s: float,
                backoff: Tuple[float, ...]) -> None:
        """What the reload thread does (:meth:`start_reload`)."""
        if wait(start_delay_s) or self._reload_stop.is_set():
            return
        statuses = self.list_models()
        to_load = sorted(name for name, status in statuses.items()
                         if status.state is ModelState.STAGED)
        to_repeat = sorted(name for name, status in statuses.items()
                           if _preflight_refused(status))
        logger.info(
            "llama.cpp reload: to load: %s; to repeat: %s; not requested: "
            "%s", _listed(to_load), _listed(to_repeat),
            _listed("{0}={1}".format(name, statuses[name].state.value)
                    for name in sorted(statuses)
                    if name not in to_load and name not in to_repeat))
        attempts = len(backoff) + 1

        # The first pass. A refusal that the snapshot found was that
        # model's first attempt.
        refused = list(to_repeat)
        for name in to_load:
            if self._reload_stop.is_set():
                return
            status = self.state(name)
            if status.state is ModelState.STAGED:
                self.request_load(name)
                self._await_load(name)
                status = self.state(name)
            elif not _preflight_refused(status):
                self._log_not_requested(name, status)
                continue
            if _preflight_refused(status):
                refused.append(name)

        # The later passes: the loads that the preflight refused.
        for attempt, delay in enumerate(backoff, start=2):
            refused = [name for name in sorted(refused)
                       if self._reload_repeats(name)]
            if not refused:
                return
            logger.warning(
                "llama.cpp reload: refused by the preflight: %s; attempt "
                "%d of %d follows in %g s", ", ".join(refused), attempt,
                attempts, delay)
            if wait(delay):
                return
            repeated = []
            for name in refused:
                if self._reload_stop.is_set():
                    return
                if not self._reload_repeats(name):
                    continue
                self.request_load(name)
                self._await_load(name)
                if _preflight_refused(self.state(name)):
                    repeated.append(name)
            refused = repeated

        # A model that was unloaded or loaded while the last pass went on
        # is no longer refused.
        for name in sorted(refused):
            if _preflight_refused(self.state(name)):
                logger.error(
                    "llama.cpp reload: %s is still refused by the "
                    "preflight after %d attempts; the automatic retries "
                    "are used up", name, attempts)

    def _reload_repeats(self, model_name: str) -> bool:
        """Whether the reload repeats the model's load: the model is still
        staged, and still ``FAILED`` because the preflight refused it.
        When not, one INFO line names the model and its state."""
        status = self.state(model_name)
        if _preflight_refused(status) and self._staged(model_name):
            return True
        self._log_not_requested(model_name, status)
        return False

    def _log_not_requested(self, model_name: str,
                           status: ModelStatus) -> None:
        """The line of a model of the snapshot that the reload does not
        request when its turn comes."""
        if not self._staged(model_name):
            logger.info(
                "llama.cpp reload: %s is no longer staged; not requested",
                model_name)
        else:
            logger.info("llama.cpp reload: %s is %s; not requested",
                        model_name, status.state.value)

    def _await_load(self, model_name: str) -> None:
        """Wait until the load worker has finished with the model's load,
        whoever requested it. A model that is not ``LOADING`` is not
        waited for. A shutdown ends the load, and with it the wait."""
        with self._lock:
            entry = self._models.get(model_name)
            loading = (entry is not None
                       and entry.status.state is ModelState.LOADING)
        if loading:
            entry.done.wait()

    # -------------------------------------------------- the load worker

    def _run_loads(self) -> None:
        """The worker: one load at a time, in the order of the requests."""
        while True:
            entry = self._queue.get()
            if entry is None:
                return
            with self._lock:
                self._loading = entry
            try:
                self._load(entry)
            except Exception:  # noqa: BLE001 - the worker outlives every load
                logger.exception(
                    "llama.cpp model %s: the load worker failed", entry.name)
            finally:
                with self._lock:
                    self._loading = None
                entry.done.set()

    def _load(self, entry: _Model) -> None:
        """The steps of one load. A failed step sets the model ``FAILED``
        with the step's category; a cancelled load changes nothing."""
        self._read_reasoning_setting()
        category = ENGINE_START_FAILED
        process = None
        try:
            self._begin_step(entry, PROGRESS_REPAIR)
            self._repair_directory(entry, model_files_only=False)
            category = WEIGHTS_UNAVAILABLE
            self._begin_step(entry, PROGRESS_WEIGHTS)
            weights_dir = self._ensure_weights(entry)
            category = PREFLIGHT_REFUSED
            self._begin_step(entry, PROGRESS_PREFLIGHT)
            chosen = self._choose_gpu(entry.name, entry.spec)
            category = ENGINE_START_FAILED
            self._begin_step(entry, PROGRESS_ENGINE)
            # The weights step can have put a file in place since the
            # first run: every file of the model is examined before an
            # engine is started on it.
            self._repair_directory(entry, model_files_only=True)
            # Here, off the event loop, so that the model's first request
            # does not pay for it there.
            _tls_context()
            process = self._engine_factory(
                entry.spec, weights_dir, chosen.uuid, self._engine_exited)
            with self._lock:
                if not self._current(entry):
                    raise _LoadCancelled()
                entry.process = process
            process.start(entry.cancel)
        except (_LoadCancelled, EngineStartCancelled):
            logger.info("llama.cpp model %s: the load was cancelled",
                        entry.name)
            # A cancelled start has stopped its engine, unless the engine
            # is still running after SIGKILL.
            self._keep_if_running(entry.name, process)
            return
        except (_LoadFailure, EngineStartError) as failure:
            self._fail(entry, failure.reason)
            return
        except Exception as error:  # noqa: BLE001 - never left LOADING
            logger.exception(
                "llama.cpp model %s: the load failed unexpectedly",
                entry.name)
            self._fail(entry, "{0} the load failed unexpectedly: {1}".format(
                category, _clipped(_error_text(error))))
            return

        ready = ModelStatus(ModelState.READY)
        with self._lock:
            current = self._current(entry)
            if current:
                previous, entry.status = entry.status, ready
        if not current:
            # Unloaded between the engine's last health poll and here.
            process.stop()
            self._keep_if_running(entry.name, process)
            return
        self._log_transition(entry.name, previous, ready)
        if not process.is_running:
            # It exited before the model was READY, when its exit report
            # found nothing to change.
            self._engine_exited(process)

    def _read_reasoning_setting(self) -> None:
        """Before a load, here on the worker thread: let the device's
        reasoning setting read its stored row while that has not been
        read, which is the case after a read that failed when the backend
        started. A setting that has been read does nothing then, and an
        object without ``ensure_loaded`` is not asked. A read that fails
        again leaves the default level in effect and never fails the
        load."""
        ensure_loaded = getattr(self._reasoning_setting, "ensure_loaded", None)
        if not callable(ensure_loaded):
            return
        try:
            ensure_loaded()
        except Exception:  # noqa: BLE001 - the load goes on
            logger.warning(
                "llama.cpp runtime: the device reasoning setting could not "
                "be read before a load", exc_info=True)

    def _current(self, entry: _Model) -> bool:
        """Whether ``entry`` is still the model's entry and its load was
        not cancelled. Call with the lock held."""
        return (not entry.cancel.is_set()
                and self._models.get(entry.name) is entry)

    def _begin_step(self, entry: _Model, phrase: str) -> None:
        """Between two steps of a load: end a cancelled load, and record
        where the load is."""
        with self._lock:
            if not self._current(entry):
                raise _LoadCancelled()
            entry.status = ModelStatus(ModelState.LOADING, phrase)
        logger.info("llama.cpp model %s: %s", entry.name, phrase)

    def _fail(self, entry: _Model, reason: str) -> None:
        """Set this model, and no other, ``FAILED``. The model's engine
        process is let go of here. One that is still running, which a
        start leaves that failed or timed out and whose child ``SIGKILL``
        did not end, goes into the table of the engines the manager could
        not stop, and the reason then ends with the sentence that names
        the process."""
        with self._lock:
            if self._models.get(entry.name) is not entry:
                return  # unloaded meanwhile
            process, entry.process = entry.process, None
            running = process is not None and process.is_running
            added = running and self._add_unstopped(entry.name, process)
            if running:
                ending = engine_process.describe_still_running([process.pid])
                # The start's own reason ends with it when the start
                # itself found the child still running.
                if not reason.endswith(ending):
                    reason = "{0}; {1}".format(reason, ending)
            failed = ModelStatus(ModelState.FAILED, reason)
            previous, entry.status = entry.status, failed
        if added:
            self._log_kept(entry.name, process)
        self._log_transition(entry.name, previous, failed)

    def _engine_exited(self, process: Any) -> None:
        """The engine process of a ``READY`` model has exited: the model
        is ``FAILED`` with the exit code and the last lines of the engine's
        log. Called by the engine process, on its own thread, and by the
        load worker; it may wait for the engine's last output."""
        reason = "{0} {1}".format(ENGINE_EXITED, process.describe_exit())
        failed = ModelStatus(ModelState.FAILED, reason)
        with self._lock:
            entry = self._models.get(process.model_name)
            if (entry is None or entry.process is not process
                    or entry.status.state is not ModelState.READY):
                return
            previous, entry.status = entry.status, failed
            entry.process = None
        self._log_transition(process.model_name, previous, failed)

    def _repair_directory(self, entry: _Model,
                          model_files_only: bool) -> None:
        """One run of the repair of the runtime's directory for a load:
        the first, of everything the load uses, or the one before the
        engine start, of the model's directories and files alone. An entry
        that the repair refuses, and a call of it that fails, end the load
        as ``engine-start-failed:`` with the entry and what was found. A
        run that changed, removed or made something is logged with one
        WARNING, whether or not it failed then."""
        try:
            changes = self._repair(
                entry.spec, self._engine_user,
                model_files_only=model_files_only)
        except weights.WeightsUnavailable as error:
            # A file of the model that leads outside the weights store.
            raise _LoadFailure(WEIGHTS_UNAVAILABLE, str(error)) from error
        except ownership.RepairRefused as refusal:
            self._log_repair(entry.name, refusal.changes)
            raise _LoadFailure(
                ENGINE_START_FAILED,
                "the repair of the runtime's directory refused an entry: "
                "{0}".format(refusal)) from refusal
        except OSError as error:
            self._log_repair(entry.name, getattr(error, "changes", ()))
            raise _LoadFailure(
                ENGINE_START_FAILED,
                "the repair of the runtime's directory failed: {0}".format(
                    _error_text(error))) from error
        self._log_repair(entry.name, changes)

    @staticmethod
    def _log_repair(model_name: str,
                    changes: Optional[Iterable[Any]]) -> None:
        """The one line of a run of the repair: a WARNING with the number
        of entries it changed, removed or made and the first of them, each
        with what it had and what it has now."""
        changed = list(changes or ())
        if not changed:
            logger.debug(
                "llama.cpp model %s: the repair of the runtime's directory "
                "changed nothing", model_name)
            return
        logger.warning(
            "llama.cpp model %s: the repair of the runtime's directory "
            "changed %d entries: %s", model_name, len(changed),
            "; ".join(str(change)
                      for change in changed[:_REPAIR_LOG_ENTRIES]))

    def _default_repair(
            self, spec: RepositorySpec, engine_user: Tuple[int, int],
            model_files_only: bool = False) -> List[ownership.Change]:
        """The repair of a device: ``ownership.repair_runtime_directory``
        on the runtime's directory, this manager's weights store and the
        state and CUDA cache directories of the constants, for the files
        of ``spec``, with the user the backend runs as."""
        files = [
            weights.local_path(self.weights_dir, spec.huggingface_repo,
                               spec.revision, entry.path)
            for entry in spec.files]
        return ownership.repair_runtime_directory(
            constants.LLAMACPP_ROOT_DIR, self.weights_dir,
            constants.LLAMACPP_STATE_DIR, constants.LLAMACPP_CUDA_CACHE_DIR,
            files, (os.geteuid(), os.getegid()), engine_user,
            model_files_only)

    def _ensure_weights(self, entry: _Model) -> str:
        """The weights step of a load: the model's directory in the
        weights store, ``{weights_dir}/{owner}--{name}/{revision}``, once
        every file of the model is verified there. A file that is missing
        is downloaded, and the model's status reason then holds the byte
        counts. An unload ends the step, in a download and in a wait."""
        reporting = threading.Event()
        reporting.set()

        def progress(downloaded: int, total: int) -> None:
            status = ModelStatus(
                ModelState.LOADING,
                PROGRESS_DOWNLOAD.format(downloaded / GIB, total / GIB))
            with self._lock:
                # Only while the step runs: a report that comes later
                # must not change the status of a model that serves.
                if reporting.is_set():
                    entry.status = status

        try:
            return self._ensure_files(
                entry.spec, self.weights_dir, progress, entry.cancel)
        except weights.WeightsCancelled:
            raise _LoadCancelled() from None
        except weights.WeightsUnavailable as error:
            raise _LoadFailure(WEIGHTS_UNAVAILABLE, str(error)) from error
        finally:
            with self._lock:
                reporting.clear()

    def _choose_gpu(self, model_name: str, spec: RepositorySpec) -> gpu.Gpu:
        """The preflight: list the GPUs, read the allow-list of the
        LocalServer configuration, and choose the candidate with the most
        free memory among those that can hold the model.

        With the sizing values of its repository, a candidate holds the
        model when its free memory less the safety margin covers the
        model's GPU requirement, and the host's available memory must
        cover its host requirement as well. Without them every candidate
        qualifies and the host is not compared: one WARNING says that the
        memory check ran unverified. A refusal for memory states every
        term of the calculation and the measured values."""
        try:
            gpus = self._list_gpus()
        except gpu.GpuListingError as error:
            raise _LoadFailure(
                PREFLIGHT_REFUSED,
                "the GPUs could not be listed: {0}".format(
                    error.reason)) from error
        try:
            configuration = localserver_config.read_localserver_config(
                self._config_reader)
            allow_list = gpu.parse_text_generation_gpus(
                configuration.get(gpu.TEXT_GENERATION_GPUS_KEY))
        except (localserver_config.LocalServerConfigUnreadable,
                gpu.TextGenerationGpusInvalid) as error:
            # A configuration that cannot be read is never taken for one
            # without an allow-list.
            raise _LoadFailure(PREFLIGHT_REFUSED, str(error)) from error
        requirement = memory_budget.model_requirement(
            spec.sizing, spec.engine_configuration,
            spec.mmproj_file is not None)
        if requirement is None:
            required, margin = 0, 0
        else:
            required = requirement.gpu_required_bytes
            margin = memory_budget.VRAM_SAFETY_MARGIN_BYTES
        selection = gpu.select_gpu(gpus, allow_list, required, margin)
        for uuid in selection.missing:
            logger.warning(
                "llama.cpp model %s: the GPU %s, listed in %s, is not "
                "present and is skipped", model_name, uuid,
                gpu.TEXT_GENERATION_GPUS_KEY)
        if allow_list and not selection.candidates:
            # None of the listed GPUs is present. No memory was compared.
            raise _LoadFailure(PREFLIGHT_REFUSED, selection.refusal)
        if requirement is None:
            logger.warning(
                "llama.cpp model %s: the repository carries no sizing "
                "values; the memory check ran unverified", model_name)
        if selection.gpu is None:
            refusal = selection.refusal
            if requirement is not None:
                refusal = "{0}; {1}".format(refusal, requirement.gpu_terms())
            raise _LoadFailure(PREFLIGHT_REFUSED, refusal)
        chosen = selection.gpu
        logger.info(
            "llama.cpp model %s: chose GPU %d (%s, %s) with %d MiB free",
            model_name, chosen.index, chosen.uuid, chosen.name,
            chosen.memory_free_mib)
        if requirement is not None:
            self._check_host_memory(model_name, requirement, chosen)
        return chosen

    @staticmethod
    def _check_host_memory(model_name: str,
                           requirement: memory_budget.Requirement,
                           chosen: gpu.Gpu) -> None:
        """The last step of the preflight: the host's available memory
        must cover the model's host requirement. A reading that cannot be
        taken refuses nothing."""
        reading = host_memory.read_memory()
        if reading is None:
            logger.warning(
                "llama.cpp model %s: the host's available memory could not "
                "be read; the host memory check was skipped", model_name)
        verdict = memory_budget.device_fit(
            requirement, chosen.free_bytes,
            reading.available_bytes if reading is not None else None)
        if not verdict.fits:
            raise _LoadFailure(
                PREFLIGHT_REFUSED,
                "{0}; the GPU is GPU {1} ({2}, {3})".format(
                    verdict.reason, chosen.index, chosen.uuid, chosen.name))

    # ------------------------------------------------------- generation

    async def generate(
        self,
        model_name: str,
        prompt: str,
        sampling_params: Optional[Mapping[str, Any]] = None,
        image: Optional[bytes] = None,
        reference_image: Optional[bytes] = None,
        system_prompt: Optional[str] = None,
        video: Optional[bytes] = None,
        reasoning_effort: Optional[str] = None,
    ) -> str:
        """Generate to completion and return the answer.

        ``image`` and ``reference_image`` are encoded image bytes. A model
        without a vision projector generates from the text alone.
        ``video`` is the bytes of one video file. It is sent after the
        prompt, to any model: the engine's answer says whether it could
        decode the file. ``reasoning_effort`` is the level of this
        request, one of ``constants.REASONING_EFFORT_LEVELS``. It takes
        the place of the device's level, which is not read then; ``None``
        means the device's level.

        Raises ``ModelUnavailableError`` with the model's status when the
        model is not ``READY``, or when its engine process has exited,
        which sets it ``FAILED``. Raises ``GenerationError`` otherwise:
        with ``retryable = True`` for a connection that was refused, reset
        or closed before the answer was complete, and without it for a
        time-out, an error status of the engine, an answer without content
        and an answer that used up ``max_tokens`` before it began.
        """
        details = await self.generate_with_details(
            model_name, prompt, sampling_params, image, reference_image,
            system_prompt, video=video, reasoning_effort=reasoning_effort)
        return details.text

    async def generate_with_breakdown(
        self,
        model_name: str,
        prompt: str,
        sampling_params: Optional[Mapping[str, Any]] = None,
        image: Optional[bytes] = None,
        reference_image: Optional[bytes] = None,
        system_prompt: Optional[str] = None,
        video: Optional[bytes] = None,
        reasoning_effort: Optional[str] = None,
    ) -> Tuple[str, Optional[GenerationPhaseBreakdown]]:
        """:meth:`generate`, with the phase and token breakdown of the
        call."""
        details = await self.generate_with_details(
            model_name, prompt, sampling_params, image, reference_image,
            system_prompt, video=video, reasoning_effort=reasoning_effort)
        return details.text, details.breakdown

    async def generate_with_details(
        self,
        model_name: str,
        prompt: str,
        sampling_params: Optional[Mapping[str, Any]] = None,
        image: Optional[bytes] = None,
        reference_image: Optional[bytes] = None,
        system_prompt: Optional[str] = None,
        video: Optional[bytes] = None,
        reasoning_effort: Optional[str] = None,
    ) -> GenerationDetails:
        """:meth:`generate`, with the breakdown and the reasoning text of
        the call (:class:`GenerationDetails`). The three share this one
        request to the engine."""
        serving, level, body = self._chat_request(
            model_name, prompt, sampling_params, image, reference_image,
            system_prompt, stream=False, video=video,
            reasoning_effort=reasoning_effort)
        read_limit = constants.ENGINE_GENERATE_READ_TIMEOUT_S
        try:
            async with self._client(serving, read_limit) as client:
                response = await client.post(CHAT_PATH, json=body)
        except asyncio.CancelledError:
            logger.warning(
                "llama.cpp model %s: the generation was cancelled; its "
                "connection to the engine is closed", model_name)
            raise
        except httpx.TimeoutException as error:
            raise self._timed_out(serving, error, read_limit) from error
        except httpx.TransportError as error:
            raise await self._connection_failed(
                serving, _error_text(error)) from error
        if response.status_code != 200:
            raise self._failed(
                serving, _status_reason("the chat request", response))
        payload = _json_body(response)
        try:
            answer = chat.parse_chat_response(
                model_name, payload, body.get("max_tokens"), level)
        except GenerationError as error:
            logger.warning("llama.cpp model %s: %s", model_name, error.reason)
            raise
        return GenerationDetails(
            text=answer.text,
            breakdown=chat.breakdown_from_response(payload, image is not None),
            reasoning_text=answer.reasoning_text)

    async def generate_stream(
        self,
        model_name: str,
        prompt: str,
        sampling_params: Optional[Mapping[str, Any]] = None,
        image: Optional[bytes] = None,
        reference_image: Optional[bytes] = None,
        system_prompt: Optional[str] = None,
        video: Optional[bytes] = None,
        reasoning_effort: Optional[str] = None,
    ) -> AsyncIterator[str]:
        """Async iterator of the answer's tokens, in generation order.

        Only a chunk with answer text yields a token: the reasoning is
        never part of a stream. The errors are those of :meth:`generate`,
        raised after the tokens that were yielded. An error the engine
        reports inside the stream is raised with the engine's message and
        is not retryable. A stream that ends before its end marker is a
        failed connection. Closing the iterator closes the connection.
        """
        serving, level, body = self._chat_request(
            model_name, prompt, sampling_params, image, reference_image,
            system_prompt, stream=True, video=video,
            reasoning_effort=reasoning_effort)
        read_limit = constants.ENGINE_STREAM_READ_TIMEOUT_S
        yielded = False
        broken = "the engine's stream ended before its end marker"
        try:
            async with self._client(serving, read_limit) as client:
                async with client.stream(
                        "POST", CHAT_PATH, json=body) as response:
                    if response.status_code != 200:
                        await response.aread()
                        raise self._failed(serving, _status_reason(
                            "the chat request", response))
                    async for line in response.aiter_lines():
                        event = chat.parse_stream_line(line)
                        if event.kind == chat.STREAM_SKIP:
                            continue
                        if event.kind == chat.STREAM_DONE:
                            return
                        if event.kind == chat.STREAM_ERROR:
                            raise self._failed(serving, event.message)
                        if event.kind == chat.STREAM_TRANSPORT_FAILURE:
                            broken = event.message
                            break
                        if event.token is not None:
                            yielded = True
                            yield event.token
                        if (event.finish_reason == chat.FINISH_LENGTH
                                and not yielded):
                            raise self._failed(
                                serving, chat.token_limit_reason(
                                    body.get("max_tokens"), level),
                                logging.WARNING)
        except (GeneratorExit, asyncio.CancelledError):
            logger.info(
                "llama.cpp model %s: the caller left the stream; its "
                "connection to the engine is closed", model_name)
            raise
        except httpx.TimeoutException as error:
            raise self._timed_out(serving, error, read_limit) from error
        except httpx.TransportError as error:
            raise await self._connection_failed(
                serving, _error_text(error)) from error
        raise await self._connection_failed(serving, broken)

    async def validate_request_text(
        self, model_name: str, fields: Mapping[str, Optional[str]],
    ) -> List[Dict[str, str]]:
        """The control-token check of a request's texts.

        ``fields`` maps a field name (``prompt``, ``system_prompt``) to
        its text. Each text that is not empty is tokenized twice, with and
        without the parsing of special tokens. Token lists that differ
        mean that the tokenizer reads part of the text as a control token,
        and give the finding ``{"field": <name>, "reason": ...}``. An
        absent or empty text gives none.

        When the check cannot be made, it raises ``GenerationError``, or
        ``ModelUnavailableError`` when the model is not ``READY`` (any
        more), so that no request is generated unchecked.
        """
        serving = self._serving(model_name)
        texts = [(name, text) for name, text in (fields or {}).items()
                 if isinstance(text, str) and text]
        if not texts:
            return []
        try:
            return await self._control_token_findings(serving, texts)
        except GenerationError as error:
            status = self.state(model_name)
            if status.state is not ModelState.READY:
                raise ModelUnavailableError(model_name, status) from error
            raise

    async def _control_token_findings(
        self, serving: _Serving, texts: Sequence[Tuple[str, str]],
    ) -> List[Dict[str, str]]:
        findings = []
        read_limit = constants.ENGINE_TOKENIZE_READ_TIMEOUT_S
        try:
            async with self._client(serving, read_limit) as client:
                for name, text in texts:
                    parsed = await self._tokenize(client, serving, text, True)
                    literal = await self._tokenize(
                        client, serving, text, False)
                    if parsed != literal:
                        findings.append(
                            {"field": name, "reason": CONTROL_TOKEN_REASON})
        except httpx.TimeoutException as error:
            raise self._timed_out(serving, error, read_limit) from error
        except httpx.TransportError as error:
            raise await self._connection_failed(
                serving, _error_text(error)) from error
        return findings

    async def _tokenize(self, client: httpx.AsyncClient, serving: _Serving,
                        text: str, parse_special: bool) -> List[Any]:
        response = await client.post(TOKENIZE_PATH, json={
            "content": text, "add_special": False,
            "parse_special": parse_special})
        if response.status_code != 200:
            raise self._failed(
                serving, _status_reason("the tokenize request", response))
        payload = _json_body(response)
        tokens = payload.get("tokens") if isinstance(payload, dict) else None
        if not isinstance(tokens, list):
            raise self._failed(
                serving,
                "the engine's answer to the tokenize request holds no "
                "token list")
        return tokens

    # --------------------------------------------- the engine connection

    def _serving(self, model_name: str) -> _Serving:
        """The ``READY`` model of this name. Raises
        ``ModelUnavailableError`` with the status of any other."""
        with self._lock:
            entry = (self._models.get(model_name)
                     if isinstance(model_name, str) else None)
            if entry is not None and entry.status.state is ModelState.READY:
                return _Serving(model_name, entry.process, entry.spec)
            status = entry.status if entry is not None else None
        raise ModelUnavailableError(
            model_name, status if status is not None
            else self.state(model_name))

    def _reasoning_level(self) -> str:
        """The reasoning effort of a request that names none: the device's
        level now, an in-memory read."""
        if self._reasoning_setting is None:
            return constants.DEFAULT_REASONING_EFFORT
        return self._reasoning_setting.current()

    def _chat_request(
        self, model_name: str, prompt: str,
        sampling_params: Optional[Mapping[str, Any]],
        image: Optional[bytes], reference_image: Optional[bytes],
        system_prompt: Optional[str], stream: bool,
        video: Optional[bytes] = None,
        reasoning_effort: Optional[str] = None,
    ) -> Tuple[_Serving, str, Dict[str, Any]]:
        """The ``READY`` model, the reasoning effort and the body of one
        chat request. Nothing is sent when it raises. The effort is
        ``reasoning_effort`` when the request names one, and the device's
        level otherwise. A ``video`` is passed on as it is, whether or not
        the model has a vision projector."""
        serving = self._serving(model_name)
        level = (reasoning_effort if reasoning_effort is not None
                 else self._reasoning_level())
        if image is not None and serving.spec.mmproj_file is None:
            logger.warning(
                "llama.cpp model %s has no vision projector; the image of "
                "the request is left out and the answer is generated from "
                "the text alone", model_name)
            image = reference_image = None
        try:
            body = chat.build_chat_request(
                model_name, prompt, sampling_params, image, reference_image,
                system_prompt, level=level,
                caps=serving.process.capabilities, stream=stream,
                video=video)
        except GenerationError as error:
            logger.warning(
                "llama.cpp model %s: %s; nothing was sent to the engine",
                model_name, error.reason)
            raise
        return serving, level, body

    @staticmethod
    def _client(serving: _Serving, read_limit: float) -> httpx.AsyncClient:
        """The client of one call, to be used in an ``async with`` block:
        the engine's address and key, and the limits of the call. The
        backend's proxy settings do not apply to a loopback request."""
        return httpx.AsyncClient(
            base_url=serving.process.base_url,
            headers={"Authorization": "Bearer " + serving.process.api_key},
            timeout=httpx.Timeout(
                connect=constants.ENGINE_HTTP_CONNECT_TIMEOUT_S,
                read=read_limit,
                write=constants.ENGINE_HTTP_WRITE_TIMEOUT_S,
                pool=constants.ENGINE_HTTP_POOL_TIMEOUT_S),
            verify=_tls_context(), trust_env=False)

    @staticmethod
    def _failed(serving: _Serving, reason: str,
                level: int = logging.ERROR) -> GenerationError:
        """A generation error that is not retryable, logged."""
        logger.log(level, "llama.cpp model %s: %s", serving.name, reason)
        return GenerationError(serving.name, reason)

    def _timed_out(self, serving: _Serving, error: httpx.TimeoutException,
                   read_limit: float) -> GenerationError:
        """The error for a request that ran into one of its limits. It is
        not retryable: the engine may still be working on the request."""
        kind = type(error).__name__
        if kind == "ReadTimeout":
            kind += "; the read limit is {0:g} s".format(read_limit)
        return self._failed(
            serving, "the request to the engine timed out ({0})".format(kind))

    async def _connection_failed(self, serving: _Serving,
                                 cause: str) -> Exception:
        """The error for a connection to the engine that was refused,
        reset, or closed before the answer was complete.

        When the engine process has exited, the model is ``FAILED`` and
        the error is ``ModelUnavailableError`` with that status. While the
        process runs, the failure is transient: a ``GenerationError`` with
        ``retryable = True``, the attribute the device API's retry rule
        reads, and the model stays ``READY``.
        """
        status = await self._status_after_exit(serving)
        if status is not None and status.state is not ModelState.READY:
            return ModelUnavailableError(serving.name, status)
        reason = "the connection to the engine failed: {0}".format(cause)
        logger.warning("llama.cpp model %s: %s", serving.name, reason)
        failure = GenerationError(serving.name, reason)
        failure.retryable = True
        return failure

    async def _status_after_exit(
            self, serving: _Serving) -> Optional[ModelStatus]:
        """After a failed connection: the model's status once its engine
        process has exited and the exit was recorded, or ``None`` when the
        process runs. Waits without blocking the event loop
        (``EXIT_NOTICE_S``)."""
        waited, limit = 0.0, EXIT_NOTICE_S
        while True:
            if not serving.process.is_running:
                with self._lock:
                    entry = self._models.get(serving.name)
                    recorded = not (
                        entry is not None
                        and entry.process is serving.process
                        and entry.status.state is ModelState.READY)
                if recorded:
                    return self.state(serving.name)
                # The process's own thread reports the exit in a moment.
                limit = EXIT_REPORT_S
            if waited >= limit:
                return None
            await asyncio.sleep(_EXIT_POLL_S)
            waited += _EXIT_POLL_S
