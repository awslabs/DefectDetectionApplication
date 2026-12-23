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
"""Links, owners and modes in the weights store (llamacpp-engine-support).

``ensure_files`` over a temporary store that holds symbolic links and files
with a second name outside the store, as a file has that was put there by a
hard link. The source is a function of this file.

* A symbolic link at the name of a model file, of a partial file or of a
  marker fails the load. Its target is neither read nor written, whether
  or not it exists.
* A verified partial file with one link gets the backend's owner and group
  and mode 0644 before it is renamed into place, through the two module
  names a test replaces. One with two links gets neither and is renamed as
  it is.
* A file with a second name is never written into. A corrupt model file is
  discarded by its name, a partial file is not appended to, and a marker
  is replaced by a new file: the other name keeps what it had.
* Every file of the store is opened with ``O_NOFOLLOW``, and a new one
  with ``O_CREAT | O_EXCL`` as well.
* What is not a regular file fails the load, and a FIFO does not hold it.
* The directories and files the step makes have modes 0755 and 0644.

Runs under ``--noconftest`` and needs pytest and Requests. No test needs
root: the owner a file is given is the owner the test runs as.

**Validates: Requirements 6.4, 17.3, 17.10**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_weights_links.py \
        -q -p no:cacheprovider --noconftest
"""
import ast
import hashlib
import json
import logging
import os
import re
import stat
import threading

import pytest

from llamacpp_runtime import weights
from llamacpp_runtime.repository import parse_document

MODEL = "model-a"
REPO = "org/model-a"
REVISION = "a" * 40

CONTENT = bytes(range(40))
OTHER = bytes(range(100, 140))


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def specification(path="model-a.gguf", content=CONTENT):
    """The validated ``model.json`` of a model with one file."""
    return parse_document({
        "schema_version": 1, "engine": "llamacpp", "model_name": MODEL,
        "source": {"huggingface_repo": REPO, "revision": REVISION,
                   "files": [{"role": "model", "path": path,
                              "size": len(content),
                              "sha256": sha256(content)}]},
        "engine_configuration": {
            "ctx_size": 4096, "image_min_tokens": 1024,
            "image_max_tokens": None, "cache_ram_mib": 0,
            "target_gpu_memory_mib": None},
    }, MODEL)


class Source:
    """An in-process source that serves ranges of ``content``.
    ``requests`` are the ``Range`` headers of its requests, ``None`` for a
    request without one."""

    def __init__(self, content=CONTENT):
        self.content = content
        self.requests = []

    def __call__(self, url, headers):
        self.requests.append(headers.get("Range"))
        if "Range" not in headers:
            return 200, {}, iter([self.content])
        first = int(re.fullmatch(
            r"bytes=([0-9]+)-", headers["Range"]).group(1))
        return 206, {"Content-Range": "bytes {0}-{1}/{2}".format(
            first, len(self.content) - 1, len(self.content))}, iter(
                [self.content[first:]])


def write(path, data, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)
    os.chmod(path, mode)


def read(path):
    with open(path, "rb") as handle:
        return handle.read()


def seen(path):
    """What a file is: its bytes and everything of its status that a
    write, a change of its owner or mode, or a new name would change."""
    status = os.stat(path)
    return (read(path), status.st_ino, status.st_mode, status.st_uid,
            status.st_gid, status.st_size, status.st_mtime_ns,
            status.st_ctime_ns, status.st_nlink)


class Store:
    """A temporary weights store beside a directory that is not part of
    it."""

    def __init__(self, root):
        self.path = str(root / "llamacpp" / "weights")
        self.directory = os.path.join(self.path, "org--model-a", REVISION)
        self.model = os.path.join(self.directory, "model-a.gguf")
        self.part = self.model + ".part"
        self.marker = self.model + ".dda-verified.json"
        #: A file outside the store, as an operator's own copy is.
        self.outside = str(root / "outside" / "owner.gguf")
        os.makedirs(self.directory)
        os.makedirs(os.path.dirname(self.outside))
        self.source = Source()

    def ensure(self, spec=None, wait=lambda seconds, cancel: None):
        return weights.ensure_files(
            spec or specification(), self.path,
            lambda downloaded, total: None, threading.Event(),
            source=self.source, wait=wait, clock=lambda: 0.0,
            free_space=lambda path: 2 ** 40)

    def names(self):
        return sorted(os.listdir(self.directory))


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


class Recorder:
    """Stands in for ``fchown`` and ``fchmod`` of the weights module. Each
    call is recorded with the file behind its descriptor and with what
    the store's names led to then."""

    def __init__(self, store, monkeypatch):
        self.store = store
        self.calls = []
        monkeypatch.setattr(weights, "fchown", self.fchown)
        monkeypatch.setattr(weights, "fchmod", self.fchmod)

    def _record(self, call, descriptor, *arguments):
        self.calls.append((
            call, arguments, os.fstat(descriptor).st_ino,
            os.stat(self.store.part).st_ino,
            os.path.lexists(self.store.model)))

    def fchown(self, descriptor, uid, gid):
        self._record("fchown", descriptor, uid, gid)

    def fchmod(self, descriptor, mode):
        self._record("fchmod", descriptor, mode)


# ---------------------------------------------------------------------------
# Symbolic links
# ---------------------------------------------------------------------------


def fitting_marker(path):
    status = os.stat(path)
    return json.dumps({
        "sha256": sha256(CONTENT), "size": status.st_size,
        "mtime_ns": status.st_mtime_ns}).encode("utf-8")


@pytest.mark.parametrize("name", ["model", "part", "marker"])
@pytest.mark.parametrize("target_exists", [True, False])
def test_a_symbolic_link_at_a_name_of_the_store_fails_the_load(
        store, monkeypatch, name, target_exists):
    """Each link leads to what the step would accept if it followed it:
    the registered bytes for the model file, their first ten for the
    partial file, and for the marker a record that fits the model file."""
    recorder = Recorder(store, monkeypatch)
    link = {"model": store.model, "part": store.part,
            "marker": store.marker}[name]
    if name == "marker":
        write(store.model, CONTENT)
    if target_exists:
        write(store.outside, {
            "model": CONTENT, "part": CONTENT[:10],
            "marker": fitting_marker(store.model) if name == "marker"
            else b""}[name], mode=0o600)
        before = seen(store.outside)
    os.symlink(store.outside, link)
    names = store.names()

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure()

    assert str(raised.value) == (
        "{0} is a symbolic link, which is not followed".format(link))
    assert store.source.requests == []
    assert recorder.calls == []
    # The link is where it was, and so is everything beside it.
    assert os.path.islink(link) and os.readlink(link) == store.outside
    assert store.names() == names
    # Its target was neither read nor written, nor made.
    if target_exists:
        assert seen(store.outside) == before
    else:
        assert not os.path.lexists(store.outside)


def test_a_link_at_the_marker_of_a_missing_file_fails_before_a_download(
        store):
    write(store.outside, b"{}")
    before = seen(store.outside)
    os.symlink(store.outside, store.marker)

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure()

    assert str(raised.value) == (
        "{0} is a symbolic link, which is not followed".format(store.marker))
    assert store.source.requests == []
    assert seen(store.outside) == before


# ---------------------------------------------------------------------------
# The owner and the mode of a verified partial file
# ---------------------------------------------------------------------------


def test_a_verified_partial_file_with_one_link_gets_owner_and_mode(
        store, monkeypatch):
    """Both through the descriptor of the file that was hashed, and both
    before the file has the model file's name."""
    recorder = Recorder(store, monkeypatch)
    write(store.part, CONTENT, mode=0o600)
    inode = os.stat(store.part).st_ino

    assert store.ensure() == store.directory

    assert recorder.calls == [
        ("fchown", (os.geteuid(), os.getegid()), inode, inode, False),
        ("fchmod", (0o644,), inode, inode, False)]
    assert os.stat(store.model).st_ino == inode
    assert store.source.requests == []


def test_a_downloaded_file_gets_owner_and_mode_before_its_rename(
        store, monkeypatch):
    recorder = Recorder(store, monkeypatch)

    assert store.ensure() == store.directory

    inode = os.stat(store.model).st_ino
    assert recorder.calls == [
        ("fchown", (os.geteuid(), os.getegid()), inode, inode, False),
        ("fchmod", (0o644,), inode, inode, False)]
    assert store.source.requests == [None]


def test_a_partial_file_that_was_left_with_another_mode_becomes_readable(
        store):
    """With the module's own two calls: a partial file that another
    program left with mode 0600 is a model file with mode 0644."""
    write(store.part, CONTENT, mode=0o600)

    assert store.ensure() == store.directory

    status = os.stat(store.model)
    assert stat.S_IMODE(status.st_mode) == 0o644
    assert (status.st_uid, status.st_gid) == (os.geteuid(), os.getegid())
    assert read(store.model) == CONTENT


def test_a_verified_partial_file_with_two_links_is_renamed_as_it_is(
        store, monkeypatch):
    recorder = Recorder(store, monkeypatch)
    write(store.outside, CONTENT, mode=0o600)
    os.link(store.outside, store.part)
    before = seen(store.outside)

    assert store.ensure() == store.directory

    assert recorder.calls == []
    # The model file is that file under a new name, which is all that
    # changed: it has the bytes, the owner, the mode, the modification
    # time and the two links it had.
    assert without_change_time(seen(store.model)) == without_change_time(
        before)
    assert seen(store.outside) == seen(store.model)
    assert store.names() == ["model-a.gguf", "model-a.gguf.dda-verified.json"]
    assert store.source.requests == []


# ---------------------------------------------------------------------------
# Files with a second name
# ---------------------------------------------------------------------------


def without_change_time(found):
    """What ``seen`` gives, without the change time: a new name and a
    name less each set that time and nothing else."""
    return found[:7] + (found[8],)


def unlinked(before):
    """What a file is after one of its names was removed and nothing
    else: one link fewer."""
    return before[:7] + (before[8] - 1,)


@pytest.mark.parametrize("content", [OTHER, CONTENT[:39], CONTENT + b"!"],
                         ids=["other-bytes", "shorter", "longer"])
def test_a_corrupt_file_with_a_second_name_is_discarded_by_its_name(
        store, content):
    write(store.outside, content)
    os.link(store.outside, store.model)
    before = seen(store.outside)

    assert store.ensure() == store.directory

    # The other name keeps the file: its bytes, owner, mode and time.
    assert without_change_time(seen(store.outside)) == unlinked(before)
    # The model file is a new file.
    assert read(store.model) == CONTENT
    assert os.stat(store.model).st_ino != before[1]
    assert os.stat(store.model).st_nlink == 1
    assert store.source.requests == [None]


def test_a_short_partial_file_with_a_second_name_is_not_appended_to(
        store, caplog):
    write(store.outside, CONTENT[:10])
    os.link(store.outside, store.part)
    before = seen(store.outside)

    with caplog.at_level(logging.WARNING, logger="llamacpp_runtime.weights"):
        assert store.ensure() == store.directory

    assert [record.getMessage() for record in caplog.records] == [
        "llama.cpp model model-a: the partial file {0} has 2 links, and "
        "nothing is written into a file that has a second name; its name "
        "is removed from the weights store and the download starts from "
        "byte 0 in a new file".format(store.part)]
    # From byte 0, and not from byte 10.
    assert store.source.requests == [None]
    # The other name keeps its ten bytes.
    assert without_change_time(seen(store.outside)) == unlinked(before)
    assert read(store.outside) == CONTENT[:10]
    # The download went into a new file with one link.
    assert read(store.model) == CONTENT
    assert os.stat(store.model).st_ino != before[1]
    assert os.stat(store.model).st_nlink == 1
    assert store.names() == ["model-a.gguf", "model-a.gguf.dda-verified.json"]


def test_a_second_name_that_appears_between_two_attempts_ends_the_append(
        store, caplog):
    """The link count is read before every attempt. The first attempt of
    this download brings eight bytes and fails. During the pause the
    partial file gets a second name outside the store, and the second
    attempt writes nothing more into it."""
    def breaking(url, headers):
        def body():
            yield CONTENT[:8]
            raise OSError("connection reset")

        return 200, {}, body()

    serving = store.source
    answers = [breaking, serving]
    requests = []

    def source(url, headers):
        requests.append(headers.get("Range"))
        return answers.pop(0)(url, headers)

    def linked_during_the_pause(seconds, cancel):
        os.link(store.part, store.outside)

    store.source = source
    with caplog.at_level(logging.WARNING, logger="llamacpp_runtime.weights"):
        assert store.ensure(
            wait=linked_during_the_pause) == store.directory

    # From byte 0 again, and not from byte 8.
    assert requests == [None, None]
    assert read(store.outside) == CONTENT[:8]
    assert os.stat(store.outside).st_nlink == 1
    assert read(store.model) == CONTENT
    assert os.stat(store.model).st_ino != os.stat(store.outside).st_ino
    assert os.stat(store.model).st_nlink == 1
    assert [record.getMessage() for record in caplog.records][1] == (
        "llama.cpp model model-a: the partial file {0} has 2 links, and "
        "nothing is written into a file that has a second name; its name "
        "is removed from the weights store and the download starts from "
        "byte 0 in a new file".format(store.part))


@pytest.mark.parametrize("content", [CONTENT + b"!", OTHER],
                         ids=["longer", "other-bytes"])
def test_a_partial_file_with_a_second_name_that_fails_keeps_its_bytes(
        store, content):
    """Longer than the registered size, or of that size with other bytes:
    the name goes, the file stays as it is under its other name, and the
    download starts from byte 0."""
    write(store.outside, content)
    os.link(store.outside, store.part)
    before = seen(store.outside)

    assert store.ensure() == store.directory

    assert store.source.requests == [None]
    assert without_change_time(seen(store.outside)) == unlinked(before)
    assert read(store.model) == CONTENT
    assert os.stat(store.model).st_ino != before[1]


@pytest.mark.parametrize("downloaded", [False, True])
def test_a_marker_with_a_second_name_is_replaced_by_a_new_file(
        store, downloaded):
    """The marker no longer fits: it records another modification time,
    or its file is gone and is downloaded."""
    stale = json.dumps({"sha256": sha256(CONTENT), "size": 40,
                        "mtime_ns": 1}).encode("utf-8")
    write(store.outside, stale)
    os.link(store.outside, store.marker)
    if not downloaded:
        write(store.model, CONTENT)
    before = seen(store.outside)

    assert store.ensure() == store.directory

    assert without_change_time(seen(store.outside)) == unlinked(before)
    assert read(store.outside) == stale
    assert os.stat(store.marker).st_ino != before[1]
    assert os.stat(store.marker).st_nlink == 1
    assert read(store.marker) == fitting_marker(store.model)
    assert store.source.requests == ([None] if downloaded else [])


def test_a_model_file_with_a_second_name_that_verifies_is_left_as_it_is(
        store, monkeypatch):
    """A file that was put into the store by a hard link: it is hashed,
    its marker is written beside it, and nothing of the file changes."""
    recorder = Recorder(store, monkeypatch)
    write(store.outside, CONTENT, mode=0o640)
    os.link(store.outside, store.model)
    before = seen(store.outside)

    assert store.ensure() == store.directory
    # And at the next load, which reads the marker.
    assert store.ensure() == store.directory

    assert recorder.calls == []
    assert seen(store.outside) == before
    assert seen(store.model) == before
    assert read(store.marker) == fitting_marker(store.model)
    assert store.source.requests == []


# ---------------------------------------------------------------------------
# How the files of the store are opened
# ---------------------------------------------------------------------------


def test_every_file_of_the_store_is_opened_without_following_a_link(
        store, monkeypatch):
    """Four loads that between them verify a file, discard one, resume a
    download, start one, and write and replace a marker."""
    real_open = os.open
    opened = []

    def recording_open(path, flags, *arguments, **options):
        if str(path).startswith(store.path):
            opened.append((os.path.basename(path), flags))
        return real_open(path, flags, *arguments, **options)

    monkeypatch.setattr(os, "open", recording_open)

    assert store.ensure() == store.directory            # a download
    os.utime(store.model, ns=(1, 1))
    assert store.ensure() == store.directory            # a marker replaced
    write(store.model, OTHER)
    write(store.part, CONTENT[:10])
    assert store.ensure() == store.directory            # discarded, resumed
    assert store.ensure() == store.directory            # verified
    monkeypatch.undo()

    assert {name for name, _ in opened} == {
        "model-a.gguf", "model-a.gguf.part",
        "model-a.gguf.dda-verified.json"}
    for name, flags in opened:
        assert flags & os.O_NOFOLLOW, name
        assert bool(flags & os.O_CREAT) == bool(flags & os.O_EXCL), name
    # A marker and a new partial file are made, and never truncated.
    created = {name for name, flags in opened if flags & os.O_CREAT}
    assert created == {"model-a.gguf.part", "model-a.gguf.dda-verified.json"}
    assert not any(flags & os.O_TRUNC for _, flags in opened)
    assert store.source.requests == [None, "bytes=10-"]


def test_the_module_opens_files_only_through_os_open():
    """So that the test above sees every open: the module calls neither
    the built-in ``open`` nor another function that opens a path."""
    with open(weights.__file__, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())

    calls = {ast.unparse(node.func) for node in ast.walk(tree)
             if isinstance(node, ast.Call)}

    assert "os.open" in calls
    assert not calls & {
        "open", "io.open", "os.fdopen", "os.truncate", "os.link",
        "os.symlink", "shutil.copy", "shutil.copyfile", "shutil.copy2",
        "shutil.move", "os.replace", "os.chmod", "os.chown", "os.lchown"}
    # The one rename puts a verified partial file into place.
    assert sum(1 for node in ast.walk(tree) if isinstance(node, ast.Call)
               and ast.unparse(node.func) == "os.rename") == 1


# ---------------------------------------------------------------------------
# What is not a regular file
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["model", "part", "marker"])
@pytest.mark.parametrize("kind", ["directory", "fifo"])
def test_what_is_not_a_regular_file_fails_the_load(store, name, kind):
    """A FIFO among it: opening one for reading would wait for a writer,
    and the load does not wait."""
    path = {"model": store.model, "part": store.part,
            "marker": store.marker}[name]
    if kind == "directory":
        os.mkdir(path)
    else:
        os.mkfifo(path)

    with pytest.raises(weights.WeightsUnavailable) as raised:
        store.ensure()

    assert str(raised.value) == "{0} is not a regular file".format(path)
    assert store.source.requests == []
    assert os.path.lexists(path)


# ---------------------------------------------------------------------------
# What the step makes
# ---------------------------------------------------------------------------


def test_directories_are_made_with_mode_0755_and_files_with_0644(tmp_path):
    store = Store(tmp_path)
    os.rmdir(store.directory)
    os.rmdir(os.path.dirname(store.directory))
    os.rmdir(store.path)
    path = os.path.join(store.directory, "q4", "model-a.gguf")
    mask = os.umask(0o022)
    try:
        assert store.ensure(
            specification("q4/model-a.gguf")) == store.directory
    finally:
        os.umask(mask)

    for directory in (store.path, os.path.dirname(store.directory),
                      store.directory, os.path.dirname(path)):
        assert stat.S_IMODE(os.stat(directory).st_mode) == 0o755, directory
    for name in (path, path + ".dda-verified.json"):
        assert stat.S_IMODE(os.stat(name).st_mode) == 0o644, name
        assert os.stat(name).st_nlink == 1
    assert read(path) == CONTENT
    assert sorted(os.listdir(os.path.dirname(path))) == [
        "model-a.gguf", "model-a.gguf.dda-verified.json"]
