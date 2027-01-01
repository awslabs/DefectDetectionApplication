# Copyright 2027 Amazon Web Services, Inc.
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
"""The two probes of the Rainier-VL engine (rainier-vl-engine-support).

``utils.text_generation_engines.rainier_target`` gives the target that
``DDA_RAINIER_TARGET`` names, and ``rainier_engine_available`` says whether
the image holds the record of the engine's environment for that target.

The properties cover every device and every image: the variable absent,
empty, naming a target or holding anything else, and a record that is
absent, names that target, names the other one or is no record of a target.
No test reads this host for its answer: a device is a mapping of the test's
own, and a record is a file of the test's own, at which the test points
``RAINIER_ENGINE_ENV_RECORD``.

The examples cover an ``exists`` that raises, an ``exists`` that fails the
test when it is asked where no target is named, the two arguments that the
probes are made for, and the record's path.

Runs under ``--noconftest`` and needs pytest and Hypothesis.

**Validates: Requirements 20.1, 20.3**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/rainier_runtime/test_property_rainier_probes.py \
        -q -p no:cacheprovider --noconftest
"""
import builtins
import collections.abc
import contextlib
import json
import os
import subprocess
import sys
import tempfile
from unittest import mock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from utils import text_generation_engines
from utils.text_generation_engines import (
    rainier_engine_available,
    rainier_target,
)

VARIABLE = "DDA_RAINIER_TARGET"
TARGETS = ("arm64_jp6", "arm64_jp7")
BACKEND_DIR = os.path.dirname(os.path.dirname(
    os.path.abspath(text_generation_engines.__file__)))

#: What the variable may hold without naming a target.
OTHER_VALUES = [
    "", " ", "arm64_jp5", "arm64_jp8", "arm64", "arm64_nvidia", "amd64",
    "x86_64_nvidia", "ARM64_JP6", "Arm64_Jp7", " arm64_jp6", "arm64_jp7 ",
    "arm64_jp6\n", "arm64_jp6,arm64_jp7", "jp6", "jp7", "1", "true", "None",
]

#: Other variables that a device may have. None of them names a target.
OTHER_VARIABLES = [
    "RAINIER_TARGET", "DDA_RAINIER_TARGETS", "dda_rainier_target",
    "DDA_RAINIER_ENGINE", "RAINIER_ENGINE", "DDA_BOOT_ID", "PATH",
]


@st.composite
def values(draw):
    """The value of the variable on a device: a target's in one half of the
    cases, and anything else in the other. ``None`` stands for a device
    without the variable."""
    if draw(st.booleans()):
        return draw(st.sampled_from(TARGETS))
    return draw(st.one_of(
        st.none(), st.sampled_from(OTHER_VALUES), st.text()))


other_variables = st.dictionaries(
    st.sampled_from(OTHER_VARIABLES), st.sampled_from(TARGETS + ("", "1")))


def named_target(value):
    """The target that a value of the variable names, by the rule."""
    return value if value in TARGETS else None


class Device(collections.abc.Mapping):
    """The environment of a device, with every name that is asked recorded.
    A walk over all its names is recorded as ``*``."""

    def __init__(self, value, others=()):
        self.variables = dict(others)
        if value is not None:
            self.variables[VARIABLE] = value
        self.names_asked = []

    def __getitem__(self, name):
        self.names_asked.append(name)
        return self.variables[name]

    def __iter__(self):
        self.names_asked.append("*")
        return iter(self.variables)

    def __len__(self):
        return len(self.variables)


# ---------------------------------------------------------------------------
# rainier_target
# ---------------------------------------------------------------------------


@settings(deadline=None)
@given(value=values(), others=other_variables)
def test_the_target_is_the_variable_exactly_when_it_names_a_target(
        value, others):
    """**Feature: rainier-vl-engine-support: the two probes**

    For any value of ``DDA_RAINIER_TARGET``, and for a device without the
    variable, the target is that value exactly when it is ``arm64_jp6`` or
    ``arm64_jp7``, and ``None`` otherwise, whatever else the environment
    holds. The probe asks for that one variable and for nothing else.

    **Validates: Requirements 20.1**
    """
    device = Device(value, others)

    assert rainier_target(device) == named_target(value)
    assert set(device.names_asked) == {VARIABLE}


@pytest.mark.parametrize("value, expected", [
    pytest.param(None, None, id="absent"),
    pytest.param("", None, id="empty"),
    pytest.param("arm64_jp6", "arm64_jp6", id="arm64_jp6"),
    pytest.param("arm64_jp7", "arm64_jp7", id="arm64_jp7"),
    pytest.param("arm64_jp5", None, id="another-value"),
    pytest.param("arm64_nvidia", None, id="arm64_nvidia"),
    pytest.param("ARM64_JP6", None, id="upper-case"),
    pytest.param("arm64_jp6 ", None, id="a-blank-behind"),
])
def test_the_target_for_each_kind_of_value(value, expected):
    assert rainier_target(Device(value)) == expected
    assert rainier_target(
        {} if value is None else {VARIABLE: value}) == expected


# ---------------------------------------------------------------------------
# rainier_engine_available
# ---------------------------------------------------------------------------


class Record:
    """One state of the record's path: what stands there, and the value
    that it names as its target, which is ``None`` for everything but a
    JSON object whose ``target`` is a string."""

    def __init__(self, label, names, content=None, directory=False):
        self.label = label
        self.names = names
        self.content = content
        self.directory = directory

    def __repr__(self):
        return "Record(%s)" % self.label

    def make(self, path):
        if self.directory:
            os.mkdir(path)
        elif self.content is not None:
            with open(path, "wb") as handle:
                handle.write(self.content)


def record_of(target):
    """A record with more keys than the one that the probe reads."""
    return json.dumps({
        "target": target,
        "python": "3.10",
        "packages": [{"name": "example", "version": "1.0"}],
        "library_dirs": ["/opt/example/lib"],
    }, indent=2, sort_keys=True).encode("utf-8")


RECORDS = [
    Record("absent", None),
    Record("names arm64_jp6", "arm64_jp6", record_of("arm64_jp6")),
    Record("names arm64_jp7", "arm64_jp7", record_of("arm64_jp7")),
    Record("names a target and nothing else", "arm64_jp6",
           b'{"target":"arm64_jp6"}'),
    Record("names another value", "arm64_jp5", record_of("arm64_jp5")),
    Record("names an empty value", "", b'{"target": ""}'),
    Record("names a target with a blank behind", "arm64_jp6 ",
           b'{"target": "arm64_jp6 "}'),
    Record("does not parse", None, record_of("arm64_jp6")[:-1]),
    Record("is empty", None, b""),
    Record("is no text", None, b"\x80\x81" + record_of("arm64_jp6")),
    Record("is a JSON array", None, b'[{"target": "arm64_jp6"}]'),
    Record("is a JSON array of names", None, b'["arm64_jp6", "arm64_jp7"]'),
    Record("is null", None, b"null"),
    Record("is a JSON string", None, b'"arm64_jp6"'),
    Record("is a JSON number", None, b"6"),
    Record("is true", None, b"true"),
    Record("has no target", None, b'{"python": "3.10"}'),
    Record("has the name under another key", None,
           b'{"Target": "arm64_jp6", "targets": ["arm64_jp6"]}'),
    Record("has a target that is a number", None, b'{"target": 6}'),
    Record("has a target that is null", None, b'{"target": null}'),
    Record("has a target that is true", None, b'{"target": true}'),
    Record("has a target that is an array", None,
           b'{"target": ["arm64_jp6"]}'),
    Record("has a target that is an object", None,
           b'{"target": {"arm64_jp6": true}}'),
    Record("is a directory", None, directory=True),
]

#: What ``exists`` may answer. ``None`` stands for the file system's own
#: answer, and every other entry is given for every path.
ANSWERS = [None, True, 1, "yes", False, 0, ""]


class Image:
    """What the probe can ask about an image, with every question
    recorded: whether a path exists."""

    def __init__(self, answer=None):
        self.answer = answer
        self.paths_asked = []

    def exists(self, path):
        self.paths_asked.append(path)
        return os.path.exists(path) if self.answer is None else self.answer


@contextlib.contextmanager
def record_at(record):
    """A directory of the test's own with ``record`` at the path that
    ``RAINIER_ENGINE_ENV_RECORD`` names while the block lasts. Gives that
    path."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "ENGINE_ENV.json")
        record.make(path)
        with mock.patch.object(
                text_generation_engines, "RAINIER_ENGINE_ENV_RECORD", path):
            yield path


@settings(deadline=None)
@given(value=values(), others=other_variables,
       record=st.sampled_from(RECORDS), answer=st.sampled_from(ANSWERS))
def test_the_engine_is_available_exactly_where_the_record_names_the_target(
        value, others, record, answer):
    """**Feature: rainier-vl-engine-support: the two probes**

    For any value of ``DDA_RAINIER_TARGET`` and anything at the record's
    path, the engine is available exactly when the variable names a target,
    ``exists`` says that the record is there, and the record is a JSON
    object whose ``target`` is that target as a string. No case raises.

    Where the variable names no target, ``exists`` is not asked. Where it
    names one, ``exists`` is asked about the record's path and about
    nothing else.

    **Validates: Requirements 20.1, 20.3**
    """
    device = Device(value, others)
    image = Image(answer)
    target = named_target(value)
    there = answer is None or bool(answer)

    with record_at(record) as path:
        available = rainier_engine_available(image.exists, device)

    assert available is (
        target is not None and there and record.names == target)
    assert set(device.names_asked) == {VARIABLE}
    if target is None:
        assert image.paths_asked == []
    else:
        assert set(image.paths_asked) == {path}


@pytest.mark.parametrize("value", [
    pytest.param(None, id="absent"),
    pytest.param("", id="empty"),
    pytest.param("arm64_jp6", id="arm64_jp6"),
    pytest.param("arm64_jp7", id="arm64_jp7"),
    pytest.param("arm64_jp5", id="another-value"),
])
@pytest.mark.parametrize("record", RECORDS, ids=lambda record: record.label)
def test_each_record_with_each_kind_of_value(value, record):
    """The cases of the property by name: the variable absent, empty, each
    target's and another value, with each state of the record's path."""
    with record_at(record):
        available = rainier_engine_available(os.path.exists, Device(value))

    assert available is (value in TARGETS and record.names == value)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("error", [
    OSError("no answer"), PermissionError(13, "Permission denied"),
    RuntimeError("exists failed"), ValueError("embedded null byte"),
    TypeError("not a path"), Exception(),
], ids=lambda error: type(error).__name__)
def test_an_exists_that_raises_gives_false(target, error):
    def exists(path):
        raise error

    with record_at(Record("names the target", target, record_of(target))):
        # The control: this record makes the engine available.
        assert rainier_engine_available(
            os.path.exists, {VARIABLE: target}) is True

        assert rainier_engine_available(exists, {VARIABLE: target}) is False


@pytest.mark.parametrize("target", TARGETS)
def test_a_record_that_is_gone_when_it_is_read_gives_false(target):
    """``exists`` said yes, and the read finds no file."""
    with record_at(Record("absent", None)):
        assert rainier_engine_available(
            lambda path: True, {VARIABLE: target}) is False


@contextlib.contextmanager
def files_opened():
    """Every file that ``open`` is given while the block lasts. The probe
    module has no ``open`` of its own, so its read goes through this
    one."""
    paths = []
    real_open = builtins.open

    def recording_open(file, *args, **kwargs):
        paths.append(file)
        return real_open(file, *args, **kwargs)

    with mock.patch.object(builtins, "open", recording_open):
        yield paths


@pytest.mark.parametrize("value", [None] + OTHER_VALUES)
def test_no_target_asks_exists_nothing_and_reads_no_file(value):
    def exists(path):
        pytest.fail("exists was asked about %r although "
                    "DDA_RAINIER_TARGET names no target" % (path,))

    # A record that makes the engine available for its target.
    record = Record("names a target", "arm64_jp6", record_of("arm64_jp6"))
    with record_at(record) as path:
        with files_opened() as opened:
            available = rainier_engine_available(exists, Device(value))
        assert available is False
        assert path not in opened

        # The control: with that target, the same watch sees the read.
        with files_opened() as opened:
            assert rainier_engine_available(
                os.path.exists, {VARIABLE: "arm64_jp6"}) is True
        assert path in opened


def test_the_probes_take_os_path_exists_and_os_environ():
    """The two arguments that the probes are made for. On a host without
    the variable, both answers are those of a device that names no
    target."""
    target = rainier_target(os.environ)
    available = rainier_engine_available(os.path.exists, os.environ)

    assert target == named_target(os.environ.get(VARIABLE))
    assert available in (True, False)
    if target is None:
        assert available is False


# ---------------------------------------------------------------------------
# The record's path
# ---------------------------------------------------------------------------


def test_the_record_s_path_is_the_one_of_the_image():
    assert text_generation_engines.RAINIER_ENGINE_ENV_RECORD == (
        "/opt/dda/rainier/ENGINE_ENV.json")


def test_no_variable_of_the_environment_changes_the_record_s_path():
    """The path in an interpreter that starts with a target and with
    variables that name another path, under names that an override of this
    constant could have."""
    environment = dict(os.environ)
    for name in ("RAINIER_ENGINE_ENV_RECORD", "DDA_RAINIER_ENGINE_ENV_RECORD",
                 "ENGINE_ENV_RECORD", "RAINIER_ENGINE_ENV"):
        environment[name] = "/tmp/engine/ENGINE_ENV.json"
    environment[VARIABLE] = "arm64_jp6"
    program = (
        "from utils import text_generation_engines as probe\n"
        "print(probe.RAINIER_ENGINE_ENV_RECORD)\n")

    result = subprocess.run(
        [sys.executable, "-B", "-c", program], cwd=BACKEND_DIR,
        env=environment, capture_output=True, text=True, timeout=60)

    assert result.returncode == 0, result.stderr
    assert result.stdout.split("\n")[0] == "/opt/dda/rainier/ENGINE_ENV.json"
