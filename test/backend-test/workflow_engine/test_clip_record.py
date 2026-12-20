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
"""The clip record ``dda.clip.v1`` (deployed-workflow-clip-playback
Requirements 2.1 to 2.3, 2.5 and 5.5).

``parse_record`` turns the bytes of a record file into the record reduced
to the fields of Requirement 2.1, or into the code of the rule the record
breaks. One case per field rule and per reason code, and Property 4 by
Hypothesis.
"""
import copy
import json
import math

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from workflow_engine.clips.store import (
    MAX_RECORD_BYTES,
    RECORD_SCHEMA,
    is_clip_id,
    is_folder_name,
    parse_record,
)

WORKFLOW_ID = "wf-people"
CLIP_ID = "20261211T220510Z_pass-023"
SHA256 = "0123456789abcdef" * 4

#: Every code ``parse_record`` documents.
REASONS = {
    "too_large", "not_utf8", "not_json", "not_object", "schema", "clip_id",
    "workflow_id", "times", "duration", "file", "registration_id", "kind",
    "title", "face_blur", "events", "attributes", "producer",
    "control_character",
}


def full_record():
    """A record with every field of Requirement 2.1."""
    return {
        "schema": RECORD_SCHEMA,
        "clipId": CLIP_ID,
        "workflowId": WORKFLOW_ID,
        "registrationId": WORKFLOW_ID + ":3",
        "kind": "source-rate",
        "title": "Pass 23",
        "startTs": 1797026710000,
        "endTs": 1797026787377,
        "durationS": 77.377,
        "file": {
            "name": CLIP_ID + ".mp4",
            "bytes": 30180881,
            "sha256": SHA256,
            "width": 1920,
            "height": 1080,
            "codec": "h264",
            "fps": 59.94,
        },
        "faceBlur": True,
        "events": {"count": 2, "labels": ["crawling", "lying"]},
        "attributes": [
            {"label": "Speed unit", "value": "px/s"},
            {"label": "Scale", "value": "assumed"},
        ],
        "producer": {"name": "example-producer", "version": "1.0.0"},
    }


def minimal_record():
    """A record with the required fields only."""
    return {
        "schema": RECORD_SCHEMA,
        "clipId": CLIP_ID,
        "workflowId": WORKFLOW_ID,
        "startTs": 1797026710000,
        "endTs": 1797026710000,
        "durationS": 1,
        "file": {"name": CLIP_ID + ".mp4", "bytes": 1, "sha256": SHA256},
    }


def parse(document, workflow_id=WORKFLOW_ID, clip_id=CLIP_ID):
    return parse_record(json.dumps(document).encode("utf-8"), workflow_id, clip_id)


def changed(base, path, value):
    """A copy of ``base`` with the field at ``path`` set to ``value``."""
    document = copy.deepcopy(base)
    target = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return document


def without(base, path):
    document = copy.deepcopy(base)
    target = document
    for key in path[:-1]:
        target = target[key]
    del target[path[-1]]
    return document


class TestNames:
    @pytest.mark.parametrize("value", [
        "a", "A", "0", "pass-023", "a_b-c", "a" * 128,
        "20261211T220510Z_pass-023_source-rate",
    ])
    def test_clip_ids(self, value):
        assert is_clip_id(value)

    @pytest.mark.parametrize("value", [
        "", "-a", "_a", ".a", "a.b", "a:b", "a/b", "a b", "a\n", "a" * 129,
        "..", "a\x00", "\u00e9", "a%2Fb", None, 7, b"a",
    ])
    def test_not_clip_ids(self, value):
        assert not is_clip_id(value)

    @pytest.mark.parametrize("value", [
        "wf-1", "a", "...", ".hidden", "with space", "caf\u00e9", "a" * 255,
        "\u00e9" * 127,
    ])
    def test_folder_names(self, value):
        assert is_folder_name(value)

    @pytest.mark.parametrize("value", [
        "", ".", "..", "a/b", "/a", "a/", "a\x00b", "a" * 256,
        "\u00e9" * 128, "\ud800", None, 7, b"wf",
    ])
    def test_not_folder_names(self, value):
        assert not is_folder_name(value)


class TestValidRecords:
    def test_a_full_record_is_returned_as_it_is(self):
        record, reason = parse(full_record())
        assert reason is None
        assert record == full_record()

    def test_a_minimal_record_has_the_required_fields_only(self):
        record, reason = parse(minimal_record())
        assert reason is None
        assert record == minimal_record()

    def test_fields_the_schema_does_not_name_are_dropped(self):
        document = full_record()
        document["extra"] = {"path": "/etc/passwd"}
        document["file"]["path"] = "/etc/passwd"
        document["events"]["frames"] = [1, 2, 3]
        document["attributes"][0]["unit"] = "px"
        document["producer"]["host"] = "somewhere"
        record, reason = parse(document)
        assert reason is None
        assert record == full_record()

    def test_face_blur_is_kept_as_it_is(self):
        for value in (True, False, None):
            record, reason = parse(changed(minimal_record(), ["faceBlur"], value))
            assert reason is None
            assert record["faceBlur"] is value
        assert "faceBlur" not in parse(minimal_record())[0]

    @pytest.mark.parametrize("path, value", [
        (["endTs"], 1797026710000 + 3600000),
        (["durationS"], 3600),
        (["durationS"], 0.001),
        (["file", "width"], 7680),
        (["file", "height"], 4320),
        (["file", "width"], 1),
        (["file", "codec"], "c" * 32),
        (["file", "codec"], ""),
        (["file", "fps"], 240),
        (["file", "fps"], 0.5),
        (["registrationId"], WORKFLOW_ID + ":" + "v" * (384 - len(WORKFLOW_ID) - 1)),
        (["kind"], "a" * 32),
        (["kind"], "0"),
        (["title"], "t" * 120),
        (["title"], "Durchgang 23, \u00fcber die Rampe"),
        (["events"], {}),
        (["events"], {"count": 0}),
        (["events"], {"count": 100000, "labels": []}),
        (["events"], {"labels": ["l" * 40] * 8}),
        (["attributes"], []),
        (["attributes"], [{"label": "l" * 40, "value": "v" * 120}] * 16),
        (["attributes"], [{"label": "Note", "value": ""}]),
        (["producer"], {}),
        (["producer"], {"name": "n" * 64, "version": "v" * 32}),
    ])
    def test_values_at_the_edges_of_their_limits(self, path, value):
        record, reason = parse(changed(minimal_record(), path, value))
        assert reason is None, reason
        target = record
        for key in path:
            target = target[key]
        assert target == value

    def test_the_last_of_two_equal_keys_counts(self):
        raw = json.dumps(minimal_record())[:-1] + ', "title": "a", "title": "b"}'
        record, reason = parse_record(raw.encode("utf-8"), WORKFLOW_ID, CLIP_ID)
        assert reason is None
        assert record["title"] == "b"


INVALID = [
    # schema
    ("schema", ["schema"], "dda.clip.v2"),
    ("schema", ["schema"], None),
    ("schema", ["schema"], 1),
    # clipId: equal to the file's name without .json
    ("clip_id", ["clipId"], "another-clip"),
    ("clip_id", ["clipId"], CLIP_ID + "\n"),
    ("clip_id", ["clipId"], None),
    # workflowId: equal to the folder's name
    ("workflow_id", ["workflowId"], "another-workflow"),
    ("workflow_id", ["workflowId"], None),
    # startTs and endTs
    ("times", ["startTs"], 0),
    ("times", ["startTs"], -5),
    ("times", ["startTs"], 1797026710000.0),
    ("times", ["startTs"], "1797026710000"),
    ("times", ["startTs"], True),
    ("times", ["startTs"], None),
    ("times", ["endTs"], 1797026709999),
    ("times", ["endTs"], 1797026710000 + 3600001),
    ("times", ["endTs"], 1797026710000.5),
    ("times", ["endTs"], None),
    # durationS
    ("duration", ["durationS"], 0),
    ("duration", ["durationS"], -1.5),
    ("duration", ["durationS"], 3600.001),
    ("duration", ["durationS"], "12"),
    ("duration", ["durationS"], True),
    ("duration", ["durationS"], None),
    # file
    ("file", ["file"], None),
    ("file", ["file"], "clip.mp4"),
    ("file", ["file"], []),
    ("file", ["file", "name"], "other.mp4"),
    ("file", ["file", "name"], CLIP_ID),
    ("file", ["file", "name"], "../" + CLIP_ID + ".mp4"),
    ("file", ["file", "bytes"], 0),
    ("file", ["file", "bytes"], 1.0),
    ("file", ["file", "bytes"], "1"),
    ("file", ["file", "bytes"], True),
    ("file", ["file", "sha256"], SHA256.upper()),
    ("file", ["file", "sha256"], SHA256[:-1]),
    ("file", ["file", "sha256"], SHA256 + "0"),
    ("file", ["file", "sha256"], SHA256[:-1] + "g"),
    ("file", ["file", "sha256"], SHA256 + "\n"),
    ("file", ["file", "sha256"], None),
    ("file", ["file", "width"], 0),
    ("file", ["file", "width"], 7681),
    ("file", ["file", "width"], 1920.0),
    ("file", ["file", "width"], None),
    ("file", ["file", "height"], 0),
    ("file", ["file", "height"], 4321),
    ("file", ["file", "height"], "1080"),
    ("file", ["file", "codec"], "c" * 33),
    ("file", ["file", "codec"], 264),
    ("file", ["file", "fps"], 0),
    ("file", ["file", "fps"], 240.5),
    ("file", ["file", "fps"], "30"),
    ("file", ["file", "fps"], False),
    # registrationId: <workflowId>:<version>
    ("registration_id", ["registrationId"], "another-workflow:3"),
    ("registration_id", ["registrationId"], WORKFLOW_ID),
    ("registration_id", ["registrationId"], WORKFLOW_ID + ":"),
    ("registration_id", ["registrationId"], WORKFLOW_ID + ":" + "v" * 384),
    ("registration_id", ["registrationId"], 3),
    ("registration_id", ["registrationId"], None),
    # kind
    ("kind", ["kind"], ""),
    ("kind", ["kind"], "Source"),
    ("kind", ["kind"], "-source"),
    ("kind", ["kind"], "source rate"),
    ("kind", ["kind"], "a" * 33),
    ("kind", ["kind"], "source\n"),
    ("kind", ["kind"], None),
    # title
    ("title", ["title"], ""),
    ("title", ["title"], "t" * 121),
    ("title", ["title"], 23),
    ("title", ["title"], None),
    # faceBlur
    ("face_blur", ["faceBlur"], "true"),
    ("face_blur", ["faceBlur"], 1),
    ("face_blur", ["faceBlur"], 0),
    ("face_blur", ["faceBlur"], []),
    # events
    ("events", ["events"], None),
    ("events", ["events"], [2]),
    ("events", ["events"], {"count": -1}),
    ("events", ["events"], {"count": 100001}),
    ("events", ["events"], {"count": 2.0}),
    ("events", ["events"], {"count": True}),
    ("events", ["events"], {"labels": "crawling"}),
    ("events", ["events"], {"labels": ["l"] * 9}),
    ("events", ["events"], {"labels": [""]}),
    ("events", ["events"], {"labels": ["l" * 41]}),
    ("events", ["events"], {"labels": [7]}),
    # attributes
    ("attributes", ["attributes"], None),
    ("attributes", ["attributes"], {"label": "a", "value": "b"}),
    ("attributes", ["attributes"], [{"label": "a", "value": "b"}] * 17),
    ("attributes", ["attributes"], ["a"]),
    ("attributes", ["attributes"], [{"label": "", "value": "b"}]),
    ("attributes", ["attributes"], [{"label": "l" * 41, "value": "b"}]),
    ("attributes", ["attributes"], [{"label": "a", "value": "v" * 121}]),
    ("attributes", ["attributes"], [{"label": "a"}]),
    ("attributes", ["attributes"], [{"value": "b"}]),
    ("attributes", ["attributes"], [{"label": "a", "value": 12}]),
    # producer
    ("producer", ["producer"], None),
    ("producer", ["producer"], "example"),
    ("producer", ["producer"], {"name": "n" * 65}),
    ("producer", ["producer"], {"version": "v" * 33}),
    ("producer", ["producer"], {"name": 1}),
    # a control character in a string that is kept
    ("control_character", ["title"], "Pass\n23"),
    ("control_character", ["title"], "Pass\x0023"),
    ("control_character", ["title"], "Pass\x7f23"),
    ("control_character", ["title"], "\x1b[31mPass"),
    ("control_character", ["file", "codec"], "h264\t"),
    ("control_character", ["registrationId"], WORKFLOW_ID + ":3\r\n"),
    ("control_character", ["events"], {"labels": ["a\x01"]}),
    ("control_character", ["attributes"], [{"label": "a\x1f", "value": "b"}]),
    ("control_character", ["attributes"], [{"label": "a", "value": "b\n"}]),
    ("control_character", ["producer"], {"name": "a\x00"}),
    ("control_character", ["producer"], {"version": "1\n"}),
    # a string that cannot be written as UTF-8
    ("not_utf8", ["title"], "Pass \ud800"),
    ("not_utf8", ["producer"], {"name": "\udfff"}),
]


class TestInvalidRecords:
    @pytest.mark.parametrize("reason, path, value", INVALID)
    def test_a_field_that_breaks_its_rule(self, reason, path, value):
        assert parse(changed(full_record(), path, value)) == (None, reason)

    @pytest.mark.parametrize("reason, path", [
        ("schema", ["schema"]),
        ("clip_id", ["clipId"]),
        ("workflow_id", ["workflowId"]),
        ("times", ["startTs"]),
        ("times", ["endTs"]),
        ("duration", ["durationS"]),
        ("file", ["file"]),
        ("file", ["file", "name"]),
        ("file", ["file", "bytes"]),
        ("file", ["file", "sha256"]),
    ])
    def test_a_required_field_that_is_absent(self, reason, path):
        assert parse(without(full_record(), path)) == (None, reason)

    def test_times_have_thirteen_digits_at_most(self):
        document = changed(minimal_record(), ["startTs"], 10 ** 13 - 1)
        document["endTs"] = 10 ** 13 - 1
        assert parse(document)[1] is None
        document["endTs"] = 10 ** 13
        assert parse(document) == (None, "times")
        document["startTs"] = 10 ** 13
        assert parse(document) == (None, "times")

    def test_the_clip_id_of_the_file_name_must_be_a_clip_id(self):
        document = changed(minimal_record(), ["clipId"], "a.b")
        document["file"]["name"] = "a.b.mp4"
        assert parse(document, clip_id="a.b") == (None, "clip_id")

    def test_a_record_of_another_folder(self):
        assert parse(full_record(), workflow_id="wf-other") == (None, "workflow_id")

    def test_a_record_under_another_name(self):
        assert parse(full_record(), clip_id="other") == (None, "clip_id")

    def test_too_large(self):
        document = minimal_record()
        document["padding"] = "x" * MAX_RECORD_BYTES
        assert parse(document) == (None, "too_large")

    def test_the_largest_record_that_is_accepted(self):
        raw = json.dumps(minimal_record()).encode("utf-8")
        padded = raw[:-1] + b" " * (MAX_RECORD_BYTES - len(raw)) + b"}"
        assert len(padded) == MAX_RECORD_BYTES
        assert parse_record(padded, WORKFLOW_ID, CLIP_ID)[1] is None
        assert parse_record(padded + b" ", WORKFLOW_ID, CLIP_ID) == (None, "too_large")

    @pytest.mark.parametrize("raw", [b"\xff\xfe{}", b'{"title": "\xc3"}', b"\x80"])
    def test_not_utf8(self, raw):
        assert parse_record(raw, WORKFLOW_ID, CLIP_ID) == (None, "not_utf8")

    @pytest.mark.parametrize("raw", [
        b"", b"{", b"{'schema': 1}", b"\xef\xbb\xbf{}", b'{"a": 1,}',
        b'{"durationS": NaN}', b'{"durationS": Infinity}',
        b'{"durationS": -Infinity}', b"[" * 5000, b'{"a":' * 1500,
    ])
    def test_not_json(self, raw):
        assert parse_record(raw, WORKFLOW_ID, CLIP_ID) == (None, "not_json")

    def test_a_number_of_thousands_of_digits(self):
        """An interpreter with a limit on the digits of a number refuses
        the text, and one without it finds the time out of range."""
        raw = json.dumps(minimal_record()).replace(
            '"startTs": 1797026710000', '"startTs": ' + "9" * 5000)
        record, reason = parse_record(raw.encode("utf-8"), WORKFLOW_ID, CLIP_ID)
        assert record is None
        assert reason in ("not_json", "times")

    @pytest.mark.parametrize("raw", [b"[]", b'"record"', b"12", b"null", b"true"])
    def test_not_object(self, raw):
        assert parse_record(raw, WORKFLOW_ID, CLIP_ID) == (None, "not_object")

    def test_a_number_too_large_for_a_float_is_not_a_number(self):
        raw = json.dumps(minimal_record()).replace('"durationS": 1', '"durationS": 1e999')
        assert parse_record(raw.encode("utf-8"), WORKFLOW_ID, CLIP_ID) == (None, "duration")

    def test_every_documented_reason_has_a_case(self):
        covered = {reason for reason, _path, _value in INVALID}
        covered |= {"too_large", "not_json", "not_object"}
        assert covered == REASONS


# ----------------------------------------------------------- Property 4

_TOP_LEVEL = {
    "schema", "clipId", "workflowId", "startTs", "endTs", "durationS", "file",
    "registrationId", "kind", "title", "faceBlur", "events", "attributes",
    "producer",
}


def _is_whole(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value):
    return (_is_whole(value)
            or (isinstance(value, float) and math.isfinite(value)))


def _is_text(value, minimum, maximum):
    return (isinstance(value, str) and minimum <= len(value) <= maximum
            and not any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value))


def assert_within_limits(record, workflow_id, clip_id):
    """Requirement 2.1, written out a second time, independently of the
    code under test."""
    assert set(record) <= _TOP_LEVEL
    assert record["schema"] == "dda.clip.v1"
    assert record["clipId"] == clip_id and is_clip_id(clip_id)
    assert record["workflowId"] == workflow_id
    assert _is_whole(record["startTs"]) and _is_whole(record["endTs"])
    assert 0 < record["startTs"] <= record["endTs"] < 10 ** 13
    assert record["endTs"] - record["startTs"] <= 3600000
    assert _is_number(record["durationS"]) and 0 < record["durationS"] <= 3600
    file = record["file"]
    assert set(file) <= {"name", "bytes", "sha256", "width", "height", "codec", "fps"}
    assert file["name"] == clip_id + ".mp4"
    assert _is_whole(file["bytes"]) and file["bytes"] >= 1
    assert len(file["sha256"]) == 64 and set(file["sha256"]) <= set("0123456789abcdef")
    if "width" in file:
        assert _is_whole(file["width"]) and 1 <= file["width"] <= 7680
    if "height" in file:
        assert _is_whole(file["height"]) and 1 <= file["height"] <= 4320
    if "codec" in file:
        assert _is_text(file["codec"], 0, 32)
    if "fps" in file:
        assert _is_number(file["fps"]) and 0 < file["fps"] <= 240
    if "registrationId" in record:
        assert _is_text(record["registrationId"], 1, 384)
        assert record["registrationId"].startswith(workflow_id + ":")
        assert len(record["registrationId"]) > len(workflow_id) + 1
    if "kind" in record:
        kind = record["kind"]
        assert isinstance(kind, str) and 1 <= len(kind) <= 32
        assert set(kind) <= set("abcdefghijklmnopqrstuvwxyz0123456789-")
        assert kind[0] != "-"
    if "title" in record:
        assert _is_text(record["title"], 1, 120)
    if "faceBlur" in record:
        assert record["faceBlur"] in (True, False, None)
        assert record["faceBlur"] is None or isinstance(record["faceBlur"], bool)
    if "events" in record:
        events = record["events"]
        assert set(events) <= {"count", "labels"}
        if "count" in events:
            assert _is_whole(events["count"]) and 0 <= events["count"] <= 100000
        if "labels" in events:
            assert len(events["labels"]) <= 8
            assert all(_is_text(label, 1, 40) for label in events["labels"])
    if "attributes" in record:
        assert len(record["attributes"]) <= 16
        for attribute in record["attributes"]:
            assert set(attribute) == {"label", "value"}
            assert _is_text(attribute["label"], 1, 40)
            assert _is_text(attribute["value"], 0, 120)
    if "producer" in record:
        producer = record["producer"]
        assert set(producer) <= {"name", "version"}
        if "name" in producer:
            assert _is_text(producer["name"], 0, 64)
        if "version" in producer:
            assert _is_text(producer["version"], 0, 32)
    # What a list answer sends must be writable as UTF-8 JSON.
    json.dumps(record, ensure_ascii=False, allow_nan=False).encode("utf-8")


_junk = st.recursive(
    st.one_of(
        st.none(), st.booleans(), st.integers(), st.floats(allow_nan=False),
        st.text(max_size=20),
        st.sampled_from(["", "\n", "a\x00", "\ud800", "x" * 400, "../..", "/etc/passwd"]),
        st.sampled_from([0, -1, 10 ** 13, 10 ** 40, 1e308, 3600001, 7681]),
    ),
    lambda children: st.one_of(
        st.lists(children, max_size=4),
        st.dictionaries(st.text(max_size=8), children, max_size=4),
    ),
    max_leaves=8,
)

_paths = st.sampled_from([
    ["schema"], ["clipId"], ["workflowId"], ["startTs"], ["endTs"],
    ["durationS"], ["file"], ["file", "name"], ["file", "bytes"],
    ["file", "sha256"], ["file", "width"], ["file", "height"],
    ["file", "codec"], ["file", "fps"], ["registrationId"], ["kind"],
    ["title"], ["faceBlur"], ["events"], ["events", "count"],
    ["events", "labels"], ["attributes"], ["producer"],
    ["producer", "name"], ["producer", "version"], ["unknown"],
])


@st.composite
def _records(draw):
    """A valid record with some of its fields replaced by anything, some
    removed, and some unknown ones added."""
    document = full_record()
    for path in draw(st.lists(_paths, max_size=4)):
        target = document
        for key in path[:-1]:
            target = target.get(key) if isinstance(target, dict) else None
        if not isinstance(target, dict):
            continue
        if draw(st.booleans()):
            target[path[-1]] = draw(_junk)
        else:
            target.pop(path[-1], None)
    return document


class TestRecordValidationIsTotal:
    """**Feature: deployed-workflow-clip-playback, Property 4: Record
    validation is total**

    For any bytes, ``parse_record`` returns a record or a reason and never
    raises, and a returned record has only the fields of Requirement 2.1,
    each within its limits.

    **Validates: Requirements 2.1, 2.2, 2.3, 5.5**
    """

    @settings(deadline=None)
    @given(raw=st.binary(max_size=MAX_RECORD_BYTES + 64))
    def test_any_bytes(self, raw):
        record, reason = parse_record(raw, WORKFLOW_ID, CLIP_ID)
        assert (record is None) != (reason is None)
        if record is None:
            assert reason in REASONS
        else:
            assert_within_limits(record, WORKFLOW_ID, CLIP_ID)

    @settings(deadline=None)
    @given(text=st.text(max_size=400))
    def test_any_text(self, text):
        record, reason = parse_record(
            text.encode("utf-8", "surrogatepass"), WORKFLOW_ID, CLIP_ID)
        assert (record is None) != (reason is None)
        assert record is not None or reason in REASONS

    @settings(deadline=None)
    @given(document=_records(), ascii_only=st.booleans())
    def test_any_record(self, document, ascii_only):
        raw = json.dumps(document, ensure_ascii=ascii_only).encode(
            "utf-8", "surrogatepass")
        record, reason = parse_record(raw, WORKFLOW_ID, CLIP_ID)
        assert (record is None) != (reason is None)
        if record is None:
            assert reason in REASONS
            return
        assert_within_limits(record, WORKFLOW_ID, CLIP_ID)
        # A returned record is a record: parsing it again changes nothing.
        again = json.dumps(record).encode("utf-8")
        assert parse_record(again, WORKFLOW_ID, CLIP_ID) == (record, None)

    @settings(deadline=None)
    @given(
        workflow_id=st.text(max_size=40),
        clip_id=st.one_of(
            st.text(max_size=140),
            st.from_regex(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", fullmatch=True),
        ),
    )
    def test_any_names(self, workflow_id, clip_id):
        document = minimal_record()
        document["clipId"] = clip_id
        document["workflowId"] = workflow_id
        document["file"]["name"] = clip_id + ".mp4"
        raw = json.dumps(document).encode("utf-8")
        record, reason = parse_record(raw, workflow_id, clip_id)
        if is_clip_id(clip_id):
            assert reason is None
            assert_within_limits(record, workflow_id, clip_id)
        else:
            assert (record, reason) == (None, "clip_id")
