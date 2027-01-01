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
"""Static pins for the pinned Python packages of the JetPack 6 backend image
(``src/backend/Dockerfile.jp6``, ``src/backend/pip_constraints/jp6``;
README.md, section 4.8).

Four lists fix the version of every Python package that pip installs for the
image's two interpreters and for the virtual environment of the Rainier-VL
engine. A list holds a version only when pip is given the
list, so every pip command of the Dockerfile names one, with
``PIP_CONSTRAINT`` in front of the command. A pip command without a list
installs whatever is newest on the day of the build, which is how an image
came to hold other versions than the image before it with no change to a
Dockerfile or a requirements file.

What is pinned:

* every command of ``Dockerfile.jp6`` that installs a Python package names
  its list: ``requirements-py311.txt`` for the 3.11 tooling interpreter,
  ``py310-before-vllm.constraints`` for the DDA interpreter before the vLLM
  layer and ``requirements-py310.txt`` from that layer on. The install
  scripts that hold pip calls count as such commands. A command of the
  Rainier-VL engine's venv (``/opt/dda/rainier/venv/bin/``) is a command of
  an interpreter of its own: it names
  ``requirements-rainier-engine-py310.txt`` and no other. The
  Edge_MCP_Server venv's install is the one exception: it keeps its own lock
  and must not carry the variable. No ``ENV`` or ``ARG`` sets the variable;
* a changed Dockerfile is reported with the command: a pip step without a
  list, with another interpreter's list, with the list of the other side of
  the vLLM layer, a new script with a pip call, the variable on the
  Edge_MCP_Server venv's command, a command of the engine's venv without its
  list or with another;
* the form of the lists: comment lines and ``name==version`` lines only,
  normalized names, no name twice, sorted, and nothing in the directory but
  the lists that the Dockerfile names;
* the names of the lists. GitHub's dependency graph, and with it Dependabot,
  lists files named ``requirements*.txt``. The two lists that say what the
  finished image holds carry such a name, and so does the list that says
  what the engine's venv holds, so that an alert can name a pinned version
  that has a known vulnerability. The list for the steps before the
  vLLM layer must not: every package it names is in ``requirements-py310.txt``
  as well, and ten of its versions are replaced before the image is finished,
  so its alerts would be doubles or would name versions that the image does
  not ship;
* the two Python 3.10 lists hold a package at one version. The exceptions are
  the packages that the header of ``py310-before-vllm.constraints`` names,
  and each of those is held at two;
* each list has the sha256 that its record holds,
  ``baselines/src_backend_pip_constraints_jp6.sha256.txt``. A list changes
  together with a build of the image, in a commit that also writes the
  record. A pull request that changes one line of a list and nothing else,
  as Dependabot's do, fails here, so that its checks do not pass and nobody
  merges it unseen;
* the lists are copied before the first pip step, and after the last one a
  ``RUN`` runs ``check_pip_constraints.py`` for each interpreter with its
  list, and under the interpreter of the engine's venv with that venv's
  list, which stops the image build when the image holds anything else.

No version of any package is pinned here: a refresh changes the lists and
their record, and nothing in this file. Text-only, no docker and no pip.
Runs under ``--noconftest``.

Run (finite, non-watch):
    python3 -m pytest test/backend-test/build_save_pkgs/test_pip_constraints_jp6.py \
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
    DOCKERFILE_REL,
    IMAGE_LISTS,
    LIST_PY310,
    LIST_PY310_BEFORE_VLLM,
    LIST_PY311,
    LIST_RAINIER_ENGINE_PY310,
    LISTS_RECORD_REL,
    LISTS_REL,
    MCP_VENV,
    PY310,
    PY311,
    RAINIER_VENV,
    RAINIER_VENV_BIN,
    VARIABLE,
    check_commands,
    header_names,
    instructions,
    list_lines,
    pip_steps,
    read_dockerfile,
    required_list,
    violations,
    vllm_run,
)
from _save_support import REPO_ROOT

LISTS = (LIST_PY310_BEFORE_VLLM, LIST_PY310, LIST_PY311, LIST_RAINIER_ENGINE_PY310)
BEFORE_VLLM = "%s=%s/%s" % (VARIABLE, IMAGE_LISTS, LIST_PY310_BEFORE_VLLM)
FINAL_310 = "%s=%s/%s" % (VARIABLE, IMAGE_LISTS, LIST_PY310)
FINAL_311 = "%s=%s/%s" % (VARIABLE, IMAGE_LISTS, LIST_PY311)
ENGINE_VENV = "%s=%s/%s" % (VARIABLE, IMAGE_LISTS, LIST_RAINIER_ENGINE_PY310)
#: The two locks from which the pip commands of the engine's venv install,
#: in the order of the commands.
ENGINE_LOCKS = ("engine-native.lock", "engine-pypi.lock")
ENTRY = re.compile(r"([a-z0-9]+(?:-[a-z0-9]+)*)==([A-Za-z0-9][A-Za-z0-9.!+_-]*)")
# The paths of the record are written with a slash, as `sha256sum` prints them
# when it is run from the repository root.
LISTS_DIR = LISTS_REL.replace(os.sep, "/")
RECORD = LISTS_RECORD_REL.replace(os.sep, "/")
RECORD_LINE = re.compile(r"([0-9a-f]{64})  (\S+)")
RECORD_COMMAND = "sha256sum %s/* > %s" % (LISTS_DIR, RECORD)


def changed(old, new):
    """The Dockerfile's text with the one occurrence of ``old`` replaced by ``new``."""
    text = read_dockerfile()
    assert text.count(old) == 1, "%r is in %s %d times, not once" % (
        old, DOCKERFILE_REL, text.count(old))
    return text.replace(old, new)


def engine_venv_command_changed(lock, old, new):
    """The Dockerfile's text with ``old`` replaced by ``new`` in the pip
    command of the engine's venv that installs ``lock``: the text from the
    variable in front of that command to the lock at its end."""
    text = read_dockerfile()
    the_lock = '"$build/%s"' % lock
    assert text.count(the_lock) == 1, "%r is in %s %d times, not once" % (
        the_lock, DOCKERFILE_REL, text.count(the_lock))
    end = text.index(the_lock)
    start = text.rindex(VARIABLE + "=", 0, end)
    command = text[start:end]
    assert RAINIER_VENV_BIN + "pip install" in command and command.count(old) == 1, command
    return text[:start] + command.replace(old, new) + text[end:]


def new_violations(text, **kwargs):
    """The violations of ``text`` that the Dockerfile as it is does not have. A
    pip command without its list in the Dockerfile itself then fails
    ``test_the_dockerfile_has_no_violation``, which names it, and not every
    test that changes a copy of the Dockerfile as well."""
    def without_line(violation):
        return re.sub(r"^line \d+: ", "", violation)

    known = {without_line(violation) for violation in violations(read_dockerfile(), **kwargs)}
    return [v for v in violations(text, **kwargs) if without_line(v) not in known]


def one_violation(text, *parts, **kwargs):
    """``text`` has exactly one new violation, and it holds every one of ``parts``."""
    found = new_violations(text, **kwargs)
    assert len(found) == 1, found
    for part in parts:
        assert part in found[0], (part, found[0])


class TestEveryPipStepNamesItsList:
    def test_the_dockerfile_has_no_violation(self):
        found = violations(read_dockerfile())
        assert not found, "%s: a pip command does not install under its list:\n  %s" % (
            DOCKERFILE_REL, "\n  ".join(found))

    def test_the_scanner_finds_the_steps_that_are_there(self):
        """Guards against a scanner that reads nothing and therefore reports nothing."""
        steps = pip_steps(read_dockerfile())
        by_interpreter = {
            name: [step for step in steps if step.interpreter == name]
            for name in (PY310, PY311, MCP_VENV, RAINIER_VENV)
        }
        get_pip = [step for step in steps if step.words[-1] == "get-pip.py"]
        assert [(step.interpreter, step.constraint) for step in get_pip] == [
            (PY311, "%s/%s" % (IMAGE_LISTS, LIST_PY311)),
            (PY310, "%s/%s" % (IMAGE_LISTS, LIST_PY310_BEFORE_VLLM)),
        ], get_pip
        for ending, interpreter, name in (
            ("-r ./requirements.txt", PY310, LIST_PY310_BEFORE_VLLM),
            ("-r ./model_conversion_requirements.txt", PY310, LIST_PY310_BEFORE_VLLM),
            ("/install_onnxruntime_gpu.sh", PY311, LIST_PY311),
            ("/install_edgemlsdk.sh", PY310, LIST_PY310),
            ("/" + ENGINE_LOCKS[0], RAINIER_VENV, LIST_RAINIER_ENGINE_PY310),
            ("/" + ENGINE_LOCKS[1], RAINIER_VENV, LIST_RAINIER_ENGINE_PY310),
        ):
            hits = [step for step in by_interpreter[interpreter] if step.text.endswith(ending)]
            assert len(hits) == 1, (ending, steps)
            assert hits[0].constraint == "%s/%s" % (IMAGE_LISTS, name), hits[0]
        vllm = [step for step in steps if step.installs_vllm]
        assert len(vllm) == 1 and vllm[0].interpreter == PY310, vllm
        assert vllm[0].constraint == "%s/%s" % (IMAGE_LISTS, LIST_PY310), vllm[0]
        assert len(by_interpreter[MCP_VENV]) == 1, by_interpreter[MCP_VENV]
        assert len(by_interpreter[RAINIER_VENV]) == len(ENGINE_LOCKS), by_interpreter[RAINIER_VENV]
        assert not any("install_aravis.sh" in step.text for step in steps), (
            "install_aravis.sh holds no pip call and is not a pip step")
        # Each list is used on both sides of the rule that chooses it.
        first_vllm_run = vllm_run(steps)
        assert {required_list(step, first_vllm_run) for step in steps} == set(LISTS) | {None}

    def test_the_scanner_finds_as_many_pip_installs_as_the_text_holds(self):
        """An independent count: the words ``pip install`` in the instructions'
        joined text against the pip installs that the scanner returns."""
        text = read_dockerfile()
        in_text = sum(
            len(re.findall(r"\bpip3? install\b", instruction.body))
            for instruction in instructions(text)
            if instruction.keyword == "RUN"
        )
        found = [step for step in pip_steps(text) if "install" in step.words and "pip" in " ".join(
            os.path.basename(word) for word in step.words)]
        assert in_text == len(found) > 0, (in_text, [step.text for step in found])

    def test_the_venv_installs_from_its_own_lock(self):
        venv = [step for step in pip_steps(read_dockerfile()) if step.interpreter == MCP_VENV]
        assert len(venv) == 1, venv
        assert venv[0].constraint is None, venv[0]
        assert "-r ./mcp_edge/requirements.lock.txt" in venv[0].text, venv[0]


class TestAChangedDockerfileIsReported:
    def test_a_pip_step_added_after_the_vllm_layer_without_a_list(self):
        anchor = "RUN %s pip install --no-cache-dir meson ninja\n" % FINAL_310
        text = changed(anchor, anchor + "RUN pip install --no-cache-dir example-package\n")
        one_violation(
            text, "`pip install --no-cache-dir example-package`", "names no list",
            "put %s in front of the command" % FINAL_310)

    def test_a_pip_step_added_before_the_vllm_layer_without_a_list(self):
        anchor = "RUN %s pip install --no-cache-dir psutil==5.9.5\n" % BEFORE_VLLM
        text = changed(anchor, anchor + "RUN python3 -m pip install example-package\n")
        one_violation(
            text, "`python3 -m pip install example-package`", "names no list",
            "put %s in front of the command" % BEFORE_VLLM)

    def test_a_python_311_pip_step_added_without_a_list(self):
        anchor = "RUN %s pip install --no-cache-dir psutil==5.9.5\n" % BEFORE_VLLM
        text = changed(anchor, anchor + "RUN python3.11 -m pip install example-package\n")
        one_violation(
            text, "`python3.11 -m pip install example-package`", "installs for Python 3.11",
            "put %s in front of the command" % FINAL_311)

    def test_a_pip_step_added_inside_an_existing_run(self):
        text = changed(
            "python3 -c \"import awscrt.mqtt, awscrt.eventstream; print('awscrt wheel OK')\"",
            "pip3 install example-package")
        one_violation(text, "`pip3 install example-package`", "names no list")

    @pytest.mark.parametrize("wrapper", ["env A=b ", "exec ", "sh -c '", 'bash -lc "'])
    def test_a_pip_step_behind_a_wrapper_is_found(self, wrapper):
        anchor = "RUN %s pip install --no-cache-dir meson ninja\n" % FINAL_310
        closing = wrapper[-1] if wrapper[-1] in "'\"" else ""
        text = changed(
            anchor, anchor + "RUN %spip install example-package%s\n" % (wrapper, closing))
        one_violation(text, "pip install example-package`", "names no list")

    def test_the_list_taken_off_a_script_that_installs(self):
        text = changed(
            "RUN %s DDA_PYTHON=python${PYTHON_VERSION} ./edge_ml1_p_camera_management/"
            "install_edgemlsdk.sh" % FINAL_310,
            "RUN DDA_PYTHON=python${PYTHON_VERSION} ./edge_ml1_p_camera_management/"
            "install_edgemlsdk.sh")
        one_violation(
            text, "./edge_ml1_p_camera_management/install_edgemlsdk.sh`", "names no list",
            "put %s in front of the command" % FINAL_310)

    def test_a_python_311_step_that_names_a_python_310_list(self):
        text = changed(
            "RUN %s python3.11 -m pip install --no-cache-dir numpy==1.24.3" % FINAL_311,
            "RUN %s python3.11 -m pip install --no-cache-dir numpy==1.24.3" % FINAL_310)
        one_violation(
            text, "python3.11 -m pip install --no-cache-dir numpy==1.24.3",
            "names %s/%s, but a pip command for Python 3.11 takes %s/%s"
            % (IMAGE_LISTS, LIST_PY310, IMAGE_LISTS, LIST_PY311))

    def test_a_python_310_step_that_names_the_python_311_list(self):
        text = changed(
            "RUN %s pip install --no-cache-dir -r ./requirements.txt" % BEFORE_VLLM,
            "RUN %s pip install --no-cache-dir -r ./requirements.txt" % FINAL_311)
        one_violation(
            text, "pip install --no-cache-dir -r ./requirements.txt`",
            "a pip command for Python 3.10 before the vLLM layer takes %s/%s"
            % (IMAGE_LISTS, LIST_PY310_BEFORE_VLLM))

    def test_a_step_after_the_vllm_layer_that_names_the_list_of_the_steps_before_it(self):
        text = changed(
            "RUN %s pip install --no-cache-dir meson ninja" % FINAL_310,
            "RUN %s pip install --no-cache-dir meson ninja" % BEFORE_VLLM)
        one_violation(
            text, "pip install --no-cache-dir meson ninja`",
            "a pip command for Python 3.10 from the vLLM layer on takes %s/%s"
            % (IMAGE_LISTS, LIST_PY310))

    def test_a_step_before_the_vllm_layer_that_names_the_list_of_the_finished_image(self):
        text = changed(
            "RUN %s pip install --no-cache-dir -r ./requirements.txt" % BEFORE_VLLM,
            "RUN %s pip install --no-cache-dir -r ./requirements.txt" % FINAL_310)
        one_violation(
            text, "pip install --no-cache-dir -r ./requirements.txt`",
            "a pip command for Python 3.10 before the vLLM layer takes %s/%s"
            % (IMAGE_LISTS, LIST_PY310_BEFORE_VLLM))

    def test_a_list_named_by_another_path(self):
        text = changed(
            "RUN %s pip install --no-cache-dir meson ninja" % FINAL_310,
            "RUN %s=pip_constraints/jp6/%s pip install --no-cache-dir meson ninja"
            % (VARIABLE, LIST_PY310))
        one_violation(
            text, "names pip_constraints/jp6/%s, but" % LIST_PY310,
            "takes %s/%s" % (IMAGE_LISTS, LIST_PY310))

    @pytest.mark.parametrize("lock", ENGINE_LOCKS)
    def test_a_command_of_the_engine_venv_without_its_list(self, lock):
        one_violation(
            engine_venv_command_changed(lock, ENGINE_VENV + " ", ""),
            "-r $build/%s`" % lock, "installs for %s and names no list" % RAINIER_VENV,
            "put %s in front of the command" % ENGINE_VENV)

    @pytest.mark.parametrize("lock", ENGINE_LOCKS)
    @pytest.mark.parametrize("other", [LIST_PY310, LIST_PY310_BEFORE_VLLM, LIST_PY311])
    def test_a_command_of_the_engine_venv_that_names_another_list(self, lock, other):
        """The venv's Python is 3.10 and its layer stands after the vLLM
        layer. Its commands still name the venv's own list, and not the list
        that a Python 3.10 command of the image names there."""
        one_violation(
            engine_venv_command_changed(
                lock, ENGINE_VENV + " ", "%s=%s/%s " % (VARIABLE, IMAGE_LISTS, other)),
            "-r $build/%s`" % lock,
            "names %s/%s, but a pip command for %s takes %s/%s"
            % (IMAGE_LISTS, other, RAINIER_VENV, IMAGE_LISTS, LIST_RAINIER_ENGINE_PY310))

    def test_a_python_310_step_that_names_the_list_of_the_engine_venv(self):
        text = changed(
            "RUN %s pip install --no-cache-dir meson ninja" % FINAL_310,
            "RUN %s pip install --no-cache-dir meson ninja" % ENGINE_VENV)
        one_violation(
            text, "pip install --no-cache-dir meson ninja`",
            "names %s/%s, but a pip command for Python 3.10 from the vLLM layer on takes %s/%s"
            % (IMAGE_LISTS, LIST_RAINIER_ENGINE_PY310, IMAGE_LISTS, LIST_PY310))

    def test_the_variable_on_the_venv_install(self):
        text = changed(
            "/opt/dda/mcp-venv/bin/pip install", "%s /opt/dda/mcp-venv/bin/pip install" % FINAL_310)
        one_violation(
            text, "/opt/dda/mcp-venv/bin/pip install", "keeps its own lock",
            "take %s off the command" % VARIABLE)

    @pytest.mark.parametrize(
        "line",
        [
            "ENV %s=%s/%s" % (VARIABLE, IMAGE_LISTS, LIST_PY310),
            "ENV %s %s/%s" % (VARIABLE, IMAGE_LISTS, LIST_PY310),
            "ENV DEBIAN_FRONTEND=noninteractive %s=%s/%s" % (VARIABLE, IMAGE_LISTS, LIST_PY310),
            "ARG %s=%s/%s" % (VARIABLE, IMAGE_LISTS, LIST_PY310),
            "ARG %s" % VARIABLE,
        ],
    )
    def test_the_variable_set_for_every_later_step(self, line):
        anchor = "COPY pip_constraints/jp6 ./pip_constraints/jp6\n"
        one_violation(changed(anchor, anchor + line + "\n"), "`%s`" % line, "every later pip")

    def test_a_new_script_with_a_pip_call_run_without_a_list(self, tmp_path):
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
        anchor = "RUN ./edge_ml1_p_camera_management/install_aravis.sh\n"
        added = (
            "RUN ./edge_ml1_p_camera_management/no_pip.sh\n"
            "RUN bash ./edge_ml1_p_camera_management/install_example.sh\n")
        one_violation(
            changed(anchor, anchor + added),
            "`bash ./edge_ml1_p_camera_management/install_example.sh`", "names no list",
            "put %s in front of the command" % FINAL_310,
            context=str(context))
        # With its list the same step passes, and so does the Dockerfile as it is.
        with_list = added.replace("RUN bash", "RUN %s bash" % FINAL_310)
        assert new_violations(changed(anchor, anchor + with_list), context=str(context)) == []

    def test_a_here_document_is_reported_because_its_body_is_not_read(self):
        anchor = "RUN %s pip install --no-cache-dir meson ninja\n" % FINAL_310
        text = changed(anchor, anchor + "RUN <<EOF\npip install example-package\nEOF\n")
        found = new_violations(text)
        assert found and all("is not an instruction that this test reads" in v for v in found)
        assert any("`PIP install example-package`" in violation for violation in found), found

    def test_without_the_vllm_step_the_rule_has_no_anchor(self):
        text = changed("            ${VLLM_SPEC} \"torch==2.8.0\"", "            \"torch==2.8.0\"")
        one_violation(text, "no RUN installs ${VLLM_SPEC} with pip")


class TestTheLists:
    def test_the_directory_holds_the_lists_that_the_dockerfile_names_and_nothing_else(self):
        named = {
            os.path.basename(step.constraint)
            for step in pip_steps(read_dockerfile())
            if step.constraint
        }
        assert named == set(LISTS), named
        assert set(os.listdir(os.path.join(REPO_ROOT, LISTS_REL))) == set(LISTS)

    @pytest.mark.parametrize("name", LISTS)
    def test_every_line_is_a_comment_or_one_package_with_its_version(self, name):
        path = os.path.join(REPO_ROOT, LISTS_REL, name)
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        assert text.endswith("\n") and "\r" not in text and "\t" not in text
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
        assert names == [line.partition("==")[0] for line in list_lines(name)]

    def test_the_steps_before_the_vllm_layer_install_nothing_that_the_image_does_not_list(self):
        final = {line.partition("==")[0] for line in list_lines(LIST_PY310)}
        before = {line.partition("==")[0] for line in list_lines(LIST_PY310_BEFORE_VLLM)}
        assert before <= final, (
            "%s names %s, which %s does not: a package that a step before the vLLM layer "
            "installs is in the finished image, so the check at the end of the build would "
            "report it" % (LIST_PY310_BEFORE_VLLM, sorted(before - final), LIST_PY310))

    def test_the_two_python_310_lists_differ_only_in_the_packages_that_the_header_names(self):
        """A package that the steps before the vLLM layer install stays in
        the image at that version, unless the vLLM layer or a later step
        replaces it. The header of the list for those steps names the
        packages that are replaced. Every other package has one version in
        both lists, and each named one has two."""
        before = dict(line.partition("==")[::2] for line in list_lines(LIST_PY310_BEFORE_VLLM))
        final = dict(line.partition("==")[::2] for line in list_lines(LIST_PY310))
        named = header_names(LIST_PY310_BEFORE_VLLM)
        assert named and len(named) == len(set(named)) and set(named) <= set(before), (
            "the header of %s names, on indented comment lines, the packages that it holds at "
            "another version than %s. Read there: %s. Each has to be a package of the list, "
            "named once" % (LIST_PY310_BEFORE_VLLM, LIST_PY310, named))
        unnamed = [
            "%s (%s and %s)" % (name, version, final[name])
            for name, version in sorted(before.items())
            if name in final and final[name] != version and name not in named
        ]
        assert not unnamed, (
            "%s and %s hold a package at two versions: %s. The steps before the vLLM layer "
            "install the first, and the check at the end of the build compares the image with "
            "the second. Change the line in both lists (README.md, section 4.8). Only a package "
            "that the vLLM layer or a later step replaces has two versions, and the header of "
            "%s names it" % (LIST_PY310_BEFORE_VLLM, LIST_PY310, ", ".join(unnamed),
                             LIST_PY310_BEFORE_VLLM))
        equal = sorted(name for name in named if final.get(name) == before[name])
        assert not equal, (
            "the header of %s names %s among the packages that it holds at another version "
            "than %s, but both lists hold the same version. Take the name out of the header "
            "and out of README.md, section 4.8" % (
                LIST_PY310_BEFORE_VLLM, ", ".join(equal), LIST_PY310))

    def test_no_list_differs_from_its_record(self):
        """The record holds the sha256 of each list. A change of a list that
        leaves the record as it is, or of the record alone, fails here. A
        missing record fails too: this test never writes it."""
        how = (
            "\nThe lists say what the JetPack 6 image holds. A list changes together with a "
            "build of the image and a check on a device, and the commit that changes it writes "
            "the record anew, from the repository root:\n  %s\n"
            "A pull request that changes a list and not the record, as Dependabot's do, is a "
            "notice and not a change to merge (README.md, section 4.8; "
            ".kiro/steering/builds.md)." % RECORD_COMMAND)
        path = os.path.join(REPO_ROOT, LISTS_RECORD_REL)
        assert os.path.isfile(path), "%s, the record of the lists, is missing.%s" % (RECORD, how)
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
        recorded = {}
        for number, line in enumerate(lines, start=1):
            match = RECORD_LINE.fullmatch(line)
            assert match and match.group(2) not in recorded, (
                "%s, line %d: %r is not a line as `sha256sum` writes it (64 hexadecimal digits, "
                "two spaces, a path), or names a path a second time.%s" % (
                    RECORD, number, line, how))
            recorded[match.group(2)] = match.group(1)
        current = {}
        directory = os.path.join(REPO_ROOT, LISTS_REL)
        for name in sorted(os.listdir(directory)):
            if os.path.isfile(os.path.join(directory, name)):
                with open(os.path.join(directory, name), "rb") as handle:
                    current["%s/%s" % (LISTS_DIR, name)] = hashlib.sha256(handle.read()).hexdigest()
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
            RECORD, "\n  ".join(differences), how)

    @pytest.mark.parametrize("name", [LIST_PY310, LIST_PY311, LIST_RAINIER_ENGINE_PY310])
    def test_the_lists_of_the_finished_image_have_a_name_that_dependabot_reads(self, name):
        assert re.fullmatch(r"requirements[A-Za-z0-9._-]*\.txt", name), (
            "%s: the two lists that say what the finished image holds, and the list that says "
            "what the finished venv of the Rainier-VL engine holds, are named "
            "requirements*.txt, because GitHub's dependency graph, and with it Dependabot, "
            "lists files of that name. Under another name nothing reports a pinned version "
            "that has a known vulnerability" % name)

    def test_the_list_of_the_steps_before_the_vllm_layer_has_a_name_that_dependabot_skips(self):
        name = LIST_PY310_BEFORE_VLLM
        assert "requirements" not in name and not name.endswith((".txt", ".in")), (
            "%s: the list for the steps before the vLLM layer must not be named so that "
            "GitHub's dependency graph or Dependabot reads it (no `requirements` in the "
            "name, no .txt or .in at its end). Every package it names is in %s as well, "
            "and ten of its versions are replaced before the image is finished: its alerts "
            "would be doubles, or would name versions that the image does not ship"
            % (name, LIST_PY310))

    def test_the_directory_of_the_lists_holds_no_python_file(self):
        """A top-level directory of ``src/backend`` with a ``.py`` file is a
        backend package, and every backend Dockerfile must then copy it
        (``stream_ingest/test_backend_image_package_coverage.py``). The lists
        belong to one image each."""
        top = os.path.join(BACKEND, "pip_constraints")
        python_files = [
            os.path.join(root, name)
            for root, _, names in os.walk(top)
            for name in names
            if name.endswith(".py")
        ]
        assert not python_files, python_files


class TestTheBuildChecksTheImage:
    def test_no_workdir_moves_the_lists(self):
        workdirs = [i for i in instructions(read_dockerfile()) if i.keyword == "WORKDIR"]
        assert not workdirs, (
            "%s sets a WORKDIR: `COPY pip_constraints/jp6 ./pip_constraints/jp6` would no "
            "longer put the lists at %s, the path every pip command names"
            % (DOCKERFILE_REL, IMAGE_LISTS))

    def test_the_lists_are_copied_before_the_first_pip_step(self):
        text = read_dockerfile()
        copies = [
            instruction.lineno
            for instruction in instructions(text)
            if instruction.keyword == "COPY"
            and instruction.body.split() == ["pip_constraints/jp6", "./pip_constraints/jp6"]
        ]
        assert len(copies) == 1, copies
        first = min(step.lineno for step in pip_steps(text))
        assert copies[0] < first, "the lists are copied on line %d, after the pip step on %d" % (
            copies[0], first)

    def test_the_check_runs_for_both_interpreters_after_the_last_pip_step(self):
        text = read_dockerfile()
        checks = check_commands(text)
        assert [(word, lists) for _, _, word, lists in checks] == [
            ("python${PYTHON_VERSION}", ["%s/%s" % (IMAGE_LISTS, LIST_PY310)]),
            ("python3.11", ["%s/%s" % (IMAGE_LISTS, LIST_PY311)]),
            (RAINIER_VENV_BIN + "python", ["%s/%s" % (IMAGE_LISTS, LIST_RAINIER_ENGINE_PY310)]),
        ], checks
        assert len({run for run, _, _, _ in checks}) == 1, (
            "every check runs in one RUN, so that one build reports every difference")
        check_run, check_line = checks[0][0], checks[0][1]
        last = max(step.run for step in pip_steps(text))
        assert last < check_run, (
            "the check on line %d must stand after the last pip step: what a later step "
            "installs would not be compared" % check_line)
        script_copies = [
            instruction.lineno
            for instruction in instructions(text)
            if instruction.keyword == "COPY" and instruction.body.split() == [CHECK_SCRIPT, "./"]
        ]
        assert len(script_copies) == 1 and script_copies[0] < check_line, script_copies
        assert os.path.isfile(os.path.join(BACKEND, CHECK_SCRIPT))
