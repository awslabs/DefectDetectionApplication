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
"""Static pins for the copy of upstream's ``generation.py`` that the Python
environment of the Rainier-VL engine gets in the place of one file of its
``mamba_ssm`` (``src/backend/rainier_engine_env/patches``;
rainier-vl-engine-support).

The engine's environment takes ``mamba_ssm`` from the Jetson index of its
target. As that wheel comes, ``import mamba_ssm`` fails beside the
``transformers`` that the model pins, on two names that this ``transformers``
does not have, and the engine then decodes on its lowest tier. With the
wheel's ``mamba_ssm/utils/generation.py`` replaced by upstream's file of
release v2.3.0 the package imports, which the device tests of both targets
showed. So the layer that builds the environment in the JetPack 6 and in the
JetPack 7 backend image puts upstream's file over the installed one, and it
takes that file from the repository: the build then needs no code host, and
the file can be read where the build is reviewed. The copy is an input of
that layer and comes before it.

The copy is ``mamba_ssm/utils/generation.py`` of
https://github.com/state-spaces/mamba at tag v2.3.0, which is commit
f1493ff6e9335160eb134eb67e59f8e4d9adefd6, byte for byte. The file is under
the Apache License 2.0, and the repository's ``NOTICE`` names it.

What is pinned:

* the size and the SHA-256 of the copy, which are those of upstream's file
  at that commit. The copy is not edited;
* no file below ``src/backend/rainier_engine_env`` has a name that ends in
  ``.py``. A directory of ``src/backend`` that holds such a file counts as a
  backend package, which every backend Dockerfile has to copy
  (``.kiro/steering/builds.md``;
  ``test/backend-test/stream_ingest/test_backend_image_package_coverage.py``).
  This directory holds inputs of the image build and no module of the
  backend, so the copy is named ``generation.py.v2.3.0``.

Reads files only: no docker, no pip and no network. Runs under
``--noconftest``.

**Validates: Requirements 6.8, 7.9**

Run (finite, non-watch):
    python3 -m pytest test/backend-test/build_save_pkgs/test_rainier_engine_mamba_ssm_copy.py \
        -p no:cacheprovider --noconftest -v
"""
import hashlib
import os

from _save_support import REPO_ROOT

#: The directory of the inputs of the engine's environment, as a path of the
#: repository.
ENGINE_ENV = "src/backend/rainier_engine_env"
#: The copy, as a path below that directory.
COPY = "patches/mamba_ssm/utils/generation.py.v2.3.0"
#: What the copy is a copy of.
UPSTREAM = (
    "mamba_ssm/utils/generation.py of https://github.com/state-spaces/mamba at tag v2.3.0, "
    "commit f1493ff6e9335160eb134eb67e59f8e4d9adefd6")
#: The size of the copy in bytes, and its SHA-256.
COPY_SIZE = 15331
COPY_DIGEST = "ae59067ba50941640e34129149daa55dd13b98c25db47d8e2cc432d876ba34f4"


def engine_env_files():
    """Every file below the directory of the engine environment's inputs, as
    a path below that directory with ``/`` between its parts."""
    top = os.path.join(REPO_ROOT, *ENGINE_ENV.split("/"))
    return sorted(
        os.path.relpath(os.path.join(directory, name), top).replace(os.sep, "/")
        for directory, _, names in os.walk(top) for name in names)


def test_the_copy_has_the_size_and_the_sha256_of_upstreams_file():
    with open(os.path.join(REPO_ROOT, *ENGINE_ENV.split("/"), *COPY.split("/")), "rb") as handle:
        data = handle.read()
    found = (len(data), hashlib.sha256(data).hexdigest())
    assert found == (COPY_SIZE, COPY_DIGEST), (
        "%s/%s has %d bytes and the SHA-256 %s, and not %d bytes and %s. The copy is %s, byte "
        "for byte, and the environment of the Rainier-VL engine gets it in the place of the "
        "file that its mamba_ssm brings. Do not edit the copy. Another release of upstream's "
        "file is another copy, with a name, a size and a SHA-256 of its own, and with its own "
        "words in the NOTICE file"
        % ((ENGINE_ENV, COPY) + found + (COPY_SIZE, COPY_DIGEST, UPSTREAM)))


def test_no_file_of_the_directory_has_a_name_that_ends_in_py():
    files = engine_env_files()
    assert COPY in files, (
        "%s/%s is not among the files that the test finds below %s, so the test does not "
        "read the directory of the engine environment's inputs" % (ENGINE_ENV, COPY, ENGINE_ENV))
    python = ["%s/%s" % (ENGINE_ENV, path) for path in files if path.endswith(".py")]
    assert not python, (
        "%s: a file below %s has a name that ends in .py. A directory of src/backend that "
        "holds such a file counts as a backend package, and every backend Dockerfile then "
        "needs a line `COPY rainier_engine_env ./rainier_engine_env` "
        "(.kiro/steering/builds.md; "
        "test/backend-test/stream_ingest/test_backend_image_package_coverage.py). The "
        "directory holds inputs of the image build and no module of the backend: a Python "
        "file that the build takes from here has another ending, as the copy of upstream's "
        "generation.py has" % (python, ENGINE_ENV))
