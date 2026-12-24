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
"""Which scripts the backend seeds to ``/aws_dda``
(llamacpp-engine-support).

When the backend starts, ``dda_triton.triton_setup.
cp_model_conversion_files`` copies the scripts that the model components
run on the host from the image's ``/dda_triton/`` to ``/aws_dda``. The
list of their names comes from ``files_for_aws_dda``. It holds
``llamacpp_model_prep.py`` only on an image that has the llama.cpp engine
binary, so every other image seeds exactly the four files it seeded before.

The function is run here with its copies recorded and not made, and with
the answer of ``os.access`` for the engine binary given by the test. No
test depends on whether this host has the binary, and none touches
``/aws_dda``.

Runs under ``--noconftest`` and needs pytest and FastAPI.

**Validates: Requirements 12.5, 15.2**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_seed_files.py \
        -q -p no:cacheprovider --noconftest
"""
import ast
import os
import shutil
from pathlib import Path

import pytest

from dda_triton import triton_setup
from utils import text_generation_engines

#: What every image seeded before the llama.cpp runtime, in copy order.
SEEDED_BEFORE = [
    "model_convertor.py",
    "convert_model_cleanup.py",
    "model_conversion_requirements.txt",
    "vllm_model_prep.py",
]
LLAMACPP_SCRIPT = "llamacpp_model_prep.py"

#: The directory an image holds as ``/dda_triton/``.
SOURCE_DIR = Path(triton_setup.__file__).resolve().parent
ENGINE_BINARY = text_generation_engines.LLAMA_SERVER_BIN


def test_without_the_engine_the_list_is_the_four_names_of_before():
    assert triton_setup.files_for_aws_dda(False) == SEEDED_BEFORE


def test_with_the_engine_the_list_gains_the_llamacpp_script():
    assert triton_setup.files_for_aws_dda(True) == (
        SEEDED_BEFORE + [LLAMACPP_SCRIPT])


def test_each_call_returns_a_list_of_its_own():
    first = triton_setup.files_for_aws_dda(True)
    first.append("another.py")

    assert triton_setup.files_for_aws_dda(True) == (
        SEEDED_BEFORE + [LLAMACPP_SCRIPT])


@pytest.mark.parametrize("name", SEEDED_BEFORE + [LLAMACPP_SCRIPT])
def test_every_seeded_file_is_in_the_images_source_directory(name):
    """Every backend image copies the whole directory to ``/dda_triton``,
    so a name of the list never names a file that an image lacks."""
    assert (SOURCE_DIR / name).is_file()


class Seeding:
    """Runs ``cp_model_conversion_files`` with every change to the file
    system recorded and none made, on an image whose engine binary is
    executable or not. ``asked`` holds the questions to ``os.access``."""

    def __init__(self, monkeypatch, engine):
        self.copied = []
        self.asked = []

        def access(path, mode):
            self.asked.append((path, mode))
            return engine and path == ENGINE_BINARY and mode == os.X_OK

        monkeypatch.setattr(triton_setup.os, "access", access)
        monkeypatch.setattr(triton_setup.os, "makedirs", lambda path: None)
        monkeypatch.setattr(triton_setup.os.path, "exists", lambda path: True)
        monkeypatch.setattr(
            shutil, "copy2",
            lambda source, target: self.copied.append((source, target)))
        monkeypatch.setattr(shutil, "copytree", lambda *args, **kwargs: None)

    def run(self):
        triton_setup.cp_model_conversion_files()
        return [source for source, target in self.copied
                if target == "/aws_dda"]


@pytest.mark.parametrize("engine, seeded", [
    (False, SEEDED_BEFORE),
    (True, SEEDED_BEFORE + [LLAMACPP_SCRIPT]),
])
def test_the_backend_seeds_the_script_exactly_with_the_engine(
        monkeypatch, engine, seeded):
    seeding = Seeding(monkeypatch, engine)

    to_aws_dda = seeding.run()

    assert to_aws_dda == ["/dda_triton/" + name for name in seeded]
    # The one question is whether the engine binary is executable.
    assert seeding.asked == [(ENGINE_BINARY, os.X_OK)]
    # What goes to /aws_dda/dda_triton/ is the same on every image.
    assert [os.path.basename(source) for source, target in seeding.copied
            if target != "/aws_dda"] == [
        "constants.py", "model_config_pb2.py", "model_autostart_utils.py",
        "model_locks.py", "model_status_records.py", "repo_entries.py"]


def test_the_seeding_imports_nothing_of_the_runtime_package():
    """``triton_setup`` runs on every image. It takes the engine binary's
    path from the probe module, which imports the standard library only."""
    tree = ast.parse(Path(triton_setup.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module)

    assert "utils" in imported
    assert not [module for module in imported
                if module.split(".")[0] == "llamacpp_runtime"]
    [function] = [node for node in tree.body
                  if isinstance(node, ast.FunctionDef)
                  and node.name == "cp_model_conversion_files"]
    [assignment] = [node for node in ast.walk(function)
                    if isinstance(node, ast.Assign)
                    and [ast.unparse(target) for target in node.targets]
                    == ["files_to_copy_to_aws_dda"]]
    assert ast.unparse(assignment.value) == (
        "files_for_aws_dda("
        "text_generation_engines.engine_binary_executable(os.access))")
