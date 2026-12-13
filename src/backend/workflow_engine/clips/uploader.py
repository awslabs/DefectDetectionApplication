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
"""The clip uploader (deployed-workflow-clip-playback Requirements 15 to
19; design 6).

While ``workflowClips.upload`` of the LocalServer component configuration
is enabled, complete and valid, one thread copies published clips to an
S3 bucket, so that the Portal can list and play them. For each clip it
puts the media at

    <prefix><thing name>/<workflow id>/<yyyy-mm-dd>/<clip id>.mp4

and then the clip's record at the same key ending in ``.json``, with the
UTC date of the clip's ``startTs``. With the prefix
``dda-telemetry/clips/<use case id>/`` that is the Portal's clip layout.

- **Off until configured** (Requirement 15). :func:`parse_upload_section`
  gives no configuration for a section that is absent, switched off,
  incomplete or not valid, and :class:`ClipUploadReconciler` then has no
  uploader: no thread, no S3 client, no request, no file written. A key
  the section does not know also switches the upload off, so that a
  misspelt privacy control never uploads what the control would keep.
  ``boto3`` is imported by the default client factory, at the first
  upload.
- **What is uploaded** (Requirement 16). The published clips the
  configuration selects, the newest first, one object at a time. The
  media is hashed before it is sent and is not sent when the hash differs
  from the record's.
- **Bounded** (Requirement 17). The media goes in parts of
  :data:`PART_BYTES` on the uploader's own thread, so one part is in
  memory at a time. An object is tried three times; a clip that still
  fails is tried again every :data:`RETRY_INTERVAL_S` while the
  configuration selects it. With ``maxBytesPerSecond`` the worker begins
  the next clip only when the bytes of the one before are within the
  limit.
- **Recorded** (Requirement 18). The outcome is the clip's upload state,
  written through the clip store. A reason that is stored is S3's error
  code or the error's class, never its message, which can name the bucket
  and the key.
- **Contained** (Requirements 15.3 and 17.5). The uploader reads the
  folder through the clip store, as the routes and the housekeeping do,
  and nothing of Part A imports this module but the start block.

Standard library at import.
"""
import hashlib
import json
import logging
import math
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, FrozenSet, List, Mapping, Optional, Tuple

from workflow_engine.clips import store as clip_store
from workflow_engine.s3_bucket_owner import derived_bucket_owner

logger = logging.getLogger(__name__)

CONFIG_KEY = "workflowClips"
UPLOAD_KEY = "upload"
THING_NAME_ENV = "AWS_IOT_THING_NAME"
THREAD_NAME = "clip-uploader"

MEDIA_CONTENT_TYPE = "video/mp4"
RECORD_CONTENT_TYPE = "application/json"

#: How often the folder is looked at while nothing is due.
SCAN_INTERVAL_S = 30.0
#: An object is tried once per entry: the wait after the first, the
#: second and the third failure (Requirement 17.2).
ATTEMPT_WAITS_S = (5.0, 30.0, 120.0)
#: A clip that failed is tried again after this long.
RETRY_INTERVAL_S = 900.0
#: One INFO line with the counts this often (Requirement 17.7).
SUMMARY_INTERVAL_S = 600.0
#: The media is sent in parts of this size, one at a time, so at most one
#: part of it is in memory (Requirement 17.1 allows 16 MiB).
PART_BYTES = 8 * 1024 ** 2
HASH_PIECE_BYTES = 1024 ** 2
#: The share of ``maxBytesPerSecond`` that the uploader aims at: the
#: managed transfer is limited to it, and the wait between clips counts
#: with it (:meth:`ClipUploader._keep_within_limit`). The rest is for
#: what the uploader cannot time or count: the first byte of a clip that
#: goes in parts leaves a moment after the part was read, and the S3
#: client can repeat a request by itself.
BANDWIDTH_SHARE = 0.9
CONNECT_TIMEOUT_S = 10
READ_TIMEOUT_S = 60

DEFAULT_MAX_AGE_HOURS = 24
MIN_MAX_AGE_HOURS, MAX_MAX_AGE_HOURS = 1, 720
DEFAULT_MAX_CLIP_BYTES = 268_435_456
MIN_MAX_CLIP_BYTES, MAX_MAX_CLIP_BYTES = 1_048_576, 2_147_483_648
MIN_BYTES_PER_SECOND, MAX_BYTES_PER_SECOND = 65_536, 10 ** 12
MAX_KINDS = 16
MAX_PREFIX_BYTES = 256

#: Why a clip without an upload state is not uploaded.
REASON_KIND = "kind"
REASON_FACE_BLUR = "face_blur"
REASON_TOO_OLD = "too_old"
REASON_TOO_LARGE = "too_large"
REASON_SHA256_MISMATCH = "sha256_mismatch"

_KEYS = frozenset({
    "enabled", "bucket", "prefix", "bucketOwner", "kinds", "requireFaceBlur",
    "maxAgeHours", "maxClipBytes", "maxBytesPerSecond",
})
# Matched with ``fullmatch``.
_BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
_ACCOUNT = re.compile(r"[0-9]{12}")
_THING_NAME = re.compile(r"[A-Za-z0-9:_-]{1,128}")
_CONTROL_CHARACTER = re.compile("[\x00-\x1f\x7f]")
_S3_ERROR = re.compile(
    r"An error occurred \(([A-Za-z0-9._-]{1,64})\) when calling the "
    r"([A-Za-z0-9]{1,64}) operation")


def _shown(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= 80 else text[:77] + "..."


def _flag(value: Any) -> Optional[bool]:
    """``true`` and ``false`` as the configuration can hold them."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
    return None


def _whole(value: Any) -> Optional[int]:
    """A whole number as the nucleus can hand it over: an ``int``, a
    ``float`` with a whole value, or a string of 1 to 13 digits."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and value.is_integer() else None
    if isinstance(value, str) and 1 <= len(value) <= 13 \
            and all(character in "0123456789" for character in value):
        return int(value)
    return None


def is_thing_name(value: Any) -> bool:
    """Whether ``value`` can be the device's thing name, and so one
    segment of an object key."""
    return isinstance(value, str) and _THING_NAME.fullmatch(value) is not None


@dataclass(frozen=True)
class UploadConfig:
    """A complete and valid ``workflowClips.upload`` section that is
    switched on."""

    bucket: str
    prefix: str
    bucket_owner: Optional[str] = None
    kinds: Optional[FrozenSet[str]] = None
    require_face_blur: bool = False
    max_age_hours: int = DEFAULT_MAX_AGE_HOURS
    max_clip_bytes: int = DEFAULT_MAX_CLIP_BYTES
    max_bytes_per_second: Optional[int] = None

    @classmethod
    def from_component_configuration(
        cls, configuration: Any
    ) -> Optional["UploadConfig"]:
        """The upload a component configuration asks for, or ``None``
        for anything that is not switched on, complete and valid."""
        return parse_upload_section(configuration)[0]

    def owner_args(self) -> Dict[str, str]:
        """``{"ExpectedBucketOwner": <account>}`` when the bucket's owner
        is known, for every S3 request (Requirement 17.6)."""
        if self.bucket_owner is None:
            return {}
        return {"ExpectedBucketOwner": self.bucket_owner}

    def unselected_reason(self, record: Mapping, now_ms: int) -> Optional[str]:
        """Why Requirement 16.4 does not select the clip of ``record``,
        or ``None`` when it does."""
        if self.kinds is not None and record.get("kind") not in self.kinds:
            return REASON_KIND
        if self.require_face_blur and record.get("faceBlur") is not True:
            return REASON_FACE_BLUR
        if now_ms - record["startTs"] > self.max_age_hours * 3_600_000:
            return REASON_TOO_OLD
        return None


def parse_upload_section(
    configuration: Any,
) -> Tuple[Optional[UploadConfig], Optional[str]]:
    """The upload a component configuration asks for, and what is wrong
    with the section when it asks for one that cannot be given.

    ``(None, None)`` while ``workflowClips.upload`` is absent or has
    ``enabled`` false: the state of every device that has not turned the
    upload on. ``(None, <text>)`` for a section that is not an object,
    has no ``enabled``, or is enabled and incomplete or not valid; the
    text names the key. A key the section does not know is not valid
    either: a misspelt ``requireFaceBlur`` must not upload clips that the
    control would have kept on the device."""
    if not isinstance(configuration, Mapping):
        return None, None
    section = configuration.get(CONFIG_KEY)
    if not isinstance(section, Mapping):
        return None, None  # absent; the housekeeping reports a bad section
    upload = section.get(UPLOAD_KEY)
    if upload is None:
        return None, None
    if not isinstance(upload, Mapping):
        return None, "it is not an object ({0})".format(_shown(upload))
    enabled = _flag(upload.get("enabled"))
    if enabled is None:
        return None, "enabled is {0}, not true or false".format(
            _shown(upload.get("enabled")))
    if not enabled:
        return None, None
    try:
        return _enabled_config(upload), None
    except ValueError as problem:
        return None, str(problem)


def _enabled_config(upload: Mapping) -> UploadConfig:
    unknown = sorted(str(key) for key in upload if key not in _KEYS)
    if unknown:
        raise ValueError("it has the unknown key {0}".format(_shown(unknown[0])))

    bucket = upload.get("bucket")
    if not isinstance(bucket, str) or _BUCKET.fullmatch(bucket) is None \
            or ".." in bucket:
        raise ValueError("bucket is {0}, not a bucket name".format(_shown(bucket)))

    prefix = upload.get("prefix")
    if not isinstance(prefix, str) or not prefix.endswith("/") \
            or prefix.startswith("/") or _CONTROL_CHARACTER.search(prefix) \
            or "//" in prefix:
        raise ValueError(
            "prefix is {0}, not a key prefix that ends in '/'".format(_shown(prefix)))
    try:
        prefix_bytes = len(prefix.encode("utf-8"))
    except UnicodeEncodeError:
        prefix_bytes = MAX_PREFIX_BYTES + 1
    if prefix_bytes > MAX_PREFIX_BYTES:
        raise ValueError(
            "prefix is longer than {0} bytes".format(MAX_PREFIX_BYTES))

    owner = upload.get("bucketOwner")
    if owner is not None and (
            not isinstance(owner, str) or _ACCOUNT.fullmatch(owner) is None):
        raise ValueError(
            "bucketOwner is {0}, not a string of twelve digits".format(_shown(owner)))
    # A bucket named dda-inference-results-<account> must belong to the
    # account its name holds (workflow_engine.s3_bucket_owner).
    derived = derived_bucket_owner(bucket)
    if owner is not None and derived is not None and owner != derived:
        raise ValueError(
            "bucketOwner is not the account that the bucket's name holds")

    kinds = upload.get("kinds")
    if kinds is not None:
        if not isinstance(kinds, (list, tuple)) or not 1 <= len(kinds) <= MAX_KINDS \
                or not all(clip_store.is_kind(kind) for kind in kinds):
            raise ValueError(
                "kinds is {0}, not a list of 1 to {1} kind labels".format(
                    _shown(kinds), MAX_KINDS))
        kinds = frozenset(kinds)

    require_face_blur = False
    if upload.get("requireFaceBlur") is not None:
        require_face_blur = _flag(upload["requireFaceBlur"])
        if require_face_blur is None:
            raise ValueError("requireFaceBlur is {0}, not true or false".format(
                _shown(upload["requireFaceBlur"])))

    def whole(key: str, default: Optional[int], minimum: int, maximum: int):
        if upload.get(key) is None:
            return default
        value = _whole(upload[key])
        if value is None or not minimum <= value <= maximum:
            raise ValueError(
                "{0} is {1}, not a whole number from {2} to {3}".format(
                    key, _shown(upload[key]), minimum, maximum))
        return value

    return UploadConfig(
        bucket=bucket,
        prefix=prefix,
        bucket_owner=owner if owner is not None else derived,
        kinds=kinds,
        require_face_blur=require_face_blur,
        max_age_hours=whole(
            "maxAgeHours", DEFAULT_MAX_AGE_HOURS,
            MIN_MAX_AGE_HOURS, MAX_MAX_AGE_HOURS),
        max_clip_bytes=whole(
            "maxClipBytes", DEFAULT_MAX_CLIP_BYTES,
            MIN_MAX_CLIP_BYTES, MAX_MAX_CLIP_BYTES),
        max_bytes_per_second=whole(
            "maxBytesPerSecond", None,
            MIN_BYTES_PER_SECOND, MAX_BYTES_PER_SECOND),
    )


def object_keys(
    prefix: str, thing_name: str, workflow_id: str, record: Mapping
) -> Tuple[str, str]:
    """The keys of a clip's media and of its record (Requirements 16.1
    and 19.2): built from the configured prefix, the thing name, the name
    of the clip's folder and the validated clip id, with the UTC date of
    ``startTs``. No other value of the record reaches a key."""
    day = datetime.fromtimestamp(
        record["startTs"] // 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    base = "{0}{1}/{2}/{3}/{4}".format(
        prefix, thing_name, workflow_id, day, record["clipId"])
    return base + clip_store.MEDIA_SUFFIX, base + clip_store.RECORD_SUFFIX


def describe_upload(config: UploadConfig, clip: clip_store.Clip, now_ms: int) -> dict:
    """What the clip list says about a clip's upload (Requirement 18.2):
    ``state``, ``uploadedAt``, and ``reason`` when there is one. Never
    the bucket or the key.

    A clip with an upload state shows it. One without shows ``pending``
    when the configuration selects it, and ``skipped`` with the reason
    when it does not."""
    state = clip.upload
    if state is not None:
        described = {"state": state["state"], "uploadedAt": state.get("uploadedAt")}
        if state.get("reason"):
            described["reason"] = state["reason"]
        return described
    reason = config.unselected_reason(clip.record, now_ms)
    if reason is None and clip.record["file"]["bytes"] > config.max_clip_bytes:
        reason = REASON_TOO_LARGE
    if reason is None:
        return {"state": clip_store.UPLOAD_PENDING, "uploadedAt": None}
    return {"state": clip_store.UPLOAD_SKIPPED, "reason": reason, "uploadedAt": None}


def _credential_secrets() -> List[str]:
    try:
        from dda_logging.redaction import credential_store_secrets

        return list(credential_store_secrets())
    except Exception:  # noqa: BLE001 - the URL rules still apply
        return []


def redacted(text: Any, limit: int) -> str:
    """``text`` as it may be logged or stored: through the product's
    redaction of credentials and signed addresses, without control
    characters, and cut to ``limit`` characters. Never raises."""
    try:
        value = text if isinstance(text, str) else str(text)
    except Exception:  # noqa: BLE001
        value = "<unprintable error>"
    try:
        from workflow_engine.vendor.workflow_core.stream_url import redact

        value = redact(value, _credential_secrets())
    except Exception:  # noqa: BLE001 - never more than the redaction lets through
        return "[withheld]"
    return _CONTROL_CHARACTER.sub(" ", value)[:limit]


def failure_reason(error: BaseException) -> str:
    """The reason that is stored for a failed upload (Requirements 18.2
    and 19.3): S3's error code with the operation, such as ``AccessDenied
    (PutObject)``, or else the class of the error. The error's message is
    not used, because it can name the bucket and the key; it goes to the
    log."""
    code = operation = None
    current: Optional[BaseException] = error
    for _depth in range(8):
        if current is None:
            break
        response = getattr(current, "response", None)
        details = response.get("Error") if isinstance(response, Mapping) else None
        if isinstance(details, Mapping) and isinstance(details.get("Code"), str) \
                and details["Code"]:
            code = details["Code"]
            operation = getattr(current, "operation_name", None)
            break
        try:
            match = _S3_ERROR.search(str(current))
        except Exception:  # noqa: BLE001
            match = None
        if match is not None:
            code, operation = match.group(1), match.group(2)
            break
        current = current.__cause__ or current.__context__
    if code is None:
        text = type(error).__name__
    elif isinstance(operation, str) and operation:
        text = "{0} ({1})".format(code, operation)
    else:
        text = code
    return redacted(text, clip_store.MAX_UPLOAD_REASON_CHARS) or "error"


def _default_s3_factory(config: UploadConfig):
    """The device's S3 client, made for the first upload. It uses the
    credentials the backend container gets from the device's token
    exchange (Requirement 19.1). When the bucket's owner is known, every
    request of this client carries it, also the ones the managed transfer
    makes by itself (Requirement 17.6)."""
    import boto3
    from botocore.config import Config

    client = boto3.client("s3", config=Config(
        connect_timeout=CONNECT_TIMEOUT_S, read_timeout=READ_TIMEOUT_S,
        retries={"max_attempts": 1}))
    owner = config.bucket_owner
    if owner is not None:
        def expect_owner(params, **_kwargs):
            params.setdefault("ExpectedBucketOwner", owner)

        client.meta.events.register("provide-client-params.s3", expect_owner)
    return client


def transfer_bandwidth(max_bytes_per_second: Optional[int]) -> Optional[int]:
    """The bytes a second the uploader aims at under
    ``maxBytesPerSecond`` (Requirement 17.4): none without a limit, else
    :data:`BANDWIDTH_SHARE` of it. The managed transfer is limited to
    this, which spreads the bytes of one object. Its limiter is made
    anew for every object and lets the first piece go at once, so the
    worker also waits between clips, and counts that wait with the same
    figure (:meth:`ClipUploader._keep_within_limit`)."""
    if max_bytes_per_second is None:
        return None
    return max(1, int(max_bytes_per_second * BANDWIDTH_SHARE))


def _default_transfer_config(max_bytes_per_second: Optional[int]):
    """The settings of the managed transfer: parts of :data:`PART_BYTES`,
    sent one after another on the calling thread, within the bandwidth
    limit when there is one (Requirements 17.1 and 17.4). Without threads
    the transfer reads a part only when it sends it."""
    from boto3.s3.transfer import TransferConfig

    settings = dict(
        multipart_threshold=PART_BYTES, multipart_chunksize=PART_BYTES,
        max_concurrency=1, use_threads=False,
        max_bandwidth=transfer_bandwidth(max_bytes_per_second))
    try:
        return TransferConfig(preferred_transfer_client="classic", **settings)
    except TypeError:  # a boto3 that has the one transfer client only
        return TransferConfig(**settings)


class _Stopped(Exception):
    """The uploader was told to stop."""


class _MediaReader:
    """The open media file as the transfer reads it. It reads through the
    descriptor the clip store opened and checked, keeps its own position,
    and refuses to read once the uploader is told to stop, which ends an
    upload in flight at its next part.

    ``began`` is when the media first began to be sent, by ``clock``: the
    time from which the clip's bytes count against ``maxBytesPerSecond``.
    The S3 client can read the media from its start more than once
    before it sends it, to hash it, and the pass that sends is the last.
    So ``began`` follows every read from the start in the first try that
    reads the media, and stands from the next try on."""

    def __init__(
        self, fd: int, size: int, stop: threading.Event,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._fd = fd
        self._size = size
        self._stop = stop
        self._clock = clock
        self._position = 0
        self._settled = False
        self.began: Optional[float] = None

    def rewind(self) -> None:
        """Back to the start, for a try of the upload."""
        self._position = 0
        self._settled = self.began is not None

    def read(self, amount: Optional[int] = -1) -> bytes:
        if self._stop.is_set():
            raise _Stopped()
        if self._position == 0 and not self._settled:
            self.began = self._clock()
        left = self._size - self._position
        if amount is None or amount < 0 or amount > left:
            amount = left
        if amount <= 0:
            return b""
        data = os.pread(self._fd, amount, self._position)
        self._position += len(data)
        return data

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        if whence == os.SEEK_CUR:
            offset += self._position
        elif whence == os.SEEK_END:
            offset += self._size
        self._position = max(0, offset)
        return self._position

    def tell(self) -> int:
        return self._position

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def close(self) -> None:
        """Nothing: the uploader owns the descriptor and closes it."""


def _sha256(fd: int, size: int, stop: threading.Event) -> Optional[str]:
    """The SHA-256 of the first ``size`` bytes of ``fd``, or ``None``
    when the file is shorter than that."""
    digest = hashlib.sha256()
    offset = 0
    while offset < size:
        if stop.is_set():
            raise _Stopped()
        piece = os.pread(fd, min(HASH_PIECE_BYTES, size - offset), offset)
        if not piece:
            return None
        digest.update(piece)
        offset += len(piece)
    return digest.hexdigest()


class ClipUploader:
    """The upload worker of one configuration. ``clock`` gives epoch
    seconds. ``gate`` is held while the worker runs, so that the worker
    of a new configuration starts its first object only when the one
    before has ended. ``wait`` waits for a number of seconds and returns
    whether the worker was told to stop meanwhile (tests)."""

    def __init__(
        self,
        config: UploadConfig,
        thing_name: str,
        store: Optional[clip_store.ClipStore] = None,
        s3_factory: Optional[Callable[[UploadConfig], Any]] = None,
        transfer_config_factory: Optional[Callable[[Optional[int]], Any]] = None,
        clock: Callable[[], float] = time.time,
        gate: Optional[threading.Lock] = None,
        scan_interval_s: float = SCAN_INTERVAL_S,
        attempt_waits_s: Tuple[float, ...] = ATTEMPT_WAITS_S,
        retry_interval_s: float = RETRY_INTERVAL_S,
        summary_interval_s: float = SUMMARY_INTERVAL_S,
        wait: Optional[Callable[[float], bool]] = None,
    ) -> None:
        self._config = config
        self._thing_name = thing_name
        self._store = store
        self._s3_factory = s3_factory or _default_s3_factory
        self._transfer_config_factory = (
            transfer_config_factory or _default_transfer_config)
        self._clock = clock
        self._gate = gate if gate is not None else threading.Lock()
        self._scan_interval_s = scan_interval_s
        self._attempt_waits_s = tuple(attempt_waits_s)
        self._retry_interval_s = retry_interval_s
        self._summary_interval_s = summary_interval_s
        self._stop = threading.Event()
        self._wait = wait if wait is not None else self._stop.wait
        self._thread: Optional[threading.Thread] = None
        self._client: Any = None
        self._transfer_config: Any = None
        #: Clips that are left alone until a time: their upload state
        #: could not be written, or their upload failed in an unforeseen
        #: way. (workflow id, clip id) -> epoch seconds.
        self._deferred: Dict[Tuple[str, str], float] = {}
        self._lock = threading.Lock()
        self._counts = {"uploaded": 0, "failed": 0, "skipped": 0, "bytes": 0}
        self._pending = 0

    @property
    def config(self) -> UploadConfig:
        return self._config

    # ------------------------------------------------------- the thread

    def start(self) -> None:
        """Start the worker thread. Idempotent."""
        with self._lock:
            if self._thread is not None or self._stop.is_set():
                return
            self._thread = threading.Thread(
                target=self._run, name=THREAD_NAME, daemon=True)
            self._thread.start()

    def stop(self, timeout: Optional[float] = None) -> None:
        """Tell the worker to stop: it starts no further object, and an
        upload in flight ends at its next part. With ``timeout`` the call
        waits that long for the thread to end."""
        self._stop.set()
        thread = self._thread
        if timeout is not None and thread is not None \
                and thread is not threading.current_thread():
            thread.join(timeout)

    def is_alive(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def _run(self) -> None:
        while not self._gate.acquire(timeout=0.2):
            if self._stop.is_set():
                return
        try:
            next_summary = self._clock() + self._summary_interval_s
            while not self._stop.is_set():
                handled = False
                try:
                    handled = self.step()
                except _Stopped:
                    break
                except Exception:  # noqa: BLE001 - the next pass still runs
                    logger.exception(
                        "A pass of the clip uploader failed; the next one "
                        "runs in %s s", self._scan_interval_s)
                if self._clock() >= next_summary:
                    next_summary = self._clock() + self._summary_interval_s
                    self.log_summary()
                if not handled and self._wait(self._scan_interval_s):
                    break
        finally:
            self._gate.release()

    # ------------------------------------------------------- one object

    def step(self) -> bool:
        """Look at the folder once and upload the newest clip that is
        due. Returns whether a clip was handled; the worker then looks
        again at once, so a clip that was published meanwhile goes
        before older ones."""
        found = self._newest_due()
        if found is None:
            return False
        workflow_id, clip = found
        try:
            self._upload(workflow_id, clip)
        except _Stopped:
            raise
        except Exception:  # noqa: BLE001 - one clip never stops the others
            self._deferred[(workflow_id, clip.clip_id)] = (
                self._clock() + self._retry_interval_s)
            logger.exception(
                "The upload of clip %s of workflow %r failed in an "
                "unforeseen way; it is tried again in %d s",
                clip.clip_id, workflow_id, self._retry_interval_s)
        return True

    def _store_in_use(self) -> clip_store.ClipStore:
        return self._store if self._store is not None else clip_store.get_store()

    def _now_ms(self) -> int:
        return int(self._clock() * 1000)

    def _newest_due(self) -> Optional[Tuple[str, clip_store.Clip]]:
        """Read every clip folder; give up the clips that failed and are
        no longer selected, skip the ones that are too large, and return
        the newest clip whose upload is due.

        ``uploaded`` and ``failed`` are outcomes: such a clip is not
        looked at again. ``skipped`` is not: a clip that was too large is
        uploaded once the configuration allows its size."""
        config, store = self._config, self._store_in_use()
        now = self._clock()
        now_ms = int(now * 1000)
        retry_ms = int(self._retry_interval_s * 1000)
        due: List[Tuple[int, str, str, clip_store.Clip]] = []
        open_keys = set()
        pending = 0
        for workflow_id in store.root_view().folders:
            if self._stop.is_set():
                raise _Stopped()
            view = store.view(workflow_id)
            if view is None:
                continue
            for clip in view.clips:
                state = clip.upload
                status = state["state"] if state is not None else None
                if status in (clip_store.UPLOAD_UPLOADED, clip_store.UPLOAD_FAILED):
                    continue  # an outcome
                key = (workflow_id, clip.clip_id)
                open_keys.add(key)
                if self._deferred.get(key, 0.0) > now:
                    pending += 1
                    continue
                unselected = config.unselected_reason(clip.record, now_ms)
                if status == clip_store.UPLOAD_PENDING:
                    if unselected is not None:
                        self._give_up(workflow_id, clip)
                        continue
                    if 0 <= now_ms - state["updatedAt"] < retry_ms:
                        pending += 1
                        continue
                elif unselected is not None:
                    continue
                if clip.record["file"]["bytes"] > config.max_clip_bytes:
                    if status != clip_store.UPLOAD_SKIPPED and self._write_state(
                            workflow_id, clip.clip_id, clip_store.UPLOAD_SKIPPED,
                            reason=REASON_TOO_LARGE,
                            attempts=state["attempts"] if state else 0):
                        self._count("skipped")
                    continue
                pending += 1
                due.append((clip.start_ts, clip.clip_id, workflow_id, clip))
        self._deferred = {
            key: until for key, until in self._deferred.items()
            if key in open_keys and until > now}
        with self._lock:
            self._pending = pending
        if not due:
            return None
        _start_ts, _clip_id, workflow_id, clip = max(due, key=lambda item: item[:3])
        return workflow_id, clip

    def _give_up(self, workflow_id: str, clip: clip_store.Clip) -> None:
        """A clip whose upload failed and that the configuration no
        longer selects stays ``failed`` (Requirement 17.2)."""
        state = clip.upload
        if self._write_state(
                workflow_id, clip.clip_id, clip_store.UPLOAD_FAILED,
                reason=state.get("reason"), attempts=state["attempts"]):
            self._count("failed")
            logger.error(
                "Clip %s of workflow %r was not uploaded after %d attempts "
                "(%s) and is not tried again",
                clip.clip_id, workflow_id, state["attempts"],
                state.get("reason") or "no reason recorded")

    def _upload(self, workflow_id: str, clip: clip_store.Clip) -> None:
        config, record = self._config, clip.record
        opened = self._store_in_use().open_media(workflow_id, clip.clip_id)
        if opened is None:
            return  # removed since it was listed: simply not uploaded
        attempts = clip.upload["attempts"] if clip.upload is not None else 0
        try:
            if _sha256(opened.fd, opened.size, self._stop) != record["file"]["sha256"]:
                if self._write_state(
                        workflow_id, clip.clip_id, clip_store.UPLOAD_FAILED,
                        reason=REASON_SHA256_MISMATCH, attempts=attempts):
                    self._count("failed")
                logger.warning(
                    "Clip %s of workflow %r is not uploaded: its media file "
                    "does not have the SHA-256 of its record",
                    clip.clip_id, workflow_id)
                return
            media_key, record_key = object_keys(
                config.prefix, self._thing_name, workflow_id, record)
            owner = config.owner_args()
            reader = _MediaReader(opened.fd, opened.size, self._stop, self._clock)
            media_args = dict(
                ContentType=MEDIA_CONTENT_TYPE,
                Metadata={"sha256": record["file"]["sha256"]}, **owner)

            def put_media() -> None:
                reader.rewind()
                self._s3().upload_fileobj(
                    reader, config.bucket, media_key, ExtraArgs=dict(media_args),
                    Config=self._transfer())

            sent, tried, reason = self._send(workflow_id, clip, "media", put_media)
            attempts += tried
            handed = opened.size * tried
            uploaded_at = self._now_ms()
            body = b""
            if sent:
                body = json.dumps(
                    dict(record, deviceId=self._thing_name, uploadedAt=uploaded_at),
                    sort_keys=True).encode("utf-8")

                def put_record() -> None:
                    self._s3().put_object(
                        Bucket=config.bucket, Key=record_key, Body=body,
                        ContentType=RECORD_CONTENT_TYPE, **owner)

                sent, tried, reason = self._send(
                    workflow_id, clip, "record", put_record)
                attempts += tried
                handed += len(body) * tried
        finally:
            os.close(opened.fd)
        if sent:
            if self._write_state(
                    workflow_id, clip.clip_id, clip_store.UPLOAD_UPLOADED,
                    attempts=attempts, uploaded_at=uploaded_at):
                self._count("uploaded")
            self._count("bytes", opened.size + len(body))
            logger.debug(
                "Clip %s of workflow %r was uploaded (%d bytes)",
                clip.clip_id, workflow_id, opened.size)
        else:
            self._write_state(
                workflow_id, clip.clip_id, clip_store.UPLOAD_PENDING,
                reason=reason, attempts=attempts)
            # The wait after the last failure, before another clip is tried.
            if self._wait(self._attempt_waits_s[-1]):
                raise _Stopped()
        self._keep_within_limit(reader.began, handed)

    def _keep_within_limit(self, began: Optional[float], handed: int) -> None:
        """Hold ``maxBytesPerSecond`` from one clip to the next
        (Requirement 17.4): wait until ``handed`` bytes, which a clip
        gave to S3 from ``began`` on, are within the share of the limit
        that the uploader aims at (:func:`transfer_bandwidth`).
        ``handed`` counts the media and the record once for every time
        they were tried, and ``began`` is when the media first began to
        be sent.

        The transfer's own limiter cannot do this. It is made anew for
        every object and lets the first piece of each go at once, so
        without this wait clips of one piece follow each other at the
        speed of the line.

        While ``began`` is ``None`` the media was never read, so nothing
        was handed over. The wait is never longer than the bytes need,
        whatever the clock did meanwhile."""
        limit = self._config.max_bytes_per_second
        if limit is None or began is None:
            return
        needed = handed / transfer_bandwidth(limit)
        left = min(began + needed - self._clock(), needed)
        if left > 0 and self._wait(left):
            raise _Stopped()

    def _send(
        self, workflow_id: str, clip: clip_store.Clip, what: str,
        operation: Callable[[], None],
    ) -> Tuple[bool, int, Optional[str]]:
        """Try one object once per entry of the waits (Requirement
        17.2). Returns whether it was sent, how often it was tried, and
        the reason of the last failure."""
        reason = None
        last = len(self._attempt_waits_s)
        for attempt in range(1, last + 1):
            if self._stop.is_set():
                raise _Stopped()
            try:
                operation()
                return True, attempt, None
            except Exception as error:  # noqa: BLE001 - tried again, then recorded
                if self._stop.is_set():
                    raise _Stopped() from None
                reason = failure_reason(error)
                logger.warning(
                    "The %s of clip %s of workflow %r was not uploaded "
                    "(attempt %d of %d): %s", what, clip.clip_id, workflow_id,
                    attempt, last, redacted(
                        "{0}: {1}".format(type(error).__name__, error), 500))
            if attempt < last and self._wait(self._attempt_waits_s[attempt - 1]):
                raise _Stopped()
        return False, last, reason

    def _s3(self) -> Any:
        if self._client is None:
            self._client = self._s3_factory(self._config)
        return self._client

    def _transfer(self) -> Any:
        if self._transfer_config is None:
            self._transfer_config = self._transfer_config_factory(
                self._config.max_bytes_per_second)
        return self._transfer_config

    def _write_state(
        self, workflow_id: str, clip_id: str, state: str,
        reason: Optional[str] = None, attempts: int = 0,
        uploaded_at: Optional[int] = None,
    ) -> bool:
        """Record an outcome as the clip's upload state. Returns whether
        it was written. A state that cannot be written is logged, and the
        clip is left alone for a while, so that it is not uploaded again
        at every look."""
        document = clip_store.upload_state(
            state, self._now_ms(), reason=reason,
            attempts=min(attempts, clip_store.MAX_UPLOAD_ATTEMPTS),
            uploaded_at_ms=uploaded_at)
        try:
            return self._store_in_use().write_upload_state(
                workflow_id, clip_id, document)
        except (OSError, ValueError) as error:
            self._deferred[(workflow_id, clip_id)] = (
                self._clock() + self._retry_interval_s)
            logger.warning(
                "The upload state of clip %s of workflow %r could not be "
                "written (%s); the clip is looked at again in %d s",
                clip_id, workflow_id, error, self._retry_interval_s)
            return False

    # ------------------------------------------------------- the counts

    def _count(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counts[name] += amount

    def counts(self) -> dict:
        """The clips uploaded, failed and skipped and the bytes sent
        since the last summary, and the clips pending at the last look."""
        with self._lock:
            return dict(self._counts, pending=self._pending)

    def log_summary(self) -> None:
        """One INFO line with the counts since the line before
        (Requirement 17.7)."""
        with self._lock:
            counts = dict(self._counts, pending=self._pending)
            self._counts = {name: 0 for name in self._counts}
        logger.info(
            "Clip upload: %d clips uploaded (%d bytes sent), %d failed and "
            "%d skipped since the last report; %d pending",
            counts["uploaded"], counts["bytes"], counts["failed"],
            counts["skipped"], counts["pending"])


class ClipUploadReconciler:
    """Keeps the one :class:`ClipUploader` in step with the component
    configuration. :meth:`on_configuration` is a listener of the engine's
    configuration poller: it starts, replaces or stops the uploader when
    ``workflowClips.upload`` changes, without a restart of LocalServer
    (Requirement 15.2). While the section gives no configuration there is
    no uploader, no thread and no client (Requirement 15.1)."""

    def __init__(
        self,
        store: Optional[clip_store.ClipStore] = None,
        s3_factory: Optional[Callable[[UploadConfig], Any]] = None,
        transfer_config_factory: Optional[Callable[[Optional[int]], Any]] = None,
        thing_name: Optional[str] = None,
        clock: Callable[[], float] = time.time,
        uploader_factory: Optional[Callable[..., ClipUploader]] = None,
    ) -> None:
        self._store = store
        self._s3_factory = s3_factory
        self._transfer_config_factory = transfer_config_factory
        self._thing_name = (
            thing_name if thing_name is not None
            else os.environ.get(THING_NAME_ENV, ""))
        self._clock = clock
        self._uploader_factory = uploader_factory or ClipUploader
        self._lock = threading.Lock()
        self._gate = threading.Lock()
        self._config: Optional[UploadConfig] = None
        self._uploader: Optional[ClipUploader] = None
        self._warned: Optional[str] = None

    @property
    def config(self) -> Optional[UploadConfig]:
        """The configuration in force, ``None`` while the upload is off."""
        return self._config

    @property
    def uploader(self) -> Optional[ClipUploader]:
        return self._uploader

    def on_configuration(self, configuration: Any) -> None:
        """Take ``workflowClips.upload`` from the raw component
        configuration. Called by the configuration poller after every
        good read. A section that asks for an upload and cannot have one
        is reported once per distinct problem."""
        config, problem = parse_upload_section(configuration)
        if config is not None and not is_thing_name(self._thing_name):
            config, problem = None, (
                "the device's thing name ({0}) is not known".format(THING_NAME_ENV))
        old = new = None
        with self._lock:
            report = problem is not None and problem != self._warned
            self._warned = problem
            changed = config != self._config
            if changed:
                old, self._uploader = self._uploader, None
                self._config = config
                if config is not None:
                    new = self._uploader_factory(
                        config, self._thing_name, store=self._store,
                        s3_factory=self._s3_factory,
                        transfer_config_factory=self._transfer_config_factory,
                        clock=self._clock, gate=self._gate)
                    self._uploader = new
        if report:
            logger.warning(
                "%s.%s in the component configuration is not used: %s. No "
                "clip is uploaded", CONFIG_KEY, UPLOAD_KEY, problem)
        if old is not None:
            old.stop()  # no wait here: this is the poller's thread
        if new is not None:
            new.start()
            logger.info(
                "Clip upload is on: published clips go to s3://%s/%s%s/",
                new.config.bucket, new.config.prefix, self._thing_name)
        elif old is not None:
            logger.info("Clip upload is off")

    def describe(self, clips, now_ms: Optional[int] = None) -> Optional[List[dict]]:
        """For the clip list route: what to say about the upload of each
        of ``clips``, in their order, or ``None`` while the upload is not
        configured (Requirement 18.2)."""
        config = self._config
        if config is None:
            return None
        if now_ms is None:
            now_ms = int(self._clock() * 1000)
        return [describe_upload(config, clip, now_ms) for clip in clips]

    def stop(self, timeout: Optional[float] = None) -> None:
        """Stop the uploader, if there is one, and forget the
        configuration (shutdown and tests)."""
        with self._lock:
            old, self._uploader = self._uploader, None
            self._config = None
        if old is not None:
            old.stop(timeout)
