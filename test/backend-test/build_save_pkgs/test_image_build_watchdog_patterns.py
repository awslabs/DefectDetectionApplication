# Copyright 2025 Amazon Web Services, Inc.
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
"""No RUN instruction of an image a component build builds may name a build
process the Portal's build fleet looks for.

The build fleet's dispatcher (``edge-cv-portal/backend/functions/
build_dispatcher.py``) counts the build processes on a build server with
``pgrep -cf "gdk component build"`` and ``pgrep -cf "build-custom.sh"``. Two or
more of one kind are a serialization violation: it stops every build process
on the server and fails the job with ``SERIALIZATION_VIOLATION``.

``pgrep -f`` matches the whole command line of every process the host sees,
and that includes the processes of an image build. Docker runs a ``RUN``
instruction as ``/bin/sh -c "<the instruction's text>"``, so a pattern that
appears anywhere in that text, in a message for example, is in the command
line of a process for as long as the step runs. A step that outlasts one
watchdog tick then counts as a second build.

Found on the first Portal build of ``aws.edgeml.dda.LocalServer.arm64Nvidia``
(2026-12-23, job 1d94c5e1): the onnxruntime install step of
``src/backend/Dockerfile.jp7`` held an error message that named
``build-custom.sh``. The watchdog failed the job 3.7 minutes into that step's
49-minute compile, having counted one build for the 52 minutes before it. The
JetPack 7 target builds from the same Dockerfile and had the same text.

Text-only: reads the dispatcher's source and the Dockerfiles. Runs under
``--noconftest``.
"""
import glob
import os
import re

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
DISPATCHER = os.path.join(
    REPO_ROOT, "edge-cv-portal", "backend", "functions", "build_dispatcher.py")
#: The build contexts of a component build (src/edgemlsdk/build.sh and
#: src/docker-compose.yaml).
IMAGE_DIRS = ("src/backend", "src/edgemlsdk", "src/frontend")
#: The line that failed job 1d94c5e1, as a fixture for the scanner.
OFFENDING_RUN = (
    'RUN if [ "$ONNXRUNTIME_GPU" = "1" ]; then \\\n'
    '        if [ ! -f "$ORT_MANIFEST_FILE" ]; then \\\n'
    '            echo "ERROR: ${ORT_MANIFEST_FILE} is missing (build-custom.sh copies it there)"; \\\n'
    '            exit 1; \\\n'
    '        fi; \\\n'
    '        JETPACK_MAJOR=7 ./edge_ml1_p_camera_management/install_onnxruntime_gpu.sh; \\\n'
    '    fi\n'
)


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def watchdog_patterns():
    """The patterns of every ``pgrep -f`` and ``pkill -f`` command in the
    dispatcher's source."""
    return sorted(set(re.findall(r'p(?:grep|kill) -[a-z]*f "([^"]+)"', _read(DISPATCHER))))


def dockerfiles():
    found = []
    for rel in IMAGE_DIRS:
        for path in sorted(glob.glob(os.path.join(REPO_ROOT, rel, "Dockerfile*"))):
            if not path.endswith(".dockerignore"):
                found.append(path)
    return found


def run_instructions(text):
    """``(first line number, text)`` of each RUN instruction, as Docker hands
    it to the shell: the continuation lines joined, and the comment lines
    between them left out."""
    instructions = []
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        start = i + 1
        parts = []
        while i < len(lines):
            line = lines[i]
            if parts and line.strip().startswith("#"):
                i += 1  # a comment line inside an instruction is dropped
                continue
            parts.append(line)
            i += 1
            if not line.rstrip().endswith("\\"):
                break
        instruction = "\n".join(parts)
        if re.match(r"\s*RUN\b", instruction, re.IGNORECASE):
            instructions.append((start, instruction))
    return instructions


def findings(text, patterns):
    """``(line number, pattern)`` for each RUN instruction whose text a
    pattern matches, with pgrep's reading of the pattern (a regular
    expression, searched in the whole command line)."""
    found = []
    for start, instruction in run_instructions(text):
        for pattern in patterns:
            if re.search(pattern, instruction):
                found.append((start, pattern))
    return found


class TestTheDispatcherPatterns:
    def test_the_two_counted_patterns_are_read_from_the_dispatcher(self):
        patterns = watchdog_patterns()
        assert "gdk component build" in patterns, patterns
        assert "build-custom.sh" in patterns, patterns

    def test_the_serialization_count_uses_them(self):
        text = _read(DISPATCHER)
        assert 'pgrep -cf "gdk component build"' in text
        assert 'pgrep -cf "build-custom.sh"' in text


class TestTheScanner:
    def test_it_flags_the_line_that_failed_the_first_arm64_nvidia_build(self):
        assert findings(OFFENDING_RUN, watchdog_patterns()) == [(1, "build-custom.sh")]

    def test_it_reads_a_pattern_as_pgrep_does(self):
        # "." in a pgrep pattern is any character.
        assert findings("RUN echo build-customXsh\n", ["build-custom.sh"]) == [(1, "build-custom.sh")]

    def test_a_comment_inside_an_instruction_is_not_part_of_the_command(self):
        text = ("RUN apt-get update && \\\n"
                "    # build-custom.sh passes this argument\n"
                "    apt-get install -y curl\n")
        assert findings(text, ["build-custom.sh"]) == []
        assert run_instructions(text) == [
            (1, "RUN apt-get update && \\\n    apt-get install -y curl")]

    def test_a_comment_between_instructions_and_other_instructions_are_not_scanned(self):
        text = ("# build-custom.sh stages the wheel\n"
                "ARG NOTE=\"set by build-custom.sh\"\n"
                "ENV WHO=build-custom.sh\n"
                "RUN true\n")
        assert findings(text, ["build-custom.sh"]) == []

    def test_no_dockerfile_uses_a_here_document(self):
        """The scanner does not read the body of ``RUN <<EOF``. None exists;
        extend ``run_instructions`` before one is added."""
        for path in dockerfiles():
            for start, instruction in run_instructions(_read(path)):
                assert not re.match(r"\s*RUN\s+(--\S+\s+)*<<", instruction), (
                    f"{os.path.relpath(path, REPO_ROOT)}:{start} uses a here-document")


def test_the_image_dockerfiles_were_found():
    names = [os.path.relpath(p, REPO_ROOT) for p in dockerfiles()]
    for expected in ("src/backend/Dockerfile.jp7", "src/backend/Dockerfile",
                     "src/edgemlsdk/Dockerfile.jp7", "src/frontend/Dockerfile"):
        assert expected in names, names
    jp7 = _read(os.path.join(REPO_ROOT, "src", "backend", "Dockerfile.jp7"))
    assert any("install_onnxruntime_gpu.sh" in text for _, text in run_instructions(jp7))


@pytest.mark.parametrize("path", dockerfiles(), ids=lambda p: os.path.relpath(p, REPO_ROOT))
def test_no_run_instruction_names_a_process_the_build_fleet_looks_for(path):
    found = findings(_read(path), watchdog_patterns())
    assert not found, (
        f"{os.path.relpath(path, REPO_ROOT)}: the RUN instruction(s) starting at "
        + ", ".join(f"line {line} (pattern {pattern!r})" for line, pattern in found)
        + " hold a pattern of the build fleet's process checks "
        "(build_dispatcher.py). While such a step runs, its shell counts as a "
        "second build on the build server and the Portal fails the build with "
        "SERIALIZATION_VIOLATION. Reword the text.")
