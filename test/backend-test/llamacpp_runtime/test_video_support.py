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
"""Whether a llama.cpp model takes a video, and whether a request to it
can name its reasoning effort (llamacpp-engine-support).

``video_supported`` and ``reasoning_supported`` of the real manager on
``llamacpp_fakes.RuntimeHarness``. The device API asks them before it
passes the ``video`` or the ``reasoning_effort`` of a request on, and
refuses the request unless the answer is true.

A model takes a video when the manager tracks it, it has a vision
projector, and ``ffmpeg`` and ``ffprobe`` are both on the ``PATH`` that an
engine process gets: the backend's ``PATH``, behind the directory of
``constants.LLAMACPP_FFMPEG_BIN_DIR`` when that directory exists
(``engine_process.child_path``). The engine looks both programs up on its
own ``PATH`` when a request carries a video, so the answer rests on the
same lookup.

The programs of a test are empty executable files in temporary
directories. Each test sets the backend's ``PATH`` with
``monkeypatch.setenv`` and the constant with ``monkeypatch.setattr``, so
none finds a program of the host that runs it, and none is started.

Runs under ``--noconftest`` and needs pytest, Requests and httpx.

**Validates: Requirements 4.17, 9.4, 9.5**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_video_support.py \
        -q -p no:cacheprovider --noconftest
"""
import os
import subprocess

import pytest

from llamacpp_fakes import (
    ChildScript,
    FakePopen,
    RuntimeHarness,
    repository_document,
)
from llamacpp_runtime import constants
from vllm_runtime.manager import ModelState, ModelStatus

MODEL = "model-a"
READY = ModelStatus(ModelState.READY)
PROGRAMS = ("ffmpeg", "ffprobe")


def install(directory, *names):
    """Make ``directory`` with an empty executable file for each of
    ``names``. Returns its path."""
    directory.mkdir(parents=True)
    for name in names:
        program = directory / name
        program.write_bytes(b"")
        program.chmod(0o755)
    return str(directory)


@pytest.fixture
def start(tmp_path):
    """Starts a manager with one ``READY`` model; ends them all."""
    started = []

    def start(projector=True, props=None):
        runtime = RuntimeHarness(
            tmp_path / "runtime-{0}".format(len(started)),
            popen=FakePopen(default=ChildScript(props=props)))
        started.append(runtime)
        runtime.stage(MODEL, document=repository_document(MODEL, projector))
        assert runtime.load(MODEL) == READY
        return runtime

    yield start
    for runtime in started:
        runtime.close()


@pytest.fixture
def no_ffmpeg_directory(tmp_path, monkeypatch):
    """Nothing is at the path of the directory that an image build
    installs the engine's programs into, so an engine's ``PATH`` is the
    backend's."""
    monkeypatch.setattr(constants, "LLAMACPP_FFMPEG_BIN_DIR",
                        str(tmp_path / "opt" / "ffmpeg" / "bin"))


def test_a_model_with_a_projector_and_both_programs_on_the_path_takes_video(
        start, tmp_path, monkeypatch, no_ffmpeg_directory):
    runtime = start()
    programs = install(tmp_path / "bin", *PROGRAMS)
    empty = install(tmp_path / "empty")
    monkeypatch.setenv("PATH", programs)

    def refused(*arguments, **options):
        raise AssertionError("a process was started")

    # The answer is read from the directories of the path.
    monkeypatch.setattr(subprocess, "Popen", refused)

    assert runtime.manager.video_supported(MODEL) is True
    # Wherever on the path the two are.
    monkeypatch.setenv("PATH", os.pathsep.join([empty, programs]))
    assert runtime.manager.video_supported(MODEL) is True
    # No process was started for the answers.
    assert len(runtime.popen.children) == 1


def test_the_two_programs_can_be_in_two_directories_of_the_path(
        start, tmp_path, monkeypatch, no_ffmpeg_directory):
    runtime = start()
    monkeypatch.setenv("PATH", os.pathsep.join([
        install(tmp_path / "first", "ffprobe"),
        install(tmp_path / "second", "ffmpeg")]))

    assert runtime.manager.video_supported(MODEL) is True


@pytest.mark.parametrize("missing", ["projector", "ffmpeg", "ffprobe"])
def test_without_one_of_the_three_a_model_takes_no_video(
        start, tmp_path, monkeypatch, no_ffmpeg_directory, missing):
    """The projector, ``ffmpeg`` and ``ffprobe``, each missing in turn
    while the two others are there."""
    runtime = start(projector=missing != "projector")
    monkeypatch.setenv("PATH", install(
        tmp_path / "bin", *[name for name in PROGRAMS if name != missing]))

    assert runtime.manager.video_supported(MODEL) is False
    assert runtime.manager.image_supported(MODEL) is (missing != "projector")


def test_a_model_that_is_not_tracked_takes_no_video(
        start, tmp_path, monkeypatch, no_ffmpeg_directory):
    """A name that was never staged, a repository that is staged and not
    loaded, a model that was unloaded, and a name that is no model
    name."""
    runtime = start()
    monkeypatch.setenv("PATH", install(tmp_path / "bin", *PROGRAMS))
    runtime.stage("model-b")
    runtime.stage("model-c")
    assert runtime.load("model-c") == READY
    runtime.manager.unload("model-c")
    assert runtime.state("model-c") == "UNLOADED"

    for name in ("never-staged", "model-b", "model-c", "../model-a"):
        assert runtime.manager.video_supported(name) is False, name
        assert runtime.manager.reasoning_supported(name) is False, name
    # The model beside them is tracked.
    assert runtime.manager.video_supported(MODEL) is True


def test_the_ffmpeg_directory_counts_when_it_exists(
        start, tmp_path, monkeypatch):
    """The directory comes first on an engine's ``PATH`` when it exists,
    whatever the backend's ``PATH`` holds, and alone when the backend has
    none."""
    runtime = start()
    directory = tmp_path / "opt" / "ffmpeg" / "bin"
    monkeypatch.setattr(constants, "LLAMACPP_FFMPEG_BIN_DIR", str(directory))
    monkeypatch.setenv("PATH", install(tmp_path / "empty"))
    # It does not exist yet, and the backend's path holds neither program.
    assert runtime.manager.video_supported(MODEL) is False

    install(directory, *PROGRAMS)

    assert runtime.manager.video_supported(MODEL) is True
    monkeypatch.delenv("PATH")
    assert runtime.manager.video_supported(MODEL) is True


def test_the_ffmpeg_directory_and_the_backends_path_are_one_path(
        start, tmp_path, monkeypatch):
    """One program in the directory and the other on the backend's
    ``PATH``: the engine finds both."""
    runtime = start()
    monkeypatch.setattr(constants, "LLAMACPP_FFMPEG_BIN_DIR", install(
        tmp_path / "opt" / "ffmpeg" / "bin", "ffprobe"))
    monkeypatch.setenv("PATH", install(tmp_path / "empty"))
    assert runtime.manager.video_supported(MODEL) is False

    monkeypatch.setenv("PATH", install(tmp_path / "bin", "ffmpeg"))

    assert runtime.manager.video_supported(MODEL) is True


def test_an_engine_that_gets_no_path_counts_as_having_neither_program(
        start, tmp_path, monkeypatch, no_ffmpeg_directory):
    """The backend has no ``PATH`` and the directory does not exist, so
    an engine gets no ``PATH``. The answer is false then, and no default
    path of the backend's process is searched in its place, where both
    programs are here."""
    runtime = start()
    default = install(tmp_path / "default", *PROGRAMS)
    monkeypatch.setattr(os, "confstr", lambda name: default)
    monkeypatch.setattr(os, "defpath", default)
    monkeypatch.delenv("PATH")

    assert runtime.manager.video_supported(MODEL) is False


@pytest.mark.parametrize("projector", [True, False])
@pytest.mark.parametrize("props", [
    None,
    {"chat_template_caps": {"supports_reasoning_effort": False,
                            "reasoning_effort_levels": []}},
])
def test_a_request_to_a_tracked_model_can_name_its_reasoning_effort(
        start, tmp_path, monkeypatch, no_ffmpeg_directory, projector, props):
    """Every model the manager tracks: with and without a projector,
    whatever its chat template takes, and whether or not the engine's
    programs for video are there."""
    runtime = start(projector=projector, props=props)
    monkeypatch.setenv("PATH", install(tmp_path / "empty"))

    assert runtime.manager.reasoning_supported(MODEL) is True
    assert runtime.manager.video_supported(MODEL) is False
