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
"""The engine process of one llama.cpp model (llamacpp-engine-support).

Each loaded model is served by its own ``llama-server`` child process,
reached over loopback HTTP. A crash or an out-of-memory error ends that
child and nothing else, and the GPU memory returns when it exits.

Pure parts:

* :func:`build_argv`: the command line. One slot, the one visible GPU as
  ``CUDA0``, all layers on it, no automatic fitting, loopback only, an API
  key file, and no web UI and no slot endpoint.
* :func:`build_env`: the child's environment, from an allow-list. The
  backend's environment holds its Greengrass IPC token and the address of
  the device's role credentials. The engine decodes caller-supplied media
  and runs as another user, who could read a copied environment, so nothing
  but the listed names is passed on: no ``AWS_*``, ``LLAMA_*`` or
  ``GGML_*`` variable, and no ``LD_LIBRARY_PATH``. The engine finds its own
  libraries through its RUNPATH. Its ``PATH`` is the one :func:`child_path`
  gives: the backend's, behind the directory of the ``ffmpeg`` and
  ``ffprobe`` programs that the image builds for the engine's video input,
  when that directory exists.
* :func:`working_directory_refusal`: the engine loads backend libraries
  from its working directory, so it runs in the directory of its binary,
  and only when no other user could have written there.

:class:`EngineProcess` starts the child, waits until it is healthy, reads
the reasoning capabilities of the model's chat template, keeps the child's
output, reports its exit, and stops it in two steps, the signal and the
wait, so that a caller can signal several children before it waits for
any. A start never leaves a child behind that nothing waits on: when a
thread of the process cannot be started, the child is killed and waited
for before the start fails.

The child runs as a user of the engine's own, ``ENGINE_UID`` and
``ENGINE_GID`` of the constants, with no supplementary group. That user
owns the state directory, the key file in it and the CUDA cache directory,
and nothing else. The ids are two literals of the package: the module
reads no variable of the backend's environment for them, so the engine is
the same user on every device.
"""
import collections
import logging
import logging.handlers
import os
import secrets
import signal
import socket
import stat
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import requests

from llamacpp_runtime import constants
from llamacpp_runtime.repository import RepositorySpec

logger = logging.getLogger(__name__)

#: Category tokens of a failure reason. A reason starts with exactly one.
ENGINE_START_FAILED = "engine-start-failed:"
ENGINE_START_TIMEOUT = "engine-start-timeout:"
ENGINE_EXITED = "engine-exited:"

#: The engine listens on loopback only.
ENGINE_HOST = "127.0.0.1"
#: The child sees one GPU, which is therefore ``CUDA0``. Naming it makes
#: the engine exit when that GPU is not usable, instead of serving the
#: model from the CPU.
ENGINE_DEVICE = "CUDA0"

#: The names copied from the backend's environment when they are set.
ENV_ALLOW_LIST = ("PATH", "LANG", "LC_ALL", "TZ", "TMPDIR")
CUDA_CACHE_MAXSIZE = "1073741824"

#: Seconds between two health polls while the engine starts.
HEALTH_POLL_INTERVAL_S = 0.5
#: Limit of the one read of ``/props`` after the engine is healthy.
PROPS_TIMEOUT_S = 10.0
#: How long a child gets to exit after ``SIGKILL``.
KILL_WAIT_S = 5.0

#: The engine's log: at most three files of 10 MiB under the component's
#: work path, and the last lines in memory for failure reasons.
ENGINE_LOG_MAX_BYTES = 10 * 1024 * 1024
ENGINE_LOG_FILES = 3
LOG_TAIL_LINES = 50
_LOG_LINE_MAX_BYTES = 8192
_LOG_READER_JOIN_S = 2.0
#: The longest log excerpt a failure reason carries. A reason travels in
#: the status surfaces of the device, which are bounded.
REASON_LOG_MAX_CHARS = 2000


class _EngineLogHandler(logging.handlers.RotatingFileHandler):
    """The engine's rotating log file. A write that fails sets ``failed``
    and prints nothing: the caller gives the file up."""

    failed = False

    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802 - the base's name
        self.failed = True


class EngineStartError(Exception):
    """An engine process did not start. ``reason`` is the failure reason:
    ``category``, one of the tokens ``engine-start-failed:`` and
    ``engine-start-timeout:``, followed by ``detail``. ``exit_code`` and
    ``log_tail`` are set when the child had exited."""

    def __init__(self, category: str, detail: str,
                 exit_code: Optional[int] = None,
                 log_tail: Iterable[str] = ()):
        self.category = category
        self.detail = detail
        self.exit_code = exit_code
        self.log_tail = list(log_tail)
        self.reason = "{0} {1}".format(category, detail)
        super().__init__(self.reason)


class EngineStartCancelled(Exception):
    """A start ended because it was cancelled, or because the process was
    asked to stop, before the engine was healthy. The child has exited."""


@dataclass(frozen=True)
class TemplateCapabilities:
    """What the chat template of a loaded model takes as reasoning effort,
    as the engine's ``/props`` reported it."""

    supports_reasoning_effort: bool
    reasoning_effort_levels: Tuple[str, ...]


# ---------------------------------------------------------------------------
# Pure parts
# ---------------------------------------------------------------------------


def build_argv(spec: RepositorySpec, weights_dir: str, port: int,
               key_file: str, server_bin: Optional[str] = None) -> List[str]:
    """The engine's command line for the model ``spec``, whose files are in
    ``weights_dir``.

    The first ``model`` file is the one passed to the engine; llama.cpp
    finds the other shards beside it. The projector and the image-token
    options are passed exactly when the model has a projector.
    """
    configuration = spec.engine_configuration
    projector = spec.mmproj_file
    argv = [server_bin or constants.LLAMA_SERVER_BIN,
            "-m", os.path.join(weights_dir, spec.model_files[0].path)]
    if projector is not None:
        argv += ["--mmproj", os.path.join(weights_dir, projector.path)]
    argv += ["-c", str(configuration.ctx_size), "-np", "1",
             "--device", ENGINE_DEVICE, "-ngl", "all", "--fit", "off"]
    if projector is not None:
        argv += ["--image-min-tokens", str(configuration.image_min_tokens)]
        if configuration.image_max_tokens is not None:
            argv += ["--image-max-tokens",
                     str(configuration.image_max_tokens)]
    argv += ["--cache-ram", str(configuration.cache_ram_mib),
             "--host", ENGINE_HOST, "--port", str(port),
             "--alias", spec.model_name,
             "--api-key-file", key_file,
             "--no-webui", "--no-slots"]
    return argv


def child_path(base: Mapping[str, str]) -> Optional[str]:
    """The ``PATH`` of an engine process for ``base``, the backend's
    environment, or ``None`` when the engine gets none.

    The engine looks ``ffprobe`` and ``ffmpeg`` up on its own ``PATH`` when
    a request carries a video. When ``constants.LLAMACPP_FFMPEG_BIN_DIR`` is
    a directory, it comes first, before the backend's ``PATH``, or alone
    when the backend has none. While it is not a directory, the result is
    the backend's ``PATH`` as it is. The constant is read at each call.
    """
    path = base.get("PATH")
    directory = constants.LLAMACPP_FFMPEG_BIN_DIR
    if not os.path.isdir(directory):
        return path
    if path is None:
        return directory
    return directory + os.pathsep + path


def build_env(base: Mapping[str, str], gpu_uuid: str,
              state_dir: Optional[str] = None,
              cuda_cache_dir: Optional[str] = None) -> Dict[str, str]:
    """The engine's environment: the allow-listed names that are set in
    ``base``, the backend's environment, and four names set here. Nothing
    else is copied, and there is no ``LD_LIBRARY_PATH``. ``PATH`` is the
    one :func:`child_path` gives."""
    environment = {name: base[name] for name in ENV_ALLOW_LIST if name in base}
    path = child_path(base)
    if path is not None:
        environment["PATH"] = path
    environment["CUDA_VISIBLE_DEVICES"] = gpu_uuid
    environment["CUDA_CACHE_PATH"] = (
        cuda_cache_dir or constants.LLAMACPP_CUDA_CACHE_DIR)
    environment["CUDA_CACHE_MAXSIZE"] = CUDA_CACHE_MAXSIZE
    environment["HOME"] = state_dir or constants.LLAMACPP_STATE_DIR
    return environment


def working_directory_refusal(entries: Sequence[Tuple[str, int, int]],
                              run_as_uid: int) -> Optional[str]:
    """Why the engine must not start in its working directory, or ``None``
    when it may.

    ``entries`` are ``(path, st_mode, st_uid)`` as ``os.lstat`` reports
    them, from the working directory up to ``/``. The start is refused when
    there is no entry, when the working directory is a symbolic link or not
    a directory, and when the directory or one of its parents is owned by a
    user other than root and ``run_as_uid``, the user the engine runs as,
    or can be written by its group or by others. A parent that is a
    symbolic link is refused by its mode, which ``lstat`` reports with
    every permission bit set.
    """
    if not entries:
        return ("the engine's working directory could not be examined: no "
                "directory was read")
    path, mode, owner = entries[0]
    if stat.S_ISLNK(mode):
        return "{0} is a symbolic link{1}".format(path, _found(owner, mode))
    if not stat.S_ISDIR(mode):
        return "{0} is not a directory{1}".format(path, _found(owner, mode))
    for path, mode, owner in entries:
        if owner not in (0, run_as_uid):
            return ("{0} is owned by a user other than root and the "
                    "engine's user, uid {1}{2}".format(
                        path, run_as_uid, _found(owner, mode)))
        if mode & (stat.S_IWGRP | stat.S_IWOTH):
            return ("{0} can be written by its group or by others"
                    "{1}".format(path, _found(owner, mode)))
    return None


def _found(owner: int, mode: int) -> str:
    """The owner and the mode of an entry, for a refusal."""
    return " (owner uid {0}, mode {1})".format(owner, oct(stat.S_IMODE(mode)))


def parse_template_capabilities(props: Any) -> TemplateCapabilities:
    """The reasoning capabilities in an answer of the engine's ``/props``,
    read as data. Raises ``ValueError`` unless the answer holds a
    ``chat_template_caps`` object whose ``supports_reasoning_effort`` is a
    boolean and whose ``reasoning_effort_levels`` is a list of strings."""
    caps = props.get("chat_template_caps") if isinstance(props, dict) else None
    if not isinstance(caps, dict):
        raise ValueError("the answer holds no chat_template_caps object")
    supports = caps.get("supports_reasoning_effort")
    if not isinstance(supports, bool):
        raise ValueError(
            "chat_template_caps.supports_reasoning_effort is not a boolean")
    levels = caps.get("reasoning_effort_levels")
    if (not isinstance(levels, list)
            or not all(isinstance(level, str) for level in levels)):
        raise ValueError(
            "chat_template_caps.reasoning_effort_levels is not a list of "
            "strings")
    return TemplateCapabilities(supports, tuple(levels))


def describe_capabilities(
        capabilities: Optional[TemplateCapabilities]) -> str:
    """The capabilities as the start logs them."""
    if capabilities is None:
        return "unknown"
    return "supports_reasoning_effort={0} levels={1}".format(
        "true" if capabilities.supports_reasoning_effort else "false",
        ",".join(capabilities.reasoning_effort_levels))


def describe_exit(exit_code: Optional[int], log_tail: Iterable[str] = (),
                  before_healthy: bool = False) -> str:
    """An exited engine for a failure reason: its exit code, the signal
    when one ended it, and the last lines of its log."""
    text = "the engine exited{0} with exit code {1}".format(
        " before it was healthy" if before_healthy else "", exit_code)
    if isinstance(exit_code, int) and exit_code < 0:
        try:
            text += " ({0})".format(signal.Signals(-exit_code).name)
        except ValueError:
            pass
    return text + "; " + describe_log_tail(log_tail)


def describe_log_tail(log_tail: Iterable[str]) -> str:
    """The last lines of an engine's log for a failure reason, at most
    ``REASON_LOG_MAX_CHARS`` characters of them, the newest kept."""
    lines = [line.strip() for line in log_tail if line.strip()]
    if not lines:
        return "its log is empty"
    text = " | ".join(lines)
    if len(text) > REASON_LOG_MAX_CHARS:
        text = "..." + text[-(REASON_LOG_MAX_CHARS - 3):]
    return "last lines of its log: " + text


def describe_still_running(pids: Sequence[int]) -> str:
    """The sentence for engine processes that ``SIGKILL`` did not end,
    with the process id of each: what an unload is answered with, and
    what a failure reason ends with."""
    return ("the engine was still running after SIGKILL (process id{0} "
            "{1}), and the memory of its GPU may still be in use".format(
                "" if len(pids) == 1 else "s",
                ", ".join(str(pid) for pid in pids)))


def find_free_port(first: int, last: int) -> Optional[int]:
    """The first port from ``first`` to ``last`` that a test bind on
    ``127.0.0.1`` finds free, or ``None``."""
    for port in range(first, last + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind((ENGINE_HOST, port))
            except OSError:
                continue
        return port
    return None


# ---------------------------------------------------------------------------
# Defaults of the injectable parts
# ---------------------------------------------------------------------------


def default_health_probe(port: int) -> bool:
    """Whether the engine on ``port`` answers ``GET /health`` with 200. The
    backend's proxy settings do not apply to a loopback request."""
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.get(
                "http://{0}:{1}/health".format(ENGINE_HOST, port),
                timeout=(constants.ENGINE_HEALTH_CONNECT_TIMEOUT_S,
                         constants.ENGINE_HEALTH_READ_TIMEOUT_S))
    except requests.RequestException:
        return False
    return response.status_code == 200


def default_props_reader(port: int, api_key: str) -> Any:
    """The parsed answer of the engine's ``GET /props``. Raises when the
    request fails, or the answer is not 200 or not JSON."""
    with requests.Session() as session:
        session.trust_env = False
        response = session.get(
            "http://{0}:{1}/props".format(ENGINE_HOST, port),
            headers={"Authorization": "Bearer " + api_key},
            timeout=PROPS_TIMEOUT_S)
    if response.status_code != 200:
        raise ValueError(
            "the engine answered with status {0}".format(response.status_code))
    return response.json()


def default_log_dir(environ: Mapping[str, str]) -> Optional[str]:
    """``$COMPONENT_WORK_PATH/logs``, or ``None`` outside a component."""
    work = environ.get("COMPONENT_WORK_PATH")
    return os.path.join(work, "logs") if work else None


def _write_key_file(path: str, key: str, uid: int, gid: int,
                    fchown: Callable[[int, int, int], None]) -> None:
    """Write ``key`` to a new file of mode 0600 at ``path`` that belongs
    to the user ``uid`` and the group ``gid``. An existing entry is
    removed first and a symbolic link is never followed: the file is in a
    directory that belongs to the engine's user. The owner is set through
    the descriptor of the file that was just created, so it is that file
    that changes hands, whatever has its name by then."""
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    descriptor = os.open(
        path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        fchown(descriptor, uid, gid)
        os.write(descriptor, key.encode("ascii") + b"\n")
    finally:
        os.close(descriptor)


def _error_text(error: BaseException) -> str:
    """An error for a reason or a log line: its text, or its type when it
    has none."""
    return str(error) or type(error).__name__


def _directory_and_parents(directory: str) -> List[str]:
    """``directory`` and each of its parents up to ``/``."""
    paths = [directory]
    while True:
        parent = os.path.dirname(directory)
        if parent == directory:
            return paths
        paths.append(parent)
        directory = parent


# ---------------------------------------------------------------------------
# The process
# ---------------------------------------------------------------------------


class EngineProcess:
    """One engine process: a single start, and a stop in two steps.

    ``spec`` is the model's validated repository, ``weights_dir`` the
    directory that holds its files, and ``gpu_uuid`` the one GPU the engine
    may see. ``on_exit(process)`` is called once, on a thread of this
    object, when the child exits after :meth:`start` returned and before a
    stop was asked for.

    After :meth:`start`: ``port``, ``api_key`` (never logged),
    ``capabilities`` (a :class:`TemplateCapabilities`, or ``None`` when
    unknown) and ``base_url``. At any time: ``pid``, ``exit_code``,
    ``is_running`` and :meth:`log_tail`.

    A child can still be running ``KILL_WAIT_S`` after ``SIGKILL``.
    Nothing ends such a child, and ``is_running`` stays true for it.
    :meth:`kill_again` and :meth:`wait_exited` let a caller try again
    later, for several children against one deadline.

    ``engine_user`` is the ``(uid, gid)`` the child runs as, with no
    supplementary group: ``ENGINE_UID`` and ``ENGINE_GID`` of the
    constants unless a test passes another. Every start runs the child as
    that user and gives it the key file. There is no start as another
    user: a child that cannot be started as it, which takes a backend
    that may not switch users, fails the start. The state directory and
    the CUDA cache directory are not made here. The repair of the load
    (``ownership``) has made them and given them to that user.

    Injectable for tests: ``popen`` (``subprocess.Popen``),
    ``health_probe(port) -> bool``, ``props_reader(port, api_key)``,
    ``fchown(descriptor, uid, gid)`` (``os.fchown``, which sets the key
    file's owner and which a test that does not run as root replaces),
    ``lstat(path)``, ``environ`` (the backend's environment), ``clock``
    (monotonic seconds), and the paths, the port range and the time
    limits, which default to :mod:`llamacpp_runtime.constants`.
    """

    def __init__(
        self,
        spec: RepositorySpec,
        weights_dir: str,
        gpu_uuid: str,
        on_exit: Optional[Callable[["EngineProcess"], None]] = None,
        *,
        engine_user: Optional[Tuple[int, int]] = None,
        popen: Callable[..., Any] = subprocess.Popen,
        health_probe: Optional[Callable[[int], bool]] = None,
        props_reader: Optional[Callable[[int, str], Any]] = None,
        fchown: Callable[[int, int, int], None] = os.fchown,
        lstat: Callable[[str], Any] = os.lstat,
        environ: Optional[Mapping[str, str]] = None,
        server_bin: Optional[str] = None,
        state_dir: Optional[str] = None,
        cuda_cache_dir: Optional[str] = None,
        log_dir: Optional[str] = None,
        port_range: Optional[Tuple[int, int]] = None,
        start_timeout_s: Optional[float] = None,
        stop_grace_s: Optional[float] = None,
        poll_interval_s: float = HEALTH_POLL_INTERVAL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.spec = spec
        self.model_name = spec.model_name
        self.weights_dir = weights_dir
        self.gpu_uuid = gpu_uuid
        self._on_exit = on_exit
        #: The user and the group the child runs as.
        self.engine_user: Tuple[int, int] = (
            (engine_user[0], engine_user[1]) if engine_user is not None
            else (constants.ENGINE_UID, constants.ENGINE_GID))
        self._popen = popen
        self._health_probe = health_probe or default_health_probe
        self._props_reader = props_reader or default_props_reader
        self._fchown = fchown
        self._lstat = lstat
        self._environ = os.environ if environ is None else environ
        self.server_bin = server_bin or constants.LLAMA_SERVER_BIN
        #: The engine's own directory: the only place it loads backend
        #: libraries from.
        self.working_directory = os.path.dirname(
            os.path.abspath(self.server_bin))
        self.state_dir = state_dir or constants.LLAMACPP_STATE_DIR
        self.cuda_cache_dir = (
            cuda_cache_dir or constants.LLAMACPP_CUDA_CACHE_DIR)
        self.key_file = os.path.join(self.state_dir, self.model_name + ".key")
        self.log_dir = (log_dir if log_dir is not None
                        else default_log_dir(self._environ))
        self._port_range = port_range or (
            constants.ENGINE_PORT_FIRST, constants.ENGINE_PORT_LAST)
        self._start_timeout_s = (
            start_timeout_s if start_timeout_s is not None
            else constants.ENGINE_START_TIMEOUT_S)
        self._stop_grace_s = (
            stop_grace_s if stop_grace_s is not None
            else constants.ENGINE_STOP_GRACE_S)
        self._poll_interval_s = poll_interval_s
        self._clock = clock

        self.port: Optional[int] = None
        self.api_key: Optional[str] = None
        self.capabilities: Optional[TemplateCapabilities] = None

        self._lock = threading.Lock()
        self._exited = threading.Event()
        self._child: Any = None
        self._exit_code: Optional[int] = None
        #: Whether no thread waits on the child, because one could not be
        #: started. Its exit is then recorded by whoever asks for it.
        self._unwatched = False
        self._started = False
        self._ready = False
        self._stopping = False
        self._signalled_at: Optional[float] = None
        self._tail_lock = threading.Lock()
        self._tail = collections.deque(maxlen=LOG_TAIL_LINES)
        self._reader: Optional[threading.Thread] = None

    # ------------------------------------------------------------- state

    @property
    def base_url(self) -> Optional[str]:
        """The engine's address, once it has a port."""
        if self.port is None:
            return None
        return "http://{0}:{1}".format(ENGINE_HOST, self.port)

    @property
    def exit_code(self) -> Optional[int]:
        """The child's exit code; ``None`` while it runs or was never
        started."""
        return self._exit_code

    @property
    def pid(self) -> Optional[int]:
        """The child's process id; ``None`` when no child was started."""
        child = self._child
        return child.pid if child is not None else None

    @property
    def is_running(self) -> bool:
        if self._unwatched:
            self._wait_unwatched(0.0)
        return self._child is not None and not self._exited.is_set()

    def log_tail(self) -> List[str]:
        """The last lines of the child's output, oldest first."""
        with self._tail_lock:
            return list(self._tail)

    def describe_exit(self) -> str:
        """The exited child for a failure reason (:func:`describe_exit`)."""
        self._join_reader()
        return describe_exit(self._exit_code, self.log_tail())

    # ------------------------------------------------------------- start

    def start(self, cancel: Optional[threading.Event] = None) -> None:
        """Start the engine and return when it is healthy.

        Raises :class:`EngineStartError` with the failure reason when the
        working directory is refused or cannot be examined, when the child
        cannot be started, exits first, or is not healthy within the start
        limit, after which it is killed. ``cancel`` is checked in every
        wait: once it is set, or once :meth:`signal_stop` was called, the
        child is stopped and :class:`EngineStartCancelled` is raised.
        """
        with self._lock:
            if self._started:
                raise RuntimeError("an engine process is started once")
            self._started = True
        if cancel is None:
            cancel = threading.Event()

        self._check_working_directory(self.engine_user[0])
        self._prepare_files()
        self.port = find_free_port(*self._port_range)
        if self.port is None:
            raise EngineStartError(
                ENGINE_START_FAILED,
                "no port from {0} to {1} is free on {2}".format(
                    self._port_range[0], self._port_range[1], ENGINE_HOST))

        if self._stopping or cancel.is_set():
            raise EngineStartCancelled(self._cancelled_text())
        self._spawn()
        try:
            self._wait_until_healthy(cancel)
            self._read_capabilities()
        except BaseException:
            self._kill()
            raise
        with self._lock:
            exited = self._exited.is_set()
            cancelled = self._stopping or cancel.is_set()
            self._ready = not exited and not cancelled
        if cancelled:
            self.signal_stop()
            self.wait_stopped()
            raise EngineStartCancelled(self._cancelled_text())
        if exited:
            raise self._exit_error()
        logger.info("llama.cpp model %s: the engine is healthy on port %d",
                    self.model_name, self.port)

    def _check_working_directory(self, run_as_uid: int) -> None:
        entries = []
        for path in _directory_and_parents(self.working_directory):
            try:
                status = self._lstat(path)
            except OSError as error:
                # Never a shorter list: what cannot be read is refused.
                raise EngineStartError(
                    ENGINE_START_FAILED,
                    "the engine's working directory {0} could not be "
                    "examined: {1}: {2}".format(
                        self.working_directory, path,
                        _error_text(error))) from error
            entries.append((path, status.st_mode, status.st_uid))
        refusal = working_directory_refusal(entries, run_as_uid)
        if refusal is not None:
            raise EngineStartError(
                ENGINE_START_FAILED,
                "the engine's working directory {0} is refused: {1}".format(
                    self.working_directory, refusal))

    def _prepare_files(self) -> None:
        """A new key in a file of mode 0600 that belongs to the engine's
        user, in the state directory that the repair of the load has
        prepared. No directory is made here, and no owner or mode is set
        by a path."""
        try:
            self.api_key = secrets.token_urlsafe(32)
            _write_key_file(self.key_file, self.api_key, self.engine_user[0],
                            self.engine_user[1], self._fchown)
        except OSError as error:
            raise EngineStartError(
                ENGINE_START_FAILED,
                "the engine's state directory, key file and CUDA cache "
                "directory could not be prepared: {0}".format(
                    _error_text(error))) from error

    def _spawn(self) -> None:
        argv = build_argv(self.spec, self.weights_dir, self.port,
                          self.key_file, self.server_bin)
        # As the engine's user at every start, with no supplementary
        # group. The ids are passed as numbers, so no account is looked
        # up.
        options: Dict[str, Any] = dict(
            cwd=self.working_directory,
            env=build_env(self._environ, self.gpu_uuid, self.state_dir,
                          self.cuda_cache_dir),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, close_fds=True, start_new_session=True,
            user=self.engine_user[0], group=self.engine_user[1],
            extra_groups=[])
        logger.info("llama.cpp model %s: starting the engine on GPU %s: %s",
                    self.model_name, self.gpu_uuid, " ".join(argv))
        try:
            child = self._popen(argv, **options)
        except Exception as error:  # noqa: BLE001 - whatever kept it from starting
            raise EngineStartError(
                ENGINE_START_FAILED,
                "the engine could not be started: {0}".format(
                    _error_text(error))) from error
        self._child = child
        thread = "the thread that reads the engine's output"
        try:
            reader = threading.Thread(
                target=self._read_output, args=(child.stdout,),
                name="llamacpp-{0}-log".format(self.model_name), daemon=True)
            reader.start()
            self._reader = reader
            thread = "the thread that waits for the engine's exit"
            threading.Thread(
                target=self._wait_for_exit, args=(child,),
                name="llamacpp-{0}-wait".format(self.model_name),
                daemon=True).start()
        except Exception as error:  # noqa: BLE001 - no thread, whatever the cause
            raise self._unwatched_start_error(
                child, thread, error) from error

    def _unwatched_start_error(self, child: Any, thread: str,
                               error: BaseException) -> EngineStartError:
        """A thread of this process could not be started, so no thread
        waits on the child. The child is killed and waited for here, on
        the calling thread, for ``KILL_WAIT_S`` at most, and the exit that
        this wait saw is recorded, so that the process does not count as
        running. Returns the error of the start, which names a child that
        is still running after the wait."""
        self._unwatched = True
        try:
            child.kill()
        except OSError:
            pass  # it has just exited
        detail = "{0} could not be started: {1}".format(
            thread, _error_text(error))
        if not self._wait_unwatched(KILL_WAIT_S):
            detail = "{0}; {1}".format(
                detail, describe_still_running([child.pid]))
        return EngineStartError(ENGINE_START_FAILED, detail)

    def _wait_unwatched(self, seconds: float) -> bool:
        """For a child that no thread waits on: wait for its exit,
        ``seconds`` at most, and record it. True once it has exited."""
        if self._exited.is_set():
            return True
        try:
            code = self._child.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            return False
        with self._lock:
            self._exit_code = code
            self._exited.set()
        logger.info("llama.cpp model %s: the engine exited with exit code %s",
                    self.model_name, code)
        return True

    def _wait_until_healthy(self, cancel: threading.Event) -> None:
        deadline = self._clock() + self._start_timeout_s
        while True:
            if self._exited.is_set():
                if self._stopping or cancel.is_set():
                    raise EngineStartCancelled(self._cancelled_text())
                raise self._exit_error()
            if self._stopping or cancel.is_set():
                self.signal_stop()
                self.wait_stopped()
                raise EngineStartCancelled(self._cancelled_text())
            if self._healthy():
                return
            if self._clock() >= deadline:
                self._kill()
                self._join_reader()
                raise EngineStartError(
                    ENGINE_START_TIMEOUT,
                    "the engine was not healthy within {0:g} s and was "
                    "killed; {1}".format(
                        self._start_timeout_s,
                        describe_log_tail(self.log_tail())))
            cancel.wait(self._poll_interval_s)

    def _healthy(self) -> bool:
        try:
            return bool(self._health_probe(self.port))
        except Exception:  # noqa: BLE001 - a probe that fails is a poll that failed
            logger.debug("llama.cpp model %s: the health probe failed",
                         self.model_name, exc_info=True)
            return False

    def _read_capabilities(self) -> None:
        """Read ``/props`` once and keep what the chat template reports. A
        failed or malformed answer leaves the capabilities unknown and does
        not fail the start."""
        try:
            self.capabilities = parse_template_capabilities(
                self._props_reader(self.port, self.api_key))
        except Exception as error:  # noqa: BLE001 - read as data; never fails a start
            self.capabilities = None
            logger.warning(
                "llama.cpp model %s: the chat template's reasoning "
                "capabilities could not be read from the engine's /props: "
                "%s", self.model_name, _error_text(error))
        logger.info(
            "llama.cpp model %s: chat template reasoning capabilities %s",
            self.model_name, describe_capabilities(self.capabilities))

    def _exit_error(self) -> EngineStartError:
        self._join_reader()
        tail = self.log_tail()
        return EngineStartError(
            ENGINE_START_FAILED,
            describe_exit(self._exit_code, tail, before_healthy=True),
            exit_code=self._exit_code, log_tail=tail)

    def _cancelled_text(self) -> str:
        return "the start of the engine of {0} was cancelled".format(
            self.model_name)

    # ------------------------------------------------------- the threads

    def _read_output(self, stream: Any) -> None:
        """Copy the child's output to its log file and keep the last
        lines. Runs until the output ends."""
        if stream is None:
            return
        handler = self._open_log()
        try:
            for raw in iter(lambda: stream.readline(_LOG_LINE_MAX_BYTES), b""):
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                with self._tail_lock:
                    self._tail.append(line)
                if handler is not None:
                    handler.handle(logging.LogRecord(
                        logger.name, logging.INFO, "", 0, line, None, None))
                    if handler.failed:
                        logger.warning(
                            "llama.cpp model %s: writing the engine's log "
                            "file failed; its output is kept in memory only",
                            self.model_name)
                        handler.close()
                        handler = None
        except (OSError, ValueError):
            pass  # the pipe was closed under the reader
        finally:
            if handler is not None:
                handler.close()
            try:
                stream.close()
            except OSError:
                pass

    def _open_log(self) -> Optional[_EngineLogHandler]:
        """The rotating log file of this model's engine, or ``None`` when
        there is no log directory or it cannot be used. The engine's
        output is kept in memory all the same."""
        if not self.log_dir:
            return None
        path = os.path.join(
            self.log_dir, "llamacpp-{0}.log".format(self.model_name))
        try:
            os.makedirs(self.log_dir, exist_ok=True)
            handler = _EngineLogHandler(
                path, maxBytes=ENGINE_LOG_MAX_BYTES,
                backupCount=ENGINE_LOG_FILES - 1, encoding="utf-8")
        except Exception:  # noqa: BLE001 - never fail a start over its log
            logger.warning(
                "llama.cpp model %s: the engine's log file %s could not be "
                "opened; its output is kept in memory only",
                self.model_name, path, exc_info=True)
            return None
        formatter = logging.Formatter(
            "%(asctime)s.%(msecs)03dZ %(message)s", "%Y-%m-%dT%H:%M:%S")
        formatter.converter = time.gmtime
        handler.setFormatter(formatter)
        return handler

    def _wait_for_exit(self, child: Any) -> None:
        """Wait on the child, and report an exit nobody asked for."""
        code = child.wait()
        with self._lock:
            self._exit_code = code
            self._exited.set()
            report = self._ready and not self._stopping
        self._join_reader()
        logger.log(
            logging.WARNING if report else logging.INFO,
            "llama.cpp model %s: the engine exited with exit code %s",
            self.model_name, code)
        if report and self._on_exit is not None:
            try:
                self._on_exit(self)
            except Exception:  # noqa: BLE001 - the report must not end the thread's work silently
                logger.exception(
                    "llama.cpp model %s: reporting the engine's exit failed",
                    self.model_name)

    def _join_reader(self) -> None:
        """Give the reader a moment to take in the child's last lines."""
        reader = self._reader
        if reader is not None and reader is not threading.current_thread():
            reader.join(_LOG_READER_JOIN_S)

    # -------------------------------------------------------------- stop

    def signal_stop(self) -> None:
        """First step of a stop: send ``SIGTERM`` and return at once."""
        with self._lock:
            self._stopping = True
            child = self._child
            if child is None or self._exited.is_set():
                return
            if self._signalled_at is None:
                self._signalled_at = self._clock()
        try:
            child.terminate()
        except OSError:
            pass  # it has just exited

    def wait_stopped(self, deadline: Optional[float] = None) -> Optional[int]:
        """Second step of a stop: wait for the child until ``deadline``, a
        value of the clock, then send ``SIGKILL``. Without a deadline the
        child has the stop grace period from its ``SIGTERM``.

        Returns the exit code once the child has exited, and ``None`` when
        no child was started or it is still there after ``SIGKILL``.
        """
        child = self._child
        if child is None:
            return None
        if deadline is None:
            signalled_at = self._signalled_at
            deadline = (signalled_at if signalled_at is not None
                        else self._clock()) + self._stop_grace_s
        if not self._exited.wait(max(0.0, deadline - self._clock())):
            logger.warning(
                "llama.cpp model %s: the engine was still running at the "
                "end of its stop grace period; sending SIGKILL",
                self.model_name)
            if not self._kill():
                logger.error(
                    "llama.cpp model %s: the engine did not exit within "
                    "%g s of SIGKILL", self.model_name, KILL_WAIT_S)
                return None
        return self._exit_code

    def stop(self) -> Optional[int]:
        """Both steps of a stop."""
        self.signal_stop()
        return self.wait_stopped()

    def _kill(self) -> bool:
        """Send ``SIGKILL`` and wait for the exit; True once the child has
        exited."""
        child = self._child
        if child is None:
            return True
        if not self._exited.is_set():
            try:
                child.kill()
            except OSError:
                pass  # it has just exited
        return self._exited.wait(KILL_WAIT_S)

    def kill_again(self) -> None:
        """Send ``SIGKILL`` to a child that an earlier stop left running,
        and return at once. With :meth:`wait_exited` a caller signals
        several such children before it waits for any."""
        child = self._child
        if child is None or not self.is_running:
            return
        try:
            child.kill()
        except OSError:
            pass  # it has just exited

    def wait_exited(self, deadline: float) -> bool:
        """Wait for the child's exit until ``deadline``, a value of the
        clock, and send no signal. True once the child has exited, or
        when none was started."""
        if self._child is None:
            return True
        remaining = max(0.0, deadline - self._clock())
        if self._unwatched:
            return self._wait_unwatched(remaining)
        return self._exited.wait(remaining)
