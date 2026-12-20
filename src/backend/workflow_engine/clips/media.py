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
"""The response that serves one clip, with HTTP byte ranges
(deployed-workflow-clip-playback Requirements 4, 5.6 and 11.1; design 4.2).

A browser seeks in a video by asking for a part of the file, so a clip is
only playable through a route that answers ``Range`` requests. The
framework's file response does that in its newer versions only, and
LocalServer images carry two generations of it. The ranges are therefore
handled here, once, on ``StreamingResponse``, which both generations have
and which stops the body when the client goes away.

:func:`media_response` returns

- ``None`` when the clip is not published (the route answers 404),
- 200 with the whole file, or 206 with one range,
- 416 for a range that lies outside the file,
- 503 with ``Retry-After`` while :data:`MAX_ACTIVE_STREAMS` answers are
  being sent.

416 and 503 are returned, not raised: the application's handler for
``HTTPException`` drops an exception's headers.

The file is read with ``os.pread`` on a worker thread, one piece of at
most :data:`CHUNK_BYTES` at a time, so the event loop never waits for the
disk and an answer holds one piece in memory. The descriptor and the
stream slot are given back exactly once: when the response has been sent
or abandoned, or when a response that was never sent is dropped.
"""
import logging
import os
import re
import threading
import time
import weakref
from typing import AsyncIterator, Optional

import anyio
from starlette.responses import JSONResponse, Response, StreamingResponse

from workflow_engine.clips import store as clip_store

logger = logging.getLogger(__name__)

MEDIA_TYPE = "video/mp4"
CHUNK_BYTES = 262144
MAX_ACTIVE_STREAMS = 16
UNSATISFIABLE = object()

#: Clips show people: keep them out of a browser's disk cache.
CACHE_CONTROL = "private, no-store"
RETRY_AFTER_S = 2
#: A refused answer is reported at most this often.
BUSY_WARNING_INTERVAL_S = 60.0

# One range, in bytes, each number of 1 to 18 digits, no space, no comma.
_RANGE = re.compile(r"bytes=([0-9]{0,18})-([0-9]{0,18})")

_slots_lock = threading.Lock()
_slots_in_use = 0
_busy_warned_at: Optional[float] = None


def parse_range(header: Optional[str], size: int):
    """What a ``Range`` header asks of a file of ``size`` bytes: ``None``
    for the whole file, :data:`UNSATISFIABLE`, or ``(first, last)``,
    inclusive, with ``0 <= first <= last < size``.

    Exactly ``bytes=<first>-<last>``, ``bytes=<first>-`` and
    ``bytes=-<length>`` are understood. A header that is absent, names
    another unit or several ranges, is malformed, or has a ``<last>``
    below its ``<first>`` is ignored, which RFC 9110 section 14.2 allows.
    """
    if not isinstance(header, str):
        return None
    match = _RANGE.fullmatch(header)
    if match is None:
        return None
    first, last = match.group(1), match.group(2)
    if not first:
        if not last:
            return None
        length = int(last)
        if length == 0 or size < 1:
            return UNSATISFIABLE
        return (max(0, size - length), size - 1)
    start = int(first)
    if last and int(last) < start:
        return None
    if start >= size:
        return UNSATISFIABLE
    return (start, min(int(last), size - 1) if last else size - 1)


def active_streams() -> int:
    """How many clip answers are being sent."""
    with _slots_lock:
        return _slots_in_use


def _take_slot() -> bool:
    global _slots_in_use
    with _slots_lock:
        if _slots_in_use >= MAX_ACTIVE_STREAMS:
            return False
        _slots_in_use += 1
        return True


def _give_slot() -> None:
    global _slots_in_use
    with _slots_lock:
        if _slots_in_use > 0:
            _slots_in_use -= 1


def _warn_busy() -> None:
    global _busy_warned_at
    now = time.monotonic()
    with _slots_lock:
        if _busy_warned_at is not None \
                and now - _busy_warned_at < BUSY_WARNING_INTERVAL_S:
            return
        _busy_warned_at = now
    logger.warning(
        "%d clip answers are being sent; a further request was answered "
        "503 with Retry-After", MAX_ACTIVE_STREAMS)


class _Lease:
    """An open media file and its stream slot. Both are given back by
    :meth:`release`, once, however often it is called."""

    def __init__(self, fd: int) -> None:
        self._fd = fd
        self._lock = threading.Lock()
        self._released = False

    def read(self, length: int, offset: int) -> Optional[bytes]:
        """``length`` bytes at ``offset``, or ``None`` after the release.
        ``pread`` keeps no file position. The lock keeps the descriptor
        from being closed, and its number reused, under a read."""
        with self._lock:
            if self._released:
                return None
            return os.pread(self._fd, length, offset)

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
            fd, self._fd = self._fd, -1
        try:
            os.close(fd)
        except OSError:
            logger.debug("Closing a clip file failed", exc_info=True)
        _give_slot()


async def _pieces(
    lease: _Lease, first: int, length: int, workflow_id: str, clip_id: str
) -> AsyncIterator[bytes]:
    """The bytes ``first`` to ``first + length - 1`` of the leased file,
    in pieces of at most :data:`CHUNK_BYTES`, each read on a worker
    thread. Ends early when the file cannot be read to the end; the
    server then finds the body shorter than ``Content-Length`` and closes
    the connection."""
    offset, remaining = first, length
    while remaining > 0:
        try:
            piece = await anyio.to_thread.run_sync(
                lease.read, min(CHUNK_BYTES, remaining), offset)
        except OSError as error:
            logger.warning(
                "Clip %s of workflow %r could not be read at byte %d: %s",
                clip_id, workflow_id, offset, error)
            return
        if piece is None:
            return  # the answer has ended and the file is closed
        if not piece:
            # The file shrank, which the publishing contract forbids.
            logger.warning(
                "Clip %s of workflow %r ends at byte %d, before the end of "
                "the answer", clip_id, workflow_id, offset)
            return
        offset += len(piece)
        remaining -= len(piece)
        yield piece


class _ClipStream(StreamingResponse):
    """A streaming response that owns a lease and releases it when the
    response has been sent or abandoned, and also when the response
    object is dropped without ever being called."""

    def __init__(self, lease: _Lease, first: int, length: int, status_code: int,
                 headers: dict, workflow_id: str, clip_id: str) -> None:
        self._lease = lease
        super().__init__(
            _pieces(lease, first, length, workflow_id, clip_id),
            status_code=status_code, headers=headers, media_type=MEDIA_TYPE)
        # The generator above holds the lease and not this object, so the
        # finalizer runs as soon as the last reference to the response goes.
        weakref.finalize(self, lease.release)

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._lease.release()


def media_response(
    workflow_id: str,
    clip_id: str,
    range_header: Optional[str],
    if_range: Optional[str],
    download: bool = False,
    store: Optional[clip_store.ClipStore] = None,
) -> Optional[Response]:
    """The answer for the media of one clip, or ``None`` when the
    workflow has no published clip of that id.

    ``workflow_id`` comes from the registration's database row and
    ``clip_id`` from the request; the store validates both and opens the
    file. No value of the clip's record reaches a header: the file name of
    a download is the validated clip id.
    """
    if store is None:
        store = clip_store.get_store()
    try:
        opened = store.open_media(workflow_id, clip_id)
    except Exception:  # noqa: BLE001 - a failing store is a 404, never a 500
        logger.exception(
            "The clip folder could not be read for a clip of workflow %r",
            workflow_id)
        return None
    if opened is None:
        return None
    fd = opened.fd
    try:
        size = opened.size
        headers = {
            "Accept-Ranges": "bytes",
            "ETag": opened.etag,
            "Cache-Control": CACHE_CONTROL,
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": (
                'attachment; filename="{0}{1}"'.format(
                    clip_id, clip_store.MEDIA_SUFFIX)
                if download else "inline"),
        }
        wanted = parse_range(range_header, size)
        if wanted is not None and if_range is not None and if_range != opened.etag:
            # The client's part is of another version of the file (or the
            # condition is a date, which no entity tag equals): the whole file.
            wanted = None
        if wanted is UNSATISFIABLE:
            headers["Content-Range"] = "bytes */{0}".format(size)
            return Response(status_code=416, headers=headers)
        if not _take_slot():
            _warn_busy()
            return JSONResponse(
                {"message": "Too many clips are being played from this "
                            "device. Try again in a moment."},
                status_code=503,
                headers={"Retry-After": str(RETRY_AFTER_S),
                         "Cache-Control": CACHE_CONTROL})
        lease = _Lease(fd)
        fd = -1  # the lease owns the descriptor and the slot from here
        try:
            if wanted is None:
                first, length, status_code = 0, size, 200
            else:
                first, last = wanted
                length, status_code = last - first + 1, 206
                headers["Content-Range"] = "bytes {0}-{1}/{2}".format(
                    first, last, size)
            headers["Content-Length"] = str(length)
            return _ClipStream(
                lease, first, length, status_code, headers, workflow_id, clip_id)
        except BaseException:
            lease.release()
            raise
    finally:
        if fd >= 0:
            os.close(fd)
