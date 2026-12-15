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
"""The engine probe of the LocalServer (llamacpp-engine-support).

``utils.text_generation_engines.available_engines`` tells ``app.py`` which
text-generation engine an image has. The property covers every image: with
and without the ``vllm`` wheel, with the engine binary executable, present
but not executable, or absent. No test reads this host for its answer: an
image is the two functions the probe is given.

The examples cover the engine binary's path: the runtime package takes it
from the probe module, which defines it once, reads its override when it is
imported, and imports the standard library only.

Runs under ``--noconftest`` and needs pytest and Hypothesis.

**Validates: Requirements 3.1, 3.2, 15.2**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_property_engine_probe.py \
        -q -p no:cacheprovider --noconftest
"""
import ast
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import types

from hypothesis import given, settings
from hypothesis import strategies as st

from llamacpp_runtime import constants
from utils import text_generation_engines
from utils.text_generation_engines import (
    available_engines,
    engine_binary_executable,
)

ENGINE_BINARY = text_generation_engines.LLAMA_SERVER_BIN
BACKEND_DIR = os.path.dirname(os.path.dirname(
    os.path.abspath(text_generation_engines.__file__)))

#: Packages an image may have. Only the first is the vLLM wheel.
PACKAGES = ["vllm", "vllm_runtime", "llamacpp_runtime", "llama_cpp", "torch"]

#: Paths an image may have. Only the first is the engine binary.
PATHS = [
    ENGINE_BINARY,
    os.path.dirname(ENGINE_BINARY),
    ENGINE_BINARY + "-cuda",
    "/usr/bin/llama-server",
    "llama-server",
]

#: What ``find_spec`` may return for a package that is installed: anything
#: but ``None``.
SPECS = [
    importlib.machinery.ModuleSpec("vllm", None),
    types.SimpleNamespace(name="vllm"),
    object(),
    0,
    "",
]


class Image:
    """What the probe can ask about an image, with every question
    recorded: the packages that are installed, the paths that are
    executable, and the paths that exist without being executable."""

    def __init__(self, installed, executable, present, spec):
        self.installed = set(installed)
        self.executable = set(executable)
        self.present = set(present) | self.executable
        self.spec = spec
        self.packages_asked = []
        self.paths_asked = []

    def find_spec(self, name):
        self.packages_asked.append(name)
        return self.spec if name in self.installed else None

    def access(self, path, mode):
        self.paths_asked.append((path, mode))
        if path not in self.present:
            return False
        if mode & os.X_OK:
            return path in self.executable
        return True


images = st.builds(
    Image,
    installed=st.sets(st.sampled_from(PACKAGES)),
    executable=st.sets(st.sampled_from(PATHS)),
    present=st.sets(st.sampled_from(PATHS)),
    spec=st.sampled_from(SPECS),
)


@settings(deadline=None)
@given(image=images)
def test_llamacpp_is_available_exactly_without_the_wheel_and_with_the_binary(
        image):
    """**Feature: llamacpp-engine-support, Property 1: Engine probe and
    wiring**

    For any combination of "the vllm wheel is importable" and "the engine
    binary is executable", llama.cpp is available exactly when the wheel is
    absent and the binary is executable, and the vLLM answer is the one
    ``app.py`` computed before the probe existed.

    **Validates: Requirements 3.1, 3.2, 15.2**
    """
    wheel = "vllm" in image.installed
    binary = ENGINE_BINARY in image.executable
    earlier_vllm_answer = image.find_spec("vllm") is not None
    image.packages_asked.clear()

    vllm, llamacpp = available_engines(image.find_spec, image.access)

    assert vllm is wheel
    assert vllm is earlier_vllm_answer
    assert llamacpp is (binary and not wheel)
    assert engine_binary_executable(image.access) is binary
    # The probe asks about the wheel and about the engine binary, and about
    # nothing else of the image.
    assert set(image.packages_asked) == {"vllm"}
    assert set(image.paths_asked) <= {(ENGINE_BINARY, os.X_OK)}


def test_the_probe_takes_the_functions_app_py_gives_it():
    vllm, llamacpp = available_engines(importlib.util.find_spec, os.access)

    assert vllm is (importlib.util.find_spec("vllm") is not None)
    assert llamacpp is (not vllm and os.access(ENGINE_BINARY, os.X_OK))


# ---------------------------------------------------------------------------
# The engine binary's path
# ---------------------------------------------------------------------------


def test_the_runtime_takes_the_engine_binary_path_from_the_probe_module():
    assert constants.LLAMA_SERVER_BIN is text_generation_engines.LLAMA_SERVER_BIN
    assert (constants.DEFAULT_LLAMA_SERVER_BIN
            is text_generation_engines.DEFAULT_LLAMA_SERVER_BIN)
    assert text_generation_engines.DEFAULT_LLAMA_SERVER_BIN == (
        "/opt/dda/llama.cpp/bin/llama-server")
    # One definition: the runtime's constants hold no path of their own.
    with open(constants.__file__, encoding="utf-8") as handle:
        assert "llama-server" not in handle.read()


def paths_in_a_new_interpreter(override):
    """The engine binary's path as the probe module and the runtime's
    constants have it in an interpreter that starts with ``override`` as
    ``LLAMACPP_SERVER_BIN``, or without the variable for ``None``."""
    environment = {name: value for name, value in os.environ.items()
                   if name != "LLAMACPP_SERVER_BIN"}
    if override is not None:
        environment["LLAMACPP_SERVER_BIN"] = override
    program = (
        "from utils import text_generation_engines as probe\n"
        "from llamacpp_runtime import constants\n"
        "print(probe.LLAMA_SERVER_BIN)\n"
        "print(constants.LLAMA_SERVER_BIN)\n")
    result = subprocess.run(
        [sys.executable, "-B", "-c", program], cwd=BACKEND_DIR,
        env=environment, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    return result.stdout.split("\n")[:2]


def test_the_override_is_read_when_the_probe_module_is_imported():
    default = text_generation_engines.DEFAULT_LLAMA_SERVER_BIN

    assert paths_in_a_new_interpreter(None) == [default, default]
    assert paths_in_a_new_interpreter("") == [default, default]
    assert paths_in_a_new_interpreter("/tmp/engine/llama-server") == [
        "/tmp/engine/llama-server", "/tmp/engine/llama-server"]


def test_the_probe_module_imports_the_standard_library_only():
    with open(text_generation_engines.__file__, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())

    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imported.add(node.module.split(".")[0])

    assert imported
    assert imported <= set(sys.stdlib_module_names)
