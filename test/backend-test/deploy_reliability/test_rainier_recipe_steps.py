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
"""The lifecycle steps of the two JetPack recipes that the Rainier-VL engine
changes (``recipe-arm64-jp6.yaml`` and ``recipe-arm64-jp7.yaml``;
rainier-vl-engine-support).

The Install step of a JetPack LocalServer recipe ends in a line that runs
the installers of what the component puts on the host. On JetPack 6 that is
the installer of the CSI capture service and then the installer of the
Railgate_Unit, ``install_gpu_railgate_service.sh``, which switches the GPU's
Railgating off at every boot. On JetPack 7 it is the installer of the CSI
capture service alone.

What is held here, of the Install step:

* its last line: the installers that it runs, in their order, each from the
  directory of the host scripts in the component's unarchived artifacts, and
  joined by ``&&`` and by nothing else;
* what that line does when the step runs. Greengrass gives a step's script
  to ``sh -c``, and the script sets no ``-e``, so the step ends with the
  status of its last line. With stand-in scripts in the place of the
  installers, the step runs each installer once and ends with 0, and an
  installer that exits 1 fails the step, and no installer behind it runs;
* where the line puts the installer of the Railgate_Unit. That installer
  takes the directory of the component's unarchived artifacts from its own
  place, five levels above it. Run by the step, with stand-ins of the two
  programs by which it changes the host, it writes the directory above the
  one that Greengrass gives the step into the unit's env file;
* no recipe of another target runs the installer of the Railgate_Unit.

Nothing here reaches the host: ``docker``, and for the one case that runs
the real installer ``install`` and ``systemctl``, are stand-ins first on the
``PATH``, and a step is run only when they are. Needs PyYAML, ``sh`` and
bash, no image, no device and no network. Runs under ``--noconftest``.

**Validates: Requirements 19.2, 19.10, 21.2**

Run (finite, non-watch):

    python3 -m pytest test/backend-test/deploy_reliability/test_rainier_recipe_steps.py \
        -q -p no:cacheprovider
"""
import glob
import os
import shutil
import subprocess

import pytest
import yaml

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))
HOST_SCRIPTS = os.path.join(REPO_ROOT, "src", "host_scripts")

#: The variable of a recipe for the directory into which Greengrass unpacks
#: the component's archives: ``<component>/<version>`` below the directory of
#: all unarchived artifacts.
DECOMPRESSED = "{artifacts:decompressedPath}"

CSI = "install_nvidia_csi_service.sh"
RAILGATE = "install_gpu_railgate_service.sh"

#: The installers that the last line of the Install step runs, in the line's
#: order, for each JetPack recipe that the feature changes.
INSTALLERS = {
    "recipe-arm64-jp6.yaml": (CSI, RAILGATE),
    "recipe-arm64-jp7.yaml": (CSI,),
}
RECIPES = sorted(INSTALLERS)


def load_recipe(name):
    with open(os.path.join(REPO_ROOT, name), encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def install_script(name):
    """The script of the Install step of a recipe's one manifest."""
    manifests = load_recipe(name)["Manifests"]
    assert len(manifests) == 1, "%s: %d manifests" % (name, len(manifests))
    return manifests[0]["Lifecycle"]["Install"]["Script"]


def last_line(name):
    return install_script(name).splitlines()[-1]


def host_scripts_of(name):
    """The directory of the host scripts in the component's unarchived
    artifacts, as a recipe names it: ``build-custom.sh`` puts them into the
    archive ``<component>-aarch64.zip`` as
    ``custom-build/<component>/host_scripts``."""
    component = load_recipe(name)["ComponentName"]
    return "%s/%s-aarch64/custom-build/%s/host_scripts" % (DECOMPRESSED, component, component)


def write_program(path, text):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, 0o755)


class Step:
    """The Install step of a recipe, as Greengrass runs it, below one
    directory of the test's own: the recipe's variable names a directory
    there, a stand-in of ``docker`` stands first on the ``PATH``, and each
    call of a stand-in is a line of one file."""

    def __init__(self, name, directory):
        self.name = name
        self.directory = str(directory)
        component = load_recipe(name)["ComponentName"]
        #: What Greengrass gives the step for the recipe's variable.
        self.decompressed = os.path.join(
            self.directory, "greengrass", "packages", "artifacts-unarchived", component, "1.0.0")
        self.host_scripts = host_scripts_of(name).replace(DECOMPRESSED, self.decompressed)
        os.makedirs(self.host_scripts)
        self.bin = os.path.join(self.directory, "bin")
        os.makedirs(self.bin)
        self.calls_file = os.path.join(self.directory, "calls")
        self.stand_in("docker")

    def stand_in(self, program, more=""):
        """A stand-in of a program of the host: it writes its name and its
        first argument into the file of the calls and ends with 0."""
        write_program(
            os.path.join(self.bin, program),
            '#!/usr/bin/env bash\necho "%s ${1:-}" >> "%s"\n%sexit 0\n' % (
                program, self.calls_file, more))

    def installer(self, installer, status=0):
        """A stand-in script in the place of an installer: it writes its name
        into the file of the calls and ends with the status."""
        with open(os.path.join(self.host_scripts, installer), "w", encoding="utf-8") as handle:
            handle.write('#!/bin/bash\necho "%s" >> "%s"\nexit %d\n' % (
                installer, self.calls_file, status))

    def run(self, needed=("docker",)):
        """Run the step's script as Greengrass does, with ``sh -c``, and give
        its status and its output."""
        env = dict(os.environ)
        env["PATH"] = self.bin + os.pathsep + env.get("PATH", "")
        for program in needed:
            assert shutil.which(program, path=env["PATH"]) == os.path.join(self.bin, program), (
                "%s is not the stand-in: the step would reach the host" % program)
        script = install_script(self.name).replace(DECOMPRESSED, self.decompressed)
        return subprocess.run(
            ["sh", "-c", script], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, universal_newlines=True, timeout=120)

    def calls(self):
        if not os.path.exists(self.calls_file):
            return []
        with open(self.calls_file, encoding="utf-8") as handle:
            return handle.read().splitlines()

    def installers_run(self):
        """The installers that ran, in their order."""
        return [call for call in self.calls() if call.endswith(".sh")]


# ---------------------------------------------------------------------------
# The line
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", RECIPES)
def test_the_last_line_of_the_install_step_runs_its_installers_in_order(name):
    """Joined by ``&&`` and by nothing else: a line that held ``;``, ``||``
    or a second command for an installer is not equal to this one."""
    directory = host_scripts_of(name)
    assert last_line(name) == " && ".join(
        "bash %s/%s" % (directory, installer) for installer in INSTALLERS[name])


@pytest.mark.parametrize("name", RECIPES)
def test_the_installers_stand_in_the_directory_whose_scripts_the_step_makes_executable(name):
    """The directory of the line is the directory that the step's own second
    line names, which is the directory of the line of main."""
    lines = install_script(name).splitlines()
    assert lines[-2] == "chmod +x %s/*.sh" % host_scripts_of(name), lines[-2]


def test_no_recipe_of_another_target_runs_the_installer_of_the_railgate_unit():
    """The unit is for JetPack 6 stations. ``recipe.yaml`` is left out: it is
    the working copy of the recipe of the target that is built, and tests of
    main hold it equal to the JetPack 6 recipe."""
    recipes = sorted(os.path.basename(path)
                     for path in glob.glob(os.path.join(REPO_ROOT, "recipe-*.yaml")))
    assert "recipe-arm64-jp6.yaml" in recipes and len(recipes) >= 7, recipes
    with_the_installer = []
    for name in recipes:
        with open(os.path.join(REPO_ROOT, name), encoding="utf-8") as handle:
            if "gpu_railgate" in handle.read():
                with_the_installer.append(name)
    assert with_the_installer == ["recipe-arm64-jp6.yaml"]


# ---------------------------------------------------------------------------
# The step, run
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", RECIPES)
def test_the_step_runs_each_installer_once_and_ends_with_0(name, tmp_path):
    step = Step(name, tmp_path)
    for installer in INSTALLERS[name]:
        step.installer(installer)

    result = step.run()

    assert result.returncode == 0, result.stdout
    assert step.installers_run() == list(INSTALLERS[name])
    assert "docker load" in step.calls(), (
        "the step's first line did not run through the stand-in of docker: %r" % step.calls())


@pytest.mark.parametrize(
    "name,failing",
    [(name, installer) for name in RECIPES for installer in INSTALLERS[name]],
    ids=["%s-%s" % (name, installer) for name in RECIPES for installer in INSTALLERS[name]])
def test_an_installer_that_exits_1_fails_the_step_and_none_behind_it_runs(name, failing, tmp_path):
    step = Step(name, tmp_path)
    for installer in INSTALLERS[name]:
        step.installer(installer, status=1 if installer == failing else 0)

    result = step.run()

    assert result.returncode != 0, (
        "the step ends with 0 although %s exited 1: %s" % (failing, result.stdout))
    position = INSTALLERS[name].index(failing)
    assert step.installers_run() == list(INSTALLERS[name][:position + 1])


def test_the_step_puts_the_railgate_installer_where_it_finds_the_components_directory(tmp_path):
    """The real installer of the Railgate_Unit, run by the step's line. It
    names no directory of Greengrass itself: it takes the directory of the
    component's unarchived artifacts, without the version, from its own
    place. The stand-in of ``install`` keeps what it is given as the env
    file."""
    name = "recipe-arm64-jp6.yaml"
    step = Step(name, tmp_path)
    step.installer(CSI)
    for source in (RAILGATE, "dda_gpu_railgate.sh", "dda-gpu-railgate.service"):
        shutil.copy(os.path.join(HOST_SCRIPTS, source), step.host_scripts)
    env_file = os.path.join(step.directory, "env-file")
    step.stand_in("install", more=(
        'for last; do :; done\n'
        'case "$last" in\n'
        '    */dda-gpu-railgate.env) cp "${@: -2:1}" "%s" ;;\n'
        'esac\n' % env_file))
    step.stand_in("systemctl")

    result = step.run(needed=("docker", "install", "systemctl"))

    assert result.returncode == 0, result.stdout
    with open(env_file, encoding="utf-8") as handle:
        assignments = [line for line in handle.read().splitlines() if not line.startswith("#")]
    assert assignments == [
        "DDA_LOCALSERVER_ARTIFACTS_DIR=" + os.path.dirname(step.decompressed)], assignments
    assert step.calls().count("systemctl enable") == 1, step.calls()
