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
"""The attempts of a weights download (llamacpp-engine-support).

``ensure_files`` over a temporary store, with a scripted source, an
injected clock and injected waits. Nothing is requested outside the test's
process and no test waits.

* What ends an attempt and is repeated after 30, 120 and 480 s: 120 s
  without data, a network error, an answer that ends early, a 408, a 429
  and a 5xx. Four failed attempts fail the load with the last error and
  keep the partial file, from which a later load goes on.
* What fails the load at once: any other status, a 404 among them, a
  redirect that was not followed, and an answer with more bytes than are
  registered, which also removes the partial file.
* What starts a download again from byte 0, once and within the same
  attempt: a 416, and a 206 whose ``Content-Range`` does not fit the
  request.
* A digest that differs: after a full download the load fails with both
  digests, and a partial file from before is downloaded once more.
* Too little free space refuses before any request, and a disk that fills
  during a download fails the load and keeps the partial file.
* The source of a device follows a redirect only to an ``https`` URL.
* A cancelled load ends in the pause, between two blocks and in a hash,
  and leaves the store as it is.
* What a download reports as its progress.

Runs under ``--noconftest`` and needs pytest and Requests.

**Validates: Requirements 6.2, 6.3, 6.4, 6.6, 6.7, 6.10, 17.3**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_weights_attempts.py \
        -q -p no:cacheprovider --noconftest
"""
import errno
import hashlib
import json
import logging
import os
import re
import threading
import time

import pytest
import requests

from llamacpp_runtime import weights
from llamacpp_runtime.repository import parse_document

MODEL = "model-a"
REPO = "org/model-a"
REVISION = "a" * 40
NAMES = ("model-a.gguf", "mmproj-model-a.gguf")
URL = "https://huggingface.co/org/model-a/resolve/" + REVISION + "/"

#: The bytes of the model file, each of them another, and as many others.
CONTENT = bytes(range(40))
OTHER = bytes(range(100, 140))
PROJECTOR = bytes(range(200, 207))
GIB = 2 ** 30


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def specification(*contents):
    """The validated ``model.json`` of a model with these files: the model
    file and, with a second content, its projector."""
    files = [{"role": role, "path": name, "size": len(content),
              "sha256": sha256(content)}
             for role, name, content in zip(
                 ("model", "mmproj"), NAMES, contents)]
    return parse_document({
        "schema_version": 1, "engine": "llamacpp", "model_name": MODEL,
        "source": {"huggingface_repo": REPO, "revision": REVISION,
                   "files": files},
        "engine_configuration": {
            "ctx_size": 4096, "image_min_tokens": 1024,
            "image_max_tokens": None, "cache_ram_mib": 0,
            "target_gpu_memory_mib": None},
    }, MODEL)


class Clock:
    """A clock that a test moves."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Store:
    """A temporary weights store, and what one call of the weights step
    gets besides its source: recorded waits, a clock that stands still
    unless the test moves it, and room enough."""

    def __init__(self, root):
        self.path = str(root / "weights")
        self.directory = os.path.join(self.path, "org--model-a", REVISION)
        self.model = os.path.join(self.directory, NAMES[0])
        self.projector = os.path.join(self.directory, NAMES[1])
        self.part = self.model + ".part"
        self.waits = []
        self.progress = []
        self.clock = Clock()
        self.cancel = threading.Event()
        self.free = 2 ** 40
        self.asked_for_space = []

    def ensure(self, spec, source, wait=None):
        def pause(seconds, cancel):
            assert cancel is self.cancel
            self.waits.append(seconds)

        def free_space(path):
            self.asked_for_space.append(path)
            return self.free

        return weights.ensure_files(
            spec, self.path,
            lambda downloaded, total: self.progress.append(
                (downloaded, total)),
            self.cancel, source=source, wait=wait or pause,
            clock=self.clock, free_space=free_space)

    def write(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(data)

    @staticmethod
    def read(path):
        with open(path, "rb") as handle:
            return handle.read()

    def names(self):
        """The names in the model's directory of the store."""
        return sorted(os.listdir(self.directory))


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


# ---------------------------------------------------------------------------
# A scripted source
# ---------------------------------------------------------------------------


class Source:
    """An in-process source. Each request gets the next of ``answers``,
    and the last of them again once they are used up. An answer is a
    function of the request's URL and headers that returns a status, the
    headers and the body, or raises. ``requests`` are the ``Range`` headers
    of the requests, ``None`` for a request without one."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []
        self.urls = []

    def __call__(self, url, headers):
        assert set(headers) <= {"Range"}
        self.urls.append(url)
        self.requests.append(headers.get("Range"))
        answer = (self.answers.pop(0) if len(self.answers) > 1
                  else self.answers[0])
        return answer(url, headers)


def first_byte(headers):
    if "Range" not in headers:
        return None
    return int(re.fullmatch(r"bytes=([0-9]+)-", headers["Range"]).group(1))


def blocks_of(data, size=8):
    return [data[start:start + size] for start in range(0, len(data), size)]


def serving(content, block=8, more=b""):
    """An answer of a source that serves ranges: the bytes of ``content``
    from the requested byte on, and ``more`` after them."""
    def answer(url, headers):
        first = first_byte(headers)
        if first is None:
            return 200, {}, iter(blocks_of(content + more, block))
        return 206, {"Content-Range": "bytes {0}-{1}/{2}".format(
            first, len(content) - 1, len(content))}, iter(
                blocks_of(content[first:] + more, block))
    return answer


def answering(status, headers=None):
    """An answer with this status and no body."""
    return lambda url, request_headers: (status, headers or {}, iter(()))


def raising(error):
    """A request that fails before it is answered."""
    def answer(url, headers):
        raise error
    return answer


def breaking(content, count, error):
    """An answer that sends ``count`` bytes from the requested byte on, and
    then fails as a connection does that is reset."""
    def answer(url, headers):
        first = first_byte(headers) or 0

        def body():
            yield content[first:first + count]
            raise error

        return (200 if first == 0 else 206), {
            "Content-Range": "bytes {0}-{1}/{2}".format(
                first, len(content) - 1, len(content))}, body()
    return answer


# ---------------------------------------------------------------------------
# The limits
# ---------------------------------------------------------------------------


def test_the_limits_have_the_values_of_the_design():
    assert weights.DOWNLOAD_URL == (
        "https://huggingface.co/{repo}/resolve/{revision}/{path}")
    assert (weights.PART_SUFFIX, weights.MARKER_SUFFIX) == (
        ".part", ".dda-verified.json")
    assert (weights.DIRECTORY_MODE, weights.FILE_MODE) == (0o755, 0o644)
    assert weights.HASH_BLOCK_BYTES == 8 * 2 ** 20
    assert (weights.CONNECT_TIMEOUT_S, weights.NO_DATA_TIMEOUT_S) == (
        10.0, 120.0)
    assert weights.RETRY_BACKOFF_SECONDS == (30, 120, 480)
    assert weights.RETRYABLE_STATUSES == (408, 429)
    assert weights.FREE_SPACE_MARGIN_BYTES == 2 * GIB
    assert weights.MAX_REDIRECTS == 30


# ---------------------------------------------------------------------------
# Attempts that are repeated
# ---------------------------------------------------------------------------


def test_an_attempt_ends_after_120_s_without_data(store):
    def stalling(url, headers):
        def body():
            yield CONTENT[:8]
            store.clock.advance(120.0)
            # Too late: the attempt has ended, and this is not written.
            yield CONTENT[8:16]
            yield CONTENT[16:]

        return 200, {}, body()

    source = Source(stalling, serving(CONTENT))

    assert store.ensure(specification(CONTENT), source) == store.directory

    # The second attempt asks for what the first did not bring.
    assert source.requests == [None, "bytes=8-"]
    assert store.waits == [30]
    assert store.read(store.model) == CONTENT


def test_data_that_arrives_within_120_s_keeps_the_attempt(store):
    def slow(url, headers):
        def body():
            for block in blocks_of(CONTENT):
                store.clock.advance(119.9)
                yield block
                # A block without a byte is no data.
                yield b""

        return 200, {}, body()

    source = Source(slow)

    assert store.ensure(specification(CONTENT), source) == store.directory

    assert source.requests == [None]
    assert store.waits == []


def test_a_block_without_a_byte_is_no_data(store):
    """Three empty blocks, 40 s apart: 120 s have passed without a byte
    when the third comes, and the attempt ends there."""
    def idle(url, headers):
        def body():
            yield CONTENT[:8]
            for _ in range(3):
                store.clock.advance(40.0)
                yield b""
            # Too late: the attempt has ended, and this is not written.
            yield CONTENT[8:]

        return 200, {}, body()

    source = Source(idle, serving(CONTENT))

    assert store.ensure(specification(CONTENT), source) == store.directory

    assert source.requests == [None, "bytes=8-"]
    assert store.waits == [30]


def test_four_failed_attempts_fail_with_the_last_error_and_keep_the_part(
        store):
    """Each attempt brings five bytes before its connection is reset. The
    partial file grows with each of them and stays."""
    source = Source(*[
        breaking(CONTENT, 5, requests.ConnectionError(
            "connection reset, attempt {0}".format(attempt)))
        for attempt in (1, 2, 3, 4)])

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), source)

    reason = str(raised.value)
    assert reason.startswith(
        "the file {0} could not be downloaded from {1}model-a.gguf in 4 "
        "attempts; the last error: ".format(store.model, URL))
    assert "connection reset, attempt 4" in reason
    assert "attempt 3" not in reason
    assert source.requests == [None, "bytes=5-", "bytes=10-", "bytes=15-"]
    assert store.waits == [30, 120, 480]
    assert store.names() == ["model-a.gguf.part"]
    assert store.read(store.part) == CONTENT[:20]

    # A later load goes on from the partial file.
    later = Source(serving(CONTENT))
    assert store.ensure(specification(CONTENT), later) == store.directory
    assert later.requests == ["bytes=20-"]
    assert store.read(store.model) == CONTENT
    assert store.names() == ["model-a.gguf", "model-a.gguf.dda-verified.json"]


def test_a_408_and_a_429_are_failed_attempts_on_the_schedule(store):
    store.write(store.part, CONTENT[:10])
    source = Source(answering(408), answering(429), answering(429),
                    serving(CONTENT))

    assert store.ensure(specification(CONTENT), source) == store.directory

    # The same request each time: the partial file was kept.
    assert source.requests == ["bytes=10-"] * 4
    assert store.waits == [30, 120, 480]
    assert store.read(store.model) == CONTENT


@pytest.mark.parametrize("status", [408, 429])
def test_four_answers_of_a_busy_source_fail_the_load(store, status):
    source = Source(answering(status))

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), source)

    assert str(raised.value).endswith(
        "in 4 attempts; the last error: the source answered HTTP "
        "{0}".format(status))
    assert source.requests == [None] * 4
    assert store.waits == [30, 120, 480]
    assert store.names() == ["model-a.gguf.part"]


@pytest.mark.parametrize("failure", [
    answering(408), answering(429), answering(500), answering(502),
    answering(503), answering(504), answering(599),
    raising(requests.ConnectionError("name resolution failed")),
    raising(requests.Timeout("connect timed out")),
    raising(OSError("network is unreachable")),
    breaking(CONTENT, 0, requests.exceptions.ChunkedEncodingError(
        "connection broken")),
    # An answer that ends before the file does.
    lambda url, headers: (200, {}, iter([CONTENT[:0]])),
], ids=["408", "429", "500", "502", "503", "504", "599", "connection-error",
        "timeout", "os-error", "broken-body", "short-body"])
def test_a_failure_that_is_repeated_costs_one_pause(store, failure):
    source = Source(failure, serving(CONTENT))

    assert store.ensure(specification(CONTENT), source) == store.directory

    assert source.requests == [None, None]
    assert store.waits == [30]
    assert store.read(store.model) == CONTENT


def test_an_answer_that_ends_early_is_repeated_for_the_rest(store):
    source = Source(
        lambda url, headers: (200, {}, iter(blocks_of(CONTENT[:24]))),
        serving(CONTENT))

    assert store.ensure(specification(CONTENT), source) == store.directory

    assert source.requests == [None, "bytes=24-"]
    assert store.waits == [30]
    assert store.read(store.model) == CONTENT


def test_the_four_attempts_of_a_file_include_its_second_download(store):
    """The partial file from before holds other bytes. One attempt fails
    before it is completed and found to differ, and the download from
    byte 0 that follows has the three attempts that are left."""
    store.write(store.part, OTHER[:10])
    source = Source(answering(503), serving(CONTENT), answering(503))

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), source)

    assert str(raised.value).endswith(
        "in 4 attempts; the last error: the source answered HTTP 503")
    assert source.requests == ["bytes=10-", "bytes=10-", None, None, None]
    assert store.waits == [30, 120, 480]
    assert store.read(store.part) == b""


def test_each_file_has_four_attempts_of_its_own(store):
    """The projector's download starts at the first pause again."""
    source = Source(
        answering(503), answering(503), answering(503), serving(CONTENT),
        answering(503), serving(PROJECTOR))

    assert store.ensure(
        specification(CONTENT, PROJECTOR), source) == store.directory

    assert source.urls == [URL + "model-a.gguf"] * 4 + [
        URL + "mmproj-model-a.gguf"] * 2
    assert store.waits == [30, 120, 480, 30]
    assert store.read(store.projector) == PROJECTOR


# ---------------------------------------------------------------------------
# Answers that fail the load at once
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410, 416, 451])
def test_a_404_and_any_other_4xx_fail_at_once(store, status):
    source = Source(answering(status))

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), source)

    assert str(raised.value) == (
        "the file {0} could not be downloaded from {1}model-a.gguf: the "
        "source answered HTTP {2}".format(store.model, URL, status))
    assert source.requests == [None]
    assert store.waits == []
    assert not os.path.exists(store.model)


@pytest.mark.parametrize("status", [100, 201, 204, 206, 304])
def test_a_status_that_is_no_answer_to_the_request_fails_at_once(
        store, status):
    """A 206 among them, for a request that asked for no range."""
    source = Source(answering(status, {"Content-Range": "bytes 0-39/40"}))

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), source)

    assert "the source answered HTTP {0}".format(status) in str(raised.value)
    assert source.requests == [None]
    assert store.waits == []


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_that_the_source_did_not_follow_fails_at_once(
        store, status):
    """The weights step follows no redirect itself."""
    source = Source(answering(
        status, {"location": "https://cdn.example/model-a.gguf"}))

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), source)

    assert str(raised.value).endswith(
        "the source answered HTTP {0}, a redirect to "
        "'https://cdn.example/model-a.gguf' that is not followed".format(
            status))
    assert source.requests == [None]
    assert store.waits == []


def test_surplus_bytes_fail_the_load_at_once_and_leave_no_partial_file(
        store):
    source = Source(serving(CONTENT, more=b"!"))

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), source)

    assert str(raised.value) == (
        "the source sent more bytes for the file {0} than are registered: "
        "41 or more, and 40 are registered; the partial file is "
        "removed".format(store.model))
    # One attempt: the answer is not asked for again.
    assert source.requests == [None]
    assert store.waits == []
    assert store.names() == []


def test_surplus_bytes_after_a_partial_file_remove_it_as_well(store):
    store.write(store.part, CONTENT[:10])
    source = Source(serving(CONTENT, more=bytes(20)))

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), source)

    assert "more bytes for the file {0} than are registered".format(
        store.model) in str(raised.value)
    assert source.requests == ["bytes=10-"]
    assert store.waits == []
    assert store.names() == []

    # A later load starts from byte 0.
    later = Source(serving(CONTENT))
    assert store.ensure(specification(CONTENT), later) == store.directory
    assert later.requests == [None]


# ---------------------------------------------------------------------------
# A range that the source refuses
# ---------------------------------------------------------------------------


def warnings_of(caplog):
    return [record.getMessage() for record in caplog.records
            if record.name == "llamacpp_runtime.weights"
            and record.levelno == logging.WARNING]


def test_a_416_starts_from_byte_0_within_the_same_attempt(store, caplog):
    store.write(store.part, CONTENT[:10])
    source = Source(answering(416, {"Content-Range": "bytes */40"}),
                    serving(CONTENT))

    with caplog.at_level(logging.WARNING, logger="llamacpp_runtime.weights"):
        assert store.ensure(
            specification(CONTENT), source) == store.directory

    assert source.requests == ["bytes=10-", None]
    # The same attempt: no pause lies between the two requests.
    assert store.waits == []
    assert store.read(store.model) == CONTENT
    assert store.names() == ["model-a.gguf", "model-a.gguf.dda-verified.json"]
    assert warnings_of(caplog) == [
        "llama.cpp model model-a: asked for {0}model-a.gguf from byte 10 "
        "on, the source answered HTTP 416; the partial file is removed and "
        "the download starts from byte 0".format(URL)]


@pytest.mark.parametrize("content_range", [
    "bytes 9-39/40",        # another first byte
    "bytes 11-39/40",
    "bytes 0-39/40",
    "bytes 10-39/41",       # another total
    "bytes 10-39/39",
    "bytes 10-39/*",        # no total
    "bytes */40",           # no range
    "10-39/40",             # no unit
    "bytes 10-39/40, bytes 10-39/40",
    "",
    None,                   # no header
])
def test_a_content_range_that_does_not_fit_starts_from_byte_0(
        store, caplog, content_range):
    """The 206 carries the bytes that are missing. They are not appended:
    the answer does not say that they are the bytes that were asked for."""
    store.write(store.part, CONTENT[:10])
    headers = {} if content_range is None else {
        "Content-Range": content_range}
    source = Source(
        lambda url, request_headers: (206, headers, iter([CONTENT[10:]])),
        serving(CONTENT))

    with caplog.at_level(logging.WARNING, logger="llamacpp_runtime.weights"):
        assert store.ensure(
            specification(CONTENT), source) == store.directory

    assert source.requests == ["bytes=10-", None]
    assert store.waits == []
    assert store.read(store.model) == CONTENT
    [warning] = warnings_of(caplog)
    assert warning.startswith(
        "llama.cpp model model-a: asked for {0}model-a.gguf from byte 10 "
        "on, the source answered HTTP 206".format(URL))
    assert warning.endswith(
        "; the partial file is removed and the download starts from byte 0")
    if content_range:
        assert "with Content-Range {0!r}".format(content_range) in warning


@pytest.mark.parametrize("content_range", [
    "bytes 10-39/40", " bytes 10-39/40 ", "bytes 10-12/40"])
def test_a_content_range_that_fits_is_appended(store, content_range):
    """It starts at the byte that was asked for and gives the registered
    size as the total. Its last byte is not compared: an answer that ends
    early is an attempt that failed."""
    store.write(store.part, CONTENT[:10])
    source = Source(lambda url, headers: (
        206, {"content-range": content_range}, iter([CONTENT[10:]])))

    assert store.ensure(specification(CONTENT), source) == store.directory

    assert source.requests == ["bytes=10-"]
    assert store.read(store.model) == CONTENT


@pytest.mark.parametrize("second", [
    answering(416), answering(206, {"Content-Range": "bytes 0-39/40"})],
    ids=["416", "206"])
def test_a_range_is_refused_once_within_an_attempt(store, second):
    """The request from byte 0 carries no range. A 416 or a 206 is no
    answer to it, and fails the load."""
    store.write(store.part, CONTENT[:10])
    source = Source(answering(416), second)

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), source)

    assert "could not be downloaded from {0}model-a.gguf: the source " \
        "answered HTTP ".format(URL) in str(raised.value)
    assert source.requests == ["bytes=10-", None]
    assert store.waits == []
    # The partial file that was refused is gone. The one in its place is
    # empty.
    assert store.names() == ["model-a.gguf.part"]
    assert store.read(store.part) == b""


def test_a_source_that_ignores_the_range_starts_the_file_again(store):
    """A 200 to a request with a range is the whole file."""
    store.write(store.part, OTHER[:10])
    source = Source(lambda url, headers: (200, {}, iter(blocks_of(CONTENT))))

    assert store.ensure(specification(CONTENT), source) == store.directory

    assert source.requests == ["bytes=10-"]
    assert store.waits == []
    assert store.read(store.model) == CONTENT


def test_a_partial_file_larger_than_the_registered_size_is_discarded(
        store, caplog):
    store.write(store.part, CONTENT + b"!")
    source = Source(serving(CONTENT))

    with caplog.at_level(logging.WARNING, logger="llamacpp_runtime.weights"):
        assert store.ensure(
            specification(CONTENT), source) == store.directory

    assert source.requests == [None]
    assert store.read(store.model) == CONTENT
    assert warnings_of(caplog) == [
        "llama.cpp model model-a: the partial file {0} has 41 bytes, and "
        "40 are registered; it is removed and the download starts from "
        "byte 0".format(store.part)]


# ---------------------------------------------------------------------------
# A digest that differs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("empty_partial_file", [False, True])
def test_a_digest_that_differs_after_a_full_download_fails_the_load(
        store, empty_partial_file):
    """A partial file without a byte is no part of the file: every byte
    comes during this load."""
    if empty_partial_file:
        store.write(store.part, b"")
    source = Source(serving(OTHER))

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), source)

    assert str(raised.value) == (
        "the file {0} was downloaded in full from {1}model-a.gguf and has "
        "the SHA-256 {2}, and {3} is registered; it is removed".format(
            store.model, URL, sha256(OTHER), sha256(CONTENT)))
    # It is not downloaded a second time.
    assert source.requests == [None]
    assert store.waits == []
    assert store.names() == []


def test_a_partial_file_with_other_bytes_is_downloaded_once_more(
        store, caplog):
    store.write(store.part, OTHER[:10])
    source = Source(serving(CONTENT))

    with caplog.at_level("WARNING", logger="llamacpp_runtime.weights"):
        assert store.ensure(
            specification(CONTENT), source) == store.directory

    # Completed, hashed and discarded; then from byte 0.
    assert source.requests == ["bytes=10-", None]
    assert store.waits == []
    assert store.read(store.model) == CONTENT
    assert [record.getMessage() for record in caplog.records] == [
        "llama.cpp model model-a: the partial file {0} has the SHA-256 "
        "{1}, and {2} is registered; it is removed and the file is "
        "downloaded once more from byte 0".format(
            store.part, sha256(OTHER[:10] + CONTENT[10:]), sha256(CONTENT))]


def test_a_file_that_differs_twice_fails_after_its_second_download(store):
    """The partial file from before is completed and differs, and the
    full download that follows differs as well."""
    store.write(store.part, CONTENT[:10])
    source = Source(serving(OTHER))

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), source)

    assert "was downloaded in full" in str(raised.value)
    assert sha256(OTHER) in str(raised.value)
    assert source.requests == ["bytes=10-", None]
    assert store.names() == []


def test_a_complete_partial_file_is_hashed_without_a_request(store):
    """What a load leaves behind that was interrupted while it verified a
    complete download."""
    store.write(store.part, CONTENT)
    source = Source(answering(404))

    assert store.ensure(specification(CONTENT), source) == store.directory

    assert source.requests == []
    assert store.progress == []
    assert store.read(store.model) == CONTENT
    assert store.names() == ["model-a.gguf", "model-a.gguf.dda-verified.json"]


def test_a_file_that_is_there_and_differs_is_discarded_and_downloaded(
        store, caplog):
    store.write(store.model, OTHER)
    source = Source(serving(CONTENT))

    with caplog.at_level("WARNING", logger="llamacpp_runtime.weights"):
        assert store.ensure(
            specification(CONTENT), source) == store.directory

    assert source.requests == [None]
    assert store.read(store.model) == CONTENT
    assert [record.getMessage() for record in caplog.records] == [
        "llama.cpp model model-a: the file {0} has the SHA-256 {1}, and "
        "{2} is registered; it is removed from the weights store and "
        "downloaded".format(store.model, sha256(OTHER), sha256(CONTENT))]


def test_a_file_that_differs_is_removed_with_its_marker(store):
    """The file was verified, and then written again with other bytes. Its
    download fails, and nothing of the file stays but the partial file of
    that download."""
    store.write(store.model, CONTENT)
    assert store.ensure(specification(CONTENT), Source(
        answering(404))) == store.directory
    assert store.names() == ["model-a.gguf", "model-a.gguf.dda-verified.json"]
    verified = os.stat(store.model)
    store.write(store.model, OTHER)
    # A second later, whatever the resolution of the file system's clock.
    os.utime(store.model, ns=(
        verified.st_atime_ns, verified.st_mtime_ns + 10 ** 9))

    with pytest.raises(weights.WeightsUnavailable):
        store.ensure(specification(CONTENT), Source(answering(404)))

    assert store.names() == ["model-a.gguf.part"]
    assert store.read(store.part) == b""


def test_a_verified_file_is_not_hashed_again(store, monkeypatch):
    """The marker records the size and the modification time of the file
    that was hashed. While the file has both, the next load reads only the
    marker."""
    store.write(store.model, CONTENT)
    source = Source(answering(404))
    spec = specification(CONTENT)
    assert store.ensure(spec, source) == store.directory
    with open(store.model + ".dda-verified.json", encoding="utf-8") as handle:
        status = os.stat(store.model)
        assert json.load(handle) == {
            "sha256": sha256(CONTENT), "size": 40,
            "mtime_ns": status.st_mtime_ns}

    def no_hash(*arguments):
        raise AssertionError("the file was hashed again")

    monkeypatch.setattr(weights.hashlib, "sha256", no_hash)
    assert store.ensure(spec, source) == store.directory
    monkeypatch.undo()

    # Written again with the same bytes: the modification time differs, so
    # the file is hashed, and the marker is written anew.
    os.utime(store.model, ns=(status.st_atime_ns, status.st_mtime_ns + 1))
    assert store.ensure(spec, source) == store.directory
    with open(store.model + ".dda-verified.json", encoding="utf-8") as handle:
        assert json.load(handle)["mtime_ns"] == status.st_mtime_ns + 1
    assert source.requests == []


# ---------------------------------------------------------------------------
# Free space
# ---------------------------------------------------------------------------


def test_too_little_free_space_refuses_before_any_request(store):
    source = Source(serving(CONTENT))
    store.free = 40 + 2 * GIB - 1

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), source)

    assert str(raised.value) == (
        "the weights store has {0} bytes free, and the download of the "
        "file {1} needs {2}: the 40 bytes that are missing and {3} "
        "more".format(40 + 2 * GIB - 1, store.model, 40 + 2 * GIB, 2 * GIB))
    assert source.requests == []
    assert store.progress == []
    # The free space is read where the file is written.
    assert store.asked_for_space == [store.directory]

    # With one byte more the download runs.
    store.free += 1
    assert store.ensure(specification(CONTENT), source) == store.directory
    assert source.requests == [None]


def test_a_full_disk_fails_the_load_and_keeps_the_partial_file(
        store, monkeypatch):
    """The write of the second block fails as it does on a full disk."""
    real_write = os.write
    written = []

    def write(descriptor, data):
        if written:
            raise OSError(errno.ENOSPC, "No space left on device")
        written.append(bytes(data))
        return real_write(descriptor, data)

    monkeypatch.setattr(weights.os, "write", write)
    source = Source(serving(CONTENT))

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), source)
    monkeypatch.undo()

    assert str(raised.value) == (
        "the weights store failed at the file {0}: OSError: [Errno 28] No "
        "space left on device".format(store.model))
    assert source.requests == [None]
    assert store.waits == []
    assert store.read(store.part) == CONTENT[:8]

    # A later load goes on from the partial file.
    assert store.ensure(specification(CONTENT), source) == store.directory
    assert source.requests == [None, "bytes=8-"]


def test_the_free_space_is_for_the_bytes_that_are_missing(store):
    store.write(store.part, CONTENT[:30])
    source = Source(serving(CONTENT))
    store.free = 10 + 2 * GIB - 1

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), source)

    assert "the 10 bytes that are missing" in str(raised.value)
    assert source.requests == []
    assert store.read(store.part) == CONTENT[:30]

    store.free += 1
    assert store.ensure(specification(CONTENT), source) == store.directory
    assert source.requests == ["bytes=30-"]


def test_a_file_that_needs_no_download_needs_no_free_space(store):
    store.write(store.model, CONTENT)
    store.write(store.projector + ".part", PROJECTOR)
    store.free = 0

    assert store.ensure(specification(CONTENT, PROJECTOR), Source(
        answering(404))) == store.directory

    assert store.asked_for_space == []


# ---------------------------------------------------------------------------
# The source of a device
# ---------------------------------------------------------------------------


class Response:
    """Stands in for the answer of ``requests.get``."""

    def __init__(self, status, headers=None, body=b""):
        self.status_code = status
        self.headers = headers or {}
        self.body = body
        self.block_size = None
        self.closed = False

    def iter_content(self, chunk_size=None):
        self.block_size = chunk_size
        return iter(blocks_of(self.body))

    def close(self):
        self.closed = True


class Get:
    """Stands in for ``requests.get``: each call gets the next response.
    ``calls`` are the URL and the keyword arguments of each call."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, **options):
        self.calls.append((url, options))
        return self.responses.pop(0)

    def source(self, url, headers):
        return weights.http_source(url, headers, get=self)


@pytest.mark.parametrize("location", [
    "http://cdn.example/model-a.gguf",
    "HTTP://cdn.example/model-a.gguf",
    "ftp://cdn.example/model-a.gguf",
    "file:///etc/passwd",
    "http://[",
])
def test_a_redirect_to_an_http_url_is_not_followed(store, location):
    response = Response(302, {"Location": location})
    get = Get(response)

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), get.source)

    assert str(raised.value) == (
        "the file {0} could not be downloaded from {1}model-a.gguf: the "
        "source answered HTTP 302, a redirect to {2!r} that is not "
        "followed".format(store.model, URL, location))
    # The one request went to huggingface.co, and nothing went on from it.
    assert [url for url, _ in get.calls] == [URL + "model-a.gguf"]
    assert response.closed
    assert store.waits == []


def test_a_redirect_to_an_https_url_is_followed_with_the_same_range(store):
    store.write(store.part, CONTENT[:10])
    hops = [Response(302, {"Location": "https://cdn.example/a?token=1"}),
            Response(307, {"Location": "/b/model-a.gguf"}),
            Response(301, {"Location": "//lfs.example/c"})]
    last = Response(206, {"Content-Range": "bytes 10-39/40"}, CONTENT[10:])
    get = Get(*hops, last)

    assert store.ensure(
        specification(CONTENT), get.source) == store.directory

    assert [url for url, _ in get.calls] == [
        URL + "model-a.gguf", "https://cdn.example/a?token=1",
        "https://cdn.example/b/model-a.gguf", "https://lfs.example/c"]
    for _, options in get.calls:
        # The request of the design: no redirect is left to Requests, 10 s
        # to connect and 120 s without data, the file's own bytes, and no
        # credential.
        assert options == {
            "headers": {"Range": "bytes=10-", "Accept-Encoding": "identity"},
            "stream": True, "allow_redirects": False,
            "timeout": (10.0, 120.0)}
    assert all(response.closed for response in hops + [last])
    assert last.block_size == weights.DOWNLOAD_BLOCK_BYTES
    assert store.read(store.model) == CONTENT


def test_a_redirect_without_a_location_is_the_answer(store):
    get = Get(Response(302))

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), get.source)

    assert str(raised.value).endswith("the source answered HTTP 302")
    assert len(get.calls) == 1


def test_at_most_30_redirects_are_followed(store):
    responses = [
        Response(302, {"Location": "https://cdn.example/{0}".format(hop)})
        for hop in range(1, 32)]
    get = Get(*responses)

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), get.source)

    assert str(raised.value).endswith(
        "the source answered HTTP 302, a redirect to "
        "'https://cdn.example/31' that is not followed")
    assert len(get.calls) == 31
    assert get.calls[-1][0] == "https://cdn.example/30"
    assert all(response.closed for response in responses)


def test_an_error_of_the_device_source_is_a_failed_attempt(store):
    def get(url, **options):
        raise requests.ConnectionError("connection refused")

    def source(url, headers):
        return weights.http_source(url, headers, get=get)

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure(specification(CONTENT), source)

    assert str(raised.value).endswith(
        "in 4 attempts; the last error: the request failed: "
        "ConnectionError: connection refused")
    assert store.waits == [30, 120, 480]


def test_the_device_source_asks_with_requests_unless_it_is_given_another(
        monkeypatch):
    """What the weights step uses when it is given no source."""
    get = Get(Response(200, body=CONTENT))
    monkeypatch.setattr(weights.requests, "get", get)

    status, headers, body = weights.http_source(URL + "model-a.gguf", {})

    assert status == 200 and b"".join(body) == CONTENT
    assert [url for url, _ in get.calls] == [URL + "model-a.gguf"]
    assert weights.ensure_files.__kwdefaults__ == {
        "source": None, "wait": None, "clock": None, "free_space": None}


# ---------------------------------------------------------------------------
# A cancelled load
# ---------------------------------------------------------------------------


def test_a_cancel_in_the_pause_between_two_attempts_ends_the_step(store):
    store.write(store.part, CONTENT[:10])
    source = Source(answering(503), serving(CONTENT))
    pauses = []

    def cancelled_pause(seconds, cancel):
        pauses.append(seconds)
        cancel.set()

    with pytest.raises(weights.WeightsCancelled):
        store.ensure(specification(CONTENT), source, wait=cancelled_pause)

    assert pauses == [30]
    assert source.requests == ["bytes=10-"]
    # The store is as it was.
    assert store.names() == ["model-a.gguf.part"]
    assert store.read(store.part) == CONTENT[:10]


def test_a_cancel_between_two_blocks_ends_the_step(store):
    def cancelled(url, headers):
        def body():
            yield CONTENT[:8]
            store.cancel.set()
            yield CONTENT[8:16]

        return 200, {}, body()

    source = Source(cancelled)

    with pytest.raises(weights.WeightsCancelled):
        store.ensure(specification(CONTENT), source)

    assert source.requests == [None]
    assert store.waits == []
    # What had arrived stays, for the next load.
    assert store.read(store.part) == CONTENT[:16]
    assert store.names() == ["model-a.gguf.part"]


def test_a_cancelled_load_reads_and_requests_nothing(store):
    store.write(store.model, CONTENT)
    source = Source(serving(CONTENT))
    store.cancel.set()

    with pytest.raises(weights.WeightsCancelled):
        store.ensure(specification(CONTENT), source)

    assert source.requests == []
    assert store.names() == ["model-a.gguf"]


class CancelledAfter:
    """A cancel flag that is set once it has been read ``count`` times."""

    def __init__(self, count):
        self.count = count

    def is_set(self):
        self.count -= 1
        return self.count < 0


def test_a_cancel_between_two_blocks_of_a_hash_ends_the_step(
        store, monkeypatch):
    monkeypatch.setattr(weights, "HASH_BLOCK_BYTES", 8)
    store.write(store.model, CONTENT)
    source = Source(answering(404))
    spec = specification(CONTENT)

    # The flag is read before the file, and before each of its five
    # blocks and the end.
    for reads in range(7):
        store.cancel = CancelledAfter(reads)
        with pytest.raises(weights.WeightsCancelled):
            store.ensure(spec, source)
        assert store.names() == ["model-a.gguf"]

    store.cancel = CancelledAfter(7)
    assert store.ensure(spec, source) == store.directory
    assert store.names() == ["model-a.gguf", "model-a.gguf.dda-verified.json"]
    assert source.requests == []


def test_the_pause_of_a_device_ends_early_on_cancel():
    cancel = threading.Event()
    started = time.monotonic()
    weights._wait(0.05, cancel)
    assert time.monotonic() - started >= 0.04

    cancel.set()
    started = time.monotonic()
    weights._wait(480.0, cancel)
    assert time.monotonic() - started < 5.0


def test_the_free_space_of_a_device_is_read_from_the_file_system(tmp_path):
    usage = os.statvfs(str(tmp_path))
    assert abs(weights._free_space(str(tmp_path))
               - usage.f_bavail * usage.f_frsize) < 2 ** 30


# ---------------------------------------------------------------------------
# Progress, and what a call leaves open
# ---------------------------------------------------------------------------


def test_the_progress_counts_the_verified_files_and_the_partial_file(store):
    """The projector is verified in the store, and the model file has a
    partial file of ten bytes: 17 of 47 bytes are there when the download
    starts."""
    store.write(store.projector, PROJECTOR)
    store.write(store.part, CONTENT[:10])
    source = Source(answering(503), serving(CONTENT, block=16))

    assert store.ensure(
        specification(CONTENT, PROJECTOR), source) == store.directory

    assert store.progress == [
        (17, 47),              # the request that was answered 503
        (17, 47),              # the request of the second attempt
        (33, 47), (47, 47)]    # after each of its blocks


def test_no_progress_is_reported_without_a_download(store):
    store.write(store.model, CONTENT)
    store.write(store.projector, PROJECTOR)

    assert store.ensure(specification(CONTENT, PROJECTOR), Source(
        answering(404))) == store.directory

    assert store.progress == []


class Body:
    """A body that knows whether it was closed."""

    def __init__(self, blocks=(), error=None):
        self.blocks, self.error = list(blocks), error
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        if self.blocks:
            return self.blocks.pop(0)
        if self.error is not None:
            raise self.error
        raise StopIteration

    def close(self):
        self.closed = True


def test_every_body_is_closed_and_no_descriptor_stays_open(store):
    refused = Body()
    broken = Body([CONTENT[:8]], requests.ConnectionError("reset"))
    surplus = Body([CONTENT, b"!"])
    served = Body(blocks_of(CONTENT))
    open_before = len(os.listdir("/proc/self/fd"))

    for answers, raised in [
            ([(404, {}, refused)], weights.WeightsUnavailable),
            ([(200, {}, broken), (206, {"Content-Range": "bytes 8-39/40"},
                                  surplus)], weights.WeightsUnavailable),
            ([(200, {}, served)], None)]:
        source = Source(*[
            lambda url, headers, answer=answer: answer
            for answer in answers])
        if raised is None:
            assert store.ensure(
                specification(CONTENT), source) == store.directory
        else:
            with pytest.raises(raised):
                store.ensure(specification(CONTENT), source)
        assert len(os.listdir("/proc/self/fd")) == open_before

    assert refused.closed and broken.closed and surplus.closed
    assert served.closed
