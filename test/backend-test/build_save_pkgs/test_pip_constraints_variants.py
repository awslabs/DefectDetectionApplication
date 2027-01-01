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
"""Static pins for the pinned Python packages of the LocalServer backend images
that have one interpreter (``VARIANTS`` of ``_pip_constraints_support``; their
lists are in ``src/backend/pip_constraints/<image>``; README.md, section 4.8).

``test_pip_constraints_jp6.py`` holds the same for the JetPack 6 image, which
has two interpreters, and says why the lists exist: a pip command without a
list installs whatever is newest on the day of the build. This file runs for
every image of ``VARIANTS``.

What is pinned:

* every command of the image's Dockerfile that installs a Python package
  names its list, with ``PIP_CONSTRAINT`` in front of the command. The install
  scripts that hold pip calls count as such commands. An image with one list
  names it on every command. The Edge_MCP_Server venv's install is the one
  exception: it keeps its own lock and must not carry the variable. No ``ENV``
  or ``ARG`` sets the variable;
* an image that holds the venv of the Rainier-VL engine (JetPack 7) has a
  list of what that venv holds, ``requirements-rainier-engine-py312.txt``. A
  command of the venv (``/opt/dda/rainier/venv/bin/``) is a command of an
  interpreter of its own: it names that list and no other, wherever its
  ``RUN`` stands, and no other command names it;
* an image whose vLLM layer a script builds (JetPack 7) has three lists for
  its interpreter: its other pip commands name
  ``py311-before-vllm.constraints`` before the ``RUN`` that runs the script,
  ``py311-vllm-layer.constraints`` in that ``RUN``, and
  ``requirements-py311.txt`` after it. The first two differ from the third
  only in the packages that their headers name, which the vLLM layer or a
  later step replaces;
* a changed Dockerfile is reported with the command: each pip command of the
  file with its list taken away or with another list, a pip step that is
  added, a new script with a pip call, the variable on the venv's command;
* the form of the lists: comment lines and ``name==version`` lines only,
  normalized names, no name twice, sorted, and nothing in the directory but
  the lists that the Dockerfile names;
* the names of the lists. The list that says what the finished image holds is
  named ``requirements*.txt``, which GitHub's dependency graph, and with it
  Dependabot, reads, so that an alert can name a pinned version that has a
  known vulnerability. The list of the engine's venv has such a name as well:
  it says what a finished environment holds. A list for steps whose packages
  a later step replaces must not have one;
* each list has the sha256 that the image's record holds,
  ``baselines/src_backend_pip_constraints_<image>.sha256.txt``, and every
  directory of lists has such a record. A list changes together with a build
  of the image, in a commit that also writes the record. A pull request that
  changes one line of a list and nothing else, as Dependabot's do, fails
  here;
* the lists are copied before the first pip step, and after the last one the
  ``RUN`` that checks the system packages also runs
  ``check_pip_constraints.py`` with the list of the finished image, which
  stops the image build when the image holds anything else. In an image with
  the engine's venv the same ``RUN`` runs it a second time, under the venv's
  interpreter and with the venv's list, without an option;
* no step of a build changes a list. ``src/backend/Dockerfile`` is the one
  exception: it also builds the generic arm64 component, which the lists of
  the amd64 image do not describe. In a build for another architecture or
  another Ubuntu release the ``RUN`` after the ``COPY`` of the lists empties
  them, so that pip holds no version there, and the check is skipped;
* the check takes ``--day-not-compared`` only for a package that the image
  build compiles, the vLLM wheel of the JetPack 7 image, whose version holds
  the day of the build. The lists name that package with the part of its
  version before the ``+``, which is the part of the option's value before
  the ``+``. No other backend Dockerfile passes the option: every other
  version of every image is compared as text.

No version of any package is pinned here: a refresh changes the lists and
their record, and nothing in this file. Text-only, no docker and no pip.
Runs under ``--noconftest``.

Run (finite, non-watch):
    python3 -m pytest test/backend-test/build_save_pkgs/test_pip_constraints_variants.py \
        -p no:cacheprovider --noconftest -v
"""
import hashlib
import os
import re
import shutil

import pytest

from _pip_constraints_support import (
    BACKEND,
    CHECK_SCRIPT,
    DAY,
    DAY_OPTION,
    MCP_VENV,
    RAINIER_VENV,
    RAINIER_VENV_BIN,
    VARIABLE,
    VARIANTS,
    check_command_words,
    header_names,
    instructions,
    list_lines,
    lists_of,
    other_build_problems,
    pip_steps,
    read_dockerfile,
    required_list_of,
    violations_of,
    vllm_layer_run,
)
from _save_support import REPO_ROOT

NAMES = sorted(VARIANTS)
#: The images whose vLLM layer a script builds: they have three lists for
#: their interpreter.
WITH_A_VLLM_SCRIPT = [name for name in NAMES if VARIANTS[name].vllm_script]
#: The images whose Dockerfile also builds an image that the lists do not
#: describe, and the images whose Dockerfile builds nothing else.
WITH_ANOTHER_BUILD = [name for name in NAMES if VARIANTS[name].only_where]
WITHOUT_ANOTHER_BUILD = [name for name in NAMES if not VARIANTS[name].only_where]
ENTRY = re.compile(r"([a-z0-9]+(?:-[a-z0-9]+)*)==([A-Za-z0-9][A-Za-z0-9.!+_-]*)")
RECORD_LINE = re.compile(r"([0-9a-f]{64})  (\S+)")
RECORDS_REL = os.path.join("test", "backend-test", "build_save_pkgs", "baselines")
LISTS_TOP_REL = os.path.join("src", "backend", "pip_constraints")
#: The variable with a list, as it stands in front of a command.
NAMED = re.compile(r"%s=(\S+) " % VARIABLE)
DPKG_CHECK_SCRIPT = "check_dpkg_packages.py"

#: What the scanner has to find in each Dockerfile, so that a scanner that
#: reads nothing does not pass: the end of a command, and which list of the
#: image the command names (a field of its ``Variant``).
STEPS = {
    "jp5": (
        ("python3 get-pip.py", "final"),
        ("pip install --no-cache-dir -r ./requirements.txt", "final"),
        ("pip install --no-cache-dir -r ./model_conversion_requirements.txt", "final"),
        ("/install_onnxruntime_gpu.sh", "final"),
        ("pip install --no-cache-dir ${VLLM_SPEC}", "final"),
        ("/install_edgemlsdk.sh", "final"),
    ),
    "jp7": (
        ("python3 get-pip.py --ignore-installed", "before_vllm"),
        ("pip install --no-cache-dir -r ./requirements.txt", "before_vllm"),
        ("pip install --no-cache-dir -r ./model_conversion_requirements.txt", "before_vllm"),
        ("/install_onnxruntime_gpu.sh", "before_vllm"),
        ("${TORCH_SPEC} ${TORCHVISION_SPEC} ${TORCHAUDIO_SPEC} ${TRITON_SPEC}", "before_vllm"),
        ("/install_vllm_gpu.sh", "vllm_layer"),
        ("pip install --no-cache-dir meson ninja", "final"),
        ("pip install --no-cache-dir py-spy", "final"),
        ("/engine-native.lock", "rainier_venv"),
        ("/engine-pypi.lock", "rainier_venv"),
        ("/install_edgemlsdk.sh", "final"),
    ),
    "amd64": (
        ("pip install --no-cache-dir --only-binary :all: awscrt==0.36.1", "final"),
        ("/prereqs_install.sh", "final"),
        ("pip install --no-cache-dir -r ./model_conversion_requirements.txt", "final"),
        ("pip install --no-cache-dir ${ONNXRUNTIME_SPEC}", "final"),
        ("/install_edgemlsdk.sh", "final"),
    ),
    "amd64nvidia": (
        ("pip install --no-cache-dir --only-binary :all: awscrt==0.36.1", "final"),
        ("/prereqs_install.sh", "final"),
        ("pip install --no-cache-dir -r ./model_conversion_requirements.txt", "final"),
        ("pip install --no-cache-dir ${ONNXRUNTIME_GPU_SPEC}", "final"),
        ("pip install --no-cache-dir ${ONNXRUNTIME_SPEC}", "final"),
        ("/install_edgemlsdk.sh", "final"),
    ),
}


def read(variant):
    return read_dockerfile(VARIANTS[variant].dockerfile_rel)


def in_image(variant, name):
    """The path of the list ``name`` in the image."""
    return "%s/%s" % (VARIANTS[variant].image_lists, name)


def copy_line(variant):
    return "COPY pip_constraints/%s ./pip_constraints/%s\n" % (variant, variant)


def changed(variant, old, new):
    """The Dockerfile's text with the one occurrence of ``old`` replaced by ``new``."""
    text = read(variant)
    assert text.count(old) == 1, "%r is in %s %d times, not once" % (
        old, VARIANTS[variant].dockerfile_rel, text.count(old))
    return text.replace(old, new)


def new_violations(variant, text, **kwargs):
    """The violations of ``text`` that the Dockerfile as it is does not have. A
    pip command without its list in the Dockerfile itself then fails
    ``test_the_dockerfile_has_no_violation``, which names it, and not every
    test that changes a copy of the Dockerfile as well."""
    def without_line(violation):
        return re.sub(r"^line \d+: ", "", violation)

    known = {
        without_line(violation)
        for violation in violations_of(VARIANTS[variant], read(variant), **kwargs)}
    return [
        violation for violation in violations_of(VARIANTS[variant], text, **kwargs)
        if without_line(violation) not in known]


def one_violation(variant, text, *parts, **kwargs):
    """``text`` has exactly one new violation, and it holds every one of ``parts``."""
    found = new_violations(variant, text, **kwargs)
    assert len(found) == 1, found
    for part in parts:
        assert part in found[0], (part, found[0])


def named_lists(text):
    """Where the variable stands with a list in ``text``, outside the comment
    lines: the matches of ``NAMED``, in the file's order."""
    found, offset = [], 0
    for line in text.split("\n"):
        if not line.lstrip().startswith("#"):
            found.extend(
                (offset + match.start(), offset + match.end(), match.group(1))
                for match in NAMED.finditer(line))
        offset += len(line) + 1
    return found


def steps_with_their_list(variant, text):
    """``[(step, the list it has to name, the words for where it stands)]`` for
    every pip step but the venv's, in the file's order."""
    steps = pip_steps(text)
    layer_run = vllm_layer_run(VARIANTS[variant], steps)
    wanted = [(step,) + required_list_of(VARIANTS[variant], step, layer_run) for step in steps]
    return [item for item in wanted if item[1] is not None]


def command_text(step, named=None):
    """The step's command as a violation quotes it: without the variable, or
    with the variable naming ``named``."""
    assignments = [
        (name, named if name == VARIABLE else value)
        for name, value in step.assignments
        if name != VARIABLE or named is not None
    ]
    return " ".join(["%s=%s" % pair for pair in assignments] + step.words)


@pytest.mark.parametrize("variant", NAMES)
class TestEveryPipStepNamesItsList:
    def test_the_dockerfile_has_no_violation(self, variant):
        found = violations_of(VARIANTS[variant], read(variant))
        assert not found, "%s: a pip command does not install under its list:\n  %s" % (
            VARIANTS[variant].dockerfile_rel, "\n  ".join(found))

    def test_the_scanner_finds_the_steps_that_are_there(self, variant):
        """Guards against a scanner that reads nothing and therefore reports nothing."""
        steps = pip_steps(read(variant))
        for ending, which in STEPS[variant]:
            hits = [step for step in steps if step.text.endswith(ending)]
            assert len(hits) == 1, (ending, [step.text for step in steps])
            assert hits[0].constraint == in_image(variant, getattr(VARIANTS[variant], which)), (
                hits[0])
        assert len([step for step in steps if step.interpreter == MCP_VENV]) == 1
        # The engine's venv installs from two locks, in an image that holds it.
        assert len([step for step in steps if step.interpreter == RAINIER_VENV]) == (
            2 if VARIANTS[variant].rainier_venv else 0)
        assert not any("install_aravis.sh" in step.text for step in steps), (
            "install_aravis.sh holds no pip call and is not a pip step")
        # Each list is used: the rule that chooses a list has a step on every side of it.
        layer_run = vllm_layer_run(VARIANTS[variant], steps)
        wanted = {required_list_of(VARIANTS[variant], step, layer_run)[0] for step in steps}
        assert wanted == set(lists_of(VARIANTS[variant])) | {None}, wanted

    def test_the_scanner_finds_as_many_pip_installs_as_the_text_holds(self, variant):
        """An independent count: the words ``pip install`` in the instructions'
        joined text against the pip installs that the scanner returns."""
        text = read(variant)
        in_text = sum(
            len(re.findall(r"\bpip3? install\b", instruction.body))
            for instruction in instructions(text)
            if instruction.keyword == "RUN"
        )
        found = [step for step in pip_steps(text) if "install" in step.words and "pip" in " ".join(
            os.path.basename(word) for word in step.words)]
        assert in_text == len(found) > 0, (in_text, [step.text for step in found])

    def test_the_venv_installs_from_its_own_lock(self, variant):
        venv = [step for step in pip_steps(read(variant)) if step.interpreter == MCP_VENV]
        assert len(venv) == 1, venv
        assert venv[0].constraint is None, venv[0]
        assert "-r ./mcp_edge/requirements.lock.txt" in venv[0].text, venv[0]

    def test_the_variable_stands_in_front_of_pip_steps_and_nowhere_else(self, variant):
        """Each place where the Dockerfile names a list is a pip step. A list
        named in front of another command would hold nothing."""
        text = read(variant)
        named = [name for _, _, name in named_lists(text)]
        on_steps = [step.constraint for step in pip_steps(text) if step.constraint is not None]
        assert named == on_steps and named, (named, on_steps)


@pytest.mark.parametrize("variant", NAMES)
class TestAChangedDockerfileIsReported:
    def test_each_pip_command_is_reported_when_its_list_is_taken_away(self, variant):
        """One copy of the Dockerfile for each of its pip commands, with the
        variable taken off that command and nothing else changed."""
        text = read(variant)
        places = named_lists(text)
        wanted = steps_with_their_list(variant, text)
        assert len(places) == len(wanted) > 0, (len(places), len(wanted))
        for (start, end, _), (step, want, stage) in zip(places, wanted):
            found = new_violations(variant, text[:start] + text[end:])
            assert len(found) == 1, (step.text, found)
            for part in (
                "`%s` installs a Python package%s and names no list" % (command_text(step), stage),
                "put %s=%s in front of the command" % (VARIABLE, in_image(variant, want)),
            ):
                assert part in found[0], (part, found[0])

    def test_each_pip_command_is_reported_when_it_names_another_list(self, variant):
        """One copy of the Dockerfile for each pip command and each other list:
        another list of this image, the list of another image, and the right
        list by a path that is not its path in the image."""
        text = read(variant)
        places = named_lists(text)
        wanted = steps_with_their_list(variant, text)
        assert len(places) == len(wanted) > 0, (len(places), len(wanted))
        for (start, end, _), (step, want, stage) in zip(places, wanted):
            others = [in_image(variant, name) for name in lists_of(VARIANTS[variant]) if name != want]
            others.append("/pip_constraints/jp6/requirements-py311.txt")
            others.append("pip_constraints/%s/%s" % (variant, want))
            for other in others:
                mutated = "%s%s=%s %s" % (text[:start], VARIABLE, other, text[end:])
                found = new_violations(variant, mutated)
                assert len(found) == 1, (step.text, other, found)
                for part in (
                    "`%s`" % command_text(step, named=other),
                    "names %s, but a pip command%s takes %s" % (
                        other, stage, in_image(variant, want)),
                ):
                    assert part in found[0], (part, found[0])

    @pytest.mark.parametrize("where", ["after the copy of the lists", "at the end of the file"])
    def test_a_pip_step_added_without_a_list(self, variant, where):
        text = read(variant)
        added = "RUN python3 -m pip install --no-cache-dir example-package\n"
        if where == "at the end of the file":
            mutated = text + ("" if text.endswith("\n") else "\n") + added
            want = VARIANTS[variant].final
        else:
            mutated = changed(variant, copy_line(variant), copy_line(variant) + added)
            want = lists_of(VARIANTS[variant])[0]
        one_violation(
            variant, mutated, "`python3 -m pip install --no-cache-dir example-package`",
            "names no list", "put %s=%s in front of the command" % (
                VARIABLE, in_image(variant, want)))
        # With its list the same step passes.
        with_list = mutated.replace(
            added, "RUN %s=%s %s" % (VARIABLE, in_image(variant, want), added[len("RUN "):]))
        assert new_violations(variant, with_list) == []

    def test_a_pip_step_added_inside_an_existing_run(self, variant):
        text = changed(
            variant,
            "/opt/dda/mcp-venv/bin/python -c \"import mcp, mcp.server; print('mcp venv OK')\"",
            "pip3 install example-package")
        one_violation(variant, text, "`pip3 install example-package`", "names no list")

    @pytest.mark.parametrize("wrapper", ["env A=b ", "exec ", "sh -c '", 'bash -lc "'])
    def test_a_pip_step_behind_a_wrapper_is_found(self, variant, wrapper):
        closing = wrapper[-1] if wrapper[-1] in "'\"" else ""
        text = changed(
            variant, copy_line(variant),
            copy_line(variant) + "RUN %spip install example-package%s\n" % (wrapper, closing))
        one_violation(variant, text, "pip install example-package`", "names no list")

    def test_the_variable_on_the_venv_install(self, variant):
        final = "%s=%s" % (VARIABLE, in_image(variant, VARIANTS[variant].final))
        text = changed(
            variant, "/opt/dda/mcp-venv/bin/pip install",
            "%s /opt/dda/mcp-venv/bin/pip install" % final)
        one_violation(
            variant, text, "/opt/dda/mcp-venv/bin/pip install", "keeps its own lock",
            "take %s off the command" % VARIABLE)

    @pytest.mark.parametrize(
        "form", ["ENV %s=%s", "ENV %s %s", "ENV DEBIAN_FRONTEND=noninteractive %s=%s", "ARG %s=%s"])
    def test_the_variable_set_for_every_later_step(self, variant, form):
        line = form % (VARIABLE, in_image(variant, VARIANTS[variant].final))
        one_violation(
            variant, changed(variant, copy_line(variant), copy_line(variant) + line + "\n"),
            "`%s`" % line, "every later pip")

    def test_the_variable_declared_as_a_build_argument(self, variant):
        line = "ARG %s" % VARIABLE
        one_violation(
            variant, changed(variant, copy_line(variant), copy_line(variant) + line + "\n"),
            "`%s`" % line, "every later pip")

    def test_a_new_script_with_a_pip_call_run_without_a_list(self, variant, tmp_path):
        context = tmp_path / "backend"
        shutil.copytree(
            os.path.join(BACKEND, "edge_ml1_p_camera_management"),
            str(context / "edge_ml1_p_camera_management"))
        (context / "edge_ml1_p_camera_management" / "install_example.sh").write_text(
            "#!/bin/bash\nset -e\n# pip install in a comment does not count\n"
            '"${PYBIN:-python3}" -m pip install --no-cache-dir example-package\n',
            encoding="utf-8")
        (context / "edge_ml1_p_camera_management" / "no_pip.sh").write_text(
            "#!/bin/bash\n# pip install only in a comment\necho done\n", encoding="utf-8")
        text = read(variant)
        added = (
            "RUN ./edge_ml1_p_camera_management/no_pip.sh\n"
            "RUN bash ./edge_ml1_p_camera_management/install_example.sh\n")
        mutated = text + ("" if text.endswith("\n") else "\n") + added
        final = "%s=%s" % (VARIABLE, in_image(variant, VARIANTS[variant].final))
        one_violation(
            variant, mutated, "`bash ./edge_ml1_p_camera_management/install_example.sh`",
            "names no list", "put %s in front of the command" % final, context=str(context))
        with_list = mutated.replace("RUN bash", "RUN %s bash" % final)
        assert new_violations(variant, with_list, context=str(context)) == []

    def test_a_here_document_is_reported_because_its_body_is_not_read(self, variant):
        text = changed(
            variant, copy_line(variant),
            copy_line(variant) + "RUN <<EOF\npip install example-package\nEOF\n")
        found = new_violations(variant, text)
        assert found and all("is not an instruction that this test reads" in v for v in found)
        assert any("`PIP install example-package`" in violation for violation in found), found


@pytest.mark.parametrize("variant", NAMES)
class TestTheLists:
    def test_the_directory_holds_the_lists_that_the_dockerfile_names_and_nothing_else(
            self, variant):
        named = {os.path.basename(name) for _, _, name in named_lists(read(variant))}
        assert named == set(lists_of(VARIANTS[variant])), named
        assert set(os.listdir(os.path.join(REPO_ROOT, VARIANTS[variant].lists_rel))) == named

    def test_every_line_is_a_comment_or_one_package_with_its_version(self, variant):
        for name in lists_of(VARIANTS[variant]):
            path = os.path.join(REPO_ROOT, VARIANTS[variant].lists_rel, name)
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            assert text.endswith("\n") and "\r" not in text and "\t" not in text, name
            lines = text.splitlines()
            assert lines[0].startswith("# "), "%s starts with a comment that says what it is" % name
            names = []
            for number, line in enumerate(lines, start=1):
                if not line or line.startswith("#"):
                    continue
                match = ENTRY.fullmatch(line)
                assert match, (
                    "%s, line %d: %r is not `name==version` with the name in lower case and "
                    "hyphens. A range, a marker or an option would leave a version open, and "
                    "check_pip_constraints.py refuses the list" % (name, number, line))
                names.append(match.group(1))
            assert names, "%s names no package" % name
            assert len(names) == len(set(names)), "%s names a package twice: %s" % (
                name, sorted(n for n in set(names) if names.count(n) > 1))
            assert names == sorted(names), "%s is not sorted by name" % name
            assert names == [
                line.partition("==")[0] for line in list_lines(name, VARIANTS[variant].lists_rel)]

    def test_no_list_differs_from_its_record(self, variant):
        """The record holds the sha256 of each list. A change of a list that
        leaves the record as it is, or of the record alone, fails here. A
        missing record fails too: this test never writes it."""
        lists_dir = VARIANTS[variant].lists_rel.replace(os.sep, "/")
        record = VARIANTS[variant].record_rel.replace(os.sep, "/")
        how = (
            "\nThe lists say what the image holds. A list changes together with a build of the "
            "image and a check on a device, and the commit that changes it writes the record "
            "anew, from the repository root:\n  sha256sum %s/* > %s\n"
            "A pull request that changes a list and not the record, as Dependabot's do, is a "
            "notice and not a change to merge (README.md, section 4.8; "
            ".kiro/steering/builds.md)." % (lists_dir, record))
        path = os.path.join(REPO_ROOT, VARIANTS[variant].record_rel)
        assert os.path.isfile(path), "%s, the record of the lists, is missing.%s" % (record, how)
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
        recorded = {}
        for number, line in enumerate(lines, start=1):
            match = RECORD_LINE.fullmatch(line)
            assert match and match.group(2) not in recorded, (
                "%s, line %d: %r is not a line as `sha256sum` writes it (64 hexadecimal digits, "
                "two spaces, a path), or names a path a second time.%s" % (
                    record, number, line, how))
            recorded[match.group(2)] = match.group(1)
        current = {}
        directory = os.path.join(REPO_ROOT, VARIANTS[variant].lists_rel)
        for name in sorted(os.listdir(directory)):
            if os.path.isfile(os.path.join(directory, name)):
                with open(os.path.join(directory, name), "rb") as handle:
                    current["%s/%s" % (lists_dir, name)] = hashlib.sha256(handle.read()).hexdigest()
        differences = []
        for listed in sorted(set(recorded) | set(current)):
            if listed not in recorded:
                differences.append("%s has no line in the record" % listed)
            elif listed not in current:
                differences.append("the record names %s, which is not there" % listed)
            elif recorded[listed] != current[listed]:
                differences.append("%s has the sha256 %s, and the record holds %s" % (
                    listed, current[listed], recorded[listed]))
        assert not differences, "%s does not agree with the lists:\n  %s%s" % (
            record, "\n  ".join(differences), how)

    def test_the_list_of_the_finished_image_has_a_name_that_dependabot_reads(self, variant):
        """The list of the Rainier-VL engine's venv is held to such a name as
        well: it says what a finished environment holds."""
        finished = [VARIANTS[variant].final]
        if VARIANTS[variant].rainier_venv:
            finished.append(VARIANTS[variant].rainier_venv)
        for name in finished:
            assert re.fullmatch(r"requirements[A-Za-z0-9._-]*\.txt", name), (
                "%s: the list that says what the finished image holds, and the list that says "
                "what the finished venv of the Rainier-VL engine holds, are named "
                "requirements*.txt, because GitHub's dependency graph, and with it Dependabot, "
                "lists files of that name. Under another name nothing reports a pinned version "
                "that has a known vulnerability" % name)

    def test_a_list_for_steps_that_a_later_step_overrides_has_a_name_that_dependabot_skips(
            self, variant):
        # The list of the engine's venv is left out as the list of the
        # finished image is: no later step replaces a version of it.
        for name in lists_of(VARIANTS[variant]):
            if name in (VARIANTS[variant].final, VARIANTS[variant].rainier_venv):
                continue
            assert "requirements" not in name and not name.endswith((".txt", ".in")), (
                "%s: a list for steps whose packages a later step replaces must not be named "
                "so that GitHub's dependency graph or Dependabot reads it (no `requirements` in "
                "the name, no .txt or .in at its end). Every package it names is in %s as "
                "well, and the versions that only it holds are not in the finished image: its "
                "alerts would be doubles, or would name versions that the image does not ship"
                % (name, VARIANTS[variant].final))


class TestTheDirectories:
    def test_every_directory_of_lists_is_described_and_has_its_record(self):
        """A directory of lists that no test file describes would be held by
        nothing: its Dockerfile could drop a list unseen, and its lists could
        change without a record."""
        top = os.path.join(REPO_ROOT, LISTS_TOP_REL)
        directories = sorted(
            name for name in os.listdir(top) if os.path.isdir(os.path.join(top, name)))
        assert directories == sorted(NAMES + ["jp6"]), (
            "src/backend/pip_constraints holds %s. `jp6` has test_pip_constraints_jp6.py; every "
            "other directory is an entry of VARIANTS in _pip_constraints_support.py" % directories)
        assert sorted(os.listdir(top)) == directories, "the directory holds directories only"
        records = sorted(
            name for name in os.listdir(os.path.join(REPO_ROOT, RECORDS_REL))
            if name.startswith("src_backend_pip_constraints_"))
        assert records == ["src_backend_pip_constraints_%s.sha256.txt" % name for name in directories]


@pytest.mark.parametrize("variant", NAMES)
class TestTheBuildChecksTheImage:
    def test_no_workdir_moves_the_lists(self, variant):
        workdirs = [i for i in instructions(read(variant)) if i.keyword == "WORKDIR"]
        assert not workdirs, (
            "%s sets a WORKDIR: `%s` would no longer put the lists at %s, the path every pip "
            "command names" % (
                VARIANTS[variant].dockerfile_rel, copy_line(variant).strip(),
                VARIANTS[variant].image_lists))

    def test_the_lists_are_copied_before_the_first_pip_step(self, variant):
        text = read(variant)
        copies = [
            instruction.lineno
            for instruction in instructions(text)
            if instruction.keyword == "COPY"
            and instruction.body.split() == copy_line(variant).split()[1:]
        ]
        assert len(copies) == 1, copies
        first = min(step.lineno for step in pip_steps(text))
        assert copies[0] < first, "the lists are copied on line %d, after the pip step on %d" % (
            copies[0], first)

    def test_the_check_runs_after_the_last_pip_step_in_the_step_of_the_dpkg_check(self, variant):
        text = read(variant)
        checks = check_command_words(text)
        final = in_image(variant, VARIANTS[variant].final)
        venv_list = VARIANTS[variant].rainier_venv
        assert len(checks) == (2 if venv_list else 1), (
            "one command runs %s, with the list of the finished image, and in an image with the "
            "venv of the Rainier-VL engine a second runs it, with the venv's list: %s"
            % (CHECK_SCRIPT, checks))
        check_run, check_line, words = checks[0]
        assert words[0] in ("python${PYTHON_VERSION}", "python3.11"), words
        assert words[1:3] == [CHECK_SCRIPT, final], (
            "the check compares what pip installed for the image's interpreter with %s: %s"
            % (final, words))
        last = max(step.run for step in pip_steps(text))
        assert last < check_run, (
            "the check on line %d must stand after the last pip step: what a later step "
            "installs would not be compared" % check_line)
        body = [i for i in instructions(text) if i.lineno == check_line][0].body
        command = "%s || rc=1;" % " ".join(words[1:])
        assert body.startswith("rc=0;") and body.endswith("exit $rc") and command in body, (
            "the check RUN sets rc=0, lets each check set rc=1, and exits with rc at its end, "
            "so that one build reports every difference: %s" % body)
        assert body.count('echo "check_pip_constraints: skipped') == len(checks), (
            "a build whose switches change the set of packages skips each run of the check and "
            "says so")
        if venv_list:
            venv_run, _, venv_words = checks[1]
            assert venv_words == [
                RAINIER_VENV_BIN + "python", CHECK_SCRIPT, in_image(variant, venv_list)], (
                "the second check runs under the interpreter of the engine's venv, so that it "
                "compares what that venv holds, with the venv's list and no option: %s"
                % venv_words)
            assert venv_run == check_run, (
                "every check runs in one RUN, so that one build reports every difference")
            assert "%s || rc=1;" % " ".join(venv_words) in body, (
                "the venv's check sets rc=1 as the other checks do: %s" % body)
        assert DPKG_CHECK_SCRIPT in body, (
            "the check of the Python packages and the check of the system packages run in one "
            "RUN, so that one build reports every difference of both")
        script_copies = [
            instruction.lineno
            for instruction in instructions(text)
            if instruction.keyword == "COPY" and instruction.body.split() == [CHECK_SCRIPT, "./"]
        ]
        assert len(script_copies) == 1 and script_copies[0] < check_line, script_copies
        assert os.path.isfile(os.path.join(BACKEND, CHECK_SCRIPT))

    def test_the_check_leaves_out_the_day_of_a_build_only_for_a_package_that_the_build_compiles(
            self, variant):
        """Every version is compared as text, but for a package whose version
        holds the day of the image build. For that package the lists name the
        part of the version before the ``+``, which pip compares, and the
        check is told the whole version with the day marked."""
        _, _, words = check_command_words(read(variant))[0]
        options = words[3:]
        compiled = VARIANTS[variant].day_not_compared
        assert options[0::2] == [DAY_OPTION] * len(compiled) and len(options) == 2 * len(compiled), (
            "%s: the check takes %s once for each of %s and no other option: %s" % (
                VARIANTS[variant].dockerfile_rel, DAY_OPTION, list(compiled) or "no package", options))
        for name, value in zip(compiled, options[1::2]):
            given, _, version = value.partition("=")
            before_plus, _, label = version.partition("+")
            assert given == name and label.split(".").count("d" + DAY) == 1 and DAY not in before_plus, (
                "the value is %s=<its whole version>, with d%s as one part of the label after "
                "the `+`: %s" % (name, DAY, value))
            holding = 0
            for list_name in lists_of(VARIANTS[variant]):
                listed = dict(
                    line.partition("==")[::2]
                    for line in list_lines(list_name, VARIANTS[variant].lists_rel))
                if name in listed:
                    holding += 1
                    assert listed[name] == before_plus, (
                        "%s names %s==%s. pip refuses a wheel whose local label differs from a "
                        "listed one, and the label of this package holds the day of the build: "
                        "the list names the part before the `+`, %s, and the check's option "
                        "holds the rest" % (list_name, name, listed[name], before_plus))
            assert holding >= 1 and name in dict(
                line.partition("==")[::2]
                for line in list_lines(VARIANTS[variant].final, VARIANTS[variant].lists_rel))


class TestADockerfileThatAlsoBuildsAnImageWithoutLists:
    """``src/backend/Dockerfile`` builds the amd64 image, which its lists
    describe, and the generic arm64 component, which they do not."""

    @staticmethod
    def emptying_run(variant):
        """The text of the ``RUN`` that empties the lists, as the Dockerfile
        has it, with its line end."""
        text = read(variant)
        start = text.index("RUN if ! sh /apt_snapshot/use_apt_snapshot.sh")
        end = text.index("    fi\n", start) + len("    fi\n")
        assert "/pip_constraints/%s/*" % variant in text[start:end], text[start:end]
        return text[start:end]

    @pytest.mark.parametrize("variant", NAMES)
    def test_no_step_changes_a_list_but_in_a_build_that_the_lists_do_not_describe(self, variant):
        found = other_build_problems(VARIANTS[variant], read(variant))
        assert not found, "%s:\n  %s" % (VARIANTS[variant].dockerfile_rel, "\n  ".join(found))

    def test_the_dockerfile_of_the_amd64_image_is_the_one_that_builds_another_image(self):
        assert WITH_ANOTHER_BUILD == ["amd64"], WITH_ANOTHER_BUILD
        variant = VARIANTS["amd64"]
        assert os.path.isfile(os.path.join(BACKEND, variant.only_where.lstrip("/"))), (
            "%s is the image's copy of src/backend%s" % (variant.only_where, variant.only_where))

    @pytest.mark.parametrize("variant", WITHOUT_ANOTHER_BUILD)
    def test_a_step_that_writes_into_a_list_is_reported(self, variant):
        final = in_image(variant, VARIANTS[variant].final)
        added = 'RUN echo "example-package==1.0" >> %s\n' % final
        text = changed(variant, copy_line(variant), copy_line(variant) + added)
        found = other_build_problems(VARIANTS[variant], text)
        assert len(found) == 1 and ">> %s`" % final in found[0] and (
            "No step of this image's build changes a list" in found[0]), found

    @pytest.mark.parametrize("variant", WITH_ANOTHER_BUILD)
    def test_a_second_step_that_writes_into_a_list_is_reported(self, variant):
        final = in_image(variant, VARIANTS[variant].final)
        added = 'RUN echo "example-package==1.0" >> %s\n' % final
        text = changed(variant, copy_line(variant), copy_line(variant) + added)
        found = other_build_problems(VARIANTS[variant], text)
        assert len(found) == 1 and ">> %s`" % final in found[0] and (
            "is not the step that empties them" in found[0]), found

    @pytest.mark.parametrize("variant", WITH_ANOTHER_BUILD)
    def test_without_the_step_that_empties_the_lists(self, variant):
        text = changed(variant, self.emptying_run(variant), "")
        found = other_build_problems(VARIANTS[variant], text)
        assert len(found) == 1 and found[0].startswith("0 RUN instructions empty the lists"), found

    @pytest.mark.parametrize("variant", WITH_ANOTHER_BUILD)
    def test_the_step_that_empties_the_lists_after_the_first_pip_step(self, variant):
        emptying = self.emptying_run(variant)
        text = changed(variant, emptying, "")
        first = "RUN %s=%s python3 -m pip install" % (
            VARIABLE, in_image(variant, VARIANTS[variant].final))
        assert text.count(first) == 1, text.count(first)
        # after the whole instruction of the first pip step, which ends on its second line
        start = text.index(first)
        end = text.index("\n", text.index("\n", start) + 1) + 1
        assert text[start:end].count("\\\n") == 1, text[start:end]
        text = text[:end] + emptying + text[end:]
        found = other_build_problems(VARIANTS[variant], text)
        assert len(found) == 1 and "before the first pip step" in found[0], found

    @pytest.mark.parametrize("variant", WITH_ANOTHER_BUILD)
    def test_the_lists_emptied_in_the_build_that_they_describe(self, variant):
        """Without the ``!`` the step would empty the lists in the amd64
        build, which then held no version, and keep them in every other."""
        emptying = self.emptying_run(variant)
        text = changed(variant, emptying, emptying.replace("RUN if ! sh ", "RUN if sh ", 1))
        found = other_build_problems(VARIANTS[variant], text)
        assert len(found) == 2 and "is not the step that empties them" in found[0] and (
            found[1].startswith("0 RUN instructions empty the lists")), found

    @pytest.mark.parametrize("variant", WITH_ANOTHER_BUILD)
    def test_the_check_in_every_build(self, variant):
        """In a build that the lists do not describe they are empty: the
        check would report every package of the image and stop the build."""
        check = "python3.11 %s %s || rc=1;" % (
            CHECK_SCRIPT, in_image(variant, VARIANTS[variant].final))
        guard = "    if sh /apt_snapshot/use_apt_snapshot.sh %s applies; then \\\n        %s" % (
            VARIANTS[variant].only_where, check)
        text = changed(variant, guard, "    if true; then \\\n        %s" % check)
        found = other_build_problems(VARIANTS[variant], text)
        assert len(found) == 1 and "the check runs only in a build that the lists describe" in (
            found[0]), found


@pytest.mark.parametrize("variant", WITH_A_VLLM_SCRIPT)
class TestAnImageWhoseVllmLayerAScriptBuilds:
    def test_without_the_run_of_the_script_the_rule_has_no_anchor(self, variant):
        script = VARIANTS[variant].vllm_script
        text = changed(
            variant,
            "VLLM_VERSION=${VLLM_VERSION} ./edge_ml1_p_camera_management/%s" % script,
            "echo no build")
        one_violation(variant, text, "no RUN runs %s" % script)

    def test_the_steps_before_the_vllm_layer_install_nothing_that_the_image_does_not_list(
            self, variant):
        rel = VARIANTS[variant].lists_rel
        final = {line.partition("==")[0] for line in list_lines(VARIANTS[variant].final, rel)}
        before = {
            line.partition("==")[0] for line in list_lines(VARIANTS[variant].before_vllm, rel)}
        assert before <= final, (
            "%s names %s, which %s does not: a package that a step before the vLLM layer "
            "installs is in the finished image, so the check at the end of the build would "
            "report it" % (
                VARIANTS[variant].before_vllm, sorted(before - final), VARIANTS[variant].final))

    @pytest.mark.parametrize("which", ["before_vllm", "vllm_layer"])
    def test_a_list_differs_from_the_finished_image_only_in_the_packages_that_its_header_names(
            self, variant, which):
        """A package that an earlier step installs stays in the image at that
        version, unless the vLLM layer or a later step replaces it. The
        header of a list names the packages that are replaced after its
        steps. Every other package has one version in both lists, and each
        named one has two."""
        rel = VARIANTS[variant].lists_rel
        name = getattr(VARIANTS[variant], which)
        final_name = VARIANTS[variant].final
        mine = dict(line.partition("==")[::2] for line in list_lines(name, rel))
        final = dict(line.partition("==")[::2] for line in list_lines(final_name, rel))
        named = header_names(name, rel)
        assert named and len(named) == len(set(named)) and set(named) <= set(mine), (
            "the header of %s names, on indented comment lines, the packages that it holds at "
            "another version than %s. Read there: %s. Each has to be a package of the list, "
            "named once" % (name, final_name, named))
        unnamed = [
            "%s (%s and %s)" % (package, version, final[package])
            for package, version in sorted(mine.items())
            if package in final and final[package] != version and package not in named
        ]
        assert not unnamed, (
            "%s and %s hold a package at two versions: %s. The steps of the first install "
            "that version, and the check at the end of the build compares the image with the "
            "second. Change the line in both lists (README.md, section 4.8). Only a package "
            "that the vLLM layer or a later step replaces has two versions, and the header of "
            "%s names it" % (name, final_name, ", ".join(unnamed), name))
        equal = sorted(package for package in named if final.get(package) == mine[package])
        assert not equal, (
            "the header of %s names %s among the packages that it holds at another version "
            "than %s, but both lists hold the same version. Take the name out of the header"
            % (name, ", ".join(equal), final_name))

    def test_the_list_of_the_vllm_layer_names_the_packages_of_the_finished_image(self, variant):
        """The vLLM layer's list is the list of the finished image with the
        lines that its header names changed: the layer installs the wheel
        with everything that the wheel needs."""
        rel = VARIANTS[variant].lists_rel
        layer = [line.partition("==")[0] for line in list_lines(VARIANTS[variant].vllm_layer, rel)]
        final = [line.partition("==")[0] for line in list_lines(VARIANTS[variant].final, rel)]
        assert layer == final, sorted(set(layer) ^ set(final))


class TestTheOptionOfTheCheck:
    def test_the_jetpack_6_check_compares_every_version_as_text(self):
        """Dockerfile.jp6 installs a wheel of vLLM that an index serves, with
        a version that no build changes. Its three checks take no option: one
        for each of the image's two interpreters, and one for the venv of the
        Rainier-VL engine, whose packages come from hash locks."""
        checks = check_command_words(read_dockerfile())
        assert len(checks) == 3, checks
        for _, _, words in checks:
            assert len(words) == 3 and DAY_OPTION not in words, words

    def test_no_other_backend_dockerfile_passes_the_option(self):
        expected = {
            os.path.basename(variant.dockerfile_rel): len(variant.day_not_compared)
            for variant in VARIANTS.values()
        }
        found = {}
        for name in sorted(os.listdir(BACKEND)):
            if not name.startswith("Dockerfile"):
                continue
            with open(os.path.join(BACKEND, name), encoding="utf-8") as handle:
                lines = [line for line in handle.read().split("\n") if not line.lstrip().startswith("#")]
            found[name] = sum(line.count(DAY_OPTION) for line in lines)
        assert len(found) >= 5 and found == {name: expected.get(name, 0) for name in found}, (
            "%s stands in a Dockerfile only for the packages that its image build compiles "
            "(a Variant's day_not_compared): %s" % (DAY_OPTION, found))
