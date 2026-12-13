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
"""The clip folder: records, safe opens and the view of a folder
(deployed-workflow-clip-playback Requirements 1, 2, 3 and 5; design 4.1).

The clip folder of a workflow is ``<root>/<workflow id>/``. A published
clip is two regular files in it, the media ``<clip id>.mp4`` and the
record ``<clip id>.json`` (schema ``dda.clip.v1``). A publisher renames
the media into place first and the record last, so a clip is published
at the instant its record gets its final name.

Processes of the group that owns the folder can put any file, link or
directory there, and LocalServer reads it as root. So this module is the
only place that opens anything under the clip root, and it does so
through directory descriptors:

1. the root, with ``O_DIRECTORY | O_NOFOLLOW``;
2. the workflow's folder, relative to the root's descriptor, with the
   same flags;
3. a file, relative to the folder's descriptor, with ``O_NOFOLLOW |
   O_NONBLOCK``, followed by ``fstat`` on the descriptor.

A link at any step makes the open fail. A file is used only when the
descriptor that is then read is a regular file with one link, so nothing
can be swapped between the check and the read. No value of a request or
of a record ever becomes part of a path: the folder's name is a workflow
id and a file's name is built from a validated clip id.

:meth:`ClipStore.view` is what the list route and the retention pass
share, and :meth:`ClipStore.open_media` is what the media route uses.
Both apply the same record validation and the same media checks, so what
is listed is what is served.

The clip uploader records the outcome of a clip's upload in a third file
beside the clip, ``<clip id>.upload.json`` (schema
``dda.clip.upload.v1``). It is part of its clip: its bytes count with the
clip and it is removed with it. :meth:`ClipStore.write_upload_state` is
the one function that writes under the clip root. Standard library only.
"""
import errno
import json
import logging
import math
import os
import re
import stat
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

CLIPS_ROOT = "/aws_dda/clips"
RECORD_SCHEMA = "dda.clip.v1"
MEDIA_SUFFIX, RECORD_SUFFIX = ".mp4", ".json"
MAX_RECORD_BYTES = 8192
MAX_CLIPS_PER_WORKFLOW = 2000

#: The upload state of a clip, written by the clip uploader beside the
#: clip (Requirement 18.1).
STATE_SCHEMA = "dda.clip.upload.v1"
STATE_SUFFIX = ".upload.json"
MAX_STATE_BYTES = 1024
UPLOAD_PENDING, UPLOAD_UPLOADED = "pending", "uploaded"
UPLOAD_FAILED, UPLOAD_SKIPPED = "failed", "skipped"
UPLOAD_STATES = (UPLOAD_PENDING, UPLOAD_UPLOADED, UPLOAD_FAILED, UPLOAD_SKIPPED)
MAX_UPLOAD_REASON_CHARS = 200
MAX_UPLOAD_ATTEMPTS = 1_000_000

#: ``endTs`` has at most 13 digits, the width of the Portal's clip index
#: key. It also keeps every time a browser's ``Date`` can represent.
MAX_TIMESTAMP_MS = 9_999_999_999_999
MAX_CLIP_SPAN_MS = 3_600_000
MAX_DURATION_S = 3600

#: How deep a subdirectory of a clip folder is walked when its bytes are
#: counted, and how deep one is entered when it is removed.
MAX_WALK_DEPTH = 16
MAX_REMOVE_DEPTH = 64

#: A folder that cannot be opened is reported at most this often.
FOLDER_WARNING_INTERVAL_S = 60.0

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_CREATE_FLAGS = (os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                 | os.O_CLOEXEC)

# Matched with ``fullmatch``: ``$`` also matches before a final newline.
_CLIP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_KIND = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_CONTROL_CHARACTER = re.compile("[\x00-\x1f\x7f]")
_SURROGATE = re.compile("[\ud800-\udfff]")


def is_clip_id(value: Any) -> bool:
    """Whether ``value`` is a clip id: one file-name stem and one URL path
    segment, ``[A-Za-z0-9][A-Za-z0-9_-]{0,127}`` in full."""
    return isinstance(value, str) and _CLIP_ID.fullmatch(value) is not None


def is_kind(value: Any) -> bool:
    """Whether ``value`` is a kind label, ``[a-z0-9][a-z0-9-]{0,31}`` in
    full."""
    return isinstance(value, str) and _KIND.fullmatch(value) is not None


def is_folder_name(value: Any) -> bool:
    """Whether a workflow id can name a clip folder: one path component
    that is not empty, not ``.`` or ``..``, at most 255 bytes, and without
    ``/`` or NUL (Requirement 1.1)."""
    if not isinstance(value, str) or value in ("", ".", ".."):
        return False
    if "/" in value or "\x00" in value:
        return False
    try:
        return len(value.encode("utf-8")) <= 255
    except UnicodeEncodeError:
        return False


class _Invalid(Exception):
    """A record breaks a rule; ``reason`` is the rule's code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _reject_constant(name: str) -> None:
    raise ValueError("{0} is not JSON".format(name))


def _is_whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _text(value: Any, reason: str, minimum: int, maximum: int) -> str:
    """``value`` as a string the record keeps: within its length, without
    a control character, and writable as UTF-8."""
    if not isinstance(value, str) or not minimum <= len(value) <= maximum:
        raise _Invalid(reason)
    if _CONTROL_CHARACTER.search(value):
        raise _Invalid("control_character")
    if _SURROGATE.search(value):
        # Only a "\\udXXX" escape gets a lone surrogate past the decoder.
        raise _Invalid("not_utf8")
    return value


def _whole_in(value: Any, reason: str, minimum: int, maximum: int) -> int:
    if not _is_whole(value) or not minimum <= value <= maximum:
        raise _Invalid(reason)
    return value


def _file_fields(value: Any, clip_id: str) -> dict:
    if not isinstance(value, dict):
        raise _Invalid("file")
    if value.get("name") != clip_id + MEDIA_SUFFIX:
        raise _Invalid("file")
    size = value.get("bytes")
    if not _is_whole(size) or size < 1:
        raise _Invalid("file")
    sha256 = value.get("sha256")
    if not isinstance(sha256, str) or _SHA256.fullmatch(sha256) is None:
        raise _Invalid("file")
    fields = {"name": value["name"], "bytes": size, "sha256": sha256}
    if "width" in value:
        fields["width"] = _whole_in(value["width"], "file", 1, 7680)
    if "height" in value:
        fields["height"] = _whole_in(value["height"], "file", 1, 4320)
    if "codec" in value:
        fields["codec"] = _text(value["codec"], "file", 0, 32)
    if "fps" in value:
        fps = value["fps"]
        if not _is_number(fps) or not 0 < fps <= 240:
            raise _Invalid("file")
        fields["fps"] = fps
    return fields


def _events_fields(value: Any) -> dict:
    if not isinstance(value, dict):
        raise _Invalid("events")
    fields: Dict[str, Any] = {}
    if "count" in value:
        fields["count"] = _whole_in(value["count"], "events", 0, 100000)
    if "labels" in value:
        labels = value["labels"]
        if not isinstance(labels, list) or len(labels) > 8:
            raise _Invalid("events")
        fields["labels"] = [_text(label, "events", 1, 40) for label in labels]
    return fields


def _attribute_fields(value: Any) -> List[dict]:
    if not isinstance(value, list) or len(value) > 16:
        raise _Invalid("attributes")
    attributes = []
    for item in value:
        if not isinstance(item, dict):
            raise _Invalid("attributes")
        attributes.append({
            "label": _text(item.get("label"), "attributes", 1, 40),
            "value": _text(item.get("value"), "attributes", 0, 120),
        })
    return attributes


def _producer_fields(value: Any) -> dict:
    if not isinstance(value, dict):
        raise _Invalid("producer")
    fields = {}
    if "name" in value:
        fields["name"] = _text(value["name"], "producer", 0, 64)
    if "version" in value:
        fields["version"] = _text(value["version"], "producer", 0, 32)
    return fields


def _record_fields(document: dict, workflow_id: str, clip_id: str) -> dict:
    if document.get("schema") != RECORD_SCHEMA:
        raise _Invalid("schema")
    if not is_clip_id(clip_id) or document.get("clipId") != clip_id:
        raise _Invalid("clip_id")
    if not isinstance(workflow_id, str) or document.get("workflowId") != workflow_id:
        raise _Invalid("workflow_id")
    start_ts, end_ts = document.get("startTs"), document.get("endTs")
    if not _is_whole(start_ts) or not _is_whole(end_ts) \
            or not 0 < start_ts <= end_ts <= MAX_TIMESTAMP_MS \
            or end_ts - start_ts > MAX_CLIP_SPAN_MS:
        raise _Invalid("times")
    duration_s = document.get("durationS")
    if not _is_number(duration_s) or not 0 < duration_s <= MAX_DURATION_S:
        raise _Invalid("duration")
    record: Dict[str, Any] = {
        "schema": RECORD_SCHEMA,
        "clipId": clip_id,
        "workflowId": workflow_id,
        "startTs": start_ts,
        "endTs": end_ts,
        "durationS": duration_s,
        "file": _file_fields(document.get("file"), clip_id),
    }
    if "registrationId" in document:
        registration_id = _text(
            document["registrationId"], "registration_id", 1, 384)
        prefix = workflow_id + ":"
        if not registration_id.startswith(prefix) \
                or len(registration_id) == len(prefix):
            raise _Invalid("registration_id")
        record["registrationId"] = registration_id
    if "kind" in document:
        kind = document["kind"]
        if not is_kind(kind):
            raise _Invalid("kind")
        record["kind"] = kind
    if "title" in document:
        record["title"] = _text(document["title"], "title", 1, 120)
    if "faceBlur" in document:
        face_blur = document["faceBlur"]
        if face_blur is not None and not isinstance(face_blur, bool):
            raise _Invalid("face_blur")
        record["faceBlur"] = face_blur
    if "events" in document:
        record["events"] = _events_fields(document["events"])
    if "attributes" in document:
        record["attributes"] = _attribute_fields(document["attributes"])
    if "producer" in document:
        record["producer"] = _producer_fields(document["producer"])
    return record


def parse_record(
    raw: bytes, workflow_id: str, clip_id: str
) -> Tuple[Optional[dict], Optional[str]]:
    """The record ``raw`` reduced to the fields of Requirement 2.1, or the
    code of the rule it breaks. Exactly one of the two is ``None``. Never
    raises.

    ``workflow_id`` is the name of the folder the record is in, and
    ``clip_id`` the record's file name without ``.json``. A field the
    schema does not name is dropped. The codes are ``too_large``,
    ``not_utf8``, ``not_json``, ``not_object``, ``schema``, ``clip_id``,
    ``workflow_id``, ``times``, ``duration``, ``file``,
    ``registration_id``, ``kind``, ``title``, ``face_blur``, ``events``,
    ``attributes``, ``producer`` and ``control_character``.
    """
    if not isinstance(raw, (bytes, bytearray)):
        return None, "not_utf8"
    if len(raw) > MAX_RECORD_BYTES:
        return None, "too_large"
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
        return None, "not_utf8"
    try:
        document = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        # ValueError: malformed JSON, NaN or Infinity, a number too long
        # to convert. RecursionError: brackets nested too deep.
        return None, "not_json"
    if not isinstance(document, dict):
        return None, "not_object"
    try:
        return _record_fields(document, workflow_id, clip_id), None
    except _Invalid as invalid:
        return None, invalid.reason


def upload_state(
    state: str, updated_at_ms: int, reason: Optional[str] = None,
    attempts: int = 0, uploaded_at_ms: Optional[int] = None,
) -> dict:
    """An upload state document (schema ``dda.clip.upload.v1``): the
    outcome of a clip's upload as the clip uploader records it."""
    document: Dict[str, Any] = {
        "schema": STATE_SCHEMA,
        "state": state,
        "attempts": attempts,
        "uploadedAt": uploaded_at_ms,
        "updatedAt": updated_at_ms,
    }
    if reason is not None:
        document["reason"] = reason
    return document


def parse_upload_state(raw: bytes) -> Optional[dict]:
    """The upload state ``raw`` reduced to its fields, or ``None`` when
    it is not one. Never raises.

    The fields: ``state``, one of :data:`UPLOAD_STATES`; ``reason``, a
    string of 1 to 200 characters, when there is one; ``attempts``, the
    upload attempts made so far; ``uploadedAt``, epoch milliseconds, or
    ``None`` unless the state is ``uploaded``; ``updatedAt``, epoch
    milliseconds at which the state was written. A publisher of the
    folder's group can write such a file too, so its content is input
    like a record's: typed, bounded, and never part of a path."""
    if not isinstance(raw, (bytes, bytearray)) or len(raw) > MAX_STATE_BYTES:
        return None
    try:
        document = json.loads(
            bytes(raw).decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return None  # UnicodeDecodeError is a ValueError
    if not isinstance(document, dict) or document.get("schema") != STATE_SCHEMA:
        return None
    state = document.get("state")
    if not isinstance(state, str) or state not in UPLOAD_STATES:
        return None
    try:
        fields: Dict[str, Any] = {"schema": STATE_SCHEMA, "state": state}
        if document.get("reason") is not None:
            fields["reason"] = _text(
                document["reason"], "reason", 1, MAX_UPLOAD_REASON_CHARS)
        fields["attempts"] = _whole_in(
            document.get("attempts", 0), "attempts", 0, MAX_UPLOAD_ATTEMPTS)
        uploaded_at = document.get("uploadedAt")
        fields["uploadedAt"] = None if uploaded_at is None else _whole_in(
            uploaded_at, "uploadedAt", 1, MAX_TIMESTAMP_MS)
        fields["updatedAt"] = _whole_in(
            document.get("updatedAt"), "updatedAt", 1, MAX_TIMESTAMP_MS)
    except _Invalid:
        return None
    if (state == UPLOAD_UPLOADED) != (fields["uploadedAt"] is not None):
        return None
    return fields


@dataclass(frozen=True)
class Clip:
    """A published clip. ``record`` is the validated record; it is shared
    with the record cache and must not be changed. ``upload`` is the
    clip's upload state as :func:`parse_upload_state` returns it, or
    ``None`` when the clip has none; it is shared with the cache too."""

    clip_id: str
    record: dict
    start_ts: int
    record_bytes: int
    media_bytes: int
    published_at_ms: int
    upload: Optional[dict] = None
    upload_bytes: int = 0

    @property
    def bytes(self) -> int:
        """The bytes of the clip's files: record, media and upload state."""
        return self.record_bytes + self.media_bytes + self.upload_bytes


@dataclass(frozen=True)
class Stray:
    """An entry of the clip root or of a clip folder that is not part of
    a published clip. ``changed_at`` is the later of its modification and
    inode change times, for a directory over everything inside it."""

    name: str
    bytes: int
    changed_at: float
    is_dir: bool


@dataclass(frozen=True)
class FolderView:
    """One read of a clip folder: its clips newest first, how many records
    were skipped, everything else in it, and the bytes of all of it."""

    workflow_id: str
    clips: Tuple[Clip, ...]
    skipped: int
    strays: Tuple[Stray, ...]
    bytes: int
    changed_at: float


@dataclass(frozen=True)
class RootView:
    """One read of the clip root: the names of the clip folders, and the
    entries that are not directories."""

    folders: Tuple[str, ...]
    strays: Tuple[Stray, ...]
    exists: bool


@dataclass(frozen=True)
class OpenMedia:
    """An open media file. The caller owns ``fd`` and closes it."""

    fd: int
    size: int
    etag: str


class _CachedRecord:
    """What is known about one version of a record file. ``parsed`` is
    false while its content was never read, which is the case for a file
    that is not a regular, single-link file of at most 8,192 bytes."""

    __slots__ = ("key", "parsed", "record", "reason", "warned",
                 "upload_key", "upload")

    def __init__(self, key: Tuple[int, int, int]) -> None:
        self.key = key
        self.parsed = False
        self.record: Optional[dict] = None
        self.reason: Optional[str] = None
        self.warned = False
        #: The version of the clip's upload state file that was read
        #: last, and what it holds.
        self.upload_key: Optional[Tuple[int, int, int]] = None
        self.upload: Optional[dict] = None


def _record_key(status: os.stat_result) -> Tuple[int, int, int]:
    return (status.st_ino, status.st_mtime_ns, status.st_size)


def _entry_for(
    cached: Optional[_CachedRecord], status: os.stat_result
) -> _CachedRecord:
    key = _record_key(status)
    if cached is not None and cached.key == key:
        return cached
    return _CachedRecord(key)


def _record_file_reason(status: os.stat_result) -> Optional[str]:
    """The rule a record file itself breaks, whatever it contains. Checked
    on every look, because a second link changes none of the cache key."""
    if not stat.S_ISREG(status.st_mode):
        return "record_not_regular"
    if status.st_nlink != 1:
        return "record_links"
    if status.st_size > MAX_RECORD_BYTES:
        return "too_large"
    return None


def _media_reason(status: Optional[os.stat_result], record: dict) -> Optional[str]:
    if status is None:
        return "media_missing"
    if not stat.S_ISREG(status.st_mode):
        return "media_not_regular"
    if status.st_nlink != 1:
        return "media_links"
    if status.st_size != record["file"]["bytes"]:
        return "media_size"
    return None


def _state_file_ok(status: os.stat_result) -> bool:
    """Whether a file named like an upload state can be one: a regular
    file with one link and at most :data:`MAX_STATE_BYTES`."""
    return (stat.S_ISREG(status.st_mode) and status.st_nlink == 1
            and status.st_size <= MAX_STATE_BYTES)


def _read_limited(fd: int, limit: int = MAX_RECORD_BYTES) -> bytes:
    """At most ``limit + 1`` bytes of ``fd``: enough to tell a file that
    is too large (Requirement 5.5)."""
    pieces, total = [], 0
    while total <= limit:
        piece = os.read(fd, limit + 1 - total)
        if not piece:
            break
        pieces.append(piece)
        total += len(piece)
    return b"".join(pieces)


def _changed_at(status: os.stat_result) -> float:
    # The inode change time counts: a file that was moved into the folder
    # keeps its old modification time.
    return max(status.st_mtime, status.st_ctime)


def _lstat(name: str, dir_fd: int) -> Optional[os.stat_result]:
    try:
        return os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except OSError:
        return None


def _walk(parent_fd: int, name: str, depth: int) -> Tuple[int, float]:
    """The bytes of everything under the directory ``name`` and the time
    of the newest change there, never through a link."""
    if depth > MAX_WALK_DEPTH:
        return 0, 0.0
    try:
        fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    except (OSError, ValueError):
        return 0, 0.0
    try:
        total, newest = 0, 0.0
        with os.scandir(fd) as scan:
            for entry in scan:
                try:
                    status = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                newest = max(newest, _changed_at(status))
                if stat.S_ISDIR(status.st_mode):
                    size, below = _walk(fd, entry.name, depth + 1)
                    total += size
                    newest = max(newest, below)
                else:
                    total += status.st_size
        return total, newest
    except OSError:
        return 0, 0.0
    finally:
        os.close(fd)


class ClipStore:
    """Every read and every removal under one clip root."""

    def __init__(self, root: str = CLIPS_ROOT) -> None:
        self._root = root
        self._lock = threading.Lock()
        #: workflow id -> clip id -> what is known about its record file.
        self._cache: Dict[str, Dict[str, _CachedRecord]] = {}
        self._folder_warned_at: Dict[str, float] = {}
        self._root_error_logged = False

    @property
    def root(self) -> str:
        return self._root

    # ------------------------------------------------------------ opens

    def _open_root(self) -> Optional[int]:
        try:
            return os.open(self._root, _DIR_FLAGS)
        except OSError:
            return None

    def _open_folder(self, workflow_id: str) -> Optional[int]:
        """A descriptor of the workflow's folder, or ``None`` when it is
        absent or cannot be opened as a directory without following a
        link. The second case is logged, at most once a minute."""
        root_fd = self._open_root()
        if root_fd is None:
            return None
        try:
            return os.open(workflow_id, _DIR_FLAGS, dir_fd=root_fd)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as error:
            self._warn_folder(workflow_id, error)
            return None
        finally:
            os.close(root_fd)

    def _require_folder(self, workflow_id: str) -> int:
        if not is_folder_name(workflow_id):
            raise OSError(errno.EINVAL, "not a clip folder name", workflow_id)
        root_fd = os.open(self._root, _DIR_FLAGS)
        try:
            return os.open(workflow_id, _DIR_FLAGS, dir_fd=root_fd)
        finally:
            os.close(root_fd)

    def ensure_root(self) -> bool:
        """Create the clip root when it is absent, owned as the other
        user directories under ``/aws_dda``. Returns whether the root can
        be opened as a directory without following a link.

        Only the root itself is created, never its parent: ``/aws_dda``
        exists on a device. A path that exists as anything but a
        directory is left alone. A root that is not available is reported
        with one ERROR per store, however often this is called."""
        root_fd = self._open_root()
        if root_fd is None and not os.path.lexists(self._root):
            error: Optional[BaseException] = None
            try:
                os.mkdir(self._root, 0o770)
            except FileExistsError:
                pass  # created by someone else since the look above
            except OSError as failure:
                error = failure
            else:
                self._set_root_owner()
            root_fd = self._open_root()
            if root_fd is None and not self._root_error_logged:
                self._root_error_logged = True
                logger.error(
                    "The clip folder %s could not be created (%s); no clip "
                    "is listed or played until it exists. Each housekeeping "
                    "pass tries again", self._root, error)
        if root_fd is not None:
            os.close(root_fd)
            return True
        if not self._root_error_logged:
            self._root_error_logged = True
            logger.error(
                "The clip folder %s is not a directory that can be opened "
                "without following a link; no clip is listed or played "
                "until it is", self._root)
        return False

    def _set_root_owner(self) -> None:
        """Give the root that was just created the owner and the mode of
        the other user directories (``dda_admin_user:dda_admin_group``,
        770). Where that fails the directory stays as root made it, and
        the component's start script sets both at the next start."""
        try:
            # The legacy directory creation, which only sets the owner
            # and the mode of a directory that exists; a lazy import, so
            # this module stays importable on a development host.
            from utils import dda_user_management_utils

            dda_user_management_utils.create_dda_user_directory(self._root)
        except Exception:  # noqa: BLE001 - the directory exists and is usable
            logger.warning(
                "The owner and the mode of the new clip folder %s could not "
                "be set; publishers of the DDA admin group cannot write to "
                "it until the LocalServer component starts again",
                self._root, exc_info=True)

    # ------------------------------------------------------------ reads

    def root_view(self) -> RootView:
        """The clip folders and the other entries directly under the
        root. A directory whose name cannot be a workflow id is a stray."""
        root_fd = self._open_root()
        if root_fd is None:
            return RootView((), (), False)
        try:
            folders: List[str] = []
            strays: List[Stray] = []
            with os.scandir(root_fd) as scan:
                for entry in scan:
                    try:
                        status = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue  # gone since it was read
                    if not stat.S_ISDIR(status.st_mode):
                        strays.append(Stray(
                            entry.name, status.st_size,
                            _changed_at(status), False))
                    elif is_folder_name(entry.name):
                        folders.append(entry.name)
                    else:
                        size, newest = _walk(root_fd, entry.name, 1)
                        strays.append(Stray(
                            entry.name, size,
                            max(_changed_at(status), newest), True))
            return RootView(tuple(sorted(folders)), tuple(strays), True)
        finally:
            os.close(root_fd)

    def view(self, workflow_id: str) -> Optional[FolderView]:
        """The clips, the skipped records and the strays of a workflow's
        folder, from one read of its directory. ``None`` when the id has
        no folder or the folder cannot be opened as a directory."""
        if not is_folder_name(workflow_id):
            return None
        folder_fd = self._open_folder(workflow_id)
        if folder_fd is None:
            with self._lock:
                self._cache.pop(workflow_id, None)
            return None
        try:
            return self._scan(folder_fd, workflow_id)
        except OSError as error:
            self._warn_folder(workflow_id, error)
            return None
        finally:
            os.close(folder_fd)

    def _scan(self, folder_fd: int, workflow_id: str) -> FolderView:
        folder_status = os.fstat(folder_fd)
        entries: Dict[str, os.stat_result] = {}
        with os.scandir(folder_fd) as scan:
            for entry in scan:
                try:
                    entries[entry.name] = entry.stat(follow_symlinks=False)
                except OSError:
                    continue  # gone since it was read
        with self._lock:
            previous = dict(self._cache.get(workflow_id, ()))
        current: Dict[str, _CachedRecord] = {}
        clips: List[Clip] = []
        claimed = set()  # the files of clips, and records that are gone
        skipped = 0
        total = 0
        for name, status in entries.items():
            if not name.endswith(RECORD_SUFFIX):
                continue
            clip_id = name[:-len(RECORD_SUFFIX)]
            if not is_clip_id(clip_id):
                continue
            cached = _entry_for(previous.get(clip_id), status)
            reason = _record_file_reason(status)
            if reason is None:
                if not cached.parsed:
                    cached, reason = self._read_record(
                        folder_fd, name, workflow_id, clip_id, cached)
                    if cached is None:
                        claimed.add(name)  # removed since the directory was read
                        continue
                else:
                    reason = cached.reason
            current[clip_id] = cached
            media_name = clip_id + MEDIA_SUFFIX
            media_status = None
            if reason is None:
                media_status = entries.get(media_name)
                if media_status is None:
                    # A scan can pass the media's place before the media
                    # is renamed into it and still meet the record, which
                    # is renamed later. Look at the name itself.
                    media_status = _lstat(media_name, folder_fd)
                reason = _media_reason(media_status, cached.record)
            if reason is not None:
                skipped += 1
                self._warn_record(cached, workflow_id, name, reason)
                continue
            claimed.add(name)
            claimed.add(media_name)
            # The clip's upload state, when it has one: part of the clip.
            # A file of that name that cannot be one stays a stray.
            state_name = clip_id + STATE_SUFFIX
            state_status = entries.get(state_name)
            upload, upload_bytes = None, 0
            if state_status is not None and _state_file_ok(state_status):
                claimed.add(state_name)
                upload_bytes = state_status.st_size
                upload = self._read_upload_state(
                    folder_fd, state_name, cached, state_status)
            total += status.st_size + media_status.st_size + upload_bytes
            clips.append(Clip(
                clip_id=clip_id,
                record=cached.record,
                start_ts=cached.record["startTs"],
                record_bytes=status.st_size,
                media_bytes=media_status.st_size,
                published_at_ms=status.st_mtime_ns // 1_000_000,
                upload=upload,
                upload_bytes=upload_bytes,
            ))
        strays: List[Stray] = []
        for name, status in entries.items():
            if name in claimed:
                continue
            changed_at = _changed_at(status)
            if stat.S_ISDIR(status.st_mode):
                size, newest = _walk(folder_fd, name, 1)
                strays.append(Stray(name, size, max(changed_at, newest), True))
            else:
                size = status.st_size
                strays.append(Stray(name, size, changed_at, False))
            total += size
        with self._lock:
            self._cache[workflow_id] = current
        clips.sort(key=lambda clip: (clip.start_ts, clip.clip_id), reverse=True)
        return FolderView(
            workflow_id=workflow_id,
            clips=tuple(clips),
            skipped=skipped,
            strays=tuple(strays),
            bytes=total,
            changed_at=_changed_at(folder_status),
        )

    def _read_record(
        self, folder_fd: int, name: str, workflow_id: str, clip_id: str,
        cached: Optional[_CachedRecord],
    ) -> Tuple[Optional[_CachedRecord], Optional[str]]:
        """Open the record ``name`` and return what is known about the
        version that was opened, with the rule it breaks or ``None``.
        The entry is ``None`` when there is no file of that name."""
        try:
            fd = os.open(name, _FILE_FLAGS, dir_fd=folder_fd)
        except FileNotFoundError:
            return None, None
        except OSError:
            return cached, "record_unreadable"
        try:
            status = os.fstat(fd)
            entry = _entry_for(cached, status)
            reason = _record_file_reason(status)
            if reason is None:
                if not entry.parsed:
                    record, parse_reason = parse_record(
                        _read_limited(fd), workflow_id, clip_id)
                    entry.record, entry.reason = record, parse_reason
                    entry.parsed = True
                reason = entry.reason
            return entry, reason
        except OSError:
            return cached, "record_unreadable"
        finally:
            os.close(fd)

    def _read_upload_state(
        self, folder_fd: int, name: str, cached: _CachedRecord,
        status: os.stat_result,
    ) -> Optional[dict]:
        """What the upload state file ``name`` of a published clip holds,
        or ``None`` when it holds no upload state. A version of the file
        is read once."""
        if cached.upload_key == _record_key(status):
            return cached.upload
        try:
            fd = os.open(name, _FILE_FLAGS, dir_fd=folder_fd)
        except OSError:
            return None
        try:
            opened = os.fstat(fd)
            if not _state_file_ok(opened):
                return None
            upload = parse_upload_state(_read_limited(fd, MAX_STATE_BYTES))
            cached.upload_key, cached.upload = _record_key(opened), upload
            return upload
        except OSError:
            return None
        finally:
            os.close(fd)

    def open_media(self, workflow_id: str, clip_id: str) -> Optional[OpenMedia]:
        """Open the media file of a published clip for reading, or
        ``None``. Does not read the directory: it validates both names,
        reads this clip's record through the cache, and requires what
        :meth:`view` requires of the media, on the open descriptor."""
        if not is_folder_name(workflow_id) or not is_clip_id(clip_id):
            return None
        folder_fd = self._open_folder(workflow_id)
        if folder_fd is None:
            return None
        try:
            record_name = clip_id + RECORD_SUFFIX
            with self._lock:
                cached = self._cache.get(workflow_id, {}).get(clip_id)
            entry, reason = self._read_record(
                folder_fd, record_name, workflow_id, clip_id, cached)
            if entry is None:
                return None  # no record of that name, or one that cannot be opened
            with self._lock:
                self._cache.setdefault(workflow_id, {})[clip_id] = entry
            if reason is not None:
                self._warn_record(entry, workflow_id, record_name, reason)
                return None
            try:
                fd = os.open(clip_id + MEDIA_SUFFIX, _FILE_FLAGS, dir_fd=folder_fd)
            except OSError:
                return None
            try:
                status = os.fstat(fd)
                if _media_reason(status, entry.record) is not None:
                    os.close(fd)
                    return None
            except BaseException:
                os.close(fd)
                raise
            return OpenMedia(
                fd=fd,
                size=status.st_size,
                etag='"{0:x}-{1:x}"'.format(status.st_mtime_ns, status.st_size),
            )
        except OSError:
            return None
        finally:
            os.close(folder_fd)

    # ----------------------------------------------------------- writes

    def write_upload_state(
        self, workflow_id: str, clip_id: str, document: dict
    ) -> bool:
        """Record the outcome of a clip's upload beside the clip, as
        ``<clip id>.upload.json`` (Requirement 18.1). This is the one
        place where LocalServer writes into a clip folder: the file is
        written under a name that begins with ``.`` and then renamed,
        relative to the folder's descriptor, and gets the folder's owner
        and group where that is permitted.

        Returns ``False``, and writes nothing, when the clip's record or
        its folder is no longer there: a clip that was removed keeps no
        state. A ``document`` that :func:`parse_upload_state` would not
        accept is a ``ValueError``. Any other ``OSError`` reaches the
        caller."""
        if not is_clip_id(clip_id):
            raise OSError(errno.EINVAL, "not a clip id", str(clip_id))
        raw = json.dumps(document, sort_keys=True).encode("utf-8")
        if parse_upload_state(raw) is None:
            raise ValueError("not an upload state")
        try:
            folder_fd = self._require_folder(workflow_id)
        except FileNotFoundError:
            return False
        try:
            if _lstat(clip_id + RECORD_SUFFIX, folder_fd) is None:
                return False
            temporary = "." + clip_id + STATE_SUFFIX + ".tmp"
            try:
                os.unlink(temporary, dir_fd=folder_fd)
            except FileNotFoundError:
                pass
            fd = os.open(temporary, _CREATE_FLAGS, 0o660, dir_fd=folder_fd)
            try:
                folder = os.fstat(folder_fd)
                try:
                    os.fchown(fd, folder.st_uid, folder.st_gid)
                except OSError:
                    pass  # the component's start script sets it later
                written = 0
                while written < len(raw):
                    written += os.write(fd, raw[written:])
            except BaseException:
                os.close(fd)
                try:
                    os.unlink(temporary, dir_fd=folder_fd)
                except OSError:
                    pass
                raise
            os.close(fd)
            os.rename(temporary, clip_id + STATE_SUFFIX,
                      src_dir_fd=folder_fd, dst_dir_fd=folder_fd)
            return True
        finally:
            os.close(folder_fd)

    # --------------------------------------------------------- removals

    def remove_clip(self, workflow_id: str, clip: Clip) -> int:
        """Remove a published clip, the record first so that it stops
        being published at once, then the media, and its upload state
        last. Returns the bytes freed. An ``OSError`` reaches the
        caller."""
        folder_fd = self._require_folder(workflow_id)
        try:
            freed = _unlink(clip.clip_id + RECORD_SUFFIX, folder_fd, clip.record_bytes)
            freed += _unlink(clip.clip_id + MEDIA_SUFFIX, folder_fd, clip.media_bytes)
            try:
                freed += _unlink(
                    clip.clip_id + STATE_SUFFIX, folder_fd, clip.upload_bytes)
            except IsADirectoryError:
                pass  # not an upload state: a stray, removed as one
            return freed
        finally:
            os.close(folder_fd)

    def remove_stray(self, workflow_id: Optional[str], stray: Stray) -> int:
        """Remove a stray of a workflow's folder, or of the root when
        ``workflow_id`` is ``None``: a file or a link is unlinked, a
        directory is removed with everything in it. Returns the bytes
        freed. An ``OSError`` reaches the caller."""
        if workflow_id is None:
            dir_fd = os.open(self._root, _DIR_FLAGS)
        else:
            dir_fd = self._require_folder(workflow_id)
        try:
            return _remove_entry(dir_fd, stray.name, 0)
        finally:
            os.close(dir_fd)

    def remove_folder_if_empty(self, workflow_id: str) -> bool:
        """Remove a workflow's folder when it holds nothing. Returns
        whether it was removed. An ``OSError`` other than "not empty" and
        "absent" reaches the caller."""
        if not is_folder_name(workflow_id):
            return False
        root_fd = os.open(self._root, _DIR_FLAGS)
        try:
            os.rmdir(workflow_id, dir_fd=root_fd)
        except FileNotFoundError:
            return False
        except OSError as error:
            if error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                return False
            raise
        finally:
            os.close(root_fd)
        with self._lock:
            self._cache.pop(workflow_id, None)
        return True

    # --------------------------------------------------------- warnings

    def _warn_record(
        self, entry: Optional[_CachedRecord], workflow_id: str, name: str,
        reason: str,
    ) -> None:
        """One WARNING per version of a record file that is not listed
        (Requirement 2.3)."""
        if entry is not None:
            if entry.warned:
                return
            entry.warned = True
        logger.warning(
            "Clip record %s of workflow %r is not listed or served: %s",
            name, workflow_id, reason)

    def _warn_folder(self, workflow_id: str, error: BaseException) -> None:
        now = time.monotonic()
        with self._lock:
            last = self._folder_warned_at.get(workflow_id)
            if last is not None and now - last < FOLDER_WARNING_INTERVAL_S:
                return
            if len(self._folder_warned_at) >= 1024:
                self._folder_warned_at.clear()
            self._folder_warned_at[workflow_id] = now
        logger.warning(
            "The clip folder of workflow %r cannot be read as a directory; "
            "it lists no clip: %s", workflow_id, error)


def _unlink(name: str, dir_fd: int, size: int) -> int:
    try:
        os.unlink(name, dir_fd=dir_fd)
    except FileNotFoundError:
        return 0
    return size


def _remove_entry(dir_fd: int, name: str, depth: int) -> int:
    """Remove ``name`` from the directory ``dir_fd``: a file or a link is
    unlinked, a directory is emptied through its own descriptor and then
    removed (``shutil.rmtree`` takes ``dir_fd`` only from Python 3.11).
    Returns the bytes freed."""
    try:
        status = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return 0
    if not stat.S_ISDIR(status.st_mode):
        return _unlink(name, dir_fd, status.st_size)
    if depth >= MAX_REMOVE_DEPTH:
        raise OSError(errno.ELOOP, "directories nested too deep to remove", name)
    fd = os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
    try:
        with os.scandir(fd) as scan:
            names = [entry.name for entry in scan]
        freed = 0
        for child in names:
            freed += _remove_entry(fd, child, depth + 1)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=dir_fd)
    return freed


_store: Optional[ClipStore] = None
_store_lock = threading.Lock()


def get_store() -> ClipStore:
    """The process-wide store over :data:`CLIPS_ROOT`."""
    global _store
    with _store_lock:
        if _store is None:
            _store = ClipStore()
        return _store


def set_store(store: Optional[ClipStore]) -> None:
    """Replace the process-wide store (tests); ``None`` restores the
    default at the next :func:`get_store`."""
    global _store
    with _store_lock:
        _store = store
