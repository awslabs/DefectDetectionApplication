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
"""
import os
from typing import Any, Callable, Tuple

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
