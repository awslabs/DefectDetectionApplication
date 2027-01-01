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
"""Which text-generation engine an image has (llamacpp-engine-support).

``app.py`` asks once, when it is imported, on every image. An image has
the vLLM runtime when the ``vllm`` wheel is installed. It has the llama.cpp
runtime when it has no ``vllm`` wheel and the llama.cpp engine binary is
executable. No image has both: where the wheel and the binary are present,
vLLM is the engine.

This module imports the standard library only and nothing of the
``llamacpp_runtime`` package, so the question costs an image without the
engine nothing. The engine binary's path is defined here, once, and
``llamacpp_runtime.constants`` takes it from here.

The managed Rainier-VL engine (rainier-vl-engine-support) has two probes of
its own here, which ask nothing about the other two engines:
``rainier_target`` gives the target that ``DDA_RAINIER_TARGET`` names, and
``rainier_engine_available`` says whether the image holds the record of the
engine's environment for that target. They import nothing of the
``rainier_runtime`` package either. The record's path is defined here, once.
"""
import json
import os
from typing import Any, Callable, Mapping, Optional, Tuple

#: The llama.cpp engine binary. The environment override
#: ``LLAMACPP_SERVER_BIN``, for tests, is used when it is not empty. It is
#: read once, when this module is imported.
DEFAULT_LLAMA_SERVER_BIN = "/opt/dda/llama.cpp/bin/llama-server"
LLAMA_SERVER_BIN = (
    os.environ.get("LLAMACPP_SERVER_BIN") or DEFAULT_LLAMA_SERVER_BIN)


def engine_binary_executable(access: Callable[[str, int], Any]) -> bool:
    """Whether the llama.cpp engine binary is present and executable.
    ``access`` is ``os.access``."""
    return bool(access(LLAMA_SERVER_BIN, os.X_OK))


def available_engines(
    find_spec: Callable[[str], Any],
    access: Callable[[str, int], Any],
) -> Tuple[bool, bool]:
    """``(vllm, llamacpp)``: the engine whose runtime the image starts.

    ``find_spec`` is ``importlib.util.find_spec`` and ``access`` is
    ``os.access``. They are parameters so that every combination can be
    tested without an image.

    ``vllm`` is ``find_spec("vllm") is not None``, the value ``app.py``
    computed before this function existed, whatever ``access`` answers.
    ``llamacpp`` is true only when ``vllm`` is false and the engine binary
    is executable.
    """
    vllm = find_spec("vllm") is not None
    llamacpp = not vllm and engine_binary_executable(access)
    return vllm, llamacpp


#: The record of the Rainier-VL engine's environment, which the build of an
#: image writes together with that environment. This is the one definition
#: of its path, and no variable of the environment changes it.
RAINIER_ENGINE_ENV_RECORD = "/opt/dda/rainier/ENGINE_ENV.json"


def rainier_target(environ: Mapping[str, str]) -> Optional[str]:
    """The Rainier-VL target that ``DDA_RAINIER_TARGET`` names:
    ``arm64_jp6`` or ``arm64_jp7``. ``None`` where the variable is absent,
    is empty or holds anything else. ``environ`` is ``os.environ``."""
    value = environ.get("DDA_RAINIER_TARGET")
    return value if value in ("arm64_jp6", "arm64_jp7") else None


def rainier_engine_available(
    exists: Callable[[str], Any],
    environ: Mapping[str, str],
) -> bool:
    """Whether the image holds the Rainier-VL engine's environment for the
    target that ``environ`` names.

    ``exists`` is ``os.path.exists`` and ``environ`` is ``os.environ``. They
    are parameters so that every case can be tested without an image.

    True only when ``rainier_target(environ)`` names a target, the file at
    ``RAINIER_ENGINE_ENV_RECORD`` exists, and that file is a JSON object
    whose ``target`` is a string equal to that target. Where
    ``rainier_target(environ)`` is ``None``, the answer is false, and
    ``exists`` is not asked and no file is read.

    It raises nothing. It is made for a call when a module is imported, as
    ``available_engines`` is called, where no ``try`` contains an exception
    and one would end the backend's start. So an exception of ``exists``,
    of the read or of the parse gives false.
    """
    target = rainier_target(environ)
    if target is None:
        return False
    try:
        if not exists(RAINIER_ENGINE_ENV_RECORD):
            return False
        with open(RAINIER_ENGINE_ENV_RECORD, "rb") as handle:
            record = json.loads(handle.read())
    except Exception:  # noqa: BLE001 - no record that can be read: no engine
        return False
    if not isinstance(record, dict):
        return False
    named = record.get("target")
    return isinstance(named, str) and named == target
