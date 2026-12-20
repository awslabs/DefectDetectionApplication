# Copyright 2025 Amazon Web Services, Inc.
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
"""The response that serves a clip (deployed-workflow-clip-playback
Requirements 4.1 to 4.6, 4.9, 4.10, 5.6, 7.8 and 11.1).

``parse_range`` by table and by Hypothesis (Property 2), and
``media_response`` through the test client and through a hand-driven ASGI
call, which is how an answer is abandoned half way (Property 6). The same
file runs under both generations of the web framework.
"""
import gc
import hashlib
import json
import logging
import os
import tempfile
import threading

import anyio
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

from workflow_engine.clips import media as clip_media
from workflow_engine.clips.media import (
    CHUNK_BYTES,
    MAX_ACTIVE_STREAMS,
    UNSATISFIABLE,
    active_streams,
    media_response,
    parse_range,
)
from workflow_engine.clips.store import ClipStore

WORKFLOW_ID = "wf-people"
CLIP_ID = "clip-1"


def publish(root, clip_id, media, workflow_id=WORKFLOW_ID):
    folder = os.path.join(str(root), workflow_id)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, clip_id + ".mp4"), "wb") as handle:
        handle.write(media)
    record = {
        "schema": "dda.clip.v1",
        "clipId": clip_id,
        "workflowId": workflow_id,
        "startTs": 1797026710000,
        "endTs": 1797026715000,
        "durationS": 5.0,
        "file": {
            "name": clip_id + ".mp4",
            "bytes": len(media),
            "sha256": hashlib.sha256(media).hexdigest(),
        },
        "title": 'A title with "quotes" that never reaches a header',
    }
    with open(os.path.join(folder, clip_id + ".json"), "w") as handle:
        json.dump(record, handle)
    return record


def open_clip_files(root):
    """The descriptors of this process that are open on something under
    ``root``."""
    found = []
    for name in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink("/proc/self/fd/" + name)
        except OSError:
            continue
        if target.startswith(str(root)):
            found.append(target)
    return found


def make_client(store):
    app = FastAPI()

    @app.get("/media/{workflow_id}/{clip_id}")
    def media(workflow_id: str, clip_id: str, request: Request, download: bool = False):
        response = media_response(
            workflow_id, clip_id, request.headers.get("range"),
            request.headers.get("if-range"), download=download, store=store)
        if response is None:
            raise HTTPException(status_code=404, detail="Clip not found")
        return response

    return TestClient(app)


def send_response(response, disconnect_after=None, fail_send_after=None, spec_version=None):
    """Send ``response`` as an ASGI server would, and return what was sent
    and the error the call ended with, if any.

    ``disconnect_after``: the client goes away once that many pieces of
    the body were sent, and the server reports it through ``receive``.
    ``fail_send_after``: the same, reported by ``send`` raising
    ``OSError``, which is what a server does from ASGI 2.4 on.
    """
    sent = []
    outcome = {}

    async def main():
        gone = anyio.Event()

        async def receive():
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            pieces = sum(1 for earlier in sent
                         if earlier["type"] == "http.response.body" and earlier.get("body"))
            if message["type"] == "http.response.body" and message.get("body"):
                if fail_send_after is not None and pieces >= fail_send_after:
                    raise OSError("the client went away")
                sent.append(message)
                if disconnect_after is not None and pieces + 1 >= disconnect_after:
                    gone.set()
                    await anyio.sleep(3600)  # until the response is cancelled
                return
            sent.append(message)

        scope = {"type": "http", "method": "GET", "path": "/", "headers": []}
        if spec_version is not None:
            scope["asgi"] = {"version": "3.0", "spec_version": spec_version}
        outcome["loop_thread"] = threading.get_ident()
        try:
            await response(scope, receive, send)
        except BaseException as error:  # noqa: BLE001 - reported to the test
            outcome["error"] = error

    anyio.run(main)
    body = b"".join(message.get("body", b"") for message in sent
                    if message["type"] == "http.response.body")
    start = next((message for message in sent
                  if message["type"] == "http.response.start"), None)
    return start, body, outcome


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "clips"
    path.mkdir()
    return path


@pytest.fixture
def store(root):
    return ClipStore(str(root))


@pytest.fixture
def media(root):
    data = os.urandom(3 * CHUNK_BYTES + 12345)
    publish(root, CLIP_ID, data)
    return data


@pytest.fixture
def client(store):
    with make_client(store) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def no_stream_slot_is_left_taken():
    gc.collect()
    assert active_streams() == 0
    yield
    gc.collect()
    assert active_streams() == 0


def get(client, clip_id=CLIP_ID, headers=None, **params):
    return client.get("/media/{0}/{1}".format(WORKFLOW_ID, clip_id),
                      headers=headers or {}, params=params)


class TestParseRange:
    @pytest.mark.parametrize("header, expected", [
        ("bytes=0-0", (0, 0)),
        ("bytes=0-99", (0, 99)),
        ("bytes=100-199", (100, 199)),
        ("bytes=999-999", (999, 999)),
        ("bytes=0-", (0, 999)),
        ("bytes=500-", (500, 999)),
        ("bytes=999-", (999, 999)),
        ("bytes=0-999", (0, 999)),
        ("bytes=0-1000", (0, 999)),          # a last byte past the end
        ("bytes=990-123456789012345678", (990, 999)),
        ("bytes=-1", (999, 999)),
        ("bytes=-100", (900, 999)),
        ("bytes=-1000", (0, 999)),
        ("bytes=-5000", (0, 999)),           # a suffix longer than the file
        ("bytes=0000-0009", (0, 9)),
    ])
    def test_one_range(self, header, expected):
        assert parse_range(header, 1000) == expected

    @pytest.mark.parametrize("header", [
        "bytes=1000-", "bytes=1000-1001", "bytes=5000-6000", "bytes=-0",
        "bytes=-000", "bytes=999999999999999999-",
    ])
    def test_unsatisfiable(self, header):
        assert parse_range(header, 1000) is UNSATISFIABLE

    @pytest.mark.parametrize("header", [
        None, "", "bytes", "bytes=", "bytes=-", "bytes=abc", "bytes=1-2-3",
        "bytes=0-1,5-6", "bytes=0-1, 5-6", "bytes=5-2", "bytes=1000-5",
        "items=0-5", "Bytes=0-5", "BYTES=0-5", "bytes =0-5", "bytes= 0-5",
        "bytes=0 -5", "bytes=0- 5", " bytes=0-5", "bytes=0-5 ", "bytes=0-5\n",
        "bytes=+1-5", "bytes=1e2-", "bytes=0x10-", "bytes=1.5-",
        "bytes=1234567890123456789-", "bytes=0-1234567890123456789",
        "bytes=-1234567890123456789", "bytes=\u0661-\u0665", "bytes=0\u20135",
        b"bytes=0-5", 5,
    ])
    def test_ignored(self, header):
        assert parse_range(header, 1000) is None

    def test_a_file_of_one_byte(self):
        assert parse_range("bytes=0-", 1) == (0, 0)
        assert parse_range("bytes=0-0", 1) == (0, 0)
        assert parse_range("bytes=-1", 1) == (0, 0)
        assert parse_range("bytes=-9", 1) == (0, 0)
        assert parse_range("bytes=1-", 1) is UNSATISFIABLE

    def test_an_empty_file_has_no_satisfiable_range(self):
        assert parse_range("bytes=0-", 0) is UNSATISFIABLE
        assert parse_range("bytes=-5", 0) is UNSATISFIABLE
        assert parse_range(None, 0) is None


_digits = st.text(alphabet="0123456789", max_size=20)
_headers = st.one_of(
    st.none(),
    st.text(max_size=30),
    st.builds("bytes={0}-{1}".format, _digits, _digits),
    st.builds("{0}={1}-{2}".format, st.sampled_from(["bytes", "Bytes", "items", ""]),
              _digits, _digits),
    st.builds("bytes={0}-{1},{2}-".format, _digits, _digits, _digits),
    st.builds("bytes={0}-{1}".format,
              st.integers(min_value=0, max_value=3000).map(str),
              st.one_of(st.just(""), st.integers(min_value=0, max_value=3000).map(str))),
    st.builds("bytes=-{0}".format, st.integers(min_value=0, max_value=3000).map(str)),
)


def _model(header, size):
    """RFC 9110 section 14.1.2 for one range, written out by cases."""
    if not isinstance(header, str) or not header.startswith("bytes="):
        return None
    spec = header[len("bytes="):]
    if spec.count("-") != 1:
        return None
    first, last = spec.split("-")
    for part in (first, last):
        if len(part) > 18 or any(ch not in "0123456789" for ch in part):
            return None
    if first == "" and last == "":
        return None
    if first == "":
        if int(last) == 0:
            return UNSATISFIABLE
        return (size - min(int(last), size), size - 1)
    if last != "" and int(last) < int(first):
        return None
    if int(first) >= size:
        return UNSATISFIABLE
    if last == "" or int(last) >= size:
        return (int(first), size - 1)
    return (int(first), int(last))


class TestRangeArithmetic:
    """**Feature: deployed-workflow-clip-playback, Property 2: Range
    arithmetic**

    For any size of at least 1 and any header string, ``parse_range``
    returns ``None``, ``UNSATISFIABLE`` or a pair with
    ``0 <= first <= last < size``. For any way of cutting ``0..size-1``
    into consecutive ranges, the bodies of the answers joined equal the
    file.

    **Validates: Requirements 4.2, 4.3, 4.4**
    """

    @settings(deadline=None)
    @given(header=_headers, size=st.integers(min_value=1, max_value=4000))
    def test_any_header(self, header, size):
        result = parse_range(header, size)
        if result is not None and result is not UNSATISFIABLE:
            first, last = result
            assert 0 <= first <= last < size
        assert result == _model(header, size)

    @settings(deadline=None)
    @given(data=st.data())
    def test_the_parts_joined_equal_the_file(self, data):
        size = data.draw(st.integers(min_value=1, max_value=3 * CHUNK_BYTES), label="size")
        cuts = sorted(data.draw(
            st.sets(st.integers(min_value=1, max_value=size - 1), max_size=6)
            if size > 1 else st.just(set()), label="cuts"))
        with tempfile.TemporaryDirectory() as base:
            content = os.urandom(size)
            publish(base, CLIP_ID, content)
            with make_client(ClipStore(base)) as test_client:
                parts = []
                bounds = [0] + cuts + [size]
                for index, (first, after) in enumerate(zip(bounds, bounds[1:])):
                    open_ended = index == len(bounds) - 2 and data.draw(
                        st.booleans(), label="open ended")
                    header = "bytes={0}-{1}".format(first, "" if open_ended else after - 1)
                    response = get(test_client, headers={"Range": header})
                    assert response.status_code == 206
                    assert response.headers["content-range"] == "bytes {0}-{1}/{2}".format(
                        first, after - 1, size)
                    assert int(response.headers["content-length"]) == after - first
                    assert len(response.content) == after - first
                    parts.append(response.content)
                assert b"".join(parts) == content
            assert open_clip_files(base) == []


class TestWholeFile:
    def test_headers_and_bytes(self, client, media, root):
        response = get(client)
        assert response.status_code == 200
        assert response.content == media
        headers = response.headers
        assert headers["content-type"] == "video/mp4"
        assert int(headers["content-length"]) == len(media)
        assert headers["accept-ranges"] == "bytes"
        assert headers["cache-control"] == "private, no-store"
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["content-disposition"] == "inline"
        assert "content-range" not in headers
        etag = headers["etag"]
        assert etag.startswith('"') and etag.endswith('"') and not etag.startswith("W/")
        status = os.stat(os.path.join(str(root), WORKFLOW_ID, CLIP_ID + ".mp4"))
        assert etag == '"{0:x}-{1:x}"'.format(status.st_mtime_ns, status.st_size)

    def test_a_whole_read_has_the_sha256_of_the_record(self, client, media, store):
        (clip,) = store.view(WORKFLOW_ID).clips
        response = get(client)
        assert hashlib.sha256(response.content).hexdigest() == clip.record["file"]["sha256"]

    def test_the_type_is_video_whatever_the_file_holds(self, client, root):
        publish(root, "page", b"<html><script>alert(1)</script></html>")
        response = get(client, "page")
        assert response.status_code == 200
        assert response.headers["content-type"] == "video/mp4"
        assert response.headers["x-content-type-options"] == "nosniff"

    def test_download(self, client, media):
        response = get(client, download="true")
        assert response.status_code == 200
        assert response.headers["content-disposition"] == 'attachment; filename="clip-1.mp4"'
        assert response.content == media
        ranged = get(client, headers={"Range": "bytes=0-9"}, download="true")
        assert ranged.status_code == 206
        assert ranged.headers["content-disposition"] == 'attachment; filename="clip-1.mp4"'

    def test_what_is_not_published_has_no_response(self, store, media, root):
        assert media_response(WORKFLOW_ID, "unknown", None, None, store=store) is None
        assert media_response("wf-other", CLIP_ID, None, None, store=store) is None
        for clip_id in ("..", "../" + WORKFLOW_ID + "/" + CLIP_ID, "clip-1.mp4", "", "a/b", "c\x00"):
            assert media_response(WORKFLOW_ID, clip_id, None, None, store=store) is None
        with open(os.path.join(str(root), WORKFLOW_ID, CLIP_ID + ".mp4"), "ab") as handle:
            handle.write(b"one byte more than the record states")
        assert media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store) is None
        assert open_clip_files(root) == []

    def test_a_store_that_fails_gives_no_response(self, caplog):
        class FailingStore:
            def open_media(self, workflow_id, clip_id):
                raise RuntimeError("the disk is on fire")

        with caplog.at_level(logging.ERROR, logger=clip_media.__name__):
            assert media_response(WORKFLOW_ID, CLIP_ID, None, None, store=FailingStore()) is None
        assert len(caplog.records) == 1

    def test_the_process_wide_store_is_the_default(self, root, media):
        from workflow_engine.clips import store as clip_store

        try:
            clip_store.set_store(ClipStore(str(root)))
            response = media_response(WORKFLOW_ID, CLIP_ID, "bytes=0-0", None)
            assert response.status_code == 206
        finally:
            clip_store.set_store(None)
        del response


class TestRanges:
    @pytest.mark.parametrize("header, first, last", [
        ("bytes=0-0", 0, 0),
        ("bytes=0-99", 0, 99),
        ("bytes=100-199", 100, 199),
        ("bytes=262143-262145", 262143, 262145),   # across two pieces
        ("bytes=1000-", 1000, None),
        ("bytes=-100", -100, None),
        ("bytes=-99999999", 0, None),
        ("bytes=0-99999999", 0, None),
    ])
    def test_one_range(self, client, media, header, first, last):
        size = len(media)
        expected = media[first:] if last is None else media[first:last + 1]
        start = first if first >= 0 else size + first
        response = get(client, headers={"Range": header})
        assert response.status_code == 206
        assert response.content == expected
        assert response.headers["content-range"] == "bytes {0}-{1}/{2}".format(
            start, start + len(expected) - 1, size)
        assert int(response.headers["content-length"]) == len(expected)
        assert response.headers["content-type"] == "video/mp4"
        assert response.headers["accept-ranges"] == "bytes"
        assert response.headers["cache-control"] == "private, no-store"
        assert response.headers["x-content-type-options"] == "nosniff"

    def test_the_last_byte(self, client, media):
        size = len(media)
        response = get(client, headers={"Range": "bytes={0}-".format(size - 1)})
        assert response.status_code == 206
        assert response.content == media[-1:]
        assert response.headers["content-range"] == "bytes {0}-{0}/{1}".format(size - 1, size)

    @pytest.mark.parametrize("header", ["bytes={size}-", "bytes={beyond}-{further}", "bytes=-0"])
    def test_unsatisfiable(self, client, media, root, header):
        size = len(media)
        response = get(client, headers={
            "Range": header.format(size=size, beyond=size + 10, further=size + 20)})
        assert response.status_code == 416
        assert response.headers["content-range"] == "bytes */{0}".format(size)
        assert response.content == b""
        assert response.headers["accept-ranges"] == "bytes"
        assert open_clip_files(root) == []

    @pytest.mark.parametrize("header", [
        "bytes=0-1,5-6", "items=0-5", "bytes=abc", "bytes=5-2", "bytes=-",
        "bytes=1-2-3", "Bytes=0-5", "bytes=0 -5", "bytes=1234567890123456789-",
    ])
    def test_a_header_that_is_ignored_gets_the_whole_file(self, client, media, header):
        response = get(client, headers={"Range": header})
        assert response.status_code == 200
        assert response.content == media
        assert "content-range" not in response.headers

    def test_if_range(self, client, media):
        etag = get(client, headers={"Range": "bytes=0-0"}).headers["etag"]
        same = get(client, headers={"Range": "bytes=10-19", "If-Range": etag})
        assert same.status_code == 206 and same.content == media[10:20]
        for condition in ('"0-0"', "W/" + etag, etag.strip('"'),
                          "Wed, 21 Oct 2026 07:28:00 GMT", ""):
            other = get(client, headers={"Range": "bytes=10-19", "If-Range": condition})
            assert other.status_code == 200, condition
            assert other.content == media
            assert "content-range" not in other.headers
        alone = get(client, headers={"If-Range": etag})
        assert alone.status_code == 200 and alone.content == media

    def test_if_range_does_not_make_an_unsatisfiable_range_whole_when_it_matches(
            self, client, media):
        etag = get(client, headers={"Range": "bytes=0-0"}).headers["etag"]
        size = len(media)
        response = get(client, headers={"Range": "bytes={0}-".format(size), "If-Range": etag})
        assert response.status_code == 416
        stale = get(client, headers={"Range": "bytes={0}-".format(size), "If-Range": '"old"'})
        assert stale.status_code == 200 and stale.content == media


class TestReading:
    def test_pieces_of_at_most_256_kib_read_on_worker_threads(self, store, media, monkeypatch):
        reads = []
        real_pread = os.pread

        def recording_pread(fd, length, offset):
            reads.append((length, offset, threading.get_ident()))
            return real_pread(fd, length, offset)

        monkeypatch.setattr(os, "pread", recording_pread)
        response = media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store)
        start, body, outcome = send_response(response)
        assert "error" not in outcome
        assert start["status"] == 200 and body == media
        assert [length for length, _offset, _thread in reads] == [
            CHUNK_BYTES, CHUNK_BYTES, CHUNK_BYTES, 12345]
        assert [offset for _length, offset, _thread in reads] == [
            0, CHUNK_BYTES, 2 * CHUNK_BYTES, 3 * CHUNK_BYTES]
        assert all(thread != outcome["loop_thread"] for _l, _o, thread in reads)

    def test_a_range_reads_only_its_bytes(self, store, media, monkeypatch):
        reads = []
        real_pread = os.pread

        def recording_pread(fd, length, offset):
            reads.append((length, offset))
            return real_pread(fd, length, offset)

        monkeypatch.setattr(os, "pread", recording_pread)
        response = media_response(WORKFLOW_ID, CLIP_ID, "bytes=1000-1999", None, store=store)
        _start, body, _outcome = send_response(response)
        assert body == media[1000:2000]
        assert reads == [(1000, 1000)]

    def test_the_file_is_closed_when_the_answer_is_complete(self, store, media, root):
        response = media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store)
        assert len(open_clip_files(root)) == 1
        assert active_streams() == 1
        send_response(response)
        assert open_clip_files(root) == []
        assert active_streams() == 0

    def test_a_clip_removed_while_it_is_sent_is_sent_to_its_end(self, store, media, root):
        """Requirement 7.8."""
        (clip,) = store.view(WORKFLOW_ID).clips
        response = media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store)
        store.remove_clip(WORKFLOW_ID, clip)
        assert os.listdir(os.path.join(str(root), WORKFLOW_ID)) == []
        start, body, outcome = send_response(response)
        assert "error" not in outcome
        assert start["status"] == 200 and body == media
        assert media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store) is None
        assert open_clip_files(root) == []

    def test_a_file_that_shrinks_ends_the_answer_early(self, store, media, root, caplog):
        response = media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store)
        os.truncate(os.path.join(str(root), WORKFLOW_ID, CLIP_ID + ".mp4"), CHUNK_BYTES + 5)
        with caplog.at_level(logging.WARNING, logger=clip_media.__name__):
            start, body, _outcome = send_response(response)
        headers = dict(start["headers"])
        assert int(headers[b"content-length"]) == len(media)
        assert body == media[:CHUNK_BYTES + 5]
        assert [record.getMessage() for record in caplog.records] == [
            "Clip clip-1 of workflow 'wf-people' ends at byte {0}, before the end "
            "of the answer".format(CHUNK_BYTES + 5)]
        assert open_clip_files(root) == []

    def test_a_read_error_ends_the_answer_early(self, store, media, root, monkeypatch, caplog):
        real_pread = os.pread

        def failing_pread(fd, length, offset):
            if offset >= CHUNK_BYTES:
                raise OSError(5, "Input/output error")
            return real_pread(fd, length, offset)

        monkeypatch.setattr(os, "pread", failing_pread)
        response = media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store)
        with caplog.at_level(logging.WARNING, logger=clip_media.__name__):
            _start, body, _outcome = send_response(response)
        assert body == media[:CHUNK_BYTES]
        assert len(caplog.records) == 1
        assert "could not be read at byte {0}".format(CHUNK_BYTES) in caplog.records[0].getMessage()
        assert open_clip_files(root) == []


class TestAbandonedAnswers:
    """Requirement 4.9."""

    @pytest.mark.parametrize("spec_version", [None, "2.3"])
    def test_a_client_that_disconnects_stops_the_reading(
            self, store, media, root, monkeypatch, spec_version):
        reads = []
        real_pread = os.pread

        def recording_pread(fd, length, offset):
            reads.append(offset)
            return real_pread(fd, length, offset)

        monkeypatch.setattr(os, "pread", recording_pread)
        response = media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store)
        _start, body, _outcome = send_response(
            response, disconnect_after=1, spec_version=spec_version)
        assert body == media[:CHUNK_BYTES]
        assert len(reads) <= 2
        assert open_clip_files(root) == []
        assert active_streams() == 0

    def test_a_send_that_fails_stops_the_reading(self, store, media, root, monkeypatch):
        reads = []
        real_pread = os.pread

        def recording_pread(fd, length, offset):
            reads.append(offset)
            return real_pread(fd, length, offset)

        monkeypatch.setattr(os, "pread", recording_pread)
        response = media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store)
        _start, body, outcome = send_response(response, fail_send_after=1, spec_version="2.4")
        assert "error" in outcome
        assert body == media[:CHUNK_BYTES]
        assert len(reads) <= 2
        assert open_clip_files(root) == []
        assert active_streams() == 0

    def test_a_response_that_is_never_sent_is_cleaned_up(self, store, media, root):
        response = media_response(WORKFLOW_ID, CLIP_ID, "bytes=0-99", None, store=store)
        assert len(open_clip_files(root)) == 1
        assert active_streams() == 1
        del response
        gc.collect()
        assert open_clip_files(root) == []
        assert active_streams() == 0

    def test_forty_abandoned_reads_leave_no_file_open(self, store, media, root):
        send_response(media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store))
        before = len(os.listdir("/proc/self/fd"))
        for attempt in range(40):
            response = media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store)
            if attempt % 2:
                send_response(response, disconnect_after=1)
            else:
                send_response(response, fail_send_after=1, spec_version="2.4")
            del response
        gc.collect()
        assert open_clip_files(root) == []
        assert active_streams() == 0
        assert len(os.listdir("/proc/self/fd")) <= before

    def test_the_release_happens_once(self, store, media, root):
        response = media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store)
        other = media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store)
        assert active_streams() == 2
        send_response(response)
        assert active_streams() == 1
        del response            # the finalizer runs after the answer released
        gc.collect()
        assert active_streams() == 1
        assert len(open_clip_files(root)) == 1
        del other
        gc.collect()
        assert active_streams() == 0


class TestStreamSlots:
    """Requirement 4.10."""

    def test_the_seventeenth_answer_is_refused(self, store, media, root, caplog):
        held = [media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store)
                for _ in range(MAX_ACTIVE_STREAMS)]
        assert all(response.status_code == 200 for response in held)
        assert active_streams() == MAX_ACTIVE_STREAMS == 16
        clip_media._busy_warned_at = None
        with caplog.at_level(logging.WARNING, logger=clip_media.__name__):
            refused = media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store)
            again = media_response(WORKFLOW_ID, CLIP_ID, "bytes=0-9", None, store=store)
        assert refused.status_code == again.status_code == 503
        assert refused.headers["retry-after"] == "2"
        assert json.loads(refused.body)["message"]
        assert len(caplog.records) == 1  # at most once a minute
        assert len(open_clip_files(root)) == MAX_ACTIVE_STREAMS
        assert active_streams() == MAX_ACTIVE_STREAMS
        # An unsatisfiable range takes no slot and is answered as always.
        outside = media_response(
            WORKFLOW_ID, CLIP_ID, "bytes={0}-".format(len(media)), None, store=store)
        assert outside.status_code == 416
        # One answer ends, and the next request is served.
        send_response(held.pop())
        served = media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store)
        assert served.status_code == 200
        del served
        del held[:]
        gc.collect()
        assert active_streams() == 0
        assert open_clip_files(root) == []

    def test_the_refusal_through_the_route(self, client, store, media):
        held = [media_response(WORKFLOW_ID, CLIP_ID, None, None, store=store)
                for _ in range(MAX_ACTIVE_STREAMS)]
        response = get(client)
        assert response.status_code == 503
        assert response.headers["retry-after"] == "2"
        assert response.json()["message"]
        del held[:]
        gc.collect()
        assert get(client).status_code == 200


_actions = st.lists(
    st.tuples(
        st.sampled_from(["complete", "disconnect", "send_fails", "never_sent",
                         "unsatisfiable", "not_published"]),
        st.sampled_from([None, "bytes=0-", "bytes=100-299999", "bytes=-5", "bytes=5-2"]),
        st.integers(min_value=0, max_value=3),
    ),
    max_size=8,
)


class TestNothingLeaks:
    """**Feature: deployed-workflow-clip-playback, Property 6: Nothing
    leaks**

    For any sequence of answers that complete, are abandoned by the client
    or are never started, the number of open descriptors and of taken
    stream slots returns to its value before the sequence.

    **Validates: Requirements 4.9, 4.10**
    """

    @settings(deadline=None)
    @given(actions=_actions)
    def test_any_sequence_of_answers(self, actions):
        with tempfile.TemporaryDirectory() as base:
            content = os.urandom(2 * CHUNK_BYTES + 77)
            publish(base, CLIP_ID, content)
            store = ClipStore(base)
            kept = []
            for action, range_header, pieces in actions:
                if action == "not_published":
                    assert media_response(WORKFLOW_ID, "absent", range_header, None, store=store) is None
                    continue
                if action == "unsatisfiable":
                    range_header = "bytes={0}-".format(len(content))
                response = media_response(WORKFLOW_ID, CLIP_ID, range_header, None, store=store)
                if action == "unsatisfiable":
                    assert response.status_code == 416
                elif action == "complete":
                    send_response(response)
                elif action == "disconnect":
                    send_response(response, disconnect_after=pieces)
                elif action == "send_fails":
                    send_response(response, fail_send_after=pieces, spec_version="2.4")
                else:
                    kept.append(response)
                del response
            del kept[:]
            gc.collect()
            assert open_clip_files(base) == []
            assert active_streams() == 0
