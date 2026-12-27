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
"""The clock step fix of Triton's Python backend is in the build of the
images that hold Triton 2.45.0 (spec: triton-python-stub-clock-step-crash).

``src/edgemlsdk/Dockerfile.jp5``, ``Dockerfile.jp6`` and ``Dockerfile`` build
the EdgeML SDK and Triton for ``aws.edgeml.dda.LocalServer.arm64JP5``,
``arm64JP6``, ``amd64``, ``amd64Nvidia`` and ``arm64``. Each clones
python_backend at ``r24.04`` into ``build/python`` (the branch that
``build.py`` of server ``v2.45.0`` takes) and applies two patches before
``build.py`` runs: the backport ``patches/edgeml-triton-python-backend.diff``
(spec: triton-model-cleanup-wedge), and then
``patches/edgeml-triton-python-backend-r24.04-clock-step.diff``, which is
written on top of the backport. Each patch has a source sentinel before
``build.py`` and a binary sentinel in the built ``libtriton_python.so``.

The clock step patch touches ``src/message_queue.h``, ``src/python_be.cc``
and ``src/stub_launcher.cc``. With it every time limit of the backend's
exchange with a model's stub process runs on the monotonic clock, a stub that
is reported as not healthy during a request is ended, later requests are
refused with an error that says so, and the stub is no longer started again
in place: in r24.04 that restart replaced the shared memory pool under the
requests of the call and ended the process that hosts Triton.

``Dockerfile.jp7`` (Triton 2.63.0) does not reference this patch: it has
``patches/edgeml-triton-python-backend-r25.11.diff``, whose test is
``test_triton_python_backend_clock_step_patch.py`` beside this file. Both
patches refuse a request for an ended stub with the same text, which the
LocalServer backend reads (``src/backend/dda_triton/stub_reload.py``).

Text-only: reads the patches and the Dockerfiles. Runs under
``--noconftest``. An image build shows that the patch applies and compiles,
and ``test/backend-test/triton_clock_step`` shows what it does in an image.
"""
import os
import re

import pytest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
EDGEMLSDK = os.path.join(REPO, "src", "edgemlsdk")
PATCH_NAME = "edgeml-triton-python-backend-r24.04-clock-step.diff"
PATCH = os.path.join(EDGEMLSDK, "patches", PATCH_NAME)
BACKPORT_NAME = "edgeml-triton-python-backend.diff"
R2511_PATCH = os.path.join(EDGEMLSDK, "patches", "edgeml-triton-python-backend-r25.11.diff")
DOCKERFILES = ("Dockerfile.jp5", "Dockerfile.jp6", "Dockerfile")

PRE_CLONE = ("git clone --single-branch --depth=1 -b r24.04 "
             "https://github.com/triton-inference-server/python_backend.git build/python")
BACKPORT_SOURCE_SENTINEL = 'grep -q "initialization_timeout_ms = 10000" build/python/src/stub_launcher.cc'
SOURCE_TOKEN = "RunUntilSteadyDeadline"
SOURCE_SENTINEL = 'grep -q "%s" build/python/src/message_queue.h' % SOURCE_TOKEN
BINARY_STRING = "It was ended when it stopped answering"
# The generic Dockerfile names the library by its absolute path, in a RUN of
# its own.
BINARY_SENTINEL = re.compile(
    r'grep -a -q "' + re.escape(BINARY_STRING) + r'" (\S*)build/python/install/backends/python/libtriton_python\.so')
MOVE = re.compile(r"mv \S*build/python/install/backends/python \S*build/tritonserver/install/backends")
# The beginning of the refusal of a request for an ended stub, as both clock
# step patches write it on one line.
REFUSAL = "' is not healthy. " + BINARY_STRING + "; the "
APPLY_RE = re.compile(r"git -C build/python apply\s+(\S+)")


def _copy_re(name):
    return re.compile(r"^COPY\s+patches/" + re.escape(name) + r"\s+(\S+)\s*$", re.M)


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _patch_lines(sign, path=PATCH):
    """The patch's added ('+') or removed ('-') lines, without the sign."""
    assert os.path.isfile(path), "the python_backend patch %s does not exist" % path
    marker = sign * 3
    return [line[1:] for line in _read(path).splitlines()
            if line.startswith(sign) and not line.startswith(marker)]


def test_patch_touches_the_queue_the_backend_and_the_launcher():
    files = re.findall(r"^diff --git a/(\S+) b/(\S+)$", _read(PATCH), re.M)
    assert files, "the patch has no 'diff --git' headers"
    touched = sorted({a for a, _ in files} | {b for _, b in files})
    assert touched == ["src/message_queue.h", "src/python_be.cc", "src/stub_launcher.cc"]


def test_patch_leaves_one_read_of_the_wall_clock_for_a_deadline():
    added, removed = _patch_lines("+"), _patch_lines("-")
    # Each deadline of r24.04 that was "wall clock now + limit" is gone ...
    assert sum("boost::get_system_time()" in line for line in removed) == 8
    # ... and the one read that is left is the helper's, which takes the time
    # that is left on the monotonic clock for one attempt.
    assert sum("boost::get_system_time()" in line for line in added) == 1
    assert any("std::chrono::steady_clock::now()" in line for line in added)
    assert any(re.match(r"^%s\($" % SOURCE_TOKEN, line) for line in added)
    assert any("TimedLockOnSteadyClock(" in line for line in added)


def test_patch_ends_a_stub_that_is_reported_as_not_healthy():
    added = _patch_lines("+")
    # Twice in SendMessageAndReceiveResponse and once in the loop of
    # ProcessRequests that waits for a model's own requests to other models.
    assert sum(line.strip() == "Stub()->KillStubProcess();" for line in added) == 3
    # KillStubProcess is then called again, by TRITONBACKEND_ModelInstanceExecute
    # and by the model's unload: kill(0, ...) would signal the process group
    # of the server itself.
    assert any(line.strip() == "if (stub_pid_ != 0) {" for line in added)
    # A stub that has been ended is not asked for its health again.
    assert any(line.strip() == "if (is_initialized_ && StubActive()) {" for line in added)
    # Later requests are refused before anything is written for the stub.
    assert any(line.strip() == "if (!Stub()->StubActive()) {" for line in added)
    assert any(BINARY_STRING in line for line in added)
    # One more look at the health flag before a stub is reported.
    assert any("constexpr uint64_t kStubHealthGraceMs = 700;" in line for line in added)


def test_patch_takes_out_the_restart_of_the_stub_in_place():
    added, removed = _patch_lines("+"), _patch_lines("-")
    # Setup() replaced the shared memory pool of the instance while the
    # requests of the call still pointed into it.
    for gone in ("instance_state->Stub()->Setup();",
                 "instance_state->Stub()->Launch();",
                 "instance_state->TerminateMonitor();",
                 "instance_state->StartMonitor();",
                 "The stub process has exited unexpectedly."):
        assert any(gone in line for line in removed), "the patch does not remove %r" % gone
    assert not any("->Setup()" in line or "->Launch()" in line for line in added)


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_dockerfile_copies_the_patch_and_applies_it_after_the_backport(dockerfile):
    text = _read(os.path.join(EDGEMLSDK, dockerfile))
    copies = _copy_re(PATCH_NAME).findall(text)
    assert len(copies) == 1, "%s must COPY patches/%s exactly once" % (dockerfile, PATCH_NAME)
    dest = copies[0]
    assert os.path.isabs(dest), "%s COPY destination %r is not absolute" % (dockerfile, dest)
    backport = _copy_re(BACKPORT_NAME).findall(text)
    assert len(backport) == 1, "%s must COPY patches/%s exactly once" % (dockerfile, BACKPORT_NAME)
    # git -C changes directory before it reads its arguments: a relative
    # patch path would resolve inside build/python and fail. The patch is
    # written on top of the backport and does not apply without it.
    applies = APPLY_RE.findall(text)
    assert applies == [backport[0], dest], \
        "%s applies %r, expected the backport and then this patch" % (dockerfile, applies)


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_dockerfile_patches_before_the_build_and_checks_both_sentinels(dockerfile):
    lines = _read(os.path.join(EDGEMLSDK, dockerfile)).splitlines()

    def only(pred, what):
        found = [i for i, line in enumerate(lines) if pred(line)]
        assert len(found) == 1, "%s: %d lines for %s, expected one" % (dockerfile, len(found), what)
        return found[0]

    clone = only(lambda l: PRE_CLONE in l, "the python_backend clone")
    backport_apply = only(lambda l: APPLY_RE.search(l) is not None and BACKPORT_NAME in l,
                          "the backport")
    backport_source = only(lambda l: BACKPORT_SOURCE_SENTINEL in l,
                           "the backport's source sentinel")
    apply_ = only(lambda l: APPLY_RE.search(l) is not None and PATCH_NAME in l, "the patch")
    source = only(lambda l: SOURCE_SENTINEL in l, "the source sentinel")
    build = only(lambda l: "build.py" in l and "--no-container-build" in l, "build.py")
    no_force = only(lambda l: l.strip().startswith("--no-force-clone"), "--no-force-clone")
    backend = only(lambda l: "--backend python" in l, "--backend python")
    binary = only(lambda l: BINARY_SENTINEL.search(l) is not None, "the binary sentinel")
    move = only(lambda l: MOVE.search(l) is not None, "the move of the built backend")

    # The backport is checked in the source before the patch that is written
    # on top of it is applied.
    assert clone < backport_apply < backport_source < apply_ < source < build, \
        "%s: the clone, both patches and their source checks must run before build.py" % dockerfile
    # --no-force-clone is an argument of the same build.py command: without
    # it build.py removes build/python and clones it anew, without the
    # patches.
    assert build < no_force < backend
    assert all(lines[i].rstrip().endswith("\\") for i in range(build, backend))
    # The library is checked where the build wrote it, before it is moved.
    assert backend < binary < move


def test_jp7_does_not_reference_the_patch():
    # Dockerfile.jp7 clones python_backend r25.11 and applies the patch that
    # is written for it.
    text = _read(os.path.join(EDGEMLSDK, "Dockerfile.jp7"))
    assert PATCH_NAME not in text
    assert "-b r24.04" not in text


def test_both_clock_step_patches_add_the_sentinels_and_the_same_refusal():
    # The LocalServer backend takes the refusal for the sign that a model has
    # to be loaded again, whichever Triton the image holds.
    for path in (PATCH, R2511_PATCH):
        added = _patch_lines("+", path)
        assert any(SOURCE_TOKEN in line for line in added), path
        assert any(REFUSAL in line for line in added), path
        removed = _patch_lines("-", path)
        assert not any(SOURCE_TOKEN in line or BINARY_STRING in line for line in removed), path
