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
"""Reading the LocalServer component configuration for the llama.cpp
runtime (llamacpp-engine-support).

``TextGenerationGpus`` is the one key the runtime reads from the
configuration, at each model load. The read goes through
``DefectDetectionConfig.get_component_config``, which turns a failed
Greengrass IPC call into an empty mapping. Without a rule for that, a
failed read would look like a configuration without the key, and a
restriction to certain GPUs would be dropped without a word.

:func:`read_localserver_config` therefore counts a configuration as read
only when it is a non-empty mapping that holds ``StreamShadowName``, a key
every LocalServer recipe sets. A read that raised, and a result that is not
a mapping, is empty or lacks that key, raise
:class:`LocalServerConfigUnreadable` with the cause. The load watchdog
applies the same rule to its switch (``dda_triton/load_watchdog.py``).
"""
from collections.abc import Mapping
from typing import Any, Callable, Optional

#: A key every LocalServer recipe sets. A configuration without it was not
#: read.
READ_SUCCESS_KEY = "StreamShadowName"


class LocalServerConfigUnreadable(Exception):
    """The LocalServer component configuration could not be read. ``cause``
    says why."""

    def __init__(self, cause: str):
        self.cause = cause
        super().__init__(
            "the LocalServer component configuration could not be read: "
            "{0}".format(cause))


_READER = None


def read_component_configuration() -> Any:
    """LocalServer's live configuration through one module-level reader,
    created on first use and reused (as ``dda_triton/load_watchdog.py``
    does). The Greengrass modules are imported here, so that this module
    imports without them."""
    global _READER
    if _READER is None:
        from defect_detection_config.defect_detection_config import DefectDetectionConfig
        from utils.ipc_client import get_ipc_client
        _READER = DefectDetectionConfig(get_ipc_client())
    reader = _READER
    return reader.get_component_config(reader.get_local_server_component_name())


def read_localserver_config(
        reader: Optional[Callable[[], Any]] = None) -> Mapping:
    """The LocalServer component configuration that ``reader`` returns
    (default: :func:`read_component_configuration`), when it was read.

    Raises :class:`LocalServerConfigUnreadable` with the cause when the
    reader raised, or returned something that is not a mapping, an empty
    mapping, or a mapping without ``StreamShadowName``.
    """
    if reader is None:
        reader = read_component_configuration
    try:
        config = reader()
    except Exception as error:  # noqa: BLE001 - any failed read
        raise LocalServerConfigUnreadable(
            "the configuration read failed: {0}".format(
                str(error) or error.__class__.__name__)) from error
    if not isinstance(config, Mapping):
        raise LocalServerConfigUnreadable(
            "the configuration read returned {0}".format(
                type(config).__name__))
    if not config:
        raise LocalServerConfigUnreadable(
            "the configuration read returned an empty configuration")
    if READ_SUCCESS_KEY not in config:
        raise LocalServerConfigUnreadable(
            "the configuration has no {0}".format(READ_SUCCESS_KEY))
    return config
