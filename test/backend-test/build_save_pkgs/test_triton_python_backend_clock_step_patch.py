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
"""The clock step fix of Triton's Python backend is in the build of the two
images that hold Triton 2.63.0 (spec: triton-python-stub-clock-step-crash).

``src/edgemlsdk/Dockerfile.jp7`` builds the EdgeML SDK and Triton for
``aws.edgeml.dda.LocalServer.arm64JP7`` and
``aws.edgeml.dda.LocalServer.arm64Nvidia``. It copies
``patches/edgeml-triton-python-backend-r25.11.diff``, clones python_backend
at ``r25.11`` into ``build/python`` (the branch that ``build.py`` of server
``v2.63.0`` takes), applies the patch with the absolute path of its ``COPY``,
checks a source sentinel, passes ``--no-force-clone`` to ``build.py`` so that
the clone is kept, and checks a binary sentinel in the built
``libtriton_python.so`` before the library is moved into the installation.

The patch touches ``src/message_queue.h``, ``src/python_be.cc`` and
``src/stub_launcher.cc``. With it every time limit of the backend's exchange
with a model's stub process runs on the monotonic clock, a stub that is
reported as not healthy during a request is ended, and later requests are
refused with an error that says so.

The edgemlsdk Dockerfiles of the Triton 2.45.0 images (``Dockerfile``,
``Dockerfile.jp5``, ``Dockerfile.jp6``) do not reference this patch: it is
written for python_backend r25.11.

Text-only: reads the patch and the Dockerfiles. Runs under ``--noconftest``.
An image build shows that the patch applies and compiles, and
``test/backend-test/triton_clock_step`` shows what it does in an image.
"""
import os
import re

import pytest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
EDGEMLSDK = os.path.join(REPO, "src", "edgemlsdk")
PATCH_NAME = "edgeml-triton-python-backend-r25.11.diff"
PATCH = os.path.join(EDGEMLSDK, "patches", PATCH_NAME)
DOCKERFILE = "Dockerfile.jp7"
OTHER_DOCKERFILES = ("Dockerfile", "Dockerfile.jp5", "Dockerfile.jp6")

SERVER_TAG = "git checkout tags/v2.63.0"
PRE_CLONE = ("git clone --single-branch --depth=1 -b r25.11 "
             "https://github.com/triton-inference-server/python_backend.git build/python")
SOURCE_TOKEN = "RunUntilSteadyDeadline"
SOURCE_SENTINEL = 'grep -q "%s" build/python/src/message_queue.h' % SOURCE_TOKEN
BINARY_STRING = "It was ended when it stopped answering"
BINARY_SENTINEL = ('grep -a -q "%s" build/python/install/backends/python/libtriton_python.so'
                   % BINARY_STRING)
MOVE = "mv build/python/install/backends/python build/tritonserver/install/backends"
COPY_RE = re.compile(r"^COPY\s+patches/" + re.escape(PATCH_NAME) + r"\s+(\S+)\s*$", re.M)
APPLY_RE = re.compile(r"git -C build/python apply\s+(\S+)")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _patch_lines(sign):
    """The patch's added ('+') or removed ('-') lines, without the sign."""
    assert os.path.isfile(PATCH), "the python_backend patch %s does not exist" % PATCH
    marker = sign * 3
    return [line[1:] for line in _read(PATCH).splitlines()
            if line.startswith(sign) and not line.startswith(marker)]


def test_patch_touches_the_queue_the_backend_and_the_launcher():
    files = re.findall(r"^diff --git a/(\S+) b/(\S+)$", _read(PATCH), re.M)
    assert files, "the patch has no 'diff --git' headers"
    touched = sorted({a for a, _ in files} | {b for _, b in files})
    assert touched == ["src/message_queue.h", "src/python_be.cc", "src/stub_launcher.cc"]


def test_patch_leaves_one_read_of_the_wall_clock_for_a_deadline():
    added, removed = _patch_lines("+"), _patch_lines("-")
    # Each deadline of r25.11 that was "wall clock now + limit" is gone ...
    assert sum("boost::get_system_time()" in line for line in removed) == 8
    # ... and the one read that is left is the helper's, which takes the time
    # that is left on the monotonic clock for one attempt.
    assert sum("boost::get_system_time()" in line for line in added) == 1
    assert any("std::chrono::steady_clock::now()" in line for line in added)
    assert any(re.match(r"^%s\($" % SOURCE_TOKEN, line) for line in added)
    assert any("TimedLockOnSteadyClock(" in line for line in added)


def test_patch_ends_a_stub_that_is_reported_as_not_healthy():
    added = _patch_lines("+")
    # In ProcessRequests and twice in SendMessageAndReceiveResponse.
    assert sum(line.strip() == "Stub()->KillStubProcess();" for line in added) == 3
    # KillStubProcess may then be called a second time: kill(0, ...) would
    # signal the process group of the server itself.
    assert any(line.strip() == "if (stub_pid_ != 0) {" for line in added)
    # A stub that has been ended is not asked for its health again.
    assert any(line.strip() == "if (is_initialized_ && StubActive()) {" for line in added)
    # Later requests are refused before anything is written for the stub.
    assert any(line.strip() == "if (!Stub()->StubActive()) {" for line in added)
    assert any(BINARY_STRING in line for line in added)
    # One more look at the health flag before a stub is reported.
    assert any("constexpr uint64_t kStubHealthGraceMs = 700;" in line for line in added)


def test_jp7_dockerfile_copies_and_applies_the_patch_with_its_absolute_copy_path():
    text = _read(os.path.join(EDGEMLSDK, DOCKERFILE))
    copies = COPY_RE.findall(text)
    assert len(copies) == 1, "%s must COPY patches/%s exactly once" % (DOCKERFILE, PATCH_NAME)
    dest = copies[0]
    assert os.path.isabs(dest), "%s COPY destination %r is not absolute" % (DOCKERFILE, dest)
    applies = APPLY_RE.findall(text)
    # git -C changes directory before it reads its arguments: a relative
    # patch path would resolve inside build/python and fail.
    assert applies == [dest], "%s applies %r, expected the COPY destination %r" % (DOCKERFILE, applies, dest)


def test_jp7_dockerfile_patches_before_the_build_and_checks_both_sentinels():
    lines = _read(os.path.join(EDGEMLSDK, DOCKERFILE)).splitlines()

    def only(pred, what):
        found = [i for i, line in enumerate(lines) if pred(line)]
        assert len(found) == 1, "%s: %d lines for %s, expected one" % (DOCKERFILE, len(found), what)
        return found[0]

    tag = only(lambda l: SERVER_TAG in l, "the server tag")
    server_apply = only(lambda l: "git apply edgeml-triton-server.diff" in l, "the server patch")
    clone = only(lambda l: PRE_CLONE in l, "the python_backend clone")
    apply_ = only(lambda l: APPLY_RE.search(l) is not None, "the python_backend patch")
    source = only(lambda l: SOURCE_SENTINEL in l, "the source sentinel")
    build = only(lambda l: "build.py" in l and "--no-container-build" in l, "build.py")
    no_force = only(lambda l: l.strip().startswith("--no-force-clone"), "--no-force-clone")
    backend = only(lambda l: "--backend python" in l, "--backend python")
    binary = only(lambda l: BINARY_SENTINEL in l, "the binary sentinel")
    move = only(lambda l: MOVE in l, "the move of the built backend")

    assert tag < server_apply < clone < apply_ < source < build, \
        "the clone, the patch and the source check must run before build.py"
    # --no-force-clone is an argument of the same build.py command: without
    # it build.py removes build/python and clones it anew, without the patch.
    assert build < no_force < backend
    assert all(lines[i].rstrip().endswith("\\") for i in range(build, backend + 1))
    # The library is checked where the build wrote it, before it is moved.
    assert backend < binary < move


def test_sentinels_name_what_the_patch_adds():
    added = _patch_lines("+")
    assert any(SOURCE_TOKEN in line for line in added)
    assert any(BINARY_STRING in line for line in added)
    removed = _patch_lines("-")
    assert not any(SOURCE_TOKEN in line or BINARY_STRING in line for line in removed)


@pytest.mark.parametrize("dockerfile", OTHER_DOCKERFILES)
def test_triton_2_45_dockerfiles_do_not_reference_the_patch(dockerfile):
    text = _read(os.path.join(EDGEMLSDK, dockerfile))
    assert PATCH_NAME not in text
    assert "-b r25.11" not in text
