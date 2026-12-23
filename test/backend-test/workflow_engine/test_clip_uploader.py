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
"""The clip uploader (deployed-workflow-clip-playback Requirements 15 to
19; design 6).

``parse_upload_section`` decides whether ``workflowClips.upload`` asks
for an upload that can be given, ``ClipUploader`` uploads the published
clips a configuration selects and records each outcome beside its clip,
and ``ClipUploadReconciler`` keeps the one uploader in step with the
component configuration.

S3 is a stand-in that records what it is asked to do: no test needs
``boto3``, and one test shows that nothing imports it while the upload
is off. The clock and the waits are stand-ins too, apart from the tests
of the thread. Everything runs on temporary directories.
"""
import hashlib
import json
import logging
import os
import pathlib
import subprocess
import sys
import textwrap
import threading
import time
import types

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from workflow_engine.clips import store as clip_store
from workflow_engine.clips import uploader as clip_uploader
from workflow_engine.clips.store import ClipStore
from workflow_engine.clips.uploader import (
    ATTEMPT_WAITS_S,
    PART_BYTES,
    RETRY_INTERVAL_S,
    ClipUploader,
    ClipUploadReconciler,
    UploadConfig,
    describe_upload,
    failure_reason,
    object_keys,
    parse_upload_section,
    redacted,
)

BACKEND = pathlib.Path(__file__).resolve().parents[3] / "src" / "backend"

WORKFLOW_ID = "wf-people"
THING = "station-7"
BASE_TS = 1797026710000
#: The uploader's clock at the start of a test: ten minutes after the
#: clips' ``startTs``.
NOW_S = BASE_TS / 1000 + 600
ACCOUNT = "1234" * 3
OTHER_ACCOUNT = "4321" * 3
BUCKET = "clips-of-the-use-case"
DERIVED_BUCKET = "dda-inference-results-" + ACCOUNT
PREFIX = "dda-telemetry/clips/uc-1/"


def section(**upload):
    """A component configuration whose upload section is switched on and
    complete, with ``upload`` on top."""
    settings_ = {"enabled": True, "bucket": BUCKET, "prefix": PREFIX}
    settings_.update(upload)
    return {"workflowClips": {"upload": settings_}}


def config_for(**upload):
    config, problem = parse_upload_section(section(**upload))
    assert problem is None, problem
    return config


def publish(root, clip_id, media=b"media-bytes", workflow_id=WORKFLOW_ID,
            start_ts=BASE_TS, sha256=None, **fields):
    folder = os.path.join(str(root), workflow_id)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, clip_id + ".mp4"), "wb") as handle:
        handle.write(media)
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
            "sha256": sha256 or hashlib.sha256(media).hexdigest(),
        },
    }
    record.update(fields)
    with open(os.path.join(folder, clip_id + ".json"), "w") as handle:
        json.dump(record, handle)
    return record


def state_of(root, clip_id, workflow_id=WORKFLOW_ID):
    """The upload state file of a clip as it is on disk, or ``None``."""
    path = os.path.join(str(root), workflow_id, clip_id + ".upload.json")
    if not os.path.exists(path):
        return None
    with open(path) as handle:
        return json.load(handle)


class S3Error(Exception):
    """An error of the shape the S3 client raises: a code, the operation,
    and a message that names the bucket and the key."""

    def __init__(self, code, operation, bucket=BUCKET, key="some/key.mp4"):
        resource = ":".join(["arn", "aws", "s3", "", "", bucket + "/" + key])
        super().__init__(
            "An error occurred ({0}) when calling the {1} operation: not "
            "authorized on resource {2}".format(code, operation, resource))
        self.response = {"Error": {"Code": code, "Message": "denied on " + resource}}
        self.operation_name = operation


class FakeS3:
    """The two operations the uploader uses. ``failures`` holds, per
    operation, the errors of its next calls. ``before_upload`` is called
    before the media is read and ``after_read`` when all of it was read:
    either can move the test's clock, and ``after_read`` can raise, as a
    request does that fails when its body has been sent."""

    def __init__(self):
        self.calls = []
        self.objects = {}
        self.failures = {"upload_fileobj": [], "put_object": []}
        self.read_sizes = []
        self.before_upload = None
        self.after_read = None

    def _fail(self, operation):
        if self.failures[operation]:
            error = self.failures[operation].pop(0)
            if error is not None:
                raise error

    def upload_fileobj(self, Fileobj, Bucket, Key, ExtraArgs=None, Callback=None,
                       Config=None):
        self.calls.append(("upload_fileobj", Bucket, Key))
        if self.before_upload is not None:
            self.before_upload()
        self._fail("upload_fileobj")
        pieces = []
        while True:
            piece = Fileobj.read(PART_BYTES)
            if not piece:
                break
            self.read_sizes.append(len(piece))
            pieces.append(piece)
        if self.after_read is not None:
            self.after_read()
        self.objects[(Bucket, Key)] = {
            "body": b"".join(pieces), "args": dict(ExtraArgs or {}), "config": Config}

    def put_object(self, **kwargs):
        self.calls.append(("put_object", kwargs["Bucket"], kwargs["Key"]))
        self._fail("put_object")
        args = {key: value for key, value in kwargs.items()
                if key not in ("Bucket", "Key", "Body")}
        self.objects[(kwargs["Bucket"], kwargs["Key"])] = {
            "body": kwargs["Body"], "args": args}


class Clock:
    def __init__(self, now=NOW_S):
        self.now = now

    def __call__(self):
        return self.now


class Harness:
    """An uploader over a temporary clip root, with a stand-in S3, a
    clock that only the test and the waits move, and waits that take no
    time."""

    def __init__(self, root, **upload):
        self.root = root
        self.s3 = FakeS3()
        self.clock = Clock()
        self.waits = []
        self.factory_calls = []
        self.transfer_calls = []
        self.stop_at_wait = None
        self.store = ClipStore(str(root))
        self.config = config_for(**upload)
        self.uploader = ClipUploader(
            self.config, THING, store=self.store, s3_factory=self._s3_factory,
            transfer_config_factory=self._transfer_config, clock=self.clock,
            wait=self._wait)

    def _s3_factory(self, config):
        self.factory_calls.append(config)
        return self.s3

    def _transfer_config(self, max_bytes_per_second):
        self.transfer_calls.append(max_bytes_per_second)
        return ("transfer-config", max_bytes_per_second)

    def _wait(self, seconds):
        self.waits.append(seconds)
        self.clock.now += seconds
        return self.stop_at_wait is not None and len(self.waits) >= self.stop_at_wait

    def run(self, limit=50):
        """Step until nothing is due; returns the number of clips handled."""
        handled = 0
        while handled < limit and self.uploader.step():
            handled += 1
        return handled

    def keys(self, clip_id, workflow_id=WORKFLOW_ID, day="2026-12-11"):
        base = "{0}{1}/{2}/{3}/{4}".format(PREFIX, THING, workflow_id, day, clip_id)
        return (BUCKET, base + ".mp4"), (BUCKET, base + ".json")


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "clips"
    path.mkdir()
    return path


@pytest.fixture
def harness(root):
    return Harness(root)


# ------------------------------------------------------- the configuration

class TestOffUntilConfigured:
    """Requirement 15.1: what gives no configuration."""

    @pytest.mark.parametrize("configuration", [
        None, {}, [], "workflowClips", 7,
        {"workflowTuning": {"enabled": True, "bucket": BUCKET, "prefix": PREFIX}},
        {"workflowClips": None},
        {"workflowClips": {}},
        {"workflowClips": []},
        {"workflowClips": {"retentionBytes": 67108864}},
        {"workflowClips": {"upload": None}},
        {"workflowClips": {"upload": {"enabled": False}}},
        {"workflowClips": {"upload": {"enabled": "false"}}},
        {"workflowClips": {"upload": {"enabled": " False "}}},
        # Switched off: whatever else the section holds is not looked at.
        {"workflowClips": {"upload": {"enabled": False, "bucket": 7, "typo": 1}}},
    ])
    def test_an_absent_or_switched_off_section_is_off_without_a_word(self, configuration):
        assert parse_upload_section(configuration) == (None, None)
        assert UploadConfig.from_component_configuration(configuration) is None

    @pytest.mark.parametrize("upload, named", [
        ("enabled", "not an object"),
        ([True], "not an object"),
        ({}, "enabled"),
        ({"bucket": BUCKET, "prefix": PREFIX}, "enabled"),
        ({"enabled": None, "bucket": BUCKET, "prefix": PREFIX}, "enabled"),
        ({"enabled": "yes", "bucket": BUCKET, "prefix": PREFIX}, "enabled"),
        ({"enabled": 1, "bucket": BUCKET, "prefix": PREFIX}, "enabled"),
        ({"enabled": True}, "bucket"),
        ({"enabled": True, "prefix": PREFIX}, "bucket"),
        ({"enabled": True, "bucket": "", "prefix": PREFIX}, "bucket"),
        ({"enabled": True, "bucket": "Upper-Case", "prefix": PREFIX}, "bucket"),
        ({"enabled": True, "bucket": "a..b", "prefix": PREFIX}, "bucket"),
        ({"enabled": True, "bucket": "ab", "prefix": PREFIX}, "bucket"),
        ({"enabled": True, "bucket": "s3://" + BUCKET, "prefix": PREFIX}, "bucket"),
        ({"enabled": True, "bucket": ["b"], "prefix": PREFIX}, "bucket"),
        ({"enabled": True, "bucket": BUCKET}, "prefix"),
        ({"enabled": True, "bucket": BUCKET, "prefix": ""}, "prefix"),
        ({"enabled": True, "bucket": BUCKET, "prefix": "no-slash"}, "prefix"),
        ({"enabled": True, "bucket": BUCKET, "prefix": "/leading/"}, "prefix"),
        ({"enabled": True, "bucket": BUCKET, "prefix": "a//b/"}, "prefix"),
        ({"enabled": True, "bucket": BUCKET, "prefix": "line\nbreak/"}, "prefix"),
        ({"enabled": True, "bucket": BUCKET, "prefix": "x" * 256 + "/"}, "prefix"),
        ({"enabled": True, "bucket": BUCKET, "prefix": 7}, "prefix"),
    ])
    def test_a_section_that_is_incomplete_is_off_and_says_why(self, upload, named):
        config, problem = parse_upload_section({"workflowClips": {"upload": upload}})
        assert config is None
        assert named in problem

    @pytest.mark.parametrize("key, value", [
        ("bucketOwner", 7), ("bucketOwner", "12345"), ("bucketOwner", ACCOUNT + "0"),
        ("bucketOwner", "account-one"), ("bucketOwner", int(ACCOUNT)),
        ("kinds", "analyzed"), ("kinds", []), ("kinds", ["Analyzed"]),
        ("kinds", ["ok", 7]), ("kinds", ["k%d" % index for index in range(17)]),
        ("kinds", {"analyzed": True}),
        ("requireFaceBlur", "yes"), ("requireFaceBlur", 1), ("requireFaceBlur", []),
        ("maxAgeHours", 0), ("maxAgeHours", 721), ("maxAgeHours", 1.5),
        ("maxAgeHours", "a day"), ("maxAgeHours", True), ("maxAgeHours", -1),
        ("maxClipBytes", 1048575), ("maxClipBytes", 2147483649), ("maxClipBytes", "big"),
        ("maxBytesPerSecond", 65535), ("maxBytesPerSecond", 0),
        ("maxBytesPerSecond", "fast"), ("maxBytesPerSecond", 10 ** 12 + 1),
    ])
    def test_one_value_that_is_not_valid_switches_the_upload_off(self, key, value):
        config, problem = parse_upload_section(section(**{key: value}))
        assert config is None
        assert key in problem

    @pytest.mark.parametrize("key", [
        "requireFaceBlurr", "require_face_blur", "kind", "Bucket", "maxAge", "",
    ])
    def test_a_key_the_section_does_not_know_switches_the_upload_off(self, key):
        """A misspelt privacy control must not upload what the control
        would have kept on the device."""
        config, problem = parse_upload_section(section(**{key: True}))
        assert config is None
        assert "unknown key" in problem

    def test_a_problem_never_holds_more_than_80_characters_of_a_value(self):
        _config, problem = parse_upload_section(section(bucket="x" * 5000))
        assert len(problem) < 200


class TestTheConfiguration:
    def test_the_defaults(self):
        assert config_for() == UploadConfig(
            bucket=BUCKET, prefix=PREFIX, bucket_owner=None, kinds=None,
            require_face_blur=False, max_age_hours=24, max_clip_bytes=268435456,
            max_bytes_per_second=None)

    @pytest.mark.parametrize("enabled", [True, "true", "TRUE", " True "])
    def test_enabled_as_a_boolean_or_as_the_word(self, enabled):
        assert config_for(enabled=enabled) is not None

    def test_every_setting(self):
        config = config_for(
            bucketOwner=ACCOUNT, kinds=["analyzed-event", "source-rate"],
            requireFaceBlur=True, maxAgeHours=720, maxClipBytes=1048576,
            maxBytesPerSecond=65536)
        assert config == UploadConfig(
            bucket=BUCKET, prefix=PREFIX, bucket_owner=ACCOUNT,
            kinds=frozenset({"analyzed-event", "source-rate"}),
            require_face_blur=True, max_age_hours=720, max_clip_bytes=1048576,
            max_bytes_per_second=65536)
        assert config.owner_args() == {"ExpectedBucketOwner": ACCOUNT}

    @pytest.mark.parametrize("value, expected", [
        (48, 48), (48.0, 48), ("48", 48), ("1", 1), (720, 720),
    ])
    def test_a_whole_number_in_any_form_the_nucleus_hands_over(self, value, expected):
        assert config_for(maxAgeHours=value).max_age_hours == expected

    @pytest.mark.parametrize("value, expected", [
        (True, True), (False, False), ("true", True), ("false", False), (None, False),
    ])
    def test_require_face_blur(self, value, expected):
        assert config_for(requireFaceBlur=value).require_face_blur is expected

    def test_a_setting_that_is_null_is_its_default(self):
        assert config_for(
            bucketOwner=None, kinds=None, maxAgeHours=None, maxClipBytes=None,
            maxBytesPerSecond=None) == config_for()

    def test_without_an_owner_no_request_names_one(self):
        assert config_for().owner_args() == {}

    def test_a_results_bucket_named_after_its_account_expects_that_account(self):
        """The rule of ``workflow_engine.s3_bucket_owner`` for every
        device-side call against a bucket of that name."""
        config = config_for(bucket=DERIVED_BUCKET)
        assert config.bucket_owner == ACCOUNT
        assert config_for(bucket=DERIVED_BUCKET, bucketOwner=ACCOUNT).bucket_owner == ACCOUNT
        refused, problem = parse_upload_section(
            section(bucket=DERIVED_BUCKET, bucketOwner=OTHER_ACCOUNT))
        assert refused is None and "bucketOwner" in problem

    def test_the_configuration_is_a_value(self):
        assert config_for(kinds=["b", "a"]) == config_for(kinds=["a", "b"])
        assert config_for() != config_for(maxAgeHours=25)
        assert hash(config_for()) == hash(config_for())


class TestSelection:
    """Requirement 16.4."""

    def record(self, **fields):
        record = {"startTs": BASE_TS, "file": {"bytes": 10}}
        record.update(fields)
        return record

    def test_every_kind_by_default_and_only_the_listed_ones_when_given(self):
        now_ms = BASE_TS + 1000
        assert config_for().unselected_reason(self.record(), now_ms) is None
        assert config_for().unselected_reason(self.record(kind="any"), now_ms) is None
        chosen = config_for(kinds=["analyzed-event"])
        assert chosen.unselected_reason(self.record(kind="analyzed-event"), now_ms) is None
        assert chosen.unselected_reason(self.record(kind="analyzed"), now_ms) == "kind"
        assert chosen.unselected_reason(self.record(), now_ms) == "kind"

    @pytest.mark.parametrize("fields, reason", [
        ({"faceBlur": True}, None), ({"faceBlur": False}, "face_blur"),
        ({"faceBlur": None}, "face_blur"), ({}, "face_blur"),
    ])
    def test_only_blurred_clips_when_the_blur_is_required(self, fields, reason):
        config = config_for(requireFaceBlur=True)
        assert config.unselected_reason(self.record(**fields), BASE_TS + 1000) == reason
        assert config_for().unselected_reason(self.record(**fields), BASE_TS + 1000) is None

    def test_at_most_max_age_hours_old(self):
        config = config_for(maxAgeHours=2)
        two_hours = 2 * 3600 * 1000
        assert config.unselected_reason(self.record(), BASE_TS + two_hours) is None
        assert config.unselected_reason(self.record(), BASE_TS + two_hours + 1) == "too_old"
        # A clip that says it starts in the future is not old.
        assert config.unselected_reason(self.record(), BASE_TS - 10 ** 9) is None

    def test_the_default_window_is_a_day(self):
        day = 24 * 3600 * 1000
        assert config_for().unselected_reason(self.record(), BASE_TS + day) is None
        assert config_for().unselected_reason(self.record(), BASE_TS + day + 1) == "too_old"


class TestObjectKeys:
    """Requirements 16.1 and 19.2."""

    def test_the_layout(self):
        record = {"startTs": BASE_TS, "clipId": "clip-1"}
        assert object_keys(PREFIX, THING, WORKFLOW_ID, record) == (
            "dda-telemetry/clips/uc-1/station-7/wf-people/2026-12-11/clip-1.mp4",
            "dda-telemetry/clips/uc-1/station-7/wf-people/2026-12-11/clip-1.json")

    @pytest.mark.parametrize("start_ts, day", [
        (1, "1970-01-01"),
        (1797033599999, "2026-12-11"),   # the last millisecond of the day, UTC
        (1797033600000, "2026-12-12"),
        (9999999999999, "2286-11-20"),
    ])
    def test_the_date_is_the_utc_date_of_the_start(self, start_ts, day):
        media_key, record_key = object_keys(
            PREFIX, THING, WORKFLOW_ID, {"startTs": start_ts, "clipId": "c"})
        assert media_key.split("/")[-2] == day == record_key.split("/")[-2]

    def test_no_other_value_of_the_record_reaches_a_key(self):
        record = {"startTs": BASE_TS, "clipId": "clip-1", "title": "../../elsewhere",
                  "kind": "x/y", "registrationId": "wf-people:../3",
                  "file": {"name": "../other.mp4"}}
        media_key, record_key = object_keys(PREFIX, THING, WORKFLOW_ID, record)
        assert ".." not in media_key and "elsewhere" not in media_key
        assert media_key[:-4] == record_key[:-5]

    @settings(deadline=None)
    @given(
        workflow_id=st.text(min_size=1, max_size=40).filter(clip_store.is_folder_name),
        clip_id=st.from_regex(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", fullmatch=True),
        start_ts=st.integers(min_value=1, max_value=9999999999999),
    )
    def test_every_key_lies_under_the_devices_prefix(self, workflow_id, clip_id, start_ts):
        """**Feature: deployed-workflow-clip-playback, Property 8: Upload
        keys stay under the device's prefix**

        For any workflow id that can name a clip folder, any clip id and
        any start time, the two keys are the configured prefix, the thing
        name, the workflow id, a date and the clip id, in that order, and
        nothing else.

        **Validates: Requirements 16.1, 19.2**
        """
        media_key, record_key = object_keys(
            PREFIX, THING, workflow_id, {"startTs": start_ts, "clipId": clip_id})
        beginning = PREFIX + THING + "/" + workflow_id + "/"
        assert media_key.startswith(beginning) and record_key.startswith(beginning)
        day, name = media_key[len(beginning):].split("/")
        assert len(day) == 10 and day[4] == day[7] == "-"
        assert name == clip_id + ".mp4"
        assert record_key == media_key[:-4] + ".json"


# ------------------------------------------------------------- the uploader

class TestUpload:
    def test_nothing_to_do_without_a_clip(self, harness):
        assert harness.uploader.step() is False
        assert harness.s3.calls == []
        assert harness.factory_calls == []      # no client without an object

    def test_a_clip_goes_as_its_media_and_then_its_record(self, harness, root):
        media = b"the bytes of the clip"
        record = publish(root, "clip-1", media, kind="analyzed", faceBlur=True,
                         title="Pass 1", registrationId=WORKFLOW_ID + ":3")
        assert harness.uploader.step() is True
        media_key, record_key = harness.keys("clip-1")
        assert harness.s3.calls == [
            ("upload_fileobj",) + media_key, ("put_object",) + record_key]
        sent = harness.s3.objects[media_key]
        assert sent["body"] == media
        assert sent["args"] == {
            "ContentType": "video/mp4",
            "Metadata": {"sha256": hashlib.sha256(media).hexdigest()}}
        assert sent["config"] == ("transfer-config", None)
        uploaded = json.loads(harness.s3.objects[record_key]["body"])
        assert harness.s3.objects[record_key]["args"] == {"ContentType": "application/json"}
        assert uploaded.pop("deviceId") == THING
        assert uploaded.pop("uploadedAt") == int(NOW_S * 1000)
        assert uploaded == record                 # the validated record, and nothing else
        assert state_of(root, "clip-1") == {
            "schema": "dda.clip.upload.v1", "state": "uploaded", "attempts": 2,
            "uploadedAt": int(NOW_S * 1000), "updatedAt": int(NOW_S * 1000)}
        assert harness.uploader.step() is False   # an uploaded clip is not sent again
        assert len(harness.s3.calls) == 2
        assert harness.waits == []

    def test_the_uploaded_record_holds_the_validated_fields_only(self, harness, root):
        publish(root, "clip-1", somethingElse="dropped", title="kept")
        harness.run()
        uploaded = json.loads(harness.s3.objects[harness.keys("clip-1")[1]]["body"])
        assert "somethingElse" not in uploaded
        assert uploaded["title"] == "kept"

    def test_one_client_and_one_transfer_configuration_for_all_objects(self, harness, root):
        for index in range(3):
            publish(root, "clip-%d" % index, start_ts=BASE_TS + index)
        assert harness.run() == 3
        assert harness.factory_calls == [harness.config]
        assert harness.transfer_calls == [None]

    def test_the_bandwidth_limit_reaches_the_transfer(self, root):
        harness = Harness(root, maxBytesPerSecond=131072)
        publish(root, "clip-1")
        harness.run()
        assert harness.transfer_calls == [131072]
        assert harness.s3.objects[harness.keys("clip-1")[0]]["config"] == (
            "transfer-config", 131072)

    def test_the_transfer_gets_nine_tenths_of_the_limit(self):
        """Requirement 17.4: the transfer's limiter holds an average, so
        it is given less than the limit."""
        assert clip_uploader.transfer_bandwidth(None) is None
        assert clip_uploader.transfer_bandwidth(65536) == 58982
        assert clip_uploader.transfer_bandwidth(1048576) == 943718
        assert clip_uploader.transfer_bandwidth(1) == 1

    def test_every_request_names_the_expected_owner_when_it_is_given(self, root):
        harness = Harness(root, bucketOwner=ACCOUNT)
        publish(root, "clip-1")
        harness.run()
        media_key, record_key = harness.keys("clip-1")
        assert harness.s3.objects[media_key]["args"]["ExpectedBucketOwner"] == ACCOUNT
        assert harness.s3.objects[record_key]["args"]["ExpectedBucketOwner"] == ACCOUNT

    def test_the_newest_clip_goes_first_over_all_workflows(self, harness, root):
        publish(root, "old", start_ts=BASE_TS, workflow_id="wf-a")
        publish(root, "newest", start_ts=BASE_TS + 30, workflow_id="wf-b")
        publish(root, "b", start_ts=BASE_TS + 10, workflow_id="wf-a")
        publish(root, "a", start_ts=BASE_TS + 10, workflow_id="wf-a")
        assert harness.run() == 4
        uploads = [key.rsplit("/", 1)[1] for operation, _bucket, key in harness.s3.calls
                   if operation == "upload_fileobj"]
        assert uploads == ["newest.mp4", "b.mp4", "a.mp4", "old.mp4"]

    def test_a_clip_published_meanwhile_goes_before_older_ones(self, harness, root):
        for index in range(3):
            publish(root, "clip-%d" % index, start_ts=BASE_TS + index)
        assert harness.uploader.step() is True      # clip-2
        publish(root, "fresh", start_ts=BASE_TS + 100)
        assert harness.run() == 3
        uploads = [key.rsplit("/", 1)[1] for operation, _bucket, key in harness.s3.calls
                   if operation == "upload_fileobj"]
        assert uploads == ["clip-2.mp4", "fresh.mp4", "clip-1.mp4", "clip-0.mp4"]

    def test_one_object_at_a_time(self, harness, root):
        for index in range(4):
            publish(root, "clip-%d" % index, start_ts=BASE_TS + index)
        in_flight, most = [0], [0]
        real_upload = harness.s3.upload_fileobj

        def counting_upload(*args, **kwargs):
            in_flight[0] += 1
            most[0] = max(most[0], in_flight[0])
            try:
                return real_upload(*args, **kwargs)
            finally:
                in_flight[0] -= 1

        harness.s3.upload_fileobj = counting_upload
        harness.run()
        assert most[0] == 1
        operations = [operation for operation, _bucket, _key in harness.s3.calls]
        assert operations == ["upload_fileobj", "put_object"] * 4

    def test_the_media_is_read_in_parts_of_at_most_8_mib(self, harness, root, monkeypatch):
        monkeypatch.setattr(clip_uploader, "HASH_PIECE_BYTES", 5)
        media = os.urandom(40)
        publish(root, "clip-1", media)
        sizes = []
        real_pread = os.pread

        def recording_pread(fd, length, offset):
            sizes.append(length)
            return real_pread(fd, length, offset)

        monkeypatch.setattr(os, "pread", recording_pread)
        harness.run()
        assert harness.s3.objects[harness.keys("clip-1")[0]]["body"] == media
        assert max(sizes) <= PART_BYTES == 8 * 1024 ** 2
        assert sizes[:8] == [5] * 8                 # the hash, piece by piece

    def test_no_descriptor_is_left_open(self, harness, root):
        publish(root, "good")
        publish(root, "changed", sha256="00" * 32, start_ts=BASE_TS + 1)
        publish(root, "failing", start_ts=BASE_TS + 2)
        harness.s3.failures["upload_fileobj"] = [S3Error("SlowDown", "PutObject")] * 3
        before = len(os.listdir("/proc/self/fd"))
        assert harness.run() == 3
        assert len(os.listdir("/proc/self/fd")) == before


#: The limit of the tests below, the lowest the section accepts, and the
#: bytes a second the uploader aims at under it: nine tenths.
LIMIT = 65536
RATE = clip_uploader.transfer_bandwidth(LIMIT)


class TestTheBandwidthLimit:
    """Requirement 17.4: with ``maxBytesPerSecond`` the worker begins the
    next clip only when the bytes of the one before are within the
    limit. It counts with nine tenths of the limit, as the transfer is
    limited. The clock is the test's: it moves in a wait, and where a
    test lets an upload take time."""

    def limited(self, root, **upload):
        return Harness(root, maxBytesPerSecond=LIMIT, **upload)

    def handed(self, harness, clip_id, media_bytes, media_tries=1, record_tries=1):
        """The bytes a clip gave to S3: its media and its record, once
        for every try."""
        record = harness.s3.objects.get(harness.keys(clip_id)[1])
        record_bytes = len(record["body"]) if record is not None else 0
        return media_bytes * media_tries + record_bytes * record_tries

    def take(self, harness, seconds):
        """Let the clock move by ``seconds`` when it is called."""
        def moved():
            harness.clock.now += seconds
        return moved

    def test_after_a_clip_the_worker_waits_until_its_bytes_are_within_the_limit(self, root):
        harness = self.limited(root)
        publish(root, "clip-1", b"x" * (2 * LIMIT))
        assert harness.uploader.step() is True
        handed = self.handed(harness, "clip-1", 2 * LIMIT)
        assert handed > 2 * LIMIT                      # the record counts too
        assert RATE == 58982
        assert harness.waits == [pytest.approx(handed / RATE)]
        # The outcome is recorded before the wait, not after it.
        state = state_of(root, "clip-1")
        assert (state["state"], state["updatedAt"]) == ("uploaded", int(NOW_S * 1000))

    def test_without_a_limit_there_is_no_wait(self, harness, root):
        publish(root, "clip-1", b"x" * (2 * LIMIT))
        publish(root, "clip-2", b"x" * LIMIT, start_ts=BASE_TS + 1)
        assert harness.run() == 2
        assert harness.waits == []

    def test_the_time_an_upload_took_is_not_waited_for_again(self, root):
        harness = self.limited(root)
        publish(root, "clip-1", b"x" * (2 * LIMIT))
        harness.s3.after_read = self.take(harness, 1.5)
        harness.uploader.step()
        handed = self.handed(harness, "clip-1", 2 * LIMIT)
        assert harness.waits == [pytest.approx(handed / RATE - 1.5)]

    def test_an_upload_that_took_as_long_as_its_bytes_need_is_not_followed_by_a_wait(
            self, root):
        harness = self.limited(root)
        publish(root, "clip-1", b"x" * (2 * LIMIT))
        harness.s3.after_read = self.take(harness, 2.5)
        harness.uploader.step()
        assert harness.waits == []

    def test_the_time_before_the_media_is_read_does_not_count(self, root):
        """Making the client and the request takes time in which nothing
        leaves the device."""
        harness = self.limited(root)
        publish(root, "clip-1", b"x" * (2 * LIMIT))
        harness.s3.before_upload = self.take(harness, 30.0)
        harness.uploader.step()
        handed = self.handed(harness, "clip-1", 2 * LIMIT)
        assert harness.waits == [pytest.approx(handed / RATE)]

    def test_the_time_the_client_takes_to_hash_the_media_does_not_count(self, root):
        """The S3 client can read the media to its end, to hash it,
        before the pass that sends it."""
        harness = self.limited(root)
        publish(root, "clip-1", b"x" * (2 * LIMIT))
        real_upload = harness.s3.upload_fileobj

        def hashes_first(Fileobj, *args, **kwargs):
            while Fileobj.read(PART_BYTES):
                pass
            harness.clock.now += 2.0
            Fileobj.seek(0)
            return real_upload(Fileobj, *args, **kwargs)
        harness.s3.upload_fileobj = hashes_first
        harness.uploader.step()
        handed = self.handed(harness, "clip-1", 2 * LIMIT)
        assert harness.waits == [pytest.approx(handed / RATE)]

    def test_from_one_clip_to_the_next_the_bytes_are_within_the_limit(self, root):
        """A backlog of clips of several sizes, whose uploads take
        nothing, less than their bytes need, or more."""
        sizes = [LIMIT // 4, 3 * LIMIT, 1, LIMIT, 5 * LIMIT, LIMIT // 2, 2 * LIMIT]
        took = [0.0, 1.0, 0.0, 4.0, 6.0, 0.25, 0.0]
        for index, size in enumerate(sizes):       # the newest goes first
            publish(root, "clip-%d" % index, b"x" * size, start_ts=BASE_TS - index)
        harness = self.limited(root)
        began = []
        harness.s3.before_upload = lambda: began.append(harness.clock.now)
        harness.s3.after_read = lambda: self.take(harness, took[len(began) - 1])()
        assert harness.run() == len(sizes)
        handed = [self.handed(harness, "clip-%d" % index, size)
                  for index, size in enumerate(sizes)]
        for first in range(len(sizes)):
            for later in range(first + 1, len(sizes)):
                # The clock holds epoch seconds, to a fraction of a microsecond.
                seconds = began[later] - began[first] + 1e-6
                assert sum(handed[first:later]) <= RATE * seconds
        # And no wait is longer than that: a clip whose upload took less
        # than its bytes need is followed at once when they are within
        # the limit.
        for index in (0, 1, 2, 5):
            assert began[index + 1] - began[index] == pytest.approx(
                handed[index] / RATE, abs=1e-6)
        for index in (3, 4):
            assert began[index + 1] - began[index] == pytest.approx(took[index], abs=1e-6)

    def test_every_try_of_the_media_counts(self, root):
        harness = self.limited(root)
        publish(root, "clip-1", b"x" * (16 * LIMIT))
        failures = [S3Error("InternalError", "PutObject")] * 2

        def fails_when_the_body_was_sent():
            if failures:
                raise failures.pop()
        harness.s3.after_read = fails_when_the_body_was_sent
        assert harness.uploader.step() is True
        assert state_of(root, "clip-1")["attempts"] == 4
        handed = self.handed(harness, "clip-1", 16 * LIMIT, media_tries=3)
        # Three times 16 seconds of the limit, of which 35 passed between the tries.
        assert harness.waits == [5.0, 30.0, pytest.approx(handed / RATE - 35.0)]
        assert harness.waits[2] > 48.0 - 35.0

    def test_every_try_of_the_record_counts(self, root):
        harness = self.limited(root)
        publish(root, "clip-1", b"x" * (40 * LIMIT))
        harness.s3.failures["put_object"] = [S3Error("SlowDown", "PutObject")] * 2
        assert harness.uploader.step() is True
        handed = self.handed(harness, "clip-1", 40 * LIMIT, record_tries=3)
        assert harness.waits == [5.0, 30.0, pytest.approx(handed / RATE - 35.0)]

    def test_a_clip_that_stays_pending_is_waited_for_too(self, root):
        harness = self.limited(root)
        publish(root, "clip-1", b"x" * (64 * LIMIT))

        def fails_when_the_body_was_sent():
            raise S3Error("InternalError", "PutObject")
        harness.s3.after_read = fails_when_the_body_was_sent
        assert harness.uploader.step() is True
        assert state_of(root, "clip-1")["state"] == "pending"
        # Three times 64 seconds of the limit, of which 155 passed in the waits
        # of the tries.
        assert harness.waits == [
            5.0, 30.0, 120.0, pytest.approx(3 * 64 * LIMIT / RATE - 155.0)]
        assert harness.waits[3] > 192.0 - 155.0

    def test_what_was_never_read_is_not_waited_for(self, root):
        """A request that S3 refuses before the body is sent hands
        nothing over."""
        harness = self.limited(root)
        publish(root, "clip-1", b"x" * (64 * LIMIT))
        harness.s3.failures["upload_fileobj"] = [S3Error("AccessDenied", "PutObject")] * 3
        assert harness.uploader.step() is True
        assert harness.waits == [5.0, 30.0, 120.0]

    def test_a_clip_that_is_not_sent_is_not_waited_for(self, root):
        harness = self.limited(root)
        publish(root, "changed", b"x" * (2 * LIMIT), sha256="00" * 32)
        assert harness.uploader.step() is True
        assert state_of(root, "changed")["state"] == "failed"
        assert harness.waits == []

    def test_a_stop_during_the_wait_ends_the_round(self, root):
        harness = self.limited(root)
        publish(root, "clip-1", b"x" * (2 * LIMIT), start_ts=BASE_TS + 1)
        publish(root, "clip-2", b"x" * LIMIT)
        harness.stop_at_wait = 1
        with pytest.raises(clip_uploader._Stopped):
            harness.uploader.step()
        assert len(harness.waits) == 1
        assert state_of(root, "clip-1")["state"] == "uploaded"
        assert state_of(root, "clip-2") is None
        assert [key for _operation, _bucket, key in harness.s3.calls] == [
            key for _bucket, key in harness.keys("clip-1")]

    def test_a_clock_that_was_set_back_does_not_lengthen_the_wait(self, root):
        harness = self.limited(root)
        publish(root, "clip-1", b"x" * (2 * LIMIT))
        harness.s3.after_read = self.take(harness, -3600.0)
        harness.uploader.step()
        handed = self.handed(harness, "clip-1", 2 * LIMIT)
        assert harness.waits == [pytest.approx(handed / RATE)]

    def test_the_reader_notes_when_the_media_first_began_to_be_sent(self, tmp_path):
        path = tmp_path / "media"
        path.write_bytes(b"0123456789")
        clock = Clock()
        fd = os.open(str(path), os.O_RDONLY)
        try:
            reader = clip_uploader._MediaReader(fd, 10, threading.Event(), clock)
            reader.rewind()                         # the first try
            assert reader.seek(0, os.SEEK_END) == 10 and reader.seek(0) == 0
            assert reader.began is None             # a look at the size is not a read
            clock.now += 3
            assert reader.read() == b"0123456789"   # the client hashes the media
            assert reader.began == NOW_S + 3
            clock.now += 3
            assert reader.seek(0) == 0 and reader.read(4) == b"0123"    # and sends it
            assert reader.began == NOW_S + 6        # the pass that sends is the last
            clock.now += 3
            assert reader.read(4) == b"4567"
            assert reader.began == NOW_S + 6        # not a read further on
            reader.rewind()                         # another try
            clock.now += 3
            assert reader.read() == b"0123456789"
            assert reader.began == NOW_S + 6        # it stands from the next try on

            unread = clip_uploader._MediaReader(fd, 10, threading.Event(), clock)
            unread.rewind()                         # a try that reads nothing
            unread.rewind()
            assert unread.began is None
            assert unread.read(1) == b"0"
            assert unread.began == NOW_S + 12       # the first try that reads
        finally:
            os.close(fd)


class TestWhatIsNotUploaded:
    def test_a_media_file_that_does_not_have_the_hash_of_its_record(
            self, harness, root, caplog):
        """Requirement 16.3."""
        publish(root, "clip-1", b"what is on disk", sha256="ab" * 32)
        with caplog.at_level(logging.WARNING, logger=clip_uploader.__name__):
            assert harness.uploader.step() is True
        assert harness.s3.calls == []
        state = state_of(root, "clip-1")
        assert (state["state"], state["reason"], state["attempts"]) == (
            "failed", "sha256_mismatch", 0)
        assert state["uploadedAt"] is None
        assert harness.uploader.step() is False     # and it stays failed
        (warning,) = caplog.records
        assert "does not have the SHA-256 of its record" in warning.getMessage()

    def test_a_clip_larger_than_the_limit(self, root):
        """Requirement 17.3."""
        harness = Harness(root, maxClipBytes=1048576)
        publish(root, "large", b"x" * 1048577)
        publish(root, "at-the-limit", b"x" * 1048576, start_ts=BASE_TS - 1)
        assert harness.run() == 1
        assert [key.rsplit("/", 1)[1] for _op, _bucket, key in harness.s3.calls] == [
            "at-the-limit.mp4", "at-the-limit.json"]
        state = state_of(root, "large")
        assert (state["state"], state["reason"]) == ("skipped", "too_large")
        assert harness.uploader.counts()["skipped"] == 1
        # The state is written once, not at every look.
        harness.clock.now += 60
        assert harness.uploader.step() is False
        assert state_of(root, "large") == state
        assert harness.uploader.counts()["skipped"] == 1

    def test_a_clip_that_was_too_large_goes_once_the_limit_allows_it(self, root):
        small_limit = Harness(root, maxClipBytes=1048576)
        publish(root, "large", b"x" * 1048577)
        assert small_limit.run() == 0
        assert state_of(root, "large")["state"] == "skipped"
        # Still too large for this section, and not selected by that one.
        assert Harness(root, maxClipBytes=1048576).run() == 0
        assert Harness(root, kinds=["another-kind"]).run() == 0
        assert state_of(root, "large")["state"] == "skipped"
        allowed = Harness(root, maxClipBytes=2097152)
        assert allowed.run() == 1
        assert state_of(root, "large")["state"] == "uploaded"
        assert allowed.s3.objects[allowed.keys("large")[0]]["body"] == b"x" * 1048577

    @pytest.mark.parametrize("upload, fields, start_ts", [
        ({"kinds": ["analyzed-event"]}, {"kind": "analyzed"}, BASE_TS),
        ({"kinds": ["analyzed-event"]}, {}, BASE_TS),
        ({"requireFaceBlur": True}, {"faceBlur": False}, BASE_TS),
        ({"requireFaceBlur": True}, {}, BASE_TS),
        ({"maxAgeHours": 1}, {}, BASE_TS - 3600 * 1000),
    ])
    def test_a_clip_the_configuration_does_not_select_is_left_alone(
            self, root, upload, fields, start_ts):
        """Requirement 16.4: nothing is sent, and no state is written, so
        another configuration can still select the clip."""
        harness = Harness(root, **upload)
        publish(root, "clip-1", start_ts=start_ts, **fields)
        assert harness.uploader.step() is False
        assert harness.s3.calls == []
        assert state_of(root, "clip-1") is None
        assert harness.uploader.counts()["pending"] == 0

    def test_a_clip_that_was_removed_before_its_turn(self, harness, root):
        """Requirement 17.5."""
        publish(root, "clip-1")
        folder = os.path.join(str(root), WORKFLOW_ID)
        real_open_media = harness.store.open_media

        def removed_just_before(workflow_id, clip_id):
            for name in os.listdir(folder):
                os.unlink(os.path.join(folder, name))
            return real_open_media(workflow_id, clip_id)

        harness.store.open_media = removed_just_before
        assert harness.uploader.step() is True
        assert harness.s3.calls == []
        assert os.listdir(folder) == []
        assert harness.uploader.step() is False

    def test_a_clip_that_is_removed_while_it_is_sent_keeps_no_state(self, harness, root):
        publish(root, "clip-1", b"media of a clip that goes")
        folder = os.path.join(str(root), WORKFLOW_ID)

        def remove():
            for name in os.listdir(folder):
                os.unlink(os.path.join(folder, name))

        harness.s3.before_upload = remove
        assert harness.uploader.step() is True
        # The answer in flight ends with the clip's bytes, and nothing is
        # written into the folder afterwards.
        assert harness.s3.objects[harness.keys("clip-1")[0]]["body"] == (
            b"media of a clip that goes")
        assert os.listdir(folder) == []

    def test_a_clip_folder_that_is_a_link_is_not_uploaded(self, harness, root, tmp_path):
        elsewhere = tmp_path / "elsewhere"
        publish(elsewhere, "clip-1", workflow_id="real")
        os.symlink(str(elsewhere / "real"), os.path.join(str(root), "linked"))
        assert harness.uploader.step() is False
        assert harness.s3.calls == []


class TestFailures:
    """Requirement 17.2."""

    def test_an_object_is_tried_three_times_with_the_three_waits(self, harness, root, caplog):
        publish(root, "clip-1")
        harness.s3.failures["upload_fileobj"] = [
            S3Error("AccessDenied", "PutObject")] * 3
        with caplog.at_level(logging.WARNING, logger=clip_uploader.__name__):
            assert harness.uploader.step() is True
        assert [operation for operation, _b, _k in harness.s3.calls] == ["upload_fileobj"] * 3
        assert harness.waits == [5.0, 30.0, 120.0] == list(ATTEMPT_WAITS_S)
        state = state_of(root, "clip-1")
        assert (state["state"], state["reason"], state["attempts"]) == (
            "pending", "AccessDenied (PutObject)", 3)
        assert state["uploadedAt"] is None
        # The state is written before the last wait.
        assert state["updatedAt"] == int((NOW_S + 35) * 1000)
        warnings = [record.getMessage() for record in caplog.records]
        assert len(warnings) == 3 and "attempt 3 of 3" in warnings[2]

    def test_a_second_or_a_third_try_can_succeed(self, harness, root):
        publish(root, "clip-1")
        harness.s3.failures["upload_fileobj"] = [S3Error("SlowDown", "UploadPart")] * 2
        harness.s3.failures["put_object"] = [S3Error("InternalError", "PutObject")]
        assert harness.uploader.step() is True
        assert harness.waits == [5.0, 30.0, 5.0]
        state = state_of(root, "clip-1")
        assert (state["state"], state["attempts"]) == ("uploaded", 5)
        media_key, record_key = harness.keys("clip-1")
        assert harness.s3.objects[media_key]["body"] == b"media-bytes"
        assert record_key in harness.s3.objects

    def test_a_clip_that_failed_is_tried_again_every_15_minutes(self, harness, root):
        publish(root, "clip-1")
        harness.s3.failures["upload_fileobj"] = [S3Error("AccessDenied", "PutObject")] * 6
        assert harness.uploader.step() is True
        first = state_of(root, "clip-1")
        assert harness.uploader.step() is False           # not yet
        assert harness.uploader.counts()["pending"] == 1
        harness.clock.now = first["updatedAt"] / 1000 + RETRY_INTERVAL_S - 1
        assert harness.uploader.step() is False
        harness.clock.now = first["updatedAt"] / 1000 + RETRY_INTERVAL_S
        assert harness.uploader.step() is True            # the second round fails too
        second = state_of(root, "clip-1")
        assert (second["state"], second["attempts"]) == ("pending", 6)
        harness.clock.now = second["updatedAt"] / 1000 + RETRY_INTERVAL_S
        assert harness.uploader.step() is True            # the third round succeeds
        final = state_of(root, "clip-1")
        assert (final["state"], final["attempts"]) == ("uploaded", 8)
        assert "reason" not in final
        assert len([call for call in harness.s3.calls if call[0] == "upload_fileobj"]) == 7

    def test_other_clips_go_on_while_one_waits_for_its_next_try(self, harness, root):
        publish(root, "failing", start_ts=BASE_TS + 10)
        publish(root, "fine", start_ts=BASE_TS)
        harness.s3.failures["upload_fileobj"] = [S3Error("AccessDenied", "PutObject")] * 3
        assert harness.run() == 2
        assert state_of(root, "failing")["state"] == "pending"
        assert state_of(root, "fine")["state"] == "uploaded"

    def test_a_record_that_fails_leaves_the_clip_pending_and_the_next_round_sends_both(
            self, harness, root):
        publish(root, "clip-1")
        harness.s3.failures["put_object"] = [S3Error("SlowDown", "PutObject")] * 3
        assert harness.uploader.step() is True
        state = state_of(root, "clip-1")
        assert (state["state"], state["reason"], state["attempts"]) == (
            "pending", "SlowDown (PutObject)", 4)
        harness.clock.now += RETRY_INTERVAL_S
        assert harness.uploader.step() is True
        assert state_of(root, "clip-1")["state"] == "uploaded"
        assert [operation for operation, _b, _k in harness.s3.calls] == (
            ["upload_fileobj"] + ["put_object"] * 3 + ["upload_fileobj", "put_object"])

    def test_a_clip_that_fails_until_it_is_no_longer_selected_stays_failed(
            self, root, caplog):
        harness = Harness(root, maxAgeHours=1)
        publish(root, "clip-1")
        harness.s3.failures["upload_fileobj"] = [S3Error("AccessDenied", "PutObject")] * 3
        assert harness.uploader.step() is True
        harness.clock.now = BASE_TS / 1000 + 3600 + 1     # older than the window now
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger=clip_uploader.__name__):
            assert harness.uploader.step() is False
        state = state_of(root, "clip-1")
        assert (state["state"], state["reason"], state["attempts"]) == (
            "failed", "AccessDenied (PutObject)", 3)
        assert harness.uploader.counts()["failed"] == 1
        (error,) = caplog.records
        assert "is not tried again" in error.getMessage()
        # And it stays failed, also when the configuration selects it again.
        again = Harness(root, maxAgeHours=720)
        assert again.uploader.step() is False
        assert again.s3.calls == []

    def test_a_client_that_cannot_be_made_is_a_failure_of_the_object(self, harness, root):
        publish(root, "clip-1")

        def no_client(config):
            raise ModuleNotFoundError("No module named 'boto3'")

        harness.uploader._s3_factory = no_client
        assert harness.uploader.step() is True
        state = state_of(root, "clip-1")
        assert (state["state"], state["reason"]) == ("pending", "ModuleNotFoundError")

    def test_a_state_that_cannot_be_written_does_not_upload_the_clip_again_at_once(
            self, harness, root, caplog):
        publish(root, "clip-1")
        # A directory where the state's temporary file goes.
        os.mkdir(os.path.join(str(root), WORKFLOW_ID, ".clip-1.upload.json.tmp"))
        with caplog.at_level(logging.WARNING, logger=clip_uploader.__name__):
            assert harness.uploader.step() is True
        assert len(harness.s3.calls) == 2
        assert state_of(root, "clip-1") is None
        assert any("could not be written" in record.getMessage()
                   for record in caplog.records)
        assert harness.uploader.step() is False
        harness.clock.now += RETRY_INTERVAL_S - 1
        assert harness.uploader.step() is False
        assert len(harness.s3.calls) == 2
        os.rmdir(os.path.join(str(root), WORKFLOW_ID, ".clip-1.upload.json.tmp"))
        harness.clock.now += 2
        assert harness.uploader.step() is True
        assert state_of(root, "clip-1")["state"] == "uploaded"

    def test_an_unforeseen_error_for_one_clip_does_not_stop_the_others(
            self, harness, root, caplog):
        publish(root, "odd", start_ts=BASE_TS + 10)
        publish(root, "fine", start_ts=BASE_TS)
        real_open_media = harness.store.open_media

        def failing(workflow_id, clip_id):
            if clip_id == "odd":
                raise RuntimeError("unforeseen")
            return real_open_media(workflow_id, clip_id)

        harness.store.open_media = failing
        with caplog.at_level(logging.ERROR, logger=clip_uploader.__name__):
            assert harness.run() == 2
        assert state_of(root, "fine")["state"] == "uploaded"
        assert state_of(root, "odd") is None
        assert harness.uploader.counts()["pending"] == 1


class TestReasons:
    """Requirements 18.2 and 19.3: what is stored and shown about a
    failure."""

    def test_the_code_and_the_operation_never_the_message(self, harness, root):
        publish(root, "clip-1")
        media_key = harness.keys("clip-1")[0][1]
        harness.s3.failures["upload_fileobj"] = [
            S3Error("AccessDenied", "CreateMultipartUpload", BUCKET, media_key)] * 3
        harness.uploader.step()
        stored = json.dumps(state_of(root, "clip-1"))
        assert "AccessDenied (CreateMultipartUpload)" in stored
        for secret in (BUCKET, media_key, PREFIX, THING, "arn"):
            assert secret not in stored

    def test_an_error_that_wraps_the_clients_error(self):
        try:
            try:
                raise S3Error("NoSuchBucket", "PutObject")
            except S3Error as inner:
                raise RuntimeError("Failed to upload") from inner
        except RuntimeError as outer:
            assert failure_reason(outer) == "NoSuchBucket (PutObject)"

    def test_an_error_that_only_quotes_the_clients_message(self):
        error = RuntimeError(
            "Failed to upload to {0}/k.mp4: An error occurred (AccessDenied) when "
            "calling the UploadPart operation: denied".format(BUCKET))
        assert failure_reason(error) == "AccessDenied (UploadPart)"

    @pytest.mark.parametrize("error, reason", [
        (TimeoutError("timed out talking to " + BUCKET), "TimeoutError"),
        (OSError(5, "Input/output error"), "OSError"),
        (ValueError(""), "ValueError"),
    ])
    def test_any_other_error_is_named_by_its_class(self, error, reason):
        assert failure_reason(error) == reason

    def test_a_code_from_the_service_is_bounded_and_redacted(self):
        error = S3Error("x", "PutObject")
        error.response = {"Error": {"Code": "token=hunter2 and more " + "y" * 500}}
        reason = failure_reason(error)
        assert len(reason) <= 200
        assert "hunter2" not in reason and "token=***" in reason
        error.response = {"Error": {"Code": "Line\nbreak\x00"}}
        assert failure_reason(error) == "Line break  (PutObject)"

    def test_a_response_of_an_odd_shape_is_no_reason_to_fail(self):
        for response in (None, "text", {}, {"Error": None}, {"Error": {"Code": 7}},
                         {"Error": {"Code": ""}}):
            error = RuntimeError("plain")
            error.response = response
            assert failure_reason(error) == "RuntimeError"

    def test_what_is_logged_passes_the_redaction(self):
        address = "https://user:hunter2" + "@" + "host.example/k?X-Amz-Signature=abcdef&x=1"
        text = redacted("could not reach " + address, 500)
        assert "hunter2" not in text and "abcdef" not in text
        assert redacted("x" * 600, 500) == "x" * 500
        assert redacted(None, 10) == "None"

        class Unprintable:
            def __str__(self):
                raise RuntimeError("no text")

        assert redacted(Unprintable(), 50) == "<unprintable error>"

    def test_the_warning_of_an_attempt_is_redacted(self, harness, root, caplog):
        publish(root, "clip-1")
        harness.s3.failures["upload_fileobj"] = [
            RuntimeError("could not sign with password=hunter2")]
        with caplog.at_level(logging.WARNING, logger=clip_uploader.__name__):
            harness.uploader.step()
        (warning,) = [record.getMessage() for record in caplog.records]
        assert "hunter2" not in warning and "password=***" in warning


class FakeEvents:
    def __init__(self):
        self.registered = []

    def register(self, name, handler):
        self.registered.append((name, handler))


@pytest.fixture
def fake_boto3(monkeypatch):
    """Modules that stand in for ``boto3`` and ``botocore`` and record how
    the two default factories use them."""
    seen = {"clients": [], "transfers": [], "refuse_transfer_client": False}

    class Config:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class TransferConfig:
        def __init__(self, **kwargs):
            if seen["refuse_transfer_client"] and "preferred_transfer_client" in kwargs:
                raise TypeError("an unexpected keyword argument")
            self.kwargs = kwargs
            seen["transfers"].append(kwargs)

    def client(*args, **kwargs):
        made = types.SimpleNamespace(meta=types.SimpleNamespace(events=FakeEvents()))
        seen["clients"].append((args, kwargs, made))
        return made

    boto3 = types.ModuleType("boto3")
    boto3.client = client
    s3 = types.ModuleType("boto3.s3")
    transfer = types.ModuleType("boto3.s3.transfer")
    transfer.TransferConfig = TransferConfig
    botocore = types.ModuleType("botocore")
    config = types.ModuleType("botocore.config")
    config.Config = Config
    for name, module in (("boto3", boto3), ("boto3.s3", s3), ("boto3.s3.transfer", transfer),
                         ("botocore", botocore), ("botocore.config", config)):
        monkeypatch.setitem(sys.modules, name, module)
    return seen


class TestTheDefaultFactories:
    """What the uploader asks of the cloud client when no test stands in
    for it (Requirements 17.1, 17.4, 17.6 and 19.1)."""

    def test_the_client_is_given_no_credential_and_no_address(self, fake_boto3):
        """Requirement 19.1: the credentials are the ones the container
        gets from the device's token exchange, which the client finds by
        itself."""
        made = clip_uploader._default_s3_factory(config_for())
        ((args, kwargs, client),) = fake_boto3["clients"]
        assert made is client
        assert args == ("s3",) and set(kwargs) == {"config"}
        assert kwargs["config"].kwargs == {
            "connect_timeout": 10, "read_timeout": 60, "retries": {"max_attempts": 1}}
        assert client.meta.events.registered == []     # no owner is known

    def test_with_an_owner_every_request_of_the_client_names_it(self, fake_boto3):
        """Requirement 17.6: also the requests the managed transfer makes
        by itself, such as the abort of an upload in parts."""
        client = clip_uploader._default_s3_factory(config_for(bucketOwner=ACCOUNT))
        ((name, handler),) = client.meta.events.registered
        assert name == "provide-client-params.s3"
        params = {"Bucket": BUCKET, "Key": "k", "UploadId": "u"}
        assert handler(params=params, model=None, context={}) is None
        assert params == {"Bucket": BUCKET, "Key": "k", "UploadId": "u",
                          "ExpectedBucketOwner": ACCOUNT}
        already = {"ExpectedBucketOwner": ACCOUNT}
        handler(params=already)
        assert already == {"ExpectedBucketOwner": ACCOUNT}

    def test_a_results_bucket_named_after_its_account_gets_the_handler_too(self, fake_boto3):
        client = clip_uploader._default_s3_factory(config_for(bucket=DERIVED_BUCKET))
        ((_name, handler),) = client.meta.events.registered
        params = {}
        handler(params=params)
        assert params == {"ExpectedBucketOwner": ACCOUNT}

    def test_the_transfer_sends_parts_of_8_mib_one_at_a_time_without_threads(self, fake_boto3):
        """Requirement 17.1: without threads the transfer reads a part
        only when it sends it."""
        clip_uploader._default_transfer_config(None)
        clip_uploader._default_transfer_config(1048576)
        assert fake_boto3["transfers"] == [
            {"preferred_transfer_client": "classic", "multipart_threshold": PART_BYTES,
             "multipart_chunksize": PART_BYTES, "max_concurrency": 1, "use_threads": False,
             "max_bandwidth": None},
            {"preferred_transfer_client": "classic", "multipart_threshold": PART_BYTES,
             "multipart_chunksize": PART_BYTES, "max_concurrency": 1, "use_threads": False,
             "max_bandwidth": 943718},
        ]

    def test_a_cloud_client_that_has_one_transfer_client_only(self, fake_boto3):
        fake_boto3["refuse_transfer_client"] = True
        clip_uploader._default_transfer_config(65536)
        assert fake_boto3["transfers"] == [
            {"multipart_threshold": PART_BYTES, "multipart_chunksize": PART_BYTES,
             "max_concurrency": 1, "use_threads": False, "max_bandwidth": 58982}]

    def test_the_worker_makes_its_client_and_its_settings_with_them(self, fake_boto3, root):
        uploader = ClipUploader(
            config_for(bucketOwner=ACCOUNT, maxBytesPerSecond=65536), THING,
            store=ClipStore(str(root)))
        assert fake_boto3["clients"] == []              # nothing before an object
        client = uploader._s3()
        assert uploader._s3() is client and len(fake_boto3["clients"]) == 1
        assert uploader._transfer() is uploader._transfer()
        assert fake_boto3["transfers"][0]["max_bandwidth"] == 58982


class TestStopping:
    """Requirement 15.2: switched off, the uploader starts no further
    object."""

    def test_a_stopped_uploader_starts_no_object(self, harness, root):
        publish(root, "clip-1")
        harness.uploader.stop()
        with pytest.raises(clip_uploader._Stopped):
            harness.uploader.step()
        assert harness.s3.calls == []
        assert state_of(root, "clip-1") is None

    def test_an_upload_in_flight_ends_at_its_next_read(self, harness, root):
        publish(root, "clip-1", b"x" * 100)
        publish(root, "clip-2", start_ts=BASE_TS - 1)
        harness.s3.before_upload = harness.uploader.stop
        with pytest.raises(clip_uploader._Stopped):
            harness.uploader.step()
        assert harness.s3.calls == [("upload_fileobj",) + harness.keys("clip-1")[0]]
        assert harness.s3.objects == {}
        assert state_of(root, "clip-1") is None       # no outcome: it was not tried
        assert state_of(root, "clip-2") is None

    def test_a_stop_during_a_wait_between_tries_ends_the_round(self, harness, root):
        publish(root, "clip-1")
        harness.s3.failures["upload_fileobj"] = [S3Error("SlowDown", "PutObject")] * 3
        harness.stop_at_wait = 1
        with pytest.raises(clip_uploader._Stopped):
            harness.uploader.step()
        assert len(harness.s3.calls) == 1
        assert state_of(root, "clip-1") is None

    def test_an_error_that_a_stop_caused_is_not_a_failure_of_the_clip(self, harness, root):
        publish(root, "clip-1")

        def stopped_while_sending():
            harness.uploader.stop()
            raise ConnectionError("the request was cut")

        harness.s3.before_upload = stopped_while_sending
        with pytest.raises(clip_uploader._Stopped):
            harness.uploader.step()
        assert state_of(root, "clip-1") is None

    def test_the_reader_keeps_its_own_position_and_refuses_after_a_stop(self, tmp_path):
        path = tmp_path / "media"
        path.write_bytes(b"0123456789")
        stop = threading.Event()
        fd = os.open(str(path), os.O_RDONLY)
        try:
            reader = clip_uploader._MediaReader(fd, 10, stop)
            assert reader.readable() and reader.seekable()
            assert reader.read(4) == b"0123" and reader.tell() == 4
            assert reader.read() == b"456789" and reader.read(3) == b""
            assert reader.seek(0, os.SEEK_END) == 10
            assert reader.seek(-3, os.SEEK_CUR) == 7 and reader.read(100) == b"789"
            assert reader.seek(2) == 2 and reader.read(None) == b"23456789"
            reader.close()                       # the uploader owns the descriptor
            assert reader.seek(0) == 0 and reader.read(1) == b"0"
            stop.set()
            with pytest.raises(clip_uploader._Stopped):
                reader.read(1)
        finally:
            os.close(fd)


class TestTheSummary:
    """Requirement 17.7."""

    def test_one_line_with_the_counts_since_the_line_before(self, root, caplog):
        harness = Harness(root, maxClipBytes=1048576)
        publish(root, "good", b"0123456789")
        publish(root, "large", b"x" * 1048577, start_ts=BASE_TS + 1)
        publish(root, "changed", sha256="00" * 32, start_ts=BASE_TS + 2)
        publish(root, "failing", start_ts=BASE_TS + 3)
        harness.s3.failures["upload_fileobj"] = [S3Error("SlowDown", "PutObject")] * 3
        harness.run()
        record_bytes = len(harness.s3.objects[harness.keys("good")[1]]["body"])
        assert harness.uploader.counts() == {
            "uploaded": 1, "failed": 1, "skipped": 1, "bytes": 10 + record_bytes,
            "pending": 1}
        caplog.clear()
        with caplog.at_level(logging.INFO, logger=clip_uploader.__name__):
            harness.uploader.log_summary()
            harness.uploader.log_summary()
        first, second = [record.getMessage() for record in caplog.records]
        assert first == (
            "Clip upload: 1 clips uploaded ({0} bytes sent), 1 failed and 1 skipped "
            "since the last report; 1 pending".format(10 + record_bytes))
        assert second == (
            "Clip upload: 0 clips uploaded (0 bytes sent), 0 failed and 0 skipped "
            "since the last report; 1 pending")


class TestDescribe:
    """Requirement 18.2: what the clip list says about a clip."""

    def clip(self, root, **fields):
        publish(root, "clip-1", **fields)
        (clip,) = ClipStore(str(root)).view(WORKFLOW_ID).clips
        return clip

    def test_a_clip_that_waits_for_its_upload(self, root):
        assert describe_upload(config_for(), self.clip(root), BASE_TS + 1000) == {
            "state": "pending", "uploadedAt": None}

    @pytest.mark.parametrize("upload, fields, reason", [
        ({"kinds": ["analyzed-event"]}, {"kind": "analyzed"}, "kind"),
        ({"requireFaceBlur": True}, {"faceBlur": False}, "face_blur"),
        ({"maxAgeHours": 1}, {"start_ts": BASE_TS - 3600 * 1000}, "too_old"),
        ({"maxClipBytes": 1048576}, {"media": b"x" * 1048577}, "too_large"),
    ])
    def test_a_clip_the_configuration_does_not_select_is_skipped_with_the_reason(
            self, root, upload, fields, reason):
        described = describe_upload(config_for(**upload), self.clip(root, **fields),
                                    BASE_TS + 1000)
        assert described == {"state": "skipped", "reason": reason, "uploadedAt": None}

    def test_a_clip_with_a_state_shows_it_whatever_the_configuration_says(self, root):
        harness = Harness(root)
        publish(root, "clip-1")
        harness.run()
        (clip,) = harness.store.view(WORKFLOW_ID).clips
        described = describe_upload(config_for(requireFaceBlur=True), clip, BASE_TS + 10 ** 10)
        assert described == {"state": "uploaded", "uploadedAt": int(NOW_S * 1000)}

    def test_a_reason_is_shown_and_neither_the_bucket_nor_the_key(self, root):
        harness = Harness(root)
        publish(root, "clip-1")
        harness.s3.failures["upload_fileobj"] = [S3Error("AccessDenied", "PutObject")] * 3
        harness.run()
        (clip,) = harness.store.view(WORKFLOW_ID).clips
        described = describe_upload(harness.config, clip, int(harness.clock.now * 1000))
        assert described == {
            "state": "pending", "reason": "AccessDenied (PutObject)", "uploadedAt": None}
        assert set(described) <= {"state", "reason", "uploadedAt"}


# ---------------------------------------------------------- the reconciler

def wait_until(condition, timeout_s=5.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


def uploader_threads():
    return [thread for thread in threading.enumerate()
            if thread.name == clip_uploader.THREAD_NAME and thread.is_alive()]


@pytest.fixture
def reconciler(root):
    """A reconciler over a temporary root with a stand-in S3; stopped
    when the test ends."""
    s3 = FakeS3()
    made = []

    def s3_factory(config):
        made.append(config)
        return s3

    reconciler = ClipUploadReconciler(
        store=ClipStore(str(root)), s3_factory=s3_factory,
        transfer_config_factory=lambda limit: None, thing_name=THING)
    reconciler.s3, reconciler.made = s3, made
    yield reconciler
    uploader = reconciler.uploader
    reconciler.stop(timeout=5)
    if uploader is not None:
        assert wait_until(lambda: not uploader.is_alive())


class TestReconciler:
    def test_without_a_section_there_is_no_uploader_no_thread_and_no_client(
            self, reconciler, root):
        """Requirement 15.1."""
        publish(root, "clip-1")
        for configuration in ({}, {"workflowClips": {"retentionBytes": 67108864}},
                              {"workflowClips": {"upload": {"enabled": False}}},
                              section(bucket="")):
            reconciler.on_configuration(configuration)
            assert reconciler.config is None and reconciler.uploader is None
        time.sleep(0.2)
        assert uploader_threads() == []
        assert reconciler.made == [] and reconciler.s3.calls == []
        assert reconciler.describe([]) is None
        assert sorted(os.listdir(os.path.join(str(root), WORKFLOW_ID))) == [
            "clip-1.json", "clip-1.mp4"]

    def test_a_valid_section_starts_one_thread_that_uploads(self, reconciler, root, caplog):
        publish(root, "clip-1", start_ts=int(time.time() * 1000))
        with caplog.at_level(logging.INFO, logger=clip_uploader.__name__):
            reconciler.on_configuration(section())
        assert reconciler.config == config_for()
        (thread,) = uploader_threads()
        assert thread.daemon
        assert wait_until(lambda: state_of(root, "clip-1") is not None)
        assert state_of(root, "clip-1")["state"] == "uploaded"
        assert reconciler.made == [config_for()]
        messages = [record.getMessage() for record in caplog.records]
        assert messages[0] == (
            "Clip upload is on: published clips go to s3://{0}/{1}{2}/".format(
                BUCKET, PREFIX, THING))

    def test_the_same_section_again_changes_nothing(self, reconciler):
        reconciler.on_configuration(section())
        uploader = reconciler.uploader
        for _ in range(3):
            reconciler.on_configuration(section())
            reconciler.on_configuration(section(maxAgeHours=24.0))   # the same value
        assert reconciler.uploader is uploader
        assert len(uploader_threads()) == 1

    def test_a_changed_section_replaces_the_uploader(self, reconciler, root):
        now_ms = int(time.time() * 1000)
        publish(root, "not-blurred", start_ts=now_ms, faceBlur=False)
        publish(root, "blurred", start_ts=now_ms - 1, faceBlur=True)
        reconciler.on_configuration(section(kinds=["no-clip-is-of-this-kind"]))
        first = reconciler.uploader
        time.sleep(0.2)
        assert reconciler.s3.calls == []
        reconciler.on_configuration(section(requireFaceBlur=True))
        second = reconciler.uploader
        assert second is not first and second.config.require_face_blur
        assert wait_until(lambda: not first.is_alive())
        # The new one works by the new section.
        assert wait_until(lambda: state_of(root, "blurred") is not None)
        assert state_of(root, "blurred")["state"] == "uploaded"
        assert state_of(root, "not-blurred") is None
        assert len(uploader_threads()) == 1
        assert reconciler.made == [second.config]     # the first made no client

    def test_switched_off_it_stops_and_starts_no_further_object(
            self, reconciler, root, caplog):
        """Requirement 15.2."""
        reconciler.on_configuration(section())
        uploader = reconciler.uploader
        with caplog.at_level(logging.INFO, logger=clip_uploader.__name__):
            reconciler.on_configuration({"workflowClips": {"upload": {"enabled": False}}})
        assert reconciler.config is None and reconciler.uploader is None
        assert wait_until(lambda: not uploader.is_alive())
        assert uploader_threads() == []
        assert "Clip upload is off" in [record.getMessage() for record in caplog.records]
        publish(root, "later", start_ts=int(time.time() * 1000))
        time.sleep(0.3)
        assert reconciler.s3.calls == []
        assert state_of(root, "later") is None
        assert reconciler.describe([]) is None

    def test_removing_the_section_switches_it_off_too(self, reconciler):
        reconciler.on_configuration(section())
        uploader = reconciler.uploader
        reconciler.on_configuration({})
        assert reconciler.config is None
        assert wait_until(lambda: not uploader.is_alive())

    def test_a_section_that_cannot_be_used_is_reported_once_per_problem(
            self, reconciler, caplog):
        with caplog.at_level(logging.WARNING, logger=clip_uploader.__name__):
            for _ in range(3):
                reconciler.on_configuration(section(maxAgeHours=0))
            reconciler.on_configuration(section(maxAgeHours=0, kinds=[]))
            for _ in range(2):
                reconciler.on_configuration(section(typo=True))
            reconciler.on_configuration({})                       # silent
            reconciler.on_configuration(section(typo=True))       # reported again
        messages = [record.getMessage() for record in caplog.records]
        assert len(messages) == 4
        assert all(message.startswith(
            "workflowClips.upload in the component configuration is not used: ")
            and message.endswith(". No clip is uploaded") for message in messages)
        assert "maxAgeHours" in messages[0] and "kinds" in messages[1]
        assert "unknown key" in messages[2] and "unknown key" in messages[3]
        assert reconciler.uploader is None and uploader_threads() == []

    def test_a_section_that_becomes_invalid_stops_the_uploader(self, reconciler):
        reconciler.on_configuration(section())
        uploader = reconciler.uploader
        reconciler.on_configuration(section(typo=True))
        assert reconciler.config is None
        assert wait_until(lambda: not uploader.is_alive())

    @pytest.mark.parametrize("thing_name", ["", "two words", "a/b", "x" * 129, "..", "é"])
    def test_without_a_thing_name_nothing_is_uploaded(self, root, caplog, thing_name):
        reconciler = ClipUploadReconciler(
            store=ClipStore(str(root)), s3_factory=lambda config: FakeS3(),
            thing_name=thing_name)
        with caplog.at_level(logging.WARNING, logger=clip_uploader.__name__):
            reconciler.on_configuration(section())
            reconciler.on_configuration(section())
        assert reconciler.config is None and reconciler.uploader is None
        (warning,) = caplog.records
        assert "thing name" in warning.getMessage()

    def test_the_thing_name_comes_from_the_environment(self, root, monkeypatch):
        monkeypatch.setenv("AWS_IOT_THING_NAME", "thing-of-the-device")
        reconciler = ClipUploadReconciler(
            store=ClipStore(str(root)), s3_factory=lambda config: FakeS3())
        try:
            reconciler.on_configuration(section())
            assert reconciler.uploader._thing_name == "thing-of-the-device"
        finally:
            reconciler.stop(timeout=5)

    def test_describe_follows_the_configuration_in_force(self, reconciler, root):
        publish(root, "clip-1", faceBlur=False)
        clips = ClipStore(str(root)).view(WORKFLOW_ID).clips
        now_ms = BASE_TS + 1000
        assert reconciler.describe(clips, now_ms) is None
        reconciler.on_configuration(section(requireFaceBlur=True))
        assert reconciler.describe(clips, now_ms) == [
            {"state": "skipped", "reason": "face_blur", "uploadedAt": None}]
        reconciler.on_configuration({})
        assert reconciler.describe(clips, now_ms) is None

    def test_a_new_uploader_waits_until_the_one_before_has_ended(self, root):
        """One object at a time, also across a change of the section."""
        gate = threading.Lock()
        release = threading.Event()
        order = []

        class SlowS3(FakeS3):
            def upload_fileobj(self, Fileobj, Bucket, Key, **kwargs):
                order.append("first begins")
                release.wait(5)
                order.append("first ends")
                return super().upload_fileobj(Fileobj, Bucket, Key, **kwargs)

        store = ClipStore(str(root))
        publish(root, "clip-1", start_ts=int(time.time() * 1000))
        first = ClipUploader(config_for(), THING, store=store, gate=gate,
                             s3_factory=lambda config: SlowS3(),
                             transfer_config_factory=lambda limit: None)
        second_s3 = FakeS3()
        second = ClipUploader(config_for(maxAgeHours=48), THING, store=store, gate=gate,
                              s3_factory=lambda config: second_s3,
                              transfer_config_factory=lambda limit: None)
        first.start()
        assert wait_until(lambda: order == ["first begins"])
        first.stop()
        second.start()
        time.sleep(0.3)
        assert second_s3.calls == []            # it waits for the gate
        order.append("released")
        release.set()
        assert wait_until(lambda: not first.is_alive())
        assert wait_until(lambda: len(second_s3.calls) >= 2)
        second.stop(timeout=5)
        assert order[:3] == ["first begins", "released", "first ends"]

    def test_the_thread_survives_a_failing_pass_and_reports(self, root, caplog):
        store = ClipStore(str(root))
        passes = []

        class Failing(ClipUploader):
            def step(self):
                passes.append(1)
                if len(passes) == 1:
                    raise RuntimeError("a pass that fails")
                return False

        uploader = Failing(config_for(), THING, store=store, scan_interval_s=0.01,
                           summary_interval_s=0.05,
                           s3_factory=lambda config: FakeS3())
        with caplog.at_level(logging.INFO, logger=clip_uploader.__name__):
            uploader.start()
            uploader.start()                    # idempotent
            assert wait_until(lambda: len(passes) >= 5)
            assert wait_until(lambda: any(
                record.getMessage().startswith("Clip upload: ")
                for record in caplog.records))
            uploader.stop(timeout=5)
        assert not uploader.is_alive()
        assert len(uploader_threads()) == 0
        errors = [record for record in caplog.records if record.levelno == logging.ERROR]
        assert len(errors) == 1 and errors[0].exc_info is not None


class TestNothingWhileOff:
    """Requirements 15.1 and 15.3: with the section absent, off or not
    valid, nothing is started, nothing is written, and ``boto3`` is not
    even imported. Run in a process of its own, because another test of
    the suite may have imported ``boto3`` already."""

    SCRIPT = textwrap.dedent('''
        import json, os, sys, threading
        root = sys.argv[1]
        from workflow_engine.clips import store as clip_store
        from workflow_engine.clips.retention import ClipRetention
        from workflow_engine.clips.uploader import ClipUploadReconciler

        store = clip_store.ClipStore(root)
        reconciler = ClipUploadReconciler(store=store, thing_name="station-7")
        retention = ClipRetention(store=store)
        for configuration in json.loads(sys.argv[2]):
            reconciler.on_configuration(configuration)
            retention.on_configuration(configuration)
            assert reconciler.config is None and reconciler.uploader is None
            assert reconciler.describe(store.view("wf-people").clips) is None
        retention.sweep_once()
        print("RESULT " + json.dumps({
            "cloud_modules": sorted(
                name for name in sys.modules
                if name.split(".")[0] in ("boto3", "botocore", "s3transfer")),
            "threads": sorted(thread.name for thread in threading.enumerate()),
            "folder": sorted(os.listdir(os.path.join(root, "wf-people"))),
        }))
    ''')

    def test_in_a_fresh_process(self, root):
        publish(root, "clip-1")
        configurations = [
            {}, {"workflowClips": {}}, {"workflowClips": {"retentionBytes": 67108864}},
            {"workflowClips": {"upload": {"enabled": False, "bucket": BUCKET,
                                          "prefix": PREFIX}}},
            section(bucket=""), section(typo=True), section(maxAgeHours=0),
        ]
        env = dict(os.environ)
        # The root conftest points PYTHONHOME at the interpreter path for
        # Triton's python backend; a child interpreter cannot start with it.
        env.pop("PYTHONHOME", None)
        env["PYTHONPATH"] = str(BACKEND)
        completed = subprocess.run(
            [sys.executable, "-c", self.SCRIPT, str(root), json.dumps(configurations)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
            universal_newlines=True, env=env)
        lines = [line for line in completed.stdout.splitlines()
                 if line.startswith("RESULT ")]
        assert completed.returncode == 0 and lines, completed.stderr[-4000:]
        seen = json.loads(lines[-1][len("RESULT "):])
        assert seen == {
            "cloud_modules": [],
            "threads": ["MainThread"],
            "folder": ["clip-1.json", "clip-1.mp4"],
        }
