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
"""Property test for the read of the LocalServer component configuration.

**Feature: llamacpp-engine-support, Property 5: GPU selection**

**Validates: Requirements 5.2, 5.3, 5.9**

The configuration half of the property: for any result of the configuration
read, a mapping with or without ``StreamShadowName``, an empty mapping, a
non-mapping or a raise, ``read_localserver_config`` returns the mapping
exactly when it is a non-empty mapping that holds ``StreamShadowName``, and
raises ``LocalServerConfigUnreadable`` with the cause otherwise, so a load
never takes a failed read for an absent ``TextGenerationGpus``.

The selection half is in ``test_property_gpu_selection.py``.

Runs under ``--noconftest`` and needs only pytest and Hypothesis.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_property_localserver_config.py \
        -q -p no:cacheprovider --noconftest
"""
import collections
import sys
import types

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from llamacpp_runtime import localserver_config
from llamacpp_runtime.localserver_config import (
    LocalServerConfigUnreadable,
    read_localserver_config,
)

KEY = "StreamShadowName"

values = st.one_of(
    st.none(), st.booleans(), st.integers(), st.text(max_size=20),
    st.lists(st.integers(), max_size=3),
    st.dictionaries(st.text(max_size=5), st.integers(), max_size=3))

#: Configuration keys other than the one that marks a read.
other_keys = st.one_of(
    st.sampled_from(["TextGenerationGpus", "AppRunnerShadowName",
                     "LocalLoginEnabled", "streamshadowname",
                     "StreamShadowName ", "accessControl"]),
    st.text(max_size=12)).filter(lambda key: key != KEY)

#: The kinds of mapping a read can return.
mapping_types = st.sampled_from([
    dict, collections.OrderedDict, types.MappingProxyType,
    collections.UserDict])


class ReadFailure(Exception):
    """An error of the read whose text is empty."""

    def __str__(self):
        return ""


@st.composite
def read_results(draw):
    """One result of the configuration read with what the rule makes of it:
    ``(kind, value, cause)``. ``kind`` is ``"read"``, ``"returned"`` (a
    result that does not count as read) or ``"raised"``; ``value`` is the
    returned value or the raised error; ``cause`` is a text the cause must
    hold."""
    kind = draw(st.sampled_from([
        "read", "without the key", "empty", "not a mapping", "raise"]))
    if kind == "read":
        content = draw(st.dictionaries(other_keys, values, max_size=4))
        content[KEY] = draw(values)
        return "read", draw(mapping_types)(content), None
    if kind == "without the key":
        content = draw(st.dictionaries(other_keys, values, min_size=1,
                                       max_size=4))
        return ("returned", draw(mapping_types)(content),
                "the configuration has no StreamShadowName")
    if kind == "empty":
        return ("returned", draw(mapping_types)({}),
                "returned an empty configuration")
    if kind == "not a mapping":
        value = draw(st.one_of(
            st.none(), st.booleans(), st.integers(), st.floats(),
            st.text(max_size=20), st.binary(max_size=5),
            st.just(KEY), st.just([KEY]), st.just((KEY, "shadow")),
            st.just([(KEY, "shadow")]), st.just({KEY}),
            st.lists(st.integers(), max_size=3)))
        return "returned", value, "returned " + type(value).__name__
    message = draw(st.text(min_size=1, max_size=40))
    error = draw(st.sampled_from([
        RuntimeError(message), ValueError(message), OSError(message),
        TimeoutError(message), KeyError(message), ReadFailure()]))
    return "raised", error, str(error) or "ReadFailure"


@settings(deadline=None)
@given(result=read_results())
def test_a_configuration_counts_as_read_exactly_when_it_holds_the_key(result):
    """**Feature: llamacpp-engine-support, Property 5: GPU selection**

    **Validates: Requirements 5.2, 5.3, 5.9**

    For any result of the configuration read, ``read_localserver_config``
    returns the mapping the read returned exactly when that is a non-empty
    mapping that holds ``StreamShadowName``. For a read that raised, a
    non-mapping, an empty mapping and a mapping without the key it raises
    ``LocalServerConfigUnreadable`` with the cause, and returns nothing
    that could pass for a configuration without ``TextGenerationGpus``. The
    read is made once.
    """
    kind, value, cause = result
    calls = []

    def reader():
        calls.append(None)
        if kind == "raised":
            raise value
        return value

    if kind == "read":
        assert read_localserver_config(reader) is value
    else:
        with pytest.raises(LocalServerConfigUnreadable) as raised:
            read_localserver_config(reader)
        error = raised.value
        assert cause in error.cause
        assert str(error) == (
            "the LocalServer component configuration could not be read: "
            + error.cause)
        if kind == "raised":
            assert error.__cause__ is value
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# Fixed cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("result, cause", [
    ({}, "the configuration read returned an empty configuration"),
    ([], "the configuration read returned list"),
    (None, "the configuration read returned NoneType"),
    ({"TextGenerationGpus": "GPU-00000000-0000-0000-0000-000000000002"},
     "the configuration has no StreamShadowName"),
])
def test_the_shapes_of_a_failed_read_are_unreadable(result, cause):
    """``get_component_config`` answers a failed Greengrass IPC call with an
    empty mapping; the three other shapes are what a broken reader could
    return."""
    with pytest.raises(LocalServerConfigUnreadable) as raised:
        read_localserver_config(lambda: result)

    assert raised.value.cause == cause


def test_a_read_that_raises_is_unreadable_with_its_error():
    def reader():
        raise RuntimeError("AWS_ERROR_INVALID_STATE")

    with pytest.raises(LocalServerConfigUnreadable) as raised:
        read_localserver_config(reader)

    assert raised.value.cause == (
        "the configuration read failed: AWS_ERROR_INVALID_STATE")


def test_a_configuration_that_was_read_keeps_an_absent_or_empty_gpu_list():
    without = {"StreamShadowName": "streamConfigurationShadow"}
    empty = dict(without, TextGenerationGpus="")

    assert read_localserver_config(lambda: without) is without
    assert read_localserver_config(lambda: empty) is empty
    assert "TextGenerationGpus" not in read_localserver_config(lambda: without)


class _FakeDefectDetectionConfig:
    """Stands in for ``DefectDetectionConfig``: it records how it was built
    and what it was asked."""

    instances = []

    def __init__(self, ipc_client):
        self.ipc_client = ipc_client
        self.asked = []
        self.instances.append(self)

    def get_local_server_component_name(self):
        return "aws.edgeml.dda.LocalServer.amd64Nvidia"

    def get_component_config(self, name):
        self.asked.append(name)
        return {"StreamShadowName": "streamConfigurationShadow",
                "TextGenerationGpus": ""}


def test_the_default_reader_asks_greengrass_for_the_localserver_configuration(
        monkeypatch):
    """Without a reader, the configuration comes from one
    ``DefectDetectionConfig`` over the shared IPC client, made at the first
    read and used again. Its modules, which need Greengrass, are imported
    by the read and not by the module, so stand-ins take their place
    here."""
    config_package = types.ModuleType("defect_detection_config")
    config_package.__path__ = []
    config_module = types.ModuleType(
        "defect_detection_config.defect_detection_config")
    config_module.DefectDetectionConfig = _FakeDefectDetectionConfig
    ipc_module = types.ModuleType("utils.ipc_client")
    ipc_module.get_ipc_client = lambda: "the shared IPC client"
    monkeypatch.setitem(sys.modules, "defect_detection_config", config_package)
    monkeypatch.setitem(
        sys.modules, "defect_detection_config.defect_detection_config",
        config_module)
    monkeypatch.setitem(sys.modules, "utils.ipc_client", ipc_module)
    monkeypatch.setattr(localserver_config, "_READER", None)
    monkeypatch.setattr(_FakeDefectDetectionConfig, "instances", [])

    first = read_localserver_config()
    second = read_localserver_config()

    assert first == second == {
        "StreamShadowName": "streamConfigurationShadow",
        "TextGenerationGpus": ""}
    assert len(_FakeDefectDetectionConfig.instances) == 1
    reader = _FakeDefectDetectionConfig.instances[0]
    assert reader.ipc_client == "the shared IPC client"
    assert reader.asked == ["aws.edgeml.dda.LocalServer.amd64Nvidia"] * 2
