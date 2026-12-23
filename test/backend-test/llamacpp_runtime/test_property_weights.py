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
"""Property test for the weights step of a llama.cpp load.

**Feature: llamacpp-engine-support, Property 8: Weights verification and resume**

**Validates: Requirements 6.2, 6.3, 6.4, 6.5, 6.6, 6.10, 17.6**

For any store content and any source, ``ensure_files`` returns the model's
directory only when every registered file is in it with the registered size
and SHA-256, and makes no request when everything is already verified. It
requests only bytes it does not already hold, except after it has discarded
a file, and it never leaves a partial file behind that makes the next load
fail in the same way. A 408 or 429 counts as a failed attempt and is
repeated on the schedule, and a source that sends more bytes than the
registered size ends the load with no partial file.

The store contents: a file that is absent, complete or corrupt; a file
whose marker records a size or a modification time that the file no longer
has; and a partial file shorter than, equal to or longer than the
registered size, with the right bytes or with others. The sources: one that
serves ranges, one that ignores them, one that answers 416, one that
answers with a ``Content-Range`` that does not fit, one that answers 408 or
429 before it serves, and one that sends more bytes than the registered
size.

The store is a temporary directory and the source a function of this file.
The source checks each request against what the store holds at that moment.
``expected`` below gives the requests of a call, in order, from the rules
of the weights step.

Runs under ``--noconftest`` and needs pytest, Hypothesis and Requests.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_property_weights.py \
        -q -p no:cacheprovider --noconftest
"""
import hashlib
import json
import os
import re
import tempfile
import threading
from typing import NamedTuple, Tuple

from hypothesis import given, settings
from hypothesis import strategies as st

from llamacpp_runtime import weights
from llamacpp_runtime.repository import parse_document

MODEL = "model-a"
REPO = "org/model-a"
REVISION = "a" * 40

#: The paths of a model's files, by their number: one file, a file with a
#: projector, and a split model in a directory with a projector.
PATHS = {
    1: ("model-a.gguf",),
    2: ("model-a.gguf", "mmproj-model-a.gguf"),
    3: ("q4/model-a-00001-of-00002.gguf", "q4/model-a-00002-of-00002.gguf",
        "mmproj-model-a.gguf"),
}

#: What the store holds at the name of a file:
#:
#: * ``absent``: nothing;
#: * ``complete``: the registered bytes, and no marker;
#: * ``verified``: the registered bytes, and the marker of a verification;
#: * ``marker-other-size``, ``marker-other-time``: the registered bytes,
#:   and a marker that records a size or a modification time the file does
#:   not have;
#: * ``corrupt``: other bytes of the registered size, and no marker;
#: * ``rewritten``: other bytes of the registered size, and the marker of
#:   a verification before the file was written again;
#: * ``marker-other-digest``: other bytes of the registered size, and a
#:   marker that records their SHA-256 with the size and the modification
#:   time this file has, as a verification against another digest left it;
#: * ``resized``: one byte more, and the marker of a verification before;
#: * ``resized-marked``: one byte more, and a marker that records the
#:   registered SHA-256 with the size and the modification time this file
#:   has.
FINALS = ("absent", "complete", "verified", "marker-other-size",
          "marker-other-time", "corrupt", "rewritten", "marker-other-digest",
          "resized", "resized-marked")
#: The contents with which a file needs no download.
RIGHT = ("complete", "verified", "marker-other-size", "marker-other-time")

#: What the store holds at the name of a file's partial file: nothing, no
#: byte, the first bytes of the file or as many other bytes, every byte of
#: the file or as many other bytes, or one byte more.
PARTS = ("absent", "empty", "shorter", "shorter-other", "equal",
         "equal-other", "longer")

#: How a ``Content-Range`` does not fit a request: another first byte,
#: another total, no total, no numbers, or no header at all.
MISFITS = ("first", "total", "no-total", "malformed", "absent")

BACKOFF = [30, 120, 480]


class FileCase(NamedTuple):
    content: bytes
    final: str
    part: str
    #: How many bytes a ``shorter`` partial file holds.
    cut: int


class Case(NamedTuple):
    files: Tuple[FileCase, ...]
    #: The source: its kind and what the kind needs.
    source: tuple
    #: The size of the blocks in which the source sends a body.
    block: int


def other(data: bytes) -> bytes:
    """As many bytes as ``data``, each of them another."""
    return bytes(byte ^ 0xFF for byte in data)


@st.composite
def cases(draw):
    """A model of one to three files with what the store holds for each,
    and a source. A file that has to be downloaded and a partial file
    that can be resumed come more often than chance brings them, because
    those are the cases in which the sources differ."""
    files = []
    for content in draw(st.lists(
            st.binary(min_size=1, max_size=40), min_size=1, max_size=3)):
        final = draw(st.sampled_from(("absent", "absent", "absent") + FINALS))
        part = draw(st.sampled_from(
            ("shorter", "shorter", "shorter-other") + PARTS))
        if part.startswith("shorter") and len(content) < 2:
            part = "empty"
        cut = (draw(st.integers(1, len(content) - 1))
               if part.startswith("shorter") else 0)
        files.append(FileCase(content, final, part, cut))
    source = draw(st.one_of(
        st.just(("ranges",)),
        st.just(("ignores-ranges",)),
        st.just(("416",)),
        st.tuples(st.just("misfit"), st.sampled_from(MISFITS)),
        st.tuples(st.just("busy"), st.sampled_from((408, 429)),
                  st.integers(1, 5)),
        st.tuples(st.just("surplus"), st.binary(min_size=1, max_size=8)),
    ))
    return Case(tuple(files), source, draw(st.integers(1, 16)))


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def specification(case):
    """The validated ``model.json`` of the case's model."""
    paths = PATHS[len(case.files)]
    entries = [
        {"role": "mmproj" if path.startswith("mmproj") else "model",
         "path": path, "size": len(file.content),
         "sha256": sha256(file.content)}
        for path, file in zip(paths, case.files)]
    return parse_document({
        "schema_version": 1, "engine": "llamacpp", "model_name": MODEL,
        "source": {"huggingface_repo": REPO, "revision": REVISION,
                   "files": entries},
        "engine_configuration": {
            "ctx_size": 4096, "image_min_tokens": 1024,
            "image_max_tokens": None, "cache_ram_mib": 0,
            "target_gpu_memory_mib": None},
    }, MODEL)


def directory_of(store):
    return os.path.join(store, "org--model-a", REVISION)


def paths_of(store, case):
    """Where the store keeps each file of the case."""
    return [os.path.join(directory_of(store), path)
            for path in PATHS[len(case.files)]]


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)


def read(path):
    with open(path, "rb") as handle:
        return handle.read()


def mark(path, digest, size=None, mtime_ns=None):
    """Write the marker of the file ``path`` by hand: the digest with the
    size and the modification time the file has, or with others."""
    status = os.stat(path)
    with open(path + ".dda-verified.json", "w", encoding="utf-8") as handle:
        json.dump({
            "sha256": digest,
            "size": status.st_size if size is None else size,
            "mtime_ns": (status.st_mtime_ns if mtime_ns is None
                         else mtime_ns)}, handle)


def marker_fits(path, digest):
    """Whether the marker of the file records this digest with the size
    and the modification time the file has now."""
    status = os.stat(path)
    with open(path + ".dda-verified.json", encoding="utf-8") as handle:
        return json.load(handle) == {
            "sha256": digest, "size": status.st_size,
            "mtime_ns": status.st_mtime_ns}


def fill(store, case):
    """Put the case's content into the store."""
    for path, file in zip(paths_of(store, case), case.files):
        content, digest = file.content, sha256(file.content)
        if file.final in RIGHT:
            write(path, content)
        elif file.final in ("corrupt", "rewritten", "marker-other-digest"):
            write(path, other(content))
        elif file.final in ("resized", "resized-marked"):
            write(path, content + b"\0")
        if file.final in ("verified", "resized-marked"):
            mark(path, digest)
        elif file.final == "marker-other-size":
            mark(path, digest, size=len(content) + 1)
        elif file.final in ("marker-other-time", "rewritten"):
            mark(path, digest, mtime_ns=os.stat(path).st_mtime_ns - 1)
        elif file.final == "marker-other-digest":
            mark(path, sha256(other(content)))
        elif file.final == "resized":
            mark(path, digest, size=len(content))

        part = path + ".part"
        if file.part == "empty":
            write(part, b"")
        elif file.part == "shorter":
            write(part, content[:file.cut])
        elif file.part == "shorter-other":
            write(part, other(content[:file.cut]))
        elif file.part == "equal":
            write(part, content)
        elif file.part == "equal-other":
            write(part, other(content))
        elif file.part == "longer":
            write(part, content + b"\0")


# ---------------------------------------------------------------------------
# The source
# ---------------------------------------------------------------------------


class Source:
    """An in-process source of the case's files, of one of the kinds.

    It checks every request: it is for a file of the model, it carries no
    header but ``Range``, and its range starts at the byte after the last
    one the file's partial file holds at that moment. ``requests`` are the
    ``(file, first byte)`` of the requests, in order, the first byte
    ``None`` for a request without a range.
    """

    def __init__(self, store, case, kind):
        self.kind = kind
        self.block = case.block
        self.busy = kind[2] if kind[0] == "busy" else 0
        self.requests = []
        self._files = {
            "https://huggingface.co/{0}/resolve/{1}/{2}".format(
                REPO, REVISION, name): (index, file.content, path + ".part")
            for index, (name, path, file) in enumerate(zip(
                PATHS[len(case.files)], paths_of(store, case), case.files))}

    def __call__(self, url, headers):
        index, content, part = self._files[url]
        assert set(headers) <= {"Range"}, headers
        first = None
        if "Range" in headers:
            first = int(re.fullmatch(
                r"bytes=([0-9]+)-", headers["Range"]).group(1))
        held = os.path.getsize(part) if os.path.lexists(part) else 0
        assert first == (held or None), (
            "asked from byte {0}, and the partial file holds {1} "
            "bytes".format(first, held))
        self.requests.append((index, first))

        kind, size = self.kind[0], len(content)
        if self.busy:
            self.busy -= 1
            return self.kind[1], {}, self._blocks(b"busy")
        if kind == "surplus":
            if first is None:
                return 200, {}, self._blocks(content + self.kind[1])
            return 206, self._range(first, size), self._blocks(
                content[first:] + self.kind[1])
        if first is None or kind == "ignores-ranges":
            return 200, {}, self._blocks(content)
        if kind == "416":
            return 416, {"Content-Range": "bytes */{0}".format(size)}, \
                self._blocks(b"")
        if kind == "misfit":
            return 206, self._misfit(first, size), self._blocks(
                content[first:])
        return 206, self._range(first, size), self._blocks(content[first:])

    def _blocks(self, data):
        return iter([data[start:start + self.block]
                     for start in range(0, len(data), self.block)])

    @staticmethod
    def _range(first, size):
        return {"Content-Range": "bytes {0}-{1}/{2}".format(
            first, size - 1, size)}

    def _misfit(self, first, size):
        how = self.kind[1]
        if how == "absent":
            return {}
        return {"content-range": {
            "first": "bytes {0}-{1}/{2}".format(first - 1, size - 1, size),
            "total": "bytes {0}-{1}/{2}".format(first, size, size + 1),
            "no-total": "bytes {0}-{1}/*".format(first, size - 1),
            "malformed": "bytes from {0}".format(first),
        }[how]}


def expected(case):
    """What a call does with the case, by the rules of the weights step:
    ``(requests, succeeds, waits)``, the requests as the source records
    them.

    A file with the registered bytes needs no request, and neither does one
    whose partial file holds them all. Any other file is requested from the
    byte after its partial file, when that holds some of the bytes and not
    all, and from byte 0 otherwise, which is also what follows a partial
    file that was discarded. The files are requested in their order.
    """
    kind = case.source[0]
    busy = case.source[2] if kind == "busy" else 0
    requests, waits = [], []
    for index, file in enumerate(case.files):
        if file.final in RIGHT or file.part == "equal":
            continue
        first = file.cut or None
        # A 408 or a 429 is a failed attempt: the same request again, after
        # the next pause of the schedule, four attempts in all.
        failed = min(busy, 4)
        requests += [(index, first)] * failed
        waits += BACKOFF[:failed]
        busy -= failed
        if failed == 4:
            return requests, False, waits
        requests.append((index, first))
        if kind == "surplus":
            return requests, False, waits
        refused = kind in ("416", "misfit")
        # Other bytes, completed: the digest differs, and the file is
        # downloaded once more.
        differs = file.part == "shorter-other" and kind != "ignores-ranges"
        if first is not None and (refused or differs):
            requests.append((index, None))
    return requests, True, waits


# ---------------------------------------------------------------------------
# The property
# ---------------------------------------------------------------------------


def ensure(spec, store, source, waits, progress):
    """One call of the weights step. Returns the directory, or the
    ``WeightsUnavailable`` it raised."""
    try:
        return weights.ensure_files(
            spec, store,
            lambda downloaded, total: progress.append((downloaded, total)),
            threading.Event(), source=source,
            wait=lambda seconds, cancel: waits.append(seconds),
            clock=lambda: 0.0, free_space=lambda path: 2 ** 40)
    except weights.WeightsUnavailable as error:
        return error


def assert_every_file_is_verified(store, case):
    for path, file in zip(paths_of(store, case), case.files):
        assert read(path) == file.content, path
        assert marker_fits(path, sha256(file.content)), path


@settings(deadline=None)
@given(case=cases())
def test_only_verified_files_are_returned_and_only_missing_bytes_requested(
        case):
    """**Feature: llamacpp-engine-support, Property 8: Weights verification and resume**

    **Validates: Requirements 6.2, 6.3, 6.4, 6.5, 6.6, 6.10, 17.6**

    For any store content and any source: the call makes exactly the
    requests the rules give, each from the byte after the last one that the
    partial file holds then, and none for a file that is in the store with
    its registered bytes; it pauses 30, 120 and 480 s after a 408 or a 429
    and fails at the fourth; it returns the model's directory only with
    every file in it at its registered size and SHA-256, marked verified,
    and with no partial file of a file it brought there. A source that
    sends more bytes than are registered fails the call at that request,
    and no partial file of that file stays. Whatever the call left behind,
    the next call, with a source that serves ranges, puts every file in
    place, and the call after that makes no request.
    """
    spec = specification(case)
    total = sum(len(file.content) for file in case.files)
    requests, succeeds, pauses = expected(case)
    with tempfile.TemporaryDirectory() as root:
        store = os.path.join(root, "weights")
        directory = directory_of(store)
        paths = paths_of(store, case)
        fill(store, case)

        source = Source(store, case, case.source)
        waits, progress = [], []
        outcome = ensure(spec, store, source, waits, progress)

        assert source.requests == requests
        assert waits == pauses
        assert bool(progress) == bool(requests)
        assert all(0 <= downloaded <= count == total
                   for downloaded, count in progress)
        if succeeds:
            assert outcome == directory
            assert_every_file_is_verified(store, case)
            for path, file in zip(paths, case.files):
                if file.final not in RIGHT:
                    assert not os.path.lexists(path + ".part"), path
        else:
            assert isinstance(outcome, weights.WeightsUnavailable)
            failed = paths[requests[-1][0]]
            assert failed in str(outcome)
            # The partial file is kept for the next call, except after an
            # answer with more bytes than are registered.
            assert os.path.lexists(failed + ".part") == (
                case.source[0] != "surplus")

        # The next call, with a source that serves ranges.
        healthy = Source(store, case, ("ranges",))
        waits, progress = [], []
        assert ensure(spec, store, healthy, waits, progress) == directory
        assert waits == []
        assert_every_file_is_verified(store, case)
        if succeeds:
            assert healthy.requests == [] and progress == []

        # With every file verified, nothing is requested.
        idle = Source(store, case, ("ranges",))
        assert ensure(spec, store, idle, waits, progress) == directory
        assert idle.requests == []
        assert_every_file_is_verified(store, case)
