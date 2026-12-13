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
"""The bound on the clip folder (deployed-workflow-clip-playback
Requirement 7).

Media files are sparse, so a folder of several hundred megabytes costs no
disk. File times cannot be set into the past for the inode change time,
so the passes run on a clock that is ahead of the real one: what was
written before the test's "now" is old, and a file is made young by a
modification time near that "now".
"""
import json
import logging
import os
import tempfile
import threading
import time

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from workflow_engine.clips import retention as clip_retention
from workflow_engine.clips import store as clip_store
from workflow_engine.clips.retention import (
    DEFAULT_RETENTION_BYTES,
    MAX_RETENTION_BYTES,
    MIN_RETENTION_BYTES,
    STRAY_GRACE_S,
    ClipRetention,
    retention_bytes_from,
)
from workflow_engine.clips.store import ClipStore

MIB = 1024 * 1024
BASE_TS = 1797026710000
#: How far the passes' clock is ahead of the real one.
AHEAD_S = 100000.0


def publish(root, workflow_id, clip_id, size=1000, start_ts=BASE_TS):
    folder = os.path.join(str(root), workflow_id)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, clip_id + ".mp4"), "wb") as handle:
        handle.truncate(size)  # sparse
    record = {
        "schema": "dda.clip.v1",
        "clipId": clip_id,
        "workflowId": workflow_id,
        "startTs": start_ts,
        "endTs": start_ts + 1000,
        "durationS": 1.0,
        "file": {"name": clip_id + ".mp4", "bytes": size, "sha256": "cd" * 32},
    }
    with open(os.path.join(folder, clip_id + ".json"), "w") as handle:
        json.dump(record, handle)


def upload_state_file(root, workflow_id, clip_id, state="uploaded"):
    """The upload state the clip uploader writes beside a clip; returns
    its size."""
    document = {"schema": "dda.clip.upload.v1", "state": state, "attempts": 1,
                "uploadedAt": BASE_TS + 60000 if state == "uploaded" else None,
                "updatedAt": BASE_TS + 60000}
    path = os.path.join(str(root), workflow_id, clip_id + ".upload.json")
    with open(path, "w") as handle:
        json.dump(document, handle)
    return os.path.getsize(path)


def stray(root, relative, size=10, young=False, now=None):
    """A file that is not part of a clip. ``young``: changed 10 s before
    the passes' ``now``."""
    path = os.path.join(str(root), relative)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.truncate(size)
    if young:
        os.utime(path, (now - 10, now - 10))
    return path


def tree_bytes(root):
    total = 0
    for directory, _subdirectories, files in os.walk(str(root)):
        for name in files:
            total += os.lstat(os.path.join(directory, name)).st_size
    return total


def clip_ids(root, workflow_id):
    folder = os.path.join(str(root), workflow_id)
    if not os.path.isdir(folder):
        return []
    return sorted(name[:-5] for name in os.listdir(folder) if name.endswith(".json"))


def configure(retention, limit_bytes):
    retention.on_configuration({"workflowClips": {"retentionBytes": limit_bytes}})


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "clips"
    path.mkdir()
    return path


@pytest.fixture
def now():
    return time.time() + AHEAD_S


@pytest.fixture
def retention(root, now):
    return ClipRetention(store=ClipStore(str(root)), clock=lambda: now)


class TestTheSetting:
    """Requirement 7.2."""

    @pytest.mark.parametrize("configuration", [
        None, {}, [], "workflowClips", 7,
        {"workflowTuning": {}},
        {"workflowClips": None},
        {"workflowClips": {}},
        {"workflowClips": {"upload": {"enabled": True}}},
        {"workflowClips": {"retentionBytes": None}},
    ])
    def test_an_absent_value_is_the_default_without_a_warning(self, configuration):
        assert retention_bytes_from(configuration) == (DEFAULT_RETENTION_BYTES, None)

    @pytest.mark.parametrize("value, expected", [
        (MIN_RETENTION_BYTES, MIN_RETENTION_BYTES),
        (MAX_RETENTION_BYTES, MAX_RETENTION_BYTES),
        (8589934592, 8589934592),
        (8589934592.0, 8589934592),
        (1e12, 1000000000000),
        ("67108864", 67108864),
        ("1099511627776", 1099511627776),
        ("0000067108864", 67108864),
    ])
    def test_a_whole_number_in_range_is_taken(self, value, expected):
        result = retention_bytes_from({"workflowClips": {"retentionBytes": value}})
        assert result == (expected, None)
        assert type(result[0]) is int

    @pytest.mark.parametrize("value", [
        MIN_RETENTION_BYTES - 1, MAX_RETENTION_BYTES + 1, 0, -1, 1,
        True, False, 8589934592.5, float("inf"), float("-inf"), float("nan"),
        "", " 67108864", "67108864 ", "+67108864", "-67108864", "6.7e7",
        "8GiB", "0x4000000", "67108863", "1099511627777", "10995116277760",
        "\u0668\u0665\u0668\u0669\u0669\u0663\u0664\u0665\u0669\u0662",
        [67108864], {"bytes": 67108864}, b"67108864",
    ])
    def test_anything_else_is_the_default_with_a_warning_that_names_it(self, value):
        limit, warning = retention_bytes_from({"workflowClips": {"retentionBytes": value}})
        assert limit == DEFAULT_RETENTION_BYTES == 8 * 1024 ** 3
        assert "workflowClips.retentionBytes" in warning
        assert repr(value)[:60] in warning

    def test_a_section_that_is_not_an_object_is_reported(self):
        limit, warning = retention_bytes_from({"workflowClips": "8 GiB"})
        assert limit == DEFAULT_RETENTION_BYTES
        assert "workflowClips" in warning and "'8 GiB'" in warning

    def test_the_range(self):
        assert MIN_RETENTION_BYTES == 67108864
        assert MAX_RETENTION_BYTES == 1099511627776
        assert DEFAULT_RETENTION_BYTES == 8589934592

    def test_a_refused_value_is_reported_once_per_distinct_value(self, retention, caplog):
        with caplog.at_level(logging.WARNING, logger=clip_retention.__name__):
            for value in ("soon", "soon", "soon", 5, 5, "soon"):
                configure(retention, value)
                assert retention.usage()["limitBytes"] == DEFAULT_RETENTION_BYTES
        warnings = [record.getMessage() for record in caplog.records
                    if record.levelno == logging.WARNING]
        assert len(warnings) == 3
        assert "'soon'" in warnings[0] and " 5," in warnings[1] and "'soon'" in warnings[2]

    def test_a_change_applies_at_the_next_pass_without_a_restart(self, retention, root):
        """Requirement 7.3."""
        for index in range(5):
            publish(root, "wf-a", "clip-%d" % index, size=30 * MIB, start_ts=BASE_TS + index)
        assert retention.sweep_once().removed_clips == 0
        configure(retention, 100 * MIB)
        assert retention.usage()["limitBytes"] == 100 * MIB
        result = retention.sweep_once()
        assert (result.removed_clips, result.limit_bytes) == (2, 100 * MIB)
        assert clip_ids(root, "wf-a") == ["clip-2", "clip-3", "clip-4"]
        configure(retention, 64 * MIB)
        assert retention.sweep_once().removed_clips == 1
        retention.on_configuration({"otherSection": 1})  # the value is gone: the default
        assert retention.usage()["limitBytes"] == DEFAULT_RETENTION_BYTES


class TestTheBound:
    """Requirements 7.1, 7.5 and 7.10."""

    def test_within_the_bound_nothing_is_removed(self, retention, root, caplog):
        publish(root, "wf-a", "clip-1", size=30 * MIB)
        publish(root, "wf-b", "clip-1", size=30 * MIB)
        with caplog.at_level(logging.INFO, logger=clip_retention.__name__):
            result = retention.sweep_once()
        assert (result.removed_clips, result.removed_strays, result.removed_bytes,
                result.errors) == (0, 0, 0, 0)
        assert result.used_bytes == tree_bytes(root)
        assert result.limit_bytes == DEFAULT_RETENTION_BYTES
        assert caplog.records == []

    def test_the_oldest_clips_go_first_over_all_workflows(self, retention, root, caplog):
        # 7 clips of 30 MiB, a bound of 100 MiB: the four oldest go.
        publish(root, "wf-a", "a-new", size=30 * MIB, start_ts=BASE_TS + 60)
        publish(root, "wf-a", "a-old", size=30 * MIB, start_ts=BASE_TS + 10)
        publish(root, "wf-a", "a-mid", size=30 * MIB, start_ts=BASE_TS + 40)
        publish(root, "wf-b", "b-oldest", size=30 * MIB, start_ts=BASE_TS)
        publish(root, "wf-b", "b-mid", size=30 * MIB, start_ts=BASE_TS + 30)
        publish(root, "wf-b", "b-newest", size=30 * MIB, start_ts=BASE_TS + 70)
        publish(root, "wf-gone-from-the-device", "c-mid", size=30 * MIB, start_ts=BASE_TS + 20)
        configure(retention, 100 * MIB)
        with caplog.at_level(logging.INFO, logger=clip_retention.__name__):
            result = retention.sweep_once()
        assert result.removed_clips == 4
        assert clip_ids(root, "wf-a") == ["a-mid", "a-new"]
        assert clip_ids(root, "wf-b") == ["b-newest"]
        assert clip_ids(root, "wf-gone-from-the-device") == []
        assert result.used_bytes == tree_bytes(root) <= 100 * MIB
        assert result.removed_bytes > 4 * 30 * MIB
        infos = [record.getMessage() for record in caplog.records]
        assert len(infos) == 1
        assert "removed 4 clips and 0 other entries" in infos[0]
        assert str(result.removed_bytes) in infos[0]

    def test_the_lower_clip_id_goes_first_among_equals(self, retention, root):
        for clip_id in ("c", "a", "d", "b"):
            publish(root, "wf-a", clip_id, size=30 * MIB, start_ts=BASE_TS)
        configure(retention, 64 * MIB)
        assert retention.sweep_once().removed_clips == 2
        assert clip_ids(root, "wf-a") == ["c", "d"]

    def test_removal_stops_as_soon_as_the_bound_holds(self, retention, root):
        publish(root, "wf-a", "big-old", size=60 * MIB, start_ts=BASE_TS)
        publish(root, "wf-a", "small-1", size=5 * MIB, start_ts=BASE_TS + 1)
        publish(root, "wf-a", "small-2", size=5 * MIB, start_ts=BASE_TS + 2)
        configure(retention, 64 * MIB)
        assert retention.sweep_once().removed_clips == 1
        assert clip_ids(root, "wf-a") == ["small-1", "small-2"]

    def test_every_file_counts_and_young_strays_cost_clips(self, retention, root, now):
        publish(root, "wf-a", "clip-1", size=30 * MIB, start_ts=BASE_TS)
        publish(root, "wf-a", "clip-2", size=30 * MIB, start_ts=BASE_TS + 1)
        stray(root, "wf-a/.clip-3.mp4.tmp", size=30 * MIB, young=True, now=now)
        configure(retention, 64 * MIB)
        result = retention.sweep_once()
        assert (result.removed_clips, result.removed_strays) == (1, 0)
        assert sorted(os.listdir(os.path.join(str(root), "wf-a"))) == [
            ".clip-3.mp4.tmp", "clip-2.json", "clip-2.mp4"]
        assert result.used_bytes == tree_bytes(root) <= 64 * MIB

    def test_when_no_clip_is_left_only_young_strays_remain(self, retention, root, now):
        publish(root, "wf-a", "clip-1", size=30 * MIB)
        stray(root, "wf-a/.being-written", size=70 * MIB, young=True, now=now)
        configure(retention, 64 * MIB)
        result = retention.sweep_once()
        assert result.removed_clips == 1
        assert os.listdir(os.path.join(str(root), "wf-a")) == [".being-written"]
        assert result.used_bytes == 70 * MIB > result.limit_bytes

    def test_the_default_bound_is_8_gib(self, retention, root):
        for index in range(9):
            publish(root, "wf-a", "clip-%d" % index, size=1000 * MIB, start_ts=BASE_TS + index)
        result = retention.sweep_once()
        assert result.limit_bytes == 8 * 1024 ** 3
        assert result.removed_clips == 1
        assert clip_ids(root, "wf-a") == ["clip-%d" % index for index in range(1, 9)]


class TestUploadStates:
    """Requirement 18.1: an upload state counts as part of its published
    clip for the bound and is removed with it."""

    def test_a_state_stays_with_its_clip_however_old_it_is(self, retention, root):
        publish(root, "wf-a", "clip-1")
        size = upload_state_file(root, "wf-a", "clip-1")
        os.utime(os.path.join(str(root), "wf-a", "clip-1.upload.json"), (1000000000,) * 2)
        result = retention.sweep_once()
        assert (result.removed_clips, result.removed_strays, result.errors) == (0, 0, 0)
        assert sorted(os.listdir(os.path.join(str(root), "wf-a"))) == [
            "clip-1.json", "clip-1.mp4", "clip-1.upload.json"]
        assert result.used_bytes == tree_bytes(root)
        assert size > 0

    def test_a_state_counts_for_the_bound_and_goes_with_its_clip(self, retention, root):
        publish(root, "wf-a", "old", size=40 * MIB, start_ts=BASE_TS)
        publish(root, "wf-a", "new", size=40 * MIB, start_ts=BASE_TS + 1)
        upload_state_file(root, "wf-a", "old")
        upload_state_file(root, "wf-a", "new", state="pending")
        configure(retention, 64 * MIB)
        result = retention.sweep_once()
        assert (result.removed_clips, result.removed_strays, result.errors) == (1, 0, 0)
        assert sorted(os.listdir(os.path.join(str(root), "wf-a"))) == [
            "new.json", "new.mp4", "new.upload.json"]
        assert result.used_bytes == tree_bytes(root)

    def test_the_states_alone_can_put_a_folder_over_its_bound(self, retention, root, monkeypatch):
        monkeypatch.setattr(clip_retention, "MIN_RETENTION_BYTES", 1)
        publish(root, "wf-a", "old", size=100, start_ts=BASE_TS)
        publish(root, "wf-a", "new", size=100, start_ts=BASE_TS + 1)
        before = tree_bytes(root)
        state_size = upload_state_file(root, "wf-a", "old")
        upload_state_file(root, "wf-a", "new")
        configure(retention, before + state_size)  # room for one state, not for two
        result = retention.sweep_once()
        assert result.removed_clips == 1
        assert sorted(os.listdir(os.path.join(str(root), "wf-a"))) == [
            "new.json", "new.mp4", "new.upload.json"]
        assert result.used_bytes == tree_bytes(root) <= before + state_size

    def test_a_state_goes_with_a_clip_that_the_ceiling_removes(self, retention, root, monkeypatch):
        monkeypatch.setattr(clip_store, "MAX_CLIPS_PER_WORKFLOW", 1)
        publish(root, "wf-a", "old", start_ts=BASE_TS)
        publish(root, "wf-a", "new", start_ts=BASE_TS + 1)
        upload_state_file(root, "wf-a", "old")
        result = retention.sweep_once()
        assert (result.removed_clips, result.removed_strays) == (1, 0)
        assert sorted(os.listdir(os.path.join(str(root), "wf-a"))) == ["new.json", "new.mp4"]
        assert result.used_bytes == tree_bytes(root)


class TestTheCeiling:
    """Requirement 7.6."""

    def test_at_most_2000_clips_stay_in_a_folder(self, retention, root):
        assert clip_store.MAX_CLIPS_PER_WORKFLOW == 2000
        for index in range(2003):
            publish(root, "wf-a", "clip-%04d" % index, size=10, start_ts=BASE_TS + index)
        publish(root, "wf-b", "clip-0", size=10, start_ts=BASE_TS - 5)
        result = retention.sweep_once()
        assert result.removed_clips == 3
        remaining = clip_ids(root, "wf-a")
        assert len(remaining) == 2000
        assert remaining[0] == "clip-0003"
        assert clip_ids(root, "wf-b") == ["clip-0"]  # the ceiling is per folder

    def test_the_ceiling_and_the_bound_together(self, retention, root, monkeypatch):
        monkeypatch.setattr(clip_store, "MAX_CLIPS_PER_WORKFLOW", 3)
        for index in range(5):
            publish(root, "wf-a", "clip-%d" % index, size=30 * MIB, start_ts=BASE_TS + index)
        configure(retention, 64 * MIB)
        result = retention.sweep_once()
        assert result.removed_clips == 3  # two for the ceiling, one more for the bound
        assert clip_ids(root, "wf-a") == ["clip-3", "clip-4"]


class TestStrays:
    """Requirement 7.7."""

    def test_old_strays_of_every_sort_are_removed(self, retention, root, tmp_path, caplog):
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "keep").write_bytes(b"must stay")
        publish(root, "wf-a", "clip-1")
        stray(root, "wf-a/.clip-2.mp4.tmp", size=500)
        stray(root, "wf-a/orphan.mp4", size=300)
        stray(root, "wf-a/notes.txt", size=20)
        stray(root, "wf-a/clip-9.upload.json", size=5)  # an upload state without its clip
        stray(root, "wf-a/sub/deeper/file", size=40)
        os.symlink(str(outside), os.path.join(str(root), "wf-a", "link"))
        with open(os.path.join(str(root), "wf-a", "no-media.json"), "w") as handle:
            handle.write("{}")
        stray(root, "file-in-the-root", size=7)
        os.symlink(str(outside / "keep"), os.path.join(str(root), "link-in-the-root"))
        with caplog.at_level(logging.INFO, logger=clip_retention.__name__):
            result = retention.sweep_once()
        assert (result.removed_clips, result.removed_strays, result.errors) == (0, 9, 0)
        assert sorted(os.listdir(str(root))) == ["wf-a"]
        assert sorted(os.listdir(os.path.join(str(root), "wf-a"))) == [
            "clip-1.json", "clip-1.mp4"]
        assert (outside / "keep").read_bytes() == b"must stay"
        assert result.used_bytes == tree_bytes(root)
        (info,) = [record for record in caplog.records
                   if record.name == clip_retention.__name__]
        assert "removed 0 clips and 9 other entries" in info.getMessage()

    def test_a_young_stray_is_kept(self, retention, root, now):
        os.makedirs(os.path.join(str(root), "wf-a"))
        young = stray(root, "wf-a/.clip-1.mp4.tmp", young=True, now=now)
        assert retention.sweep_once().removed_strays == 0
        os.utime(young, (now - STRAY_GRACE_S + 1, now - STRAY_GRACE_S + 1))
        assert retention.sweep_once().removed_strays == 0
        os.utime(young, (now - STRAY_GRACE_S - 1, now - STRAY_GRACE_S - 1))
        assert retention.sweep_once().removed_strays == 1

    def test_a_file_moved_in_counts_as_changed_whatever_its_modification_time(self, root):
        """An old modification time and a new inode change time: what a
        tool leaves that moves a finished clip into the folder."""
        real_now = time.time()
        moved = stray(root, "wf-a/moved-in.mp4")
        os.utime(moved, (real_now - 5000, real_now - 5000))
        assert os.stat(moved).st_mtime < real_now - STRAY_GRACE_S
        retention = ClipRetention(store=ClipStore(str(root)), clock=lambda: real_now + 60)
        assert retention.sweep_once().removed_strays == 0
        later = ClipRetention(store=ClipStore(str(root)), clock=lambda: real_now + STRAY_GRACE_S + 60)
        assert later.sweep_once().removed_strays == 1

    def test_a_stray_directory_is_young_while_something_inside_it_changes(self, retention, root, now):
        stray(root, "wf-a/sub/old-file")
        stray(root, "wf-a/sub/deeper/young-file", young=True, now=now)
        assert retention.sweep_once().removed_strays == 0
        assert os.path.exists(os.path.join(str(root), "wf-a", "sub", "old-file"))

    def test_a_record_whose_media_never_came_is_removed_after_the_grace_period(
            self, root, now):
        os.makedirs(os.path.join(str(root), "wf-a"))
        publish(root, "wf-a", "clip-1")
        os.unlink(os.path.join(str(root), "wf-a", "clip-1.mp4"))
        early = ClipRetention(store=ClipStore(str(root)), clock=lambda: time.time() + 60)
        assert early.sweep_once().removed_strays == 0
        late = ClipRetention(store=ClipStore(str(root)), clock=lambda: now)
        assert late.sweep_once().removed_strays == 1
        assert os.listdir(os.path.join(str(root), "wf-a")) == []

    def test_an_empty_folder_goes_after_the_grace_period_and_not_before(self, root):
        real_now = time.time()
        clock = [real_now + AHEAD_S]
        retention = ClipRetention(store=ClipStore(str(root)), clock=lambda: clock[0])
        stray(root, "wf-a/.left-behind")
        os.makedirs(os.path.join(str(root), "wf-empty"))
        retention.sweep_once()
        # wf-empty was empty and old. wf-a was emptied by this pass.
        assert os.listdir(str(root)) == ["wf-a"]
        assert os.listdir(os.path.join(str(root), "wf-a")) == []
        clock[0] = time.time() + STRAY_GRACE_S - 60
        retention.sweep_once()
        assert os.listdir(str(root)) == ["wf-a"]
        clock[0] = time.time() + STRAY_GRACE_S + 60
        retention.sweep_once()
        assert os.listdir(str(root)) == []

    def test_a_folder_with_a_clip_is_never_removed(self, retention, root):
        publish(root, "wf-a", "clip-1")
        for _ in range(3):
            retention.sweep_once()
        assert clip_ids(root, "wf-a") == ["clip-1"]


class TestContainment:
    """Requirements 7.8 and 7.9."""

    def test_a_clip_removed_while_a_descriptor_is_open_can_still_be_read(self, retention, root):
        folder = os.path.join(str(root), "wf-a")
        os.makedirs(folder)
        media = os.urandom(70000)
        with open(os.path.join(folder, "clip-1.mp4"), "wb") as handle:
            handle.write(media)
        record = {"schema": "dda.clip.v1", "clipId": "clip-1", "workflowId": "wf-a",
                  "startTs": BASE_TS, "endTs": BASE_TS, "durationS": 1,
                  "file": {"name": "clip-1.mp4", "bytes": len(media), "sha256": "cd" * 32}}
        with open(os.path.join(folder, "clip-1.json"), "w") as handle:
            json.dump(record, handle)
        publish(root, "wf-a", "clip-2", size=70 * MIB, start_ts=BASE_TS + 5)
        store = ClipStore(str(root))
        opened = store.open_media("wf-a", "clip-1")
        try:
            configure(retention, 64 * MIB)
            # clip-1 is the oldest, and removing it does not get under the bound
            assert retention.sweep_once().removed_clips == 2
            assert os.listdir(folder) == []
            assert os.pread(opened.fd, len(media), 0) == media
            assert store.open_media("wf-a", "clip-1") is None
        finally:
            os.close(opened.fd)

    def test_a_removal_that_fails_is_counted_and_the_pass_goes_on(self, root, now, caplog):
        class StubbornStore(ClipStore):
            def remove_clip(self, workflow_id, clip):
                if clip.clip_id == "stuck":
                    raise PermissionError(13, "Permission denied", "stuck.json")
                return super().remove_clip(workflow_id, clip)

            def remove_stray(self, workflow_id, stray_entry):
                if stray_entry.name == "stuck-stray":
                    raise OSError(30, "Read-only file system", "stuck-stray")
                return super().remove_stray(workflow_id, stray_entry)

        publish(root, "wf-a", "stuck", size=30 * MIB, start_ts=BASE_TS)
        publish(root, "wf-a", "second", size=30 * MIB, start_ts=BASE_TS + 1)
        publish(root, "wf-a", "third", size=30 * MIB, start_ts=BASE_TS + 2)
        stray(root, "wf-a/stuck-stray")
        stray(root, "wf-a/other-stray")
        retention = ClipRetention(store=StubbornStore(str(root)), clock=lambda: now)
        configure(retention, 64 * MIB)
        with caplog.at_level(logging.INFO, logger=clip_retention.__name__):
            result = retention.sweep_once()
        assert (result.removed_clips, result.removed_strays, result.errors) == (1, 1, 2)
        assert clip_ids(root, "wf-a") == ["stuck", "third"]
        assert result.used_bytes == tree_bytes(root)
        errors = [record for record in caplog.records if record.levelno == logging.ERROR]
        assert len(errors) == 1
        assert "could not remove 2 entries" in errors[0].getMessage()
        assert "Read-only file system" in errors[0].getMessage()
        # The next pass tries again: the stray, and no clip, because the
        # bound holds now.
        assert retention.sweep_once().errors == 1

    def test_a_root_that_was_deleted_is_created_again(self, retention, root):
        os.rmdir(str(root))
        result = retention.sweep_once()
        assert os.path.isdir(str(root))
        assert (result.used_bytes, result.errors) == (0, 0)

    def test_a_root_that_is_not_a_directory_is_left_alone(self, tmp_path, now):
        path = tmp_path / "clips"
        path.write_bytes(b"a file")
        retention = ClipRetention(store=ClipStore(str(path)), clock=lambda: now)
        result = retention.sweep_once()
        assert (result.removed_strays, result.used_bytes, result.errors) == (0, 0, 0)
        assert path.read_bytes() == b"a file"

    def test_without_a_clip_a_pass_only_reads_the_empty_root(self, retention, root, monkeypatch):
        """Requirement 11.4."""
        calls = []
        real_open = os.open

        def recording_open(path, flags, mode=0o777, *, dir_fd=None):
            calls.append(path)
            return real_open(path, flags, mode, dir_fd=dir_fd)

        monkeypatch.setattr(os, "open", recording_open)
        for name in ("unlink", "rmdir", "rename", "mkdir", "makedirs"):
            monkeypatch.setattr(os, name, lambda *args, **kwargs: pytest.fail("the pass wrote"))
        result = retention.sweep_once()
        assert set(calls) == {str(root)}
        assert (result.removed_clips, result.removed_strays, result.used_bytes) == (0, 0, 0)


class TestUsage:
    def test_usage_before_and_after_a_pass(self, retention, root):
        assert retention.usage() == {"limitBytes": DEFAULT_RETENTION_BYTES, "usedBytes": None}
        publish(root, "wf-a", "clip-1", size=5 * MIB)
        stray(root, "stray-in-the-root", size=100)
        configure(retention, 200 * MIB)
        assert retention.usage() == {"limitBytes": 200 * MIB, "usedBytes": None}
        retention.sweep_once()
        usage = retention.usage()
        assert usage["limitBytes"] == 200 * MIB
        assert usage["usedBytes"] == tree_bytes(root) > 5 * MIB

    def test_the_process_wide_store_is_the_default(self, root, now):
        publish(root, "wf-a", "clip-1", size=5 * MIB)
        try:
            clip_store.set_store(ClipStore(str(root)))
            result = ClipRetention(clock=lambda: now).sweep_once()
        finally:
            clip_store.set_store(None)
        assert result.used_bytes == tree_bytes(root)


def wait_until(condition, timeout_s=5.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


class TestTheThread:
    """Requirement 7.4."""

    def test_the_first_pass_waits_for_the_configuration(self, root, monkeypatch):
        monkeypatch.setattr(clip_retention, "FIRST_PASS_WAIT_S", 30.0)
        for index in range(3):
            publish(root, "wf-a", "clip-%d" % index, size=30 * MIB, start_ts=BASE_TS + index)
        retention = ClipRetention(store=ClipStore(str(root)), interval_s=30.0)
        retention.start()
        try:
            time.sleep(0.3)
            assert retention.usage()["usedBytes"] is None  # no pass yet
            configure(retention, 64 * MIB)
            assert wait_until(lambda: retention.usage()["usedBytes"] is not None)
            # the first pass already ran with the configured bound
            assert clip_ids(root, "wf-a") == ["clip-1", "clip-2"]
        finally:
            retention.stop()

    def test_the_first_pass_waits_no_longer_than_its_limit(self, root, monkeypatch):
        assert clip_retention.FIRST_PASS_WAIT_S == 60.0
        monkeypatch.setattr(clip_retention, "FIRST_PASS_WAIT_S", 0.4)
        publish(root, "wf-a", "clip-1")
        retention = ClipRetention(store=ClipStore(str(root)), interval_s=30.0)
        started = time.monotonic()
        retention.start()
        try:
            assert wait_until(lambda: retention.usage()["usedBytes"] is not None)
            assert time.monotonic() - started >= 0.35
        finally:
            retention.stop()

    def test_without_a_poller_the_first_pass_runs_at_once(self, root, monkeypatch):
        monkeypatch.setattr(clip_retention, "FIRST_PASS_WAIT_S", 30.0)
        publish(root, "wf-a", "clip-1")
        retention = ClipRetention(store=ClipStore(str(root)), interval_s=30.0)
        retention.start(wait_for_configuration=False)
        try:
            assert wait_until(lambda: retention.usage()["usedBytes"] is not None, 3.0)
        finally:
            retention.stop()

    def test_a_configuration_that_came_before_the_start_counts(self, root, monkeypatch):
        monkeypatch.setattr(clip_retention, "FIRST_PASS_WAIT_S", 30.0)
        retention = ClipRetention(store=ClipStore(str(root)), interval_s=30.0)
        configure(retention, 64 * MIB)
        retention.start()
        try:
            assert wait_until(lambda: retention.usage()["usedBytes"] is not None, 3.0)
        finally:
            retention.stop()

    def test_a_pass_runs_every_interval_and_survives_a_failing_one(self, root, caplog):
        assert clip_retention.SWEEP_INTERVAL_S == 60.0
        passes = []

        class FlakyStore(ClipStore):
            def root_view(self):
                passes.append(time.monotonic())
                if len(passes) == 2:
                    raise RuntimeError("the second pass fails")
                return super().root_view()

        retention = ClipRetention(store=FlakyStore(str(root)), interval_s=0.05)
        with caplog.at_level(logging.ERROR, logger=clip_retention.__name__):
            retention.start(wait_for_configuration=False)
            try:
                assert wait_until(lambda: len(passes) >= 5)
            finally:
                retention.stop()
        failures = [record for record in caplog.records if record.exc_info]
        assert len(failures) == 1
        assert "housekeeping pass failed" in failures[0].getMessage()

    def test_the_thread_is_a_named_daemon_and_stops(self, root):
        retention = ClipRetention(store=ClipStore(str(root)), interval_s=30.0)
        retention.start(wait_for_configuration=False)
        retention.start(wait_for_configuration=False)  # idempotent
        threads = [thread for thread in threading.enumerate()
                   if thread.name == "clip-folder-retention"]
        assert len(threads) == 1 and threads[0].daemon
        retention.stop()
        assert wait_until(lambda: not threads[0].is_alive())


# ----------------------------------------------------------- Property 5

_clip = st.fixed_dictionaries({
    "workflow": st.sampled_from(["wf-a", "wf-b", "wf-c"]),
    "start_ts": st.integers(min_value=BASE_TS, max_value=BASE_TS + 4),
    "size": st.integers(min_value=1, max_value=2000),
    "state": st.sampled_from([None, None, "uploaded", "pending"]),
})
_stray = st.fixed_dictionaries({
    "where": st.sampled_from(["", "wf-a/", "wf-b/", "wf-d/", "wf-a/sub/"]),
    "size": st.integers(min_value=0, max_value=2000),
    "young": st.booleans(),
})


class TestTheBoundProperty:
    """**Feature: deployed-workflow-clip-playback, Property 5: The bound**

    For any folder content and any limit in range, after ``sweep_once``
    the bytes under the root are at most the limit, or every remaining
    file is a stray younger than the grace period. The clips removed for
    the bound are the oldest by ``(startTs, clipId)``: no kept clip is
    older than a removed one. A clip's upload state counts with the
    clip and goes with it.

    **Validates: Requirements 7.1, 7.5, 7.6, 7.7**
    """

    @settings(deadline=None)
    @given(
        clips=st.lists(_clip, max_size=12),
        strays=st.lists(_stray, max_size=6),
        limit=st.integers(min_value=1, max_value=12000),
        ceiling=st.integers(min_value=1, max_value=6),
    )
    def test_any_folder_and_any_limit(self, clips, strays, limit, ceiling):
        saved = (clip_retention.MIN_RETENTION_BYTES, clip_store.MAX_CLIPS_PER_WORKFLOW)
        clip_retention.MIN_RETENTION_BYTES = 1  # small files stand in for large ones
        clip_store.MAX_CLIPS_PER_WORKFLOW = ceiling
        try:
            with tempfile.TemporaryDirectory() as root:
                now = time.time() + AHEAD_S
                published = {}
                states = set()
                for index, clip in enumerate(clips):
                    clip_id = "clip-%02d" % index
                    publish(root, clip["workflow"], clip_id, clip["size"], clip["start_ts"])
                    published[(clip["workflow"], clip_id)] = clip["start_ts"]
                    if clip["state"] is not None:
                        upload_state_file(root, clip["workflow"], clip_id, clip["state"])
                        # An old file: only its clip keeps it from going as a stray.
                        os.utime(os.path.join(root, clip["workflow"], clip_id + ".upload.json"),
                                 (1000000000, 1000000000))
                        states.add((clip["workflow"], clip_id))
                # A subdirectory is one stray: it is young while anything in
                # it is, and it goes or stays with everything in it.
                young_directories = {
                    entry["where"] for entry in strays
                    if entry["young"] and entry["where"].count("/") == 2}
                staying, going = set(), set()
                for index, entry in enumerate(strays):
                    relative = "%sstray-%d" % (entry["where"], index)
                    stray(root, relative, entry["size"], entry["young"], now)
                    stays = entry["young"] or entry["where"] in young_directories
                    (staying if stays else going).add(os.path.join(root, relative))
                clip_bytes = {
                    key: (os.path.getsize(os.path.join(root, key[0], key[1] + ".json"))
                          + os.path.getsize(os.path.join(root, key[0], key[1] + ".mp4"))
                          + (os.path.getsize(os.path.join(
                              root, key[0], key[1] + ".upload.json"))
                             if key in states else 0))
                    for key in published}

                retention = ClipRetention(store=ClipStore(root), clock=lambda: now)
                configure(retention, limit)
                result = retention.sweep_once()

                assert result.errors == 0
                remaining_files = {
                    os.path.join(directory, name)
                    for directory, _subdirectories, files in os.walk(root)
                    for name in files}
                kept = {key for key in published
                        if os.path.exists(os.path.join(root, key[0], key[1] + ".json"))}
                removed = set(published) - kept
                # a clip is removed whole or not at all
                for workflow, clip_id in published:
                    record = os.path.join(root, workflow, clip_id + ".json")
                    media = os.path.join(root, workflow, clip_id + ".mp4")
                    state = os.path.join(root, workflow, clip_id + ".upload.json")
                    assert os.path.exists(record) == os.path.exists(media)
                    assert os.path.exists(state) == (
                        os.path.exists(record) and (workflow, clip_id) in states)
                # old strays go, young ones stay
                assert not any(os.path.lexists(path) for path in going)
                assert all(os.path.exists(path) for path in staying)
                # the bound: within it, or nothing but young strays is left
                assert result.used_bytes == tree_bytes(root)
                if tree_bytes(root) > limit:
                    assert kept == set()
                    assert remaining_files == staying
                # the ceiling: the oldest of a folder go until it holds
                by_ceiling = set()
                for workflow in ("wf-a", "wf-b", "wf-c"):
                    assert len([key for key in kept if key[0] == workflow]) <= ceiling
                    ordered = sorted((published[key], key[1], key) for key in published
                                     if key[0] == workflow)
                    by_ceiling |= {key for _start, _id, key
                                   in ordered[:max(0, len(ordered) - ceiling)]}
                assert by_ceiling <= removed
                # the bound: no kept clip is older than one removed for it,
                # and the last clip removed for it was needed
                by_bound = removed - by_ceiling
                if by_bound:
                    newest_removed = max(by_bound, key=lambda key: (published[key], key[1]))
                    if kept:
                        oldest_kept = min(kept, key=lambda key: (published[key], key[1]))
                        assert ((published[newest_removed], newest_removed[1])
                                < (published[oldest_kept], oldest_kept[1]))
                    assert tree_bytes(root) + clip_bytes[newest_removed] > limit
        finally:
            clip_retention.MIN_RETENTION_BYTES, clip_store.MAX_CLIPS_PER_WORKFLOW = saved
