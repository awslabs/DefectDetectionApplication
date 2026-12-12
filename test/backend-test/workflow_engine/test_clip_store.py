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
"""The clip folder as LocalServer reads it (deployed-workflow-clip-playback
Requirements 1.3, 1.4, 2.4, 3.1, 3.5 to 3.7, 5.2 and 5.3).

``ClipStore.view`` is one read of a workflow's clip folder,
``ClipStore.open_media`` opens one clip's media, and the removal functions
are what the retention pass uses. Everything runs on temporary
directories.
"""
import json
import logging
import os
import stat
import tempfile

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from workflow_engine.clips import store as clip_store
from workflow_engine.clips.store import (
    MAX_RECORD_BYTES,
    MAX_REMOVE_DEPTH,
    ClipStore,
    is_clip_id,
    parse_record,
)

WORKFLOW_ID = "wf-people"
BASE_TS = 1797026710000


def record_for(clip_id, media, workflow_id=WORKFLOW_ID, start_ts=BASE_TS, **fields):
    record = {
        "schema": "dda.clip.v1",
        "clipId": clip_id,
        "workflowId": workflow_id,
        "startTs": start_ts,
        "endTs": start_ts + 5000,
        "durationS": 5.0,
        "file": {
            "name": clip_id + ".mp4",
            "bytes": len(media),
            "sha256": "ab" * 32,
        },
    }
    record.update(fields)
    return record


def folder_of(root, workflow_id=WORKFLOW_ID):
    return os.path.join(str(root), workflow_id)


def write(path, data):
    with open(path, "wb") as handle:
        handle.write(data)


def publish(root, clip_id, media=b"media-bytes", workflow_id=WORKFLOW_ID,
            start_ts=BASE_TS, **fields):
    """Publish a clip as the contract says: both files under names that
    begin with a dot, the media renamed first, the record last."""
    folder = folder_of(root, workflow_id)
    os.makedirs(folder, exist_ok=True)
    media_tmp = os.path.join(folder, "." + clip_id + ".mp4.tmp")
    record_tmp = os.path.join(folder, "." + clip_id + ".json.tmp")
    write(media_tmp, media)
    os.rename(media_tmp, os.path.join(folder, clip_id + ".mp4"))
    record = record_for(clip_id, media, workflow_id, start_ts, **fields)
    write(record_tmp, json.dumps(record).encode("utf-8"))
    os.rename(record_tmp, os.path.join(folder, clip_id + ".json"))
    return record


def open_descriptors():
    return len(os.listdir("/proc/self/fd"))


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "clips"
    path.mkdir()
    return path


@pytest.fixture
def store(root):
    return ClipStore(str(root))


@pytest.fixture
def opened(monkeypatch):
    """The first argument of every ``os.open`` made while the test runs."""
    calls = []
    real_open = os.open

    def recording_open(path, flags, mode=0o777, *, dir_fd=None):
        calls.append(path)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", recording_open)
    return calls


def record_opens(calls):
    return [name for name in calls if str(name).endswith(".json")]


class TestView:
    def test_a_workflow_without_a_folder_has_no_view(self, store):
        assert store.view(WORKFLOW_ID) is None

    def test_an_absent_root_has_no_view(self, tmp_path):
        assert ClipStore(str(tmp_path / "absent")).view(WORKFLOW_ID) is None

    @pytest.mark.parametrize("workflow_id", ["", ".", "..", "a/b", "/etc", "a\x00b", "w" * 256, None])
    def test_an_id_that_cannot_name_a_folder_has_no_view(self, store, root, workflow_id):
        publish(root, "clip-1")
        assert store.view(workflow_id) is None

    def test_an_empty_folder(self, store, root):
        os.makedirs(folder_of(root))
        view = store.view(WORKFLOW_ID)
        assert view.workflow_id == WORKFLOW_ID
        assert (view.clips, view.skipped, view.strays, view.bytes) == ((), 0, (), 0)

    def test_a_published_clip(self, store, root):
        record = publish(root, "clip-1", media=b"0123456789", title="Pass 1")
        view = store.view(WORKFLOW_ID)
        assert view.skipped == 0 and view.strays == ()
        (clip,) = view.clips
        assert clip.clip_id == "clip-1"
        assert clip.record == record
        assert clip.start_ts == BASE_TS
        assert clip.media_bytes == 10
        record_path = os.path.join(folder_of(root), "clip-1.json")
        assert clip.record_bytes == os.path.getsize(record_path)
        assert clip.published_at_ms == os.stat(record_path).st_mtime_ns // 1000000
        assert view.bytes == clip.record_bytes + clip.media_bytes

    def test_clips_are_ordered_newest_first_then_by_id(self, store, root):
        publish(root, "b", start_ts=BASE_TS + 10)
        publish(root, "a", start_ts=BASE_TS + 10)
        publish(root, "old", start_ts=BASE_TS)
        publish(root, "new", start_ts=BASE_TS + 20)
        view = store.view(WORKFLOW_ID)
        assert [clip.clip_id for clip in view.clips] == ["new", "b", "a", "old"]

    def test_a_workflow_sees_its_own_clips_only(self, store, root):
        publish(root, "mine")
        publish(root, "theirs", workflow_id="wf-other")
        assert [clip.clip_id for clip in store.view(WORKFLOW_ID).clips] == ["mine"]
        assert [clip.clip_id for clip in store.view("wf-other").clips] == ["theirs"]

    def test_records_that_break_a_rule_are_skipped_and_become_strays(self, store, root):
        publish(root, "good")
        folder = folder_of(root)
        write(os.path.join(folder, "not-json.json"), b"{")
        write(os.path.join(folder, "not-json.mp4"), b"media")
        write(os.path.join(folder, "no-media.json"),
              json.dumps(record_for("no-media", b"media")).encode())
        write(os.path.join(folder, "short.json"),
              json.dumps(record_for("short", b"media-bytes")).encode())
        write(os.path.join(folder, "short.mp4"), b"media")
        write(os.path.join(folder, "other-name.json"),
              json.dumps(record_for("renamed", b"media")).encode())
        write(os.path.join(folder, "other-name.mp4"), b"media")
        view = store.view(WORKFLOW_ID)
        assert [clip.clip_id for clip in view.clips] == ["good"]
        assert view.skipped == 4
        assert sorted(stray.name for stray in view.strays) == [
            "no-media.json", "not-json.json", "not-json.mp4",
            "other-name.json", "other-name.mp4", "short.json", "short.mp4",
        ]
        on_disk = sum(os.path.getsize(os.path.join(folder, name))
                      for name in os.listdir(folder))
        assert view.bytes == on_disk

    def test_everything_that_is_not_a_clip_is_a_stray(self, store, root):
        publish(root, "good")
        folder = folder_of(root)
        write(os.path.join(folder, ".good-2.mp4.tmp"), b"being written")
        write(os.path.join(folder, ".hidden.json"), b"{}")
        write(os.path.join(folder, "orphan.mp4"), b"media without a record")
        write(os.path.join(folder, "notes.txt"), b"notes")
        write(os.path.join(folder, "a.b.json"), b"{}")
        write(os.path.join(folder, "good.upload.json"), b"{}")
        os.symlink("/etc/hostname", os.path.join(folder, "link"))
        os.makedirs(os.path.join(folder, "sub", "deeper"))
        write(os.path.join(folder, "sub", "one"), b"12345")
        write(os.path.join(folder, "sub", "deeper", "two"), b"1234567")
        view = store.view(WORKFLOW_ID)
        assert [clip.clip_id for clip in view.clips] == ["good"]
        assert view.skipped == 0
        strays = {stray.name: stray for stray in view.strays}
        assert sorted(strays) == [
            ".good-2.mp4.tmp", ".hidden.json", "a.b.json", "good.upload.json",
            "link", "notes.txt", "orphan.mp4", "sub",
        ]
        assert strays["sub"].is_dir and strays["sub"].bytes == 12
        assert not strays["link"].is_dir
        assert strays["orphan.mp4"].bytes == len(b"media without a record")
        clip = view.clips[0]
        assert view.bytes == (clip.record_bytes + clip.media_bytes
                              + sum(stray.bytes for stray in view.strays))

    def test_a_stray_changes_when_its_content_or_its_entry_does(self, store, root):
        folder = folder_of(root)
        os.makedirs(folder)
        path = os.path.join(folder, "old-file")
        write(path, b"x")
        os.utime(path, (1000000000, 1000000000))  # an old modification time
        (stray,) = store.view(WORKFLOW_ID).strays
        status = os.stat(path)
        assert status.st_mtime == 1000000000
        assert stray.changed_at == status.st_ctime > 1000000000

    def test_a_subdirectory_changes_when_something_inside_it_does(self, store, root):
        folder = folder_of(root)
        os.makedirs(os.path.join(folder, "sub"))
        os.utime(os.path.join(folder, "sub"), (1000000000, 1000000000))
        inner = os.path.join(folder, "sub", "inner")
        write(inner, b"x")
        (stray,) = store.view(WORKFLOW_ID).strays
        assert stray.changed_at >= os.stat(inner).st_mtime

    def test_the_folder_view_carries_the_folders_own_change_time(self, store, root):
        os.makedirs(folder_of(root))
        status = os.stat(folder_of(root))
        assert store.view(WORKFLOW_ID).changed_at == max(status.st_mtime, status.st_ctime)


class TestPublishingSequence:
    """Requirement 1.4: a clip counts as published from the moment its
    record has its final name, and not before."""

    def test_step_by_step(self, store, root):
        folder = folder_of(root)
        media = b"the media bytes"

        os.makedirs(folder)
        assert store.view(WORKFLOW_ID).clips == ()

        write(os.path.join(folder, ".clip-1.mp4.tmp"), media[:5])
        view = store.view(WORKFLOW_ID)
        assert (view.clips, view.skipped) == ((), 0)
        assert [stray.name for stray in view.strays] == [".clip-1.mp4.tmp"]

        write(os.path.join(folder, ".clip-1.mp4.tmp"), media)
        os.rename(os.path.join(folder, ".clip-1.mp4.tmp"),
                  os.path.join(folder, "clip-1.mp4"))
        view = store.view(WORKFLOW_ID)
        assert (view.clips, view.skipped) == ((), 0)
        assert [stray.name for stray in view.strays] == ["clip-1.mp4"]
        assert store.open_media(WORKFLOW_ID, "clip-1") is None

        write(os.path.join(folder, ".clip-1.json.tmp"),
              json.dumps(record_for("clip-1", media)).encode())
        view = store.view(WORKFLOW_ID)
        assert (view.clips, view.skipped) == ((), 0)
        assert sorted(stray.name for stray in view.strays) == [
            ".clip-1.json.tmp", "clip-1.mp4"]
        assert store.open_media(WORKFLOW_ID, "clip-1") is None

        os.rename(os.path.join(folder, ".clip-1.json.tmp"),
                  os.path.join(folder, "clip-1.json"))
        view = store.view(WORKFLOW_ID)
        assert [clip.clip_id for clip in view.clips] == ["clip-1"]
        assert (view.skipped, view.strays) == (0, ())
        opened_media = store.open_media(WORKFLOW_ID, "clip-1")
        assert opened_media is not None
        os.close(opened_media.fd)

    def test_a_record_renamed_before_its_media_is_skipped_until_the_media_arrives(
            self, store, root, caplog):
        folder = folder_of(root)
        os.makedirs(folder)
        media = b"media"
        write(os.path.join(folder, "clip-1.json"),
              json.dumps(record_for("clip-1", media)).encode())
        with caplog.at_level(logging.WARNING, logger=clip_store.__name__):
            for _ in range(3):
                view = store.view(WORKFLOW_ID)
                assert (view.clips, view.skipped) == ((), 1)
        assert [record.getMessage() for record in caplog.records] == [
            "Clip record clip-1.json of workflow 'wf-people' is not listed "
            "or served: media_missing"]
        write(os.path.join(folder, "clip-1.mp4"), media)
        view = store.view(WORKFLOW_ID)
        assert [clip.clip_id for clip in view.clips] == ["clip-1"]
        assert view.skipped == 0

    def test_a_clip_published_while_the_directory_is_read_is_not_reported_as_broken(
            self, store, root, monkeypatch):
        """A scan can pass the place of the media before the media is
        renamed into it, and still meet the record."""
        folder = folder_of(root)
        publish(root, "late")
        real_scandir = os.scandir

        class WithoutTheMedia:
            def __init__(self, target):
                self._scan = real_scandir(target)

            def __enter__(self):
                return (entry for entry in self._scan if entry.name != "late.mp4")

            def __exit__(self, *exc_info):
                self._scan.close()

        monkeypatch.setattr(os, "scandir", WithoutTheMedia)
        view = store.view(WORKFLOW_ID)
        monkeypatch.undo()
        assert [clip.clip_id for clip in view.clips] == ["late"]
        assert view.skipped == 0
        assert view.bytes == sum(os.path.getsize(os.path.join(folder, name))
                                 for name in os.listdir(folder))


class TestRecordCache:
    """Requirement 3.7: a record whose file has not changed is not read
    again."""

    def test_an_unchanged_record_is_read_once(self, store, root, opened):
        publish(root, "clip-1")
        publish(root, "clip-2")
        for _ in range(4):
            assert len(store.view(WORKFLOW_ID).clips) == 2
        assert sorted(record_opens(opened)) == ["clip-1.json", "clip-2.json"]

    def test_only_a_changed_record_is_read_again(self, store, root, opened):
        publish(root, "clip-1", title="first")
        publish(root, "clip-2")
        store.view(WORKFLOW_ID)
        del opened[:]
        os.unlink(os.path.join(folder_of(root), "clip-1.json"))
        os.unlink(os.path.join(folder_of(root), "clip-1.mp4"))
        publish(root, "clip-1", title="second")
        view = store.view(WORKFLOW_ID)
        assert record_opens(opened) == ["clip-1.json"]
        titles = {clip.clip_id: clip.record.get("title") for clip in view.clips}
        assert titles == {"clip-1": "second", "clip-2": None}

    def test_a_broken_record_is_read_and_reported_once(self, store, root, opened, caplog):
        folder = folder_of(root)
        os.makedirs(folder)
        write(os.path.join(folder, "broken.json"), b"{")
        with caplog.at_level(logging.WARNING, logger=clip_store.__name__):
            for _ in range(3):
                assert store.view(WORKFLOW_ID).skipped == 1
        assert record_opens(opened) == ["broken.json"]
        assert [record.getMessage() for record in caplog.records] == [
            "Clip record broken.json of workflow 'wf-people' is not listed "
            "or served: not_json"]
        caplog.clear()
        write(os.path.join(folder, "broken.json"), b"[1]")
        os.utime(os.path.join(folder, "broken.json"), ns=(1, 1))
        with caplog.at_level(logging.WARNING, logger=clip_store.__name__):
            for _ in range(3):
                assert store.view(WORKFLOW_ID).skipped == 1
        assert [record.getMessage() for record in caplog.records] == [
            "Clip record broken.json of workflow 'wf-people' is not listed "
            "or served: not_object"]

    def test_the_media_is_checked_on_every_read(self, store, root, opened):
        publish(root, "clip-1", media=b"0123456789")
        media_path = os.path.join(folder_of(root), "clip-1.mp4")
        assert len(store.view(WORKFLOW_ID).clips) == 1
        write(media_path, b"01234")
        view = store.view(WORKFLOW_ID)
        assert (view.clips, view.skipped) == ((), 1)
        write(media_path, b"9876543210")
        assert len(store.view(WORKFLOW_ID).clips) == 1
        assert record_opens(opened) == ["clip-1.json"]

    def test_a_second_link_to_a_record_is_seen_without_reading_it_again(
            self, store, root, opened):
        publish(root, "clip-1")
        folder = folder_of(root)
        assert len(store.view(WORKFLOW_ID).clips) == 1
        os.link(os.path.join(folder, "clip-1.json"), os.path.join(folder, "second-name"))
        view = store.view(WORKFLOW_ID)
        assert (view.clips, view.skipped) == ((), 1)
        assert store.open_media(WORKFLOW_ID, "clip-1") is None
        os.unlink(os.path.join(folder, "second-name"))
        assert len(store.view(WORKFLOW_ID).clips) == 1
        assert opened.count("clip-1.json") == 2  # the first view, and open_media

    def test_open_media_uses_and_fills_the_cache(self, store, root, opened):
        publish(root, "clip-1")
        for _ in range(3):
            os.close(store.open_media(WORKFLOW_ID, "clip-1").fd)
        store.view(WORKFLOW_ID)
        # open_media opens the record to look at the file it would serve
        # from, and view does not open it again.
        assert opened.count("clip-1.json") == 3
        reads = []
        real_read = os.read

        def counting_read(fd, length):
            reads.append(length)
            return real_read(fd, length)

        os.read, saved = counting_read, os.read
        try:
            os.close(store.open_media(WORKFLOW_ID, "clip-1").fd)
            store.view(WORKFLOW_ID)
        finally:
            os.read = saved
        assert reads == []

    def test_a_folder_that_is_gone_leaves_nothing_cached(self, store, root):
        publish(root, "clip-1", title="first")
        assert store.view(WORKFLOW_ID).clips[0].record["title"] == "first"
        for name in os.listdir(folder_of(root)):
            os.unlink(os.path.join(folder_of(root), name))
        os.rmdir(folder_of(root))
        assert store.view(WORKFLOW_ID) is None
        assert store._cache == {}


class TestLinksAndOddEntries:
    """Requirements 2.3, 2.4, 5.2 and 5.3: nothing is read through a link,
    and only regular files with one link are clips."""

    def test_a_folder_that_is_a_link_is_not_read(self, store, root, tmp_path, caplog):
        elsewhere = tmp_path / "elsewhere"
        publish(elsewhere, "clip-1", workflow_id="real")
        os.symlink(str(elsewhere / "real"), folder_of(root))
        with caplog.at_level(logging.WARNING, logger=clip_store.__name__):
            assert store.view(WORKFLOW_ID) is None
            assert store.view(WORKFLOW_ID) is None
            assert store.open_media(WORKFLOW_ID, "clip-1") is None
        # reported, and at most once a minute
        assert len(caplog.records) == 1
        assert "cannot be read as a directory" in caplog.records[0].getMessage()

    def test_a_folder_that_is_a_file_is_not_read(self, store, root):
        write(folder_of(root), b"a file where the folder would be")
        assert store.view(WORKFLOW_ID) is None
        assert store.open_media(WORKFLOW_ID, "clip-1") is None

    def test_a_root_that_is_a_link_is_not_read(self, tmp_path):
        real = tmp_path / "real"
        publish(real, "clip-1")
        os.symlink(str(real), str(tmp_path / "linked"))
        linked = ClipStore(str(tmp_path / "linked"))
        assert linked.view(WORKFLOW_ID) is None
        assert linked.open_media(WORKFLOW_ID, "clip-1") is None
        assert linked.root_view().exists is False
        assert linked.ensure_root() is False

    def test_a_record_that_is_a_link(self, store, root, tmp_path, opened):
        folder = folder_of(root)
        os.makedirs(folder)
        media = b"media"
        real = tmp_path / "real.json"
        write(str(real), json.dumps(record_for("clip-1", media)).encode())
        os.symlink(str(real), os.path.join(folder, "clip-1.json"))
        write(os.path.join(folder, "clip-1.mp4"), media)
        view = store.view(WORKFLOW_ID)
        assert (view.clips, view.skipped) == ((), 1)
        assert sorted(stray.name for stray in view.strays) == ["clip-1.json", "clip-1.mp4"]
        assert record_opens(opened) == []  # the view does not even try
        assert store.open_media(WORKFLOW_ID, "clip-1") is None

    def test_a_media_file_that_is_a_link(self, store, root, tmp_path):
        folder = folder_of(root)
        os.makedirs(folder)
        media = b"media"
        real = tmp_path / "real.mp4"
        write(str(real), media)
        os.symlink(str(real), os.path.join(folder, "clip-1.mp4"))
        write(os.path.join(folder, "clip-1.json"),
              json.dumps(record_for("clip-1", media)).encode())
        view = store.view(WORKFLOW_ID)
        assert (view.clips, view.skipped) == ((), 1)
        assert store.open_media(WORKFLOW_ID, "clip-1") is None

    def test_a_media_file_with_a_second_link(self, store, root, tmp_path):
        publish(root, "clip-1")
        media_path = os.path.join(folder_of(root), "clip-1.mp4")
        os.link(media_path, str(tmp_path / "second-name"))
        view = store.view(WORKFLOW_ID)
        assert (view.clips, view.skipped) == ((), 1)
        assert store.open_media(WORKFLOW_ID, "clip-1") is None
        os.unlink(str(tmp_path / "second-name"))
        assert len(store.view(WORKFLOW_ID).clips) == 1

    def test_a_file_of_another_owner_linked_in_as_media(self, store, root, tmp_path):
        """What the link count rule is for: a hard link into the folder
        to a file the publisher does not own."""
        secret = tmp_path / "secret"
        write(str(secret), b"not a clip")
        folder = folder_of(root)
        os.makedirs(folder)
        os.link(str(secret), os.path.join(folder, "clip-1.mp4"))
        write(os.path.join(folder, "clip-1.json"),
              json.dumps(record_for("clip-1", b"not a clip")).encode())
        assert store.view(WORKFLOW_ID).clips == ()
        assert store.open_media(WORKFLOW_ID, "clip-1") is None

    def test_a_fifo_named_like_a_media_file_does_not_block(self, store, root):
        folder = folder_of(root)
        os.makedirs(folder)
        os.mkfifo(os.path.join(folder, "clip-1.mp4"))
        write(os.path.join(folder, "clip-1.json"),
              json.dumps(record_for("clip-1", b"media")).encode())
        view = store.view(WORKFLOW_ID)
        assert (view.clips, view.skipped) == ((), 1)
        before = open_descriptors()
        assert store.open_media(WORKFLOW_ID, "clip-1") is None
        assert open_descriptors() == before

    def test_a_fifo_named_like_a_record_does_not_block(self, store, root, opened):
        folder = folder_of(root)
        os.makedirs(folder)
        os.mkfifo(os.path.join(folder, "clip-1.json"))
        write(os.path.join(folder, "clip-1.mp4"), b"media")
        view = store.view(WORKFLOW_ID)
        assert (view.clips, view.skipped) == ((), 1)
        assert record_opens(opened) == []
        before = open_descriptors()
        assert store.open_media(WORKFLOW_ID, "clip-1") is None
        assert open_descriptors() == before

    def test_directories_named_like_a_clip(self, store, root):
        folder = folder_of(root)
        os.makedirs(os.path.join(folder, "a.json"))
        os.makedirs(os.path.join(folder, "b.mp4"))
        write(os.path.join(folder, "b.json"),
              json.dumps(record_for("b", b"media")).encode())
        view = store.view(WORKFLOW_ID)
        assert (view.clips, view.skipped) == ((), 2)
        assert {stray.name: stray.is_dir for stray in view.strays} == {
            "a.json": True, "b.mp4": True, "b.json": False}
        assert store.open_media(WORKFLOW_ID, "a") is None
        assert store.open_media(WORKFLOW_ID, "b") is None

    def test_at_most_8193_bytes_of_a_record_are_read(self, store, root, monkeypatch):
        folder = folder_of(root)
        os.makedirs(folder)
        write(os.path.join(folder, "huge.json"), b"{" + b" " * 100000)
        read = []
        real_read = os.read

        def counting_read(fd, length):
            data = real_read(fd, length)
            read.append(len(data))
            return data

        monkeypatch.setattr(os, "read", counting_read)
        assert store.view(WORKFLOW_ID).skipped == 1
        assert read == []  # its size alone rules it out
        assert store.open_media(WORKFLOW_ID, "huge") is None
        assert read == []
        # A file that grows after it was looked at is still read to the limit only.
        monkeypatch.setattr(clip_store, "_record_file_reason", lambda status: None)
        assert ClipStore(str(root)).view(WORKFLOW_ID).skipped == 1
        assert sum(read) == MAX_RECORD_BYTES + 1


class TestOpenMedia:
    def test_the_descriptor_reads_the_media(self, store, root):
        media = os.urandom(5000)
        publish(root, "clip-1", media=media)
        opened_media = store.open_media(WORKFLOW_ID, "clip-1")
        try:
            status = os.fstat(opened_media.fd)
            assert stat.S_ISREG(status.st_mode) and status.st_nlink == 1
            assert opened_media.size == 5000
            assert opened_media.etag == '"{0:x}-{1:x}"'.format(status.st_mtime_ns, 5000)
            assert os.pread(opened_media.fd, 5000, 0) == media
            assert os.pread(opened_media.fd, 10, 4995) == media[4995:]
        finally:
            os.close(opened_media.fd)

    def test_the_entity_tag_follows_the_file(self, store, root):
        publish(root, "clip-1", media=b"first media")
        first = store.open_media(WORKFLOW_ID, "clip-1")
        os.close(first.fd)
        again = store.open_media(WORKFLOW_ID, "clip-1")
        os.close(again.fd)
        assert again.etag == first.etag
        media_path = os.path.join(folder_of(root), "clip-1.mp4")
        os.utime(media_path, ns=(1, 1))
        changed = store.open_media(WORKFLOW_ID, "clip-1")
        os.close(changed.fd)
        assert changed.etag != first.etag

    @pytest.mark.parametrize("clip_id", [
        "", ".", "..", "../clip-1", "clip-1.mp4", "clip-1.json", "a/b",
        "/etc/passwd", "clip-1\x00", "clip-1\n", "%2e%2e", "clip-1/", ".clip-1",
        "c" * 129, None, 7,
    ])
    def test_a_name_that_is_not_a_clip_id_opens_nothing(self, store, root, opened, clip_id):
        publish(root, "clip-1")
        assert store.open_media(WORKFLOW_ID, clip_id) is None
        assert opened == []

    @pytest.mark.parametrize("workflow_id", ["", ".", "..", "../wf-people", "a/b", "wf\x00", None])
    def test_an_id_that_cannot_name_a_folder_opens_nothing(self, store, root, opened, workflow_id):
        publish(root, "clip-1")
        assert store.open_media(workflow_id, "clip-1") is None
        assert opened == []

    def test_only_the_workflows_own_clip_is_opened(self, store, root):
        publish(root, "mine")
        publish(root, "theirs", workflow_id="wf-other")
        assert store.open_media(WORKFLOW_ID, "theirs") is None
        assert store.open_media(WORKFLOW_ID, "unknown") is None
        assert store.open_media("wf-unknown", "mine") is None

    def test_what_is_not_listed_is_not_served(self, store, root):
        folder = folder_of(root)
        os.makedirs(folder)
        write(os.path.join(folder, "orphan.mp4"), b"media without a record")
        write(os.path.join(folder, "broken.json"), b"{")
        write(os.path.join(folder, "broken.mp4"), b"media")
        write(os.path.join(folder, "short.json"),
              json.dumps(record_for("short", b"media-bytes")).encode())
        write(os.path.join(folder, "short.mp4"), b"media")
        write(os.path.join(folder, ".hidden.mp4"), b"media")
        assert store.view(WORKFLOW_ID).clips == ()
        for clip_id in ("orphan", "broken", "short", "hidden", ".hidden"):
            assert store.open_media(WORKFLOW_ID, clip_id) is None

    def test_no_descriptor_is_left_open(self, store, root):
        publish(root, "clip-1")
        write(os.path.join(folder_of(root), "broken.json"), b"{")
        before = open_descriptors()
        for _ in range(50):
            os.close(store.open_media(WORKFLOW_ID, "clip-1").fd)
            assert store.open_media(WORKFLOW_ID, "broken") is None
            assert store.open_media(WORKFLOW_ID, "unknown") is None
            store.view(WORKFLOW_ID)
            store.root_view()
        assert open_descriptors() == before


class TestRemoval:
    def test_remove_clip_removes_the_record_first(self, store, root, monkeypatch):
        publish(root, "clip-1", media=b"0123456789")
        publish(root, "clip-2")
        clip = next(c for c in store.view(WORKFLOW_ID).clips if c.clip_id == "clip-1")
        unlinked = []
        real_unlink = os.unlink

        def recording_unlink(path, *, dir_fd=None):
            unlinked.append(path)
            return real_unlink(path, dir_fd=dir_fd)

        monkeypatch.setattr(os, "unlink", recording_unlink)
        freed = store.remove_clip(WORKFLOW_ID, clip)
        assert unlinked == ["clip-1.json", "clip-1.mp4"]
        assert freed == clip.record_bytes + 10
        assert sorted(os.listdir(folder_of(root))) == ["clip-2.json", "clip-2.mp4"]
        assert [c.clip_id for c in store.view(WORKFLOW_ID).clips] == ["clip-2"]

    def test_removing_a_clip_that_is_gone_frees_nothing(self, store, root):
        publish(root, "clip-1")
        (clip,) = store.view(WORKFLOW_ID).clips
        assert store.remove_clip(WORKFLOW_ID, clip) > 0
        assert store.remove_clip(WORKFLOW_ID, clip) == 0

    def test_removing_from_a_folder_that_is_gone_is_an_error(self, store, root):
        publish(root, "clip-1")
        (clip,) = store.view(WORKFLOW_ID).clips
        with pytest.raises(OSError):
            store.remove_clip("wf-absent", clip)
        with pytest.raises(OSError):
            store.remove_clip("..", clip)

    def test_remove_stray_file_link_and_directory(self, store, root, tmp_path):
        outside = tmp_path / "outside"
        outside.mkdir()
        write(str(outside / "keep"), b"must stay")
        folder = folder_of(root)
        os.makedirs(os.path.join(folder, "sub", "deeper"))
        write(os.path.join(folder, "sub", "one"), b"12345")
        write(os.path.join(folder, "sub", "deeper", "two"), b"1234567")
        os.symlink(str(outside), os.path.join(folder, "sub", "way-out"))
        write(os.path.join(folder, "file"), b"123")
        os.symlink(str(outside / "keep"), os.path.join(folder, "link"))
        strays = {stray.name: stray for stray in store.view(WORKFLOW_ID).strays}
        assert store.remove_stray(WORKFLOW_ID, strays["file"]) == 3
        store.remove_stray(WORKFLOW_ID, strays["link"])
        assert store.remove_stray(WORKFLOW_ID, strays["sub"]) >= 12
        assert os.listdir(folder) == []
        assert (outside / "keep").read_bytes() == b"must stay"

    def test_remove_stray_of_the_root(self, store, root):
        write(os.path.join(str(root), "stray-file"), b"1234")
        os.symlink("/etc", os.path.join(str(root), "stray-link"))
        publish(root, "clip-1")
        root_view = store.root_view()
        assert root_view.exists and root_view.folders == (WORKFLOW_ID,)
        strays = {stray.name: stray for stray in root_view.strays}
        assert sorted(strays) == ["stray-file", "stray-link"]
        assert store.remove_stray(None, strays["stray-file"]) == 4
        store.remove_stray(None, strays["stray-link"])
        assert os.listdir(str(root)) == [WORKFLOW_ID]
        assert os.path.isdir("/etc")

    def test_removing_a_stray_that_is_gone_frees_nothing(self, store, root):
        os.makedirs(folder_of(root))
        write(os.path.join(folder_of(root), "file"), b"123")
        (stray,) = store.view(WORKFLOW_ID).strays
        assert store.remove_stray(WORKFLOW_ID, stray) == 3
        assert store.remove_stray(WORKFLOW_ID, stray) == 0

    def test_a_directory_nested_too_deep_is_an_error_not_a_crash(self, store, root):
        folder = folder_of(root)
        deep = os.path.join(folder, *(["d"] * (MAX_REMOVE_DEPTH + 5)))
        os.makedirs(deep)
        (stray,) = store.view(WORKFLOW_ID).strays
        with pytest.raises(OSError):
            store.remove_stray(WORKFLOW_ID, stray)

    def test_remove_folder_if_empty(self, store, root):
        publish(root, "clip-1")
        assert store.remove_folder_if_empty(WORKFLOW_ID) is False
        (clip,) = store.view(WORKFLOW_ID).clips
        store.remove_clip(WORKFLOW_ID, clip)
        assert store.remove_folder_if_empty(WORKFLOW_ID) is True
        assert os.listdir(str(root)) == []
        assert store.remove_folder_if_empty(WORKFLOW_ID) is False
        assert store.remove_folder_if_empty("..") is False


class TestRoot:
    def test_root_view(self, store, root):
        publish(root, "clip-1", workflow_id="wf-b")
        publish(root, "clip-1", workflow_id="wf-a")
        write(os.path.join(str(root), "file"), b"12")
        view = store.root_view()
        assert view.exists
        assert view.folders == ("wf-a", "wf-b")
        assert [(stray.name, stray.bytes, stray.is_dir) for stray in view.strays] == [
            ("file", 2, False)]

    def test_root_view_of_an_absent_root(self, tmp_path):
        view = ClipStore(str(tmp_path / "absent")).root_view()
        assert (view.folders, view.strays, view.exists) == ((), (), False)

    def test_ensure_root_creates_an_absent_root(self, tmp_path):
        path = tmp_path / "clips"
        store = ClipStore(str(path))
        assert store.ensure_root() is True
        assert path.is_dir()
        assert store.root_view().exists
        assert store.ensure_root() is True

    def test_ensure_root_never_creates_the_parent(self, tmp_path, caplog):
        """``/aws_dda`` exists on a device. Where it does not, nothing is
        created, and the failure is reported once."""
        path = tmp_path / "not-a-device" / "clips"
        store = ClipStore(str(path))
        with caplog.at_level(logging.ERROR, logger=clip_store.__name__):
            for _ in range(3):
                assert store.ensure_root() is False
        assert not (tmp_path / "not-a-device").exists()
        assert len(caplog.records) == 1
        assert "could not be created" in caplog.records[0].getMessage()
        # Once the parent is there, the next call creates the root.
        (tmp_path / "not-a-device").mkdir()
        assert store.ensure_root() is True
        assert path.is_dir()

    def test_ensure_root_gives_a_new_root_the_owner_of_the_user_directories(
            self, tmp_path, monkeypatch):
        import sys
        import types

        calls = []
        fake = types.ModuleType("utils.dda_user_management_utils")
        fake.create_dda_user_directory = calls.append
        monkeypatch.setitem(sys.modules, "utils.dda_user_management_utils", fake)
        import utils

        monkeypatch.setattr(utils, "dda_user_management_utils", fake, raising=False)
        path = tmp_path / "clips"
        store = ClipStore(str(path))
        assert store.ensure_root() is True
        assert store.ensure_root() is True
        assert calls == [str(path)]  # once, when the root was created

    def test_ensure_root_leaves_an_existing_root_alone(self, store, root):
        publish(root, "clip-1")
        before = os.stat(str(root))
        assert store.ensure_root() is True
        after = os.stat(str(root))
        assert (after.st_mode, after.st_uid, after.st_gid, after.st_ctime_ns) == (
            before.st_mode, before.st_uid, before.st_gid, before.st_ctime_ns)
        assert len(store.view(WORKFLOW_ID).clips) == 1

    def test_a_root_that_is_a_file_is_reported_once_and_left_alone(self, tmp_path, caplog):
        path = tmp_path / "clips"
        path.write_bytes(b"a file where the root would be")
        store = ClipStore(str(path))
        with caplog.at_level(logging.ERROR, logger=clip_store.__name__):
            for _ in range(3):
                assert store.ensure_root() is False
        assert len(caplog.records) == 1
        assert path.read_bytes() == b"a file where the root would be"
        assert store.view(WORKFLOW_ID) is None
        assert store.open_media(WORKFLOW_ID, "clip-1") is None

    def test_the_process_wide_store(self):
        try:
            clip_store.set_store(None)
            default = clip_store.get_store()
            assert default.root == clip_store.CLIPS_ROOT == "/aws_dda/clips"
            assert clip_store.get_store() is default
            other = ClipStore("/somewhere/else")
            clip_store.set_store(other)
            assert clip_store.get_store() is other
        finally:
            clip_store.set_store(None)


# ----------------------------------------------------------- Property 1

_RECORD_KINDS = ("valid", "valid", "valid", "not_json", "other_id", "other_workflow",
                 "too_large", "link", "directory", "second_link", "absent")
_MEDIA_KINDS = ("right", "right", "right", "wrong_size", "missing", "link",
                "second_link", "directory")

_entry = st.fixed_dictionaries({
    "clip_id": st.sampled_from(["a", "b", "c", "d", "e", "f", "g", "h"]),
    "record": st.sampled_from(_RECORD_KINDS),
    "media": st.sampled_from(_MEDIA_KINDS),
    "start_ts": st.integers(min_value=BASE_TS, max_value=BASE_TS + 3),
    "size": st.integers(min_value=1, max_value=64),
})


_ticks = iter(range(1, 10 ** 9))


def _stamp(path):
    """Give a record file a modification time of its own. Two files
    written within one tick of the file system's clock can share inode
    number, size and time, which no cache keyed on them can tell apart."""
    tick = next(_ticks) * 1000000000
    os.utime(path, ns=(tick, tick))


def _build(root, outside, entries):
    """Put the drawn entries into the workflow's folder."""
    folder = folder_of(root)
    os.makedirs(folder)
    seen = set()
    for index, entry in enumerate(entries):
        clip_id = entry["clip_id"]
        if clip_id in seen:
            continue
        seen.add(clip_id)
        media = b"m" * entry["size"]
        media_path = os.path.join(folder, clip_id + ".mp4")
        record_path = os.path.join(folder, clip_id + ".json")
        kind = entry["media"]
        if kind == "right":
            write(media_path, media)
        elif kind == "wrong_size":
            write(media_path, media + b"x")
        elif kind == "link":
            write(os.path.join(outside, "media-%d" % index), media)
            os.symlink(os.path.join(outside, "media-%d" % index), media_path)
        elif kind == "second_link":
            write(media_path, media)
            os.link(media_path, os.path.join(outside, "media-link-%d" % index))
        elif kind == "directory":
            os.mkdir(media_path)
        record = json.dumps(record_for(clip_id, media, start_ts=entry["start_ts"])).encode()
        kind = entry["record"]
        if kind == "valid":
            write(record_path, record)
        elif kind == "not_json":
            write(record_path, record[:-1])
        elif kind == "other_id":
            write(record_path, json.dumps(record_for("zz", media)).encode())
        elif kind == "other_workflow":
            write(record_path, json.dumps(record_for(clip_id, media, workflow_id="wf-x")).encode())
        elif kind == "too_large":
            write(record_path, record[:-1] + b" " * MAX_RECORD_BYTES + b"}")
        elif kind == "link":
            write(os.path.join(outside, "record-%d" % index), record)
            os.symlink(os.path.join(outside, "record-%d" % index), record_path)
        elif kind == "directory":
            os.mkdir(record_path)
        elif kind == "second_link":
            write(record_path, record)
            os.link(record_path, os.path.join(outside, "record-link-%d" % index))
        if os.path.isfile(record_path) and not os.path.islink(record_path):
            _stamp(record_path)


def _model(root):
    """The clips and the number of skipped records of the workflow's
    folder, worked out by path, without the store."""
    folder = folder_of(root)
    clips, skipped = [], 0
    for name in os.listdir(folder):
        if not name.endswith(".json") or not is_clip_id(name[:-5]):
            continue
        clip_id = name[:-5]
        status = os.lstat(os.path.join(folder, name))
        record = None
        if stat.S_ISREG(status.st_mode) and status.st_nlink == 1 \
                and status.st_size <= MAX_RECORD_BYTES:
            with open(os.path.join(folder, name), "rb") as handle:
                record, _reason = parse_record(handle.read(), WORKFLOW_ID, clip_id)
        if record is not None:
            try:
                media = os.lstat(os.path.join(folder, clip_id + ".mp4"))
            except FileNotFoundError:
                media = None
            if media is not None and stat.S_ISREG(media.st_mode) \
                    and media.st_nlink == 1 \
                    and media.st_size == record["file"]["bytes"]:
                clips.append((record["startTs"], clip_id))
                continue
        skipped += 1
    return [clip_id for _start, clip_id in sorted(clips, reverse=True)], skipped


class TestTheListEqualsTheFolder:
    """**Feature: deployed-workflow-clip-playback, Property 1: The list
    equals the folder**

    For any content of a clip folder, ``view().clips`` holds exactly the
    clip ids whose record passes ``parse_record`` and whose media is a
    regular file with one link and the record's size, ordered by
    ``(startTs, clipId)`` descending, and ``skipped`` counts the other
    records.

    **Validates: Requirements 2.3, 2.4, 3.1, 3.5**
    """

    @settings(deadline=None)
    @given(entries=st.lists(_entry, max_size=8), later=st.lists(_entry, max_size=8))
    def test_view_against_a_model(self, entries, later):
        with tempfile.TemporaryDirectory() as base:
            root = os.path.join(base, "clips")
            outside = os.path.join(base, "outside")
            os.makedirs(outside)
            _build(root, outside, entries)
            store = ClipStore(root)
            for _ in range(2):  # the second read comes from the cache
                view = store.view(WORKFLOW_ID)
                expected_clips, expected_skipped = _model(root)
                assert [clip.clip_id for clip in view.clips] == expected_clips
                assert view.skipped == expected_skipped
                for clip in view.clips:
                    opened_media = store.open_media(WORKFLOW_ID, clip.clip_id)
                    assert opened_media is not None
                    os.close(opened_media.fd)
                listed = {clip.clip_id for clip in view.clips}
                for clip_id in "abcdefgh":
                    if clip_id not in listed:
                        assert store.open_media(WORKFLOW_ID, clip_id) is None
            # The folder changes, and the same store reads it again.
            folder = folder_of(root)
            for name in os.listdir(folder):
                path = os.path.join(folder, name)
                if os.path.isdir(path) and not os.path.islink(path):
                    os.rmdir(path)
                else:
                    os.unlink(path)
            os.rmdir(folder)
            os.makedirs(os.path.join(base, "outside-2"))
            _build(root, os.path.join(base, "outside-2"), later)
            view = store.view(WORKFLOW_ID)
            expected_clips, expected_skipped = _model(root)
            assert [clip.clip_id for clip in view.clips] == expected_clips
            assert view.skipped == expected_skipped
