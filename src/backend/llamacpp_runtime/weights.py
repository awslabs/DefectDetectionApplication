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
"""The files of a llama.cpp model in the weights store of a device
(llamacpp-engine-support).

:func:`ensure_files` is the weights step of a load. It returns the model's
directory in the store, ``{weights_dir}/{owner}--{name}/{revision}``, once
every file of the model is there with its registered size and SHA-256. A
file that is missing is downloaded from ``huggingface.co``. Anything that
keeps a file from getting there raises :class:`WeightsUnavailable`, and a
cancelled load raises :class:`WeightsCancelled`.

**Paths.** A file is at ``{weights_dir}/{owner}--{name}/{revision}/{path}``
(:func:`local_path`), and is downloaded from
``https://huggingface.co/{repo}/resolve/{revision}/{path}``
(:func:`download_url`). Every path is confined to the store before anything
is read. The module makes directories with mode 0755 and files with mode
0644.

**A verified file** exists, has the registered size, and has a marker
``{path}.dda-verified.json`` that records the registered SHA-256 with the
size and the modification time the file has now. Without such a marker the
file is hashed, in blocks of 8 MiB, and on a match the marker is written.
So a file is hashed once and not at every load. The marker notices a file
that was replaced or rewritten. It does not notice a change that puts both
the size and the modification time back, which takes write access to the
store, and with it to the marker. A file that is there and fails is removed
with its marker and downloaded.

**A download** goes into ``{path}.part``. What a partial file that is
already there means depends on its size, and for a smaller one on its link
count:

* smaller than the registered size, with one link: the rest is requested
  with ``Range: bytes=<size>-``. A 206 whose ``Content-Range`` starts at
  that byte and gives the registered size as the total is appended. A 200
  starts the file again from byte 0;
* smaller, with more than one link: nothing is written into it. Its name is
  removed from the store and the download starts from byte 0 in a new file;
* of the registered size: nothing is requested, and the file is hashed.
  This is what an interrupted verification leaves behind;
* larger: it is removed and the download starts from byte 0.

A 416, or a 206 whose ``Content-Range`` does not fit the request, removes
the partial file and starts from byte 0, once within the same attempt. An
answer with more bytes than are registered removes the partial file and
fails the load. It is not repeated: at a pinned commit a file's size
cannot change, so a source that sends more is wrong.

A complete partial file is hashed. On a match it is renamed into place and
marked verified. On a mismatch it is removed, and when not all of it was
downloaded during this call the file is downloaded once more from byte 0.
A mismatch after a full download fails the load with both digests.

**Attempts.** A network error, 120 s without data, a 5xx, a 408 and a 429
each end an attempt and keep the partial file. The attempt is repeated
after 30, 120 and 480 s, and the fourth attempt of a file that fails, fails
the load. Any other status fails the load at once. Before each attempt the
store must have room for the bytes that are missing and 2 GiB more.

**Links.** No symbolic link is followed: every file of the store, a model
file, a partial file or a marker, is opened with ``O_NOFOLLOW``, and a new
one with ``O_CREAT | O_EXCL`` as well. A symbolic link at one of those
names fails the load, and its target is neither read nor written. No file
that has a second name is changed. The module appends only to a partial
file with one link, a count it reads before every attempt from the
descriptor it appends through, and every other write goes into a file it
has just made. A marker is always written as a new file. Removing a file
removes its name in the store, so a file that has another name elsewhere
keeps its content there. A verified partial file with one link gets the
backend's owner and group and mode 0644, through its descriptor, before it
is renamed into place. One with more links is renamed as it is.

**What a test replaces.** The four keyword arguments of
:func:`ensure_files` are the module's only contact with what lies outside
the store: ``source(url, headers)`` opens one request and returns its
status, its headers and an iterator over its body; ``wait(seconds,
cancel)`` is the pause between two attempts; ``clock()`` measures the time
without data; ``free_space(path)`` reads the free bytes of the store. A
caller that passes none of them gets a device's behaviour:
:func:`http_source`, a wait on the cancel flag, ``time.monotonic`` and the
file system. ``fchown`` and ``fchmod`` are module names, so that a test can
replace them too.

Beyond the standard library the module imports ``requests`` and the
package's ``repository``. It reads no constant of a device: the store's
directory is an argument.
"""
import errno
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import time
import urllib.parse
from collections.abc import Mapping
from typing import Any, Callable, Iterable, List, Optional, Tuple

import requests

from llamacpp_runtime.repository import RepositoryFile, RepositorySpec

logger = logging.getLogger(__name__)

MIB = 1024 ** 2
GIB = 1024 ** 3

#: Where a file of a repository is downloaded from.
DOWNLOAD_URL = "https://huggingface.co/{repo}/resolve/{revision}/{path}"

#: The names beside a file of the store: its download, and the record of
#: its verification.
PART_SUFFIX = ".part"
MARKER_SUFFIX = ".dda-verified.json"

DIRECTORY_MODE = 0o755
FILE_MODE = 0o644

#: A file is hashed in blocks of this size.
HASH_BLOCK_BYTES = 8 * MIB
#: A download is read in blocks of this size. The time without data is
#: measured between two blocks, so a block is small: a connection that
#: brings one within that time is one on which data arrives.
DOWNLOAD_BLOCK_BYTES = 64 * 1024
#: A marker is read as data, up to this size.
MARKER_MAX_BYTES = 4096

#: The limits of one request: to connect, and without data.
CONNECT_TIMEOUT_S = 10.0
NO_DATA_TIMEOUT_S = 120.0
#: The pauses between the attempts of one download: four attempts in all.
RETRY_BACKOFF_SECONDS = (30, 120, 480)
#: The statuses that end an attempt, besides every 5xx.
RETRYABLE_STATUSES = (408, 429)
#: A download needs room for its missing bytes and this much more.
FREE_SPACE_MARGIN_BYTES = 2 * GIB

#: The redirects :func:`http_source` follows, and how many of them in one
#: request, which is the limit of ``requests`` itself.
REDIRECT_STATUSES = (301, 302, 303, 307, 308)
MAX_REDIRECTS = 30

_CONTENT_RANGE = re.compile(r"bytes (\d{1,20})-(\d{1,20})/(\d{1,20})")
_TEXT_MAX_CHARS = 300

#: The two calls that set the owner and the mode of a file, always through
#: its open descriptor. Module names, so that a test can replace them.
fchown = os.fchown
fchmod = os.fchmod


class WeightsUnavailable(Exception):
    """A file of the model cannot be brought into the weights store. The
    text is the reason, without a category token."""


class WeightsCancelled(Exception):
    """The load was cancelled while its weights step ran. The store is
    left as it is."""


class _AttemptFailed(Exception):
    """One attempt of a download ended on a failure that is repeated."""


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def _below(base: str, *parts: str) -> Optional[str]:
    """``parts`` joined to the directory ``base``, normalized, or ``None``
    when that is not a path below ``base``."""
    path = os.path.normpath(os.path.join(base, *parts))
    if not path.startswith(base.rstrip(os.sep) + os.sep):
        return None
    return path


def model_directory(weights_dir: str, repo: str, revision: str) -> str:
    """The directory of a repository's files in the weights store,
    ``{weights_dir}/{owner}--{name}/{revision}``. Nothing is read. Raises
    :class:`WeightsUnavailable` when that is not below the store."""
    store = os.path.abspath(weights_dir)
    owner, _, name = repo.partition("/")
    directory = _below(store, "{0}--{1}".format(owner, name), revision)
    if directory is None:
        raise WeightsUnavailable(
            "the weights of {0} at {1} are not below the weights store "
            "{2}".format(repo, revision, store))
    return directory


def local_path(weights_dir: str, repo: str, revision: str, path: str) -> str:
    """Where the weights store keeps the file ``path`` of a repository:
    ``{weights_dir}/{owner}--{name}/{revision}/{path}``. Nothing is read.
    Raises :class:`WeightsUnavailable` for a repository or a file that
    leads outside the store."""
    directory = model_directory(weights_dir, repo, revision)
    local = _below(directory, path)
    if local is None:
        raise WeightsUnavailable(
            "the file {0} is not below {1}".format(path, directory))
    return local


def download_url(repo: str, revision: str, path: str) -> str:
    """Where the file ``path`` of a repository is downloaded from."""
    return DOWNLOAD_URL.format(repo=repo, revision=revision, path=path)


# ---------------------------------------------------------------------------
# What a device uses for the four keyword arguments
# ---------------------------------------------------------------------------


class _Body:
    """The body of a ``requests`` answer as an iterator over its blocks.
    ``close()`` gives the connection back, whether or not the body was
    read."""

    def __init__(self, response: Any):
        self._response = response
        self._blocks = response.iter_content(DOWNLOAD_BLOCK_BYTES)

    def __iter__(self) -> "_Body":
        return self

    def __next__(self) -> bytes:
        return next(self._blocks)

    def close(self) -> None:
        self._response.close()


def _redirect_target(url: str, response: Any) -> Optional[str]:
    """Where a redirect leads, when that is an ``https`` URL. ``None`` for
    any other answer and any other target."""
    if response.status_code not in REDIRECT_STATUSES:
        return None
    location = response.headers.get("Location")
    if not location:
        return None
    try:
        target = urllib.parse.urljoin(url, location)
        scheme = urllib.parse.urlsplit(target).scheme
    except ValueError:
        return None
    return target if scheme.lower() == "https" else None


def http_source(
        url: str, headers: Mapping[str, str], *,
        get: Optional[Callable[..., Any]] = None,
) -> Tuple[int, Mapping[str, str], Iterable[bytes]]:
    """The source of a device: one ``GET`` request with ``requests``.
    Returns the status, the headers and the body of the answer.

    The request sends ``headers`` and ``Accept-Encoding: identity``, so
    that the bytes it counts are the file's bytes, and no credential. It
    has 10 s to connect and 120 s for each read. A redirect is followed
    here and not by ``requests``: only to an ``https`` URL, with the same
    headers, and at most 30 times. A redirect that is not followed is the
    answer.

    ``get`` is ``requests.get``; a test passes its own.
    """
    get = get if get is not None else requests.get
    sent = dict(headers)
    sent["Accept-Encoding"] = "identity"
    followed = 0
    while True:
        response = get(
            url, headers=sent, stream=True, allow_redirects=False,
            timeout=(CONNECT_TIMEOUT_S, NO_DATA_TIMEOUT_S))
        target = _redirect_target(url, response)
        if target is None or followed == MAX_REDIRECTS:
            return response.status_code, response.headers, _Body(response)
        response.close()
        url, followed = target, followed + 1


def _wait(seconds: float, cancel: Any) -> None:
    """The pause between two attempts. It ends early on cancel."""
    cancel.wait(seconds)


def _free_space(path: str) -> int:
    """The free bytes of the file system that holds ``path``."""
    return shutil.disk_usage(path).free


# ---------------------------------------------------------------------------
# The files of the store
# ---------------------------------------------------------------------------


def _check(cancel: Any) -> None:
    if cancel.is_set():
        raise WeightsCancelled()


def _clipped(text: str) -> str:
    if len(text) > _TEXT_MAX_CHARS:
        return text[:_TEXT_MAX_CHARS - 3] + "..."
    return text


def _error_text(error: BaseException) -> str:
    """An error for a reason: its type and the start of its text."""
    text = _clipped(str(error))
    name = type(error).__name__
    return "{0}: {1}".format(name, text) if text else name


def _open(path: str, flags: int) -> Optional[int]:
    """A descriptor of the regular file ``path``, opened without following
    a symbolic link, or ``None`` when nothing has that name. A symbolic
    link there, and anything else that is not a regular file, raises
    :class:`WeightsUnavailable` with the name. ``O_NONBLOCK`` keeps the
    open of a FIFO from waiting."""
    try:
        descriptor = os.open(
            path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, FILE_MODE)
    except FileNotFoundError:
        return None
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise WeightsUnavailable(
                "{0} is a symbolic link, which is not followed".format(
                    path)) from None
        if error.errno == errno.EISDIR:
            raise WeightsUnavailable(
                "{0} is not a regular file".format(path)) from None
        raise WeightsUnavailable("{0} cannot be opened: {1}".format(
            path, _error_text(error))) from None
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise WeightsUnavailable("{0} is not a regular file".format(path))
    return descriptor


def _create(path: str, flags: int) -> int:
    """A descriptor of the new file ``path``. Whatever has that name
    already, a symbolic link among it, raises
    :class:`WeightsUnavailable`."""
    descriptor = _open(path, flags | os.O_CREAT | os.O_EXCL)
    if descriptor is None:
        raise WeightsUnavailable(
            "{0} cannot be made: its directory is not there".format(path))
    return descriptor


def _remove(path: str) -> None:
    """Remove the name ``path`` from the store. A file that has another
    name elsewhere keeps its content there."""
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def _write_all(descriptor: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(descriptor, view):]


def _make_directories(store: str, directory: str) -> None:
    """Make ``directory``, which lies below the store, and every directory
    that is missing on the way to it, each with mode 0755."""
    os.makedirs(store, DIRECTORY_MODE, exist_ok=True)
    path = store
    for name in os.path.relpath(directory, store).split(os.sep):
        path = os.path.join(path, name)
        try:
            os.mkdir(path, DIRECTORY_MODE)
        except FileExistsError:
            pass


def _sha256(descriptor: int, cancel: Any) -> str:
    """The SHA-256 of the file behind ``descriptor``, read from its first
    byte in blocks of 8 MiB."""
    digest = hashlib.sha256()
    position = 0
    while True:
        _check(cancel)
        block = os.pread(descriptor, HASH_BLOCK_BYTES, position)
        if not block:
            return digest.hexdigest()
        digest.update(block)
        position += len(block)


def _is_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _read_marker(path: str) -> Any:
    """What the marker of the file ``path`` holds, read as data: the value
    of its JSON, or ``None`` when there is no marker or it is not JSON."""
    descriptor = _open(path + MARKER_SUFFIX, os.O_RDONLY)
    if descriptor is None:
        return None
    try:
        raw = os.read(descriptor, MARKER_MAX_BYTES + 1)
    finally:
        os.close(descriptor)
    if len(raw) > MARKER_MAX_BYTES:
        return None
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        return None


def _marker_fits(marker: Any, entry: RepositoryFile,
                 status: os.stat_result) -> bool:
    """Whether a marker records the registered SHA-256 with the size and
    the modification time the file has now."""
    if not isinstance(marker, dict):
        return False
    size, mtime_ns = marker.get("size"), marker.get("mtime_ns")
    return (marker.get("sha256") == entry.sha256
            and _is_integer(size) and size == status.st_size
            and _is_integer(mtime_ns) and mtime_ns == status.st_mtime_ns)


def _write_marker(path: str, entry: RepositoryFile,
                  status: os.stat_result) -> None:
    """Mark the file ``path`` verified, as ``status`` found it. The marker
    is a new file: one that is there is removed by its name first, and
    never written into."""
    marker = path + MARKER_SUFFIX
    _remove(marker)
    descriptor = _create(marker, os.O_WRONLY)
    try:
        _write_all(descriptor, json.dumps({
            "sha256": entry.sha256, "size": status.st_size,
            "mtime_ns": status.st_mtime_ns}).encode("utf-8"))
    finally:
        os.close(descriptor)


class _PartialFile:
    """The partial file of one file's download, behind one descriptor:
    every byte is appended through it, the file is hashed through it, and
    its owner and mode are set through it."""

    def __init__(self, path: str):
        self.path = path
        self.descriptor: Optional[int] = None
        #: Whether this call downloaded every byte of the file, from
        #: byte 0.
        self.fresh = False
        #: The attempts of this call to download the file that failed.
        self.failed_attempts = 0

    def open(self) -> None:
        """Open the file that has the name, or put a new one there when
        none has."""
        self.descriptor = _open(self.path, os.O_RDWR | os.O_APPEND)
        if self.descriptor is None:
            self.start_again()
        else:
            self.fresh = self.status().st_size == 0

    def start_again(self) -> None:
        """Remove the name and put a new, empty file there."""
        self.close()
        _remove(self.path)
        self.descriptor = _create(self.path, os.O_RDWR | os.O_APPEND)
        self.fresh = True

    def status(self) -> os.stat_result:
        return os.fstat(self.descriptor)

    def remove(self) -> None:
        self.close()
        _remove(self.path)

    def close(self) -> None:
        if self.descriptor is not None:
            os.close(self.descriptor)
            self.descriptor = None


# ---------------------------------------------------------------------------
# Answers of the source
# ---------------------------------------------------------------------------


def _header(headers: Any, name: str) -> Optional[str]:
    """The value of the header ``name``, given in lower case, whatever the
    case of its name in ``headers``."""
    if not isinstance(headers, Mapping):
        return None
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == name:
            return value if isinstance(value, str) else None
    return None


def _range_fits(headers: Any, first: int, size: int) -> bool:
    """Whether the ``Content-Range`` of a 206 starts at the byte ``first``
    and gives ``size`` as the total."""
    value = _header(headers, "content-range")
    match = _CONTENT_RANGE.fullmatch(value.strip()) if value else None
    return (match is not None and int(match.group(1)) == first
            and int(match.group(3)) == size)


def _answer_text(status: int, headers: Any) -> str:
    """An answer for a reason: its status and, for a redirect, where it
    leads."""
    text = "the source answered HTTP {0}".format(status)
    location = _header(headers, "location")
    if 300 <= status <= 399 and location:
        text += ", a redirect to {0!r} that is not followed".format(
            _clipped(location))
    content_range = _header(headers, "content-range")
    if status == 206 and content_range:
        text += " with Content-Range {0!r}".format(_clipped(content_range))
    return text


# ---------------------------------------------------------------------------
# The weights step
# ---------------------------------------------------------------------------


def ensure_files(
        spec: RepositorySpec,
        weights_dir: str,
        progress: Callable[[int, int], None],
        cancel: Any,
        *,
        source: Optional[Callable[..., Any]] = None,
        wait: Optional[Callable[[float, Any], Any]] = None,
        clock: Optional[Callable[[], float]] = None,
        free_space: Optional[Callable[[str], int]] = None,
) -> str:
    """The model's directory in the weights store, once every file of
    ``spec`` is verified there (module docstring). It makes no request
    when every file is verified already.

    ``progress(downloaded, total)`` gets byte counts while a download
    runs: ``total`` is the sum of the registered sizes of the model's
    files, and ``downloaded`` is how many of those bytes the store holds,
    the verified files and the partial file together. ``cancel`` is the
    load's cancel flag, an event. It is checked between two blocks of a
    download and of a hash, and in every wait.

    Raises :class:`WeightsUnavailable` with the reason, and
    :class:`WeightsCancelled` once ``cancel`` is set.
    """
    step = _WeightsStep(
        spec, weights_dir, progress, cancel,
        source if source is not None else http_source,
        wait if wait is not None else _wait,
        clock if clock is not None else time.monotonic,
        free_space if free_space is not None else _free_space)
    return step.run()


class _WeightsStep:
    """One call of :func:`ensure_files`."""

    def __init__(self, spec: RepositorySpec, weights_dir: str,
                 progress: Callable[[int, int], None], cancel: Any,
                 source: Callable[..., Any],
                 wait: Callable[[float, Any], Any],
                 clock: Callable[[], float],
                 free_space: Callable[[str], int]):
        self.spec = spec
        self.store = os.path.abspath(weights_dir)
        self.progress = progress
        self.cancel = cancel
        self.source = source
        self.wait = wait
        self.clock = clock
        self.free_space = free_space
        self.total = sum(entry.size for entry in spec.files)
        #: The bytes of the model's files that are verified in the store.
        self.verified_bytes = 0

    def run(self) -> str:
        spec = self.spec
        # Every path is confined before anything is read.
        directory = model_directory(
            self.store, spec.huggingface_repo, spec.revision)
        files = [
            (entry, local_path(self.store, spec.huggingface_repo,
                               spec.revision, entry.path))
            for entry in spec.files]
        # What the store holds is examined first, so that a download
        # reports the bytes of every file that is there.
        missing: List[Tuple[RepositoryFile, str]] = []
        for entry, path in files:
            if self._in_store(self._verified, entry, path):
                self.verified_bytes += entry.size
            else:
                missing.append((entry, path))
        for entry, path in missing:
            self._in_store(self._fetch, entry, path)
            self.verified_bytes += entry.size
        return directory

    def _in_store(self, step: Callable[[RepositoryFile, str], Any],
                  entry: RepositoryFile, path: str) -> Any:
        """Run one step for one file. An error of the file system there,
        a full disk among them, is the reason the load fails with."""
        _check(self.cancel)
        try:
            return step(entry, path)
        except OSError as error:
            raise WeightsUnavailable(
                "the weights store failed at the file {0}: {1}".format(
                    path, _error_text(error))) from error

    # ------------------------------------------------- a file that is there

    def _verified(self, entry: RepositoryFile, path: str) -> bool:
        """Whether the file is in the store and verified. A file that is
        there and fails is removed with its marker."""
        marker = _read_marker(path)
        descriptor = _open(path, os.O_RDONLY)
        if descriptor is None:
            return False
        try:
            status = os.fstat(descriptor)
            if status.st_size != entry.size:
                found = "has {0} bytes, and {1} are registered".format(
                    status.st_size, entry.size)
            elif _marker_fits(marker, entry, status):
                return True
            else:
                digest = _sha256(descriptor, self.cancel)
                if digest == entry.sha256:
                    _write_marker(path, entry, status)
                    return True
                found = "has the SHA-256 {0}, and {1} is registered".format(
                    digest, entry.sha256)
        finally:
            os.close(descriptor)
        logger.warning(
            "llama.cpp model %s: the file %s %s; it is removed from the "
            "weights store and downloaded", self.spec.model_name, path,
            found)
        _remove(path)
        _remove(path + MARKER_SUFFIX)
        return False

    # ------------------------------------------------ a file that is missing

    def _fetch(self, entry: RepositoryFile, path: str) -> None:
        """Bring the file into the store: complete its partial file, hash
        that, rename it into place and mark it verified."""
        name = self.spec.model_name
        url = download_url(
            self.spec.huggingface_repo, self.spec.revision, entry.path)
        _make_directories(self.store, os.path.dirname(path))
        part = _PartialFile(path + PART_SUFFIX)
        try:
            part.open()
            while True:
                self._complete(entry, path, url, part)
                status = part.status()
                digest = _sha256(part.descriptor, self.cancel)
                if digest == entry.sha256:
                    break
                if part.fresh:
                    part.remove()
                    raise WeightsUnavailable(
                        "the file {0} was downloaded in full from {1} and "
                        "has the SHA-256 {2}, and {3} is registered; it is "
                        "removed".format(path, url, digest, entry.sha256))
                logger.warning(
                    "llama.cpp model %s: the partial file %s has the "
                    "SHA-256 %s, and %s is registered; it is removed and "
                    "the file is downloaded once more from byte 0", name,
                    part.path, digest, entry.sha256)
                part.start_again()
            if part.status().st_nlink == 1:
                # Through the descriptor: the file that was hashed is the
                # file that is changed, whatever has its name by now.
                fchown(part.descriptor, os.geteuid(), os.getegid())
                fchmod(part.descriptor, FILE_MODE)
            os.rename(part.path, path)
            _write_marker(path, entry, status)
        finally:
            part.close()
        logger.info(
            "llama.cpp model %s: the file %s is in the weights store and "
            "verified", name, path)

    def _complete(self, entry: RepositoryFile, path: str, url: str,
                  part: _PartialFile) -> None:
        """Give the partial file the registered size: by nothing when it
        has it, else by a download. The fourth attempt of the file that
        fails, fails the load, whether or not the file was started again
        in between.

        What the file is, is read before every attempt, from the
        descriptor that the attempt appends through: one that is larger
        than the registered size, or smaller with a second name, is not
        used, and a new file takes its place."""
        name = self.spec.model_name
        while True:
            _check(self.cancel)
            status = part.status()
            if status.st_size == entry.size:
                return
            if status.st_size > entry.size:
                logger.warning(
                    "llama.cpp model %s: the partial file %s has %d bytes, "
                    "and %d are registered; it is removed and the download "
                    "starts from byte 0", name, part.path, status.st_size,
                    entry.size)
                part.start_again()
            elif status.st_nlink > 1:
                logger.warning(
                    "llama.cpp model %s: the partial file %s has %d links, "
                    "and nothing is written into a file that has a second "
                    "name; its name is removed from the weights store and "
                    "the download starts from byte 0 in a new file", name,
                    part.path, status.st_nlink)
                part.start_again()
            missing = entry.size - part.status().st_size
            free = self.free_space(os.path.dirname(path))
            if free < missing + FREE_SPACE_MARGIN_BYTES:
                raise WeightsUnavailable(
                    "the weights store has {0} bytes free, and the download "
                    "of the file {1} needs {2}: the {3} bytes that are "
                    "missing and {4} more".format(
                        free, path, missing + FREE_SPACE_MARGIN_BYTES,
                        missing, FREE_SPACE_MARGIN_BYTES))
            try:
                self._attempt(entry, path, url, part)
            except _AttemptFailed as failure:
                part.failed_attempts += 1
                failed = part.failed_attempts
                if failed > len(RETRY_BACKOFF_SECONDS):
                    raise WeightsUnavailable(
                        "the file {0} could not be downloaded from {1} in "
                        "{2} attempts; the last error: {3}".format(
                            path, url, failed, failure)) from None
                pause = RETRY_BACKOFF_SECONDS[failed - 1]
                logger.warning(
                    "llama.cpp model %s: attempt %d of %d to download %s "
                    "failed: %s; the next attempt starts in %d s", name,
                    failed, len(RETRY_BACKOFF_SECONDS) + 1, url, failure,
                    pause)
                self.wait(pause, self.cancel)

    def _attempt(self, entry: RepositoryFile, path: str, url: str,
                 part: _PartialFile) -> None:
        """One attempt to complete the partial file. Raises
        ``_AttemptFailed`` for a failure that is repeated."""
        name = self.spec.model_name
        while True:
            held = part.status().st_size
            headers = {"Range": "bytes={0}-".format(held)} if held else {}
            self.progress(self.verified_bytes + held, self.total)
            logger.info(
                "llama.cpp model %s: downloading %s from byte %d of %d",
                name, url, held, entry.size)
            try:
                status, answered, body = self.source(url, headers)
            except OSError as error:
                raise _AttemptFailed(
                    "the request failed: " + _error_text(error)) from None
            try:
                if status == 200:
                    if held:
                        # The source ignored the range: its answer is the
                        # whole file.
                        part.start_again()
                elif status in (206, 416) and held:
                    if status == 416 or not _range_fits(
                            answered, held, entry.size):
                        # Asked from byte 0, the next request of this
                        # attempt carries no range.
                        logger.warning(
                            "llama.cpp model %s: asked for %s from byte %d "
                            "on, %s; the partial file is removed and the "
                            "download starts from byte 0", name, url, held,
                            _answer_text(status, answered))
                        part.start_again()
                        continue
                elif status in RETRYABLE_STATUSES or 500 <= status <= 599:
                    raise _AttemptFailed(_answer_text(status, answered))
                else:
                    raise WeightsUnavailable(
                        "the file {0} could not be downloaded from {1}: "
                        "{2}".format(
                            path, url, _answer_text(status, answered)))
                self._receive(entry, path, part, body)
                return
            finally:
                close = getattr(body, "close", None)
                if callable(close):
                    close()

    def _receive(self, entry: RepositoryFile, path: str,
                 part: _PartialFile, body: Iterable[bytes]) -> None:
        """Append the body of an answer to the partial file."""
        held = part.status().st_size
        blocks = iter(body)
        last_data = self.clock()
        while True:
            _check(self.cancel)
            try:
                block = next(blocks)
            except StopIteration:
                break
            except OSError as error:
                raise _AttemptFailed(
                    "the connection failed after {0} of {1} bytes: "
                    "{2}".format(held, entry.size,
                                 _error_text(error))) from None
            now = self.clock()
            if now - last_data >= NO_DATA_TIMEOUT_S:
                raise _AttemptFailed(
                    "no data arrived for {0:g} s, after {1} of {2} "
                    "bytes".format(NO_DATA_TIMEOUT_S, held, entry.size))
            if not block:
                continue
            last_data = now
            if held + len(block) > entry.size:
                part.remove()
                raise WeightsUnavailable(
                    "the source sent more bytes for the file {0} than are "
                    "registered: {1} or more, and {2} are registered; the "
                    "partial file is removed".format(
                        path, held + len(block), entry.size))
            _write_all(part.descriptor, block)
            held += len(block)
            self.progress(self.verified_bytes + held, self.total)
        if held < entry.size:
            raise _AttemptFailed(
                "the answer ended after {0} of {1} bytes".format(
                    held, entry.size))
