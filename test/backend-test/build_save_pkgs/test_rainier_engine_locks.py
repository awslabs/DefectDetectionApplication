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
"""Static pins for the hash locks of the Python environment of the Rainier-VL
engine (``src/backend/rainier_engine_env/<jp6|jp7>``;
rainier-vl-engine-support).

The engine runs in a virtual environment of its own, which a layer of the
JetPack 6 and of the JetPack 7 backend image builds. Two locks for each
target say what pip installs into it, each from one index and with
``--no-deps --require-hashes``: ``engine-native.lock`` names the four wheels
that come from the Jetson index of the target, and ``engine-pypi.lock`` the
wheels that come from PyPI. Nothing is resolved, so the two locks together
are what the environment holds. A list in the directory of the image's
pinned lists says the same without the hashes:
``requirements-rainier-engine-py310.txt`` in
``src/backend/pip_constraints/jp6`` and
``requirements-rainier-engine-py312.txt`` in
``src/backend/pip_constraints/jp7``. The layer's pip commands name that
list, and the check at the end of the image build compares the environment
with it. The locks are the layer's inputs and come before it.

What is pinned:

* the form of a lock. Every line is ``name==version --hash=sha256:<digest>``:
  one package with one exact version and the SHA-256 of one wheel, and
  nothing else. No comment, no blank line, no option, no marker and no second
  hash;
* a target's two locks name a package once, so that they say one version of
  it;
* the native lock names torch, mamba_ssm, causal_conv1d and triton and no
  other package. With the rule before, the PyPI lock names none of them: PyPI
  has a torch of the same version without CUDA;
* the PyPI lock names pip, and on JetPack 6 setuptools. The environment
  starts with the pip and the setuptools that its Python bundles, and
  mamba_ssm asks for a newer setuptools than Python 3.10 brings;
* the locks name sentencepiece and protobuf, which the tokenizer of the
  model's SigLIP base model needs and the model's requirements file does not
  name. They do not name kernels, with which transformers would take the
  language model's kernels from the Hugging Face Hub and not from the
  installed packages, and no package of the model's OCR add-ons, which are
  out of scope;
* the locks and the list name the same packages at the same versions. The
  names are compared as pip normalizes them, in lower case and with a hyphen
  for an underscore or a dot: a list holds that form, and a lock names a
  package as its project does. A list comes with the image layer that names
  it, because ``test_pip_constraints_jp6.py`` and
  ``test_pip_constraints_variants.py`` hold the directory of an image's lists
  to the lists that the pip steps of its Dockerfile name. So where a
  target's Dockerfile names the list, the list is there and says what the
  locks say, and where it does not, the directory holds no list of the
  environment;
* a changed tree is reported: a lock line of another form; a list that lacks
  a package of the locks, names one more or holds another version; a
  Dockerfile that names a list which is not there; and a list that the
  Dockerfile does not name.

No version of any package and no digest is pinned here: a refresh changes
the locks, the list and the list's record, and nothing in this file.
Text-only, no docker, no pip and no network. Runs under ``--noconftest``.

**Validates: Requirements 5.3, 5.4, 5.5, 5.10, 6.3, 17.2, 21.3**

Run (finite, non-watch):
    python3 -m pytest test/backend-test/build_save_pkgs/test_rainier_engine_locks.py \
        -p no:cacheprovider --noconftest -v
"""
import os
import re
from collections import namedtuple

import pytest

from _pip_constraints_support import instructions
from _save_support import REPO_ROOT

ENGINE_ENV_REL = os.path.join("src", "backend", "rainier_engine_env")
NATIVE_LOCK = "engine-native.lock"
PYPI_LOCK = "engine-pypi.lock"
LOCKS = (NATIVE_LOCK, PYPI_LOCK)

Target = namedtuple("Target", "dockerfile_rel lists_rel list_name")
#: The engine's targets, by the name of their directory of locks: the
#: Dockerfile of the image, the directory of the image's pinned lists, and
#: the list of the engine's environment in it.
TARGETS = {
    "jp6": Target(
        os.path.join("src", "backend", "Dockerfile.jp6"),
        os.path.join("src", "backend", "pip_constraints", "jp6"),
        "requirements-rainier-engine-py310.txt"),
    "jp7": Target(
        os.path.join("src", "backend", "Dockerfile.jp7"),
        os.path.join("src", "backend", "pip_constraints", "jp7"),
        "requirements-rainier-engine-py312.txt"),
}
NAMES = sorted(TARGETS)
#: How a list of the engine's environment begins, for any Python.
LIST_PREFIX = "requirements-rainier-engine-"

_PROJECT = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_VERSION = r"[A-Za-z0-9][A-Za-z0-9.!+_-]*"
LOCK_LINE = re.compile(r"(%s)==(%s) --hash=sha256:([0-9a-f]{64})" % (_PROJECT, _VERSION))
LIST_LINE = re.compile(r"(%s)==(%s)" % (_PROJECT, _VERSION))

#: The wheels of the Jetson index, by their names as pip normalizes them.
NATIVE = {"torch", "mamba-ssm", "causal-conv1d", "triton"}
#: What the model's OCR add-ons need.
OCR_ADD_ONS = {"rapidocr", "onnxruntime", "rapidfuzz"}


def normalized(name):
    """A project's name as pip normalizes it: in lower case, with one hyphen
    for each run of hyphens, underscores and dots."""
    return re.sub(r"[-_.]+", "-", name).lower()


def slashed(*parts):
    """A path of the repository as a message names it."""
    return "/".join(part.replace(os.sep, "/") for part in parts)


def lock_entries(target, lock, root=REPO_ROOT):
    """The packages of a lock in the file's order: ``[(name, version)]``,
    with the name as pip normalizes it. A line of another form than a lock's
    fails the test that reads the lock."""
    with open(os.path.join(root, ENGINE_ENV_REL, target, lock), encoding="utf-8") as handle:
        lines = handle.read().splitlines()
    entries = []
    for number, line in enumerate(lines, start=1):
        match = LOCK_LINE.fullmatch(line)
        assert match, (
            "%s, line %d: %r is not `name==version --hash=sha256:<64 hexadecimal digits>`. A "
            "lock holds one package on a line, with one exact version and the SHA-256 of one "
            "wheel, and nothing else: pip installs it with --no-deps and --require-hashes, "
            "so its lines say everything that the step installs"
            % (slashed(ENGINE_ENV_REL, target, lock), number, line))
        entries.append((normalized(match.group(1)), match.group(2)))
    return entries


def locked(target, root=REPO_ROOT):
    """What a target's two locks name: ``{name: version}``, with the name as
    pip normalizes it."""
    return dict(entry for lock in LOCKS for entry in lock_entries(target, lock, root))


def dockerfile_names_the_list(target, root=REPO_ROOT):
    """Whether an instruction of the target's Dockerfile names the list of
    the engine's environment. A comment line does not count."""
    with open(os.path.join(root, TARGETS[target].dockerfile_rel), encoding="utf-8") as handle:
        text = handle.read()
    return any(
        TARGETS[target].list_name in instruction.body for instruction in instructions(text))


def list_problems(target, root=REPO_ROOT):
    """What keeps the list of a target's engine environment from saying what
    the target's two locks say: one sentence each. Empty where the Dockerfile
    names the list and the list names each package of the locks at its
    version and no other package, and where the Dockerfile does not name the
    list and the directory of the image's lists holds none of the
    environment."""
    variant = TARGETS[target]
    dockerfile = slashed(variant.dockerfile_rel)
    the_list = slashed(variant.lists_rel, variant.list_name)
    directory = os.path.join(root, variant.lists_rel)
    there = sorted(name for name in os.listdir(directory) if name.startswith(LIST_PREFIX))
    if not dockerfile_names_the_list(target, root):
        return [
            "%s is a list of the engine's environment, and no instruction of %s names %s. "
            "The list comes in the commit that gives the Dockerfile the layer that names it"
            % (slashed(variant.lists_rel, name), dockerfile, variant.list_name)
            for name in there]
    if variant.list_name not in there:
        return ["%s names %s, which is not there" % (dockerfile, the_list)]
    found, listed = [], {}
    with open(os.path.join(directory, variant.list_name), encoding="utf-8") as handle:
        for number, line in enumerate(handle.read().splitlines(), start=1):
            if not line.strip() or line.startswith("#"):
                continue
            match = LIST_LINE.fullmatch(line)
            if match:
                listed[normalized(match.group(1))] = match.group(2)
            else:
                found.append("%s, line %d: %r is not `name==version`" % (the_list, number, line))
    locks = locked(target, root)
    for name in sorted(set(locks) | set(listed)):
        if name not in listed:
            found.append(
                "%s does not name %s, which the locks hold at %s" % (the_list, name, locks[name]))
        elif name not in locks:
            found.append("%s names %s, which neither lock holds" % (the_list, name))
        elif listed[name] != locks[name]:
            found.append("%s holds %s at %s, and the locks hold it at %s" % (
                the_list, name, listed[name], locks[name]))
    return found


@pytest.mark.parametrize("target", NAMES)
class TestTheFormOfALock:
    @pytest.mark.parametrize("lock", LOCKS)
    def test_every_line_is_one_package_with_its_version_and_one_sha256(self, target, lock):
        path = os.path.join(REPO_ROOT, ENGINE_ENV_REL, target, lock)
        with open(path, encoding="utf-8", newline="") as handle:
            text = handle.read()
        assert text.endswith("\n") and "\r" not in text and "\t" not in text, lock
        assert lock_entries(target, lock), "%s names no package" % lock

    def test_the_two_locks_name_a_package_once(self, target):
        names = [name for lock in LOCKS for name, _ in lock_entries(target, lock)]
        twice = sorted(name for name in set(names) if names.count(name) > 1)
        assert not twice, (
            "%s: the two locks name a package twice: %s. Each pip step of the engine's "
            "environment installs one lock without a look at the other, so the later step "
            "would replace what the earlier one installed, and the list could name one of "
            "the two versions only" % (slashed(ENGINE_ENV_REL, target), twice))


@pytest.mark.parametrize("target", NAMES)
class TestWhatTheLocksName:
    def test_the_native_lock_names_the_four_wheels_of_the_jetson_index(self, target):
        names = {name for name, _ in lock_entries(target, NATIVE_LOCK)}
        assert names == NATIVE, (
            "%s names %s. It names the four wheels that come from the Jetson index, %s, and "
            "no other: a wheel of another index belongs into %s, and one of these four must "
            "not be there, because PyPI has a torch of the same version without CUDA"
            % (NATIVE_LOCK, sorted(names), sorted(NATIVE), PYPI_LOCK))

    def test_the_pypi_lock_names_pip_and_on_jetpack_6_setuptools(self, target):
        names = {name for name, _ in lock_entries(target, PYPI_LOCK)}
        wanted = {"pip", "setuptools"} if target == "jp6" else {"pip"}
        assert wanted <= names, (
            "%s does not name %s. A new environment holds the pip, and under Python 3.10 the "
            "setuptools, that its Python bundles: the lock says which the finished "
            "environment holds, and mamba_ssm asks for a newer setuptools than Python 3.10 "
            "brings" % (PYPI_LOCK, sorted(wanted - names)))

    def test_the_locks_name_sentencepiece_and_protobuf(self, target):
        missing = {"sentencepiece", "protobuf"} - set(locked(target))
        assert not missing, (
            "the locks of %s do not name %s. The tokenizer of the model's SigLIP base model "
            "needs both, and the model's requirements file names neither"
            % (target, sorted(missing)))

    def test_the_locks_name_neither_kernels_nor_a_package_of_the_ocr_add_ons(self, target):
        unwanted = ({"kernels"} | OCR_ADD_ONS) & set(locked(target))
        assert not unwanted, (
            "the locks of %s name %s. With kernels in the environment, transformers takes "
            "the language model's kernels from the Hugging Face Hub and not from the "
            "installed packages. The model's OCR add-ons, which need %s, are out of scope"
            % (target, sorted(unwanted), sorted(OCR_ADD_ONS)))


@pytest.mark.parametrize("target", NAMES)
class TestTheLocksAndTheList:
    def test_the_list_says_what_the_locks_say_where_the_dockerfile_names_it(self, target):
        found = list_problems(target)
        assert not found, (
            "the locks of the engine's environment and its list do not agree for %s:\n  %s\n"
            "The two locks say what pip installs into the environment, and the list says what "
            "the check at the end of the image build finds there. A package or a version "
            "changes in the lock and in the list together, and the commit writes the record "
            "of the list's directory anew (README.md, section 4.8)"
            % (target, "\n  ".join(found)))


#: The two locks of a tree of the test's own, for a tree that has changed:
#: the names as their projects write them, the versions and the digest made
#: up.
OWN_LOCKS = {
    NATIVE_LOCK: ("torch==1.0", "mamba_ssm==1.0.post1", "causal_conv1d==1.0", "triton==1.0"),
    PYPI_LOCK: ("Jinja2==1.0", "pip==1.0", "protobuf==1.0", "typing_extensions==1.0"),
}
OWN_DIGEST = "0" * 64
#: What those two locks name, as a list names it.
OWN_LIST = (
    "causal-conv1d==1.0", "jinja2==1.0", "mamba-ssm==1.0.post1", "pip==1.0", "protobuf==1.0",
    "torch==1.0", "triton==1.0", "typing-extensions==1.0",
)


def a_tree(tmp_path, target, layer=True, lines=None):
    """A tree of the test's own. It holds the two locks of ``OWN_LOCKS`` for
    the target, a Dockerfile that names the list of the engine's environment
    in a comment and, with ``layer``, on a pip command, and that list with
    the package lines ``lines``, or no list when ``lines`` is None. Gives the
    tree's root."""
    root = str(tmp_path)
    variant = TARGETS[target]
    os.makedirs(os.path.join(root, ENGINE_ENV_REL, target))
    for lock, pins in OWN_LOCKS.items():
        path = os.path.join(root, ENGINE_ENV_REL, target, lock)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("".join("%s --hash=sha256:%s\n" % (pin, OWN_DIGEST) for pin in pins))
    os.makedirs(os.path.join(root, variant.lists_rel))
    pip_step = (
        "RUN PIP_CONSTRAINT=/pip_constraints/%s/%s /opt/dda/rainier/venv/bin/pip install "
        "--no-deps --require-hashes -r %s\n" % (target, variant.list_name, NATIVE_LOCK))
    with open(os.path.join(root, variant.dockerfile_rel), "w", encoding="utf-8") as handle:
        handle.write("FROM scratch\n# %s\n%s" % (
            variant.list_name, pip_step if layer else "RUN true\n"))
    if lines is not None:
        path = os.path.join(root, variant.lists_rel, variant.list_name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("# What the engine's environment holds.\n")
            handle.write("".join(line + "\n" for line in lines))
    return root


def one_problem(root, target, *parts):
    """The tree at ``root`` has exactly one problem, and it holds every one
    of ``parts``."""
    found = list_problems(target, root)
    assert len(found) == 1, found
    for part in parts:
        assert part in found[0], (part, found[0])


@pytest.mark.parametrize("target", NAMES)
class TestAChangedTreeIsReported:
    def test_the_list_of_the_locks_with_its_layer_has_no_problem(self, target, tmp_path):
        """Guards against a comparison that finds a problem in every list, and
        shows that a name is compared as pip normalizes it: the locks name
        ``mamba_ssm``, ``Jinja2`` and ``typing_extensions``, and the list
        ``mamba-ssm``, ``jinja2`` and ``typing-extensions``."""
        assert list_problems(target, a_tree(tmp_path, target, lines=OWN_LIST)) == []

    def test_a_tree_without_the_layer_and_without_a_list_has_no_problem(self, target, tmp_path):
        assert list_problems(target, a_tree(tmp_path, target, layer=False)) == []

    def test_a_list_that_lacks_a_package_of_the_locks(self, target, tmp_path):
        lines = [line for line in OWN_LIST if line != "protobuf==1.0"]
        one_problem(
            a_tree(tmp_path, target, lines=lines), target,
            "does not name protobuf, which the locks hold at 1.0")

    def test_a_list_that_names_a_package_more(self, target, tmp_path):
        lines = sorted(OWN_LIST + ("example-package==1.0",))
        one_problem(
            a_tree(tmp_path, target, lines=lines), target,
            "names example-package, which neither lock holds")

    def test_a_list_that_holds_another_version(self, target, tmp_path):
        lines = ["torch==2.0" if line == "torch==1.0" else line for line in OWN_LIST]
        one_problem(
            a_tree(tmp_path, target, lines=lines), target,
            "holds torch at 2.0, and the locks hold it at 1.0")

    def test_a_dockerfile_that_names_a_list_which_is_not_there(self, target, tmp_path):
        one_problem(
            a_tree(tmp_path, target), target,
            "names %s, which is not there"
            % slashed(TARGETS[target].lists_rel, TARGETS[target].list_name))

    def test_a_list_that_the_dockerfile_names_in_a_comment_alone(self, target, tmp_path):
        one_problem(
            a_tree(tmp_path, target, layer=False, lines=OWN_LIST), target,
            "is a list of the engine's environment",
            "no instruction of %s names %s"
            % (slashed(TARGETS[target].dockerfile_rel), TARGETS[target].list_name))

    @pytest.mark.parametrize(
        "line",
        [
            pytest.param("example-package==1.0", id="no hash"),
            pytest.param("example-package>=1.0 --hash=sha256:" + "0" * 64, id="a range"),
            pytest.param("example-package --hash=sha256:" + "0" * 64, id="no version"),
            pytest.param("example-package==1.0 --hash=sha256:" + "0" * 63, id="a short digest"),
            pytest.param(
                "example-package==1.0 --hash=sha256:" + "0" * 64 + " --hash=sha256:" + "1" * 64,
                id="two hashes"),
            pytest.param("example-package==1.0 --hash=md5:" + "0" * 32, id="another algorithm"),
            pytest.param(
                'example-package==1.0; python_version < "3.11" --hash=sha256:' + "0" * 64,
                id="a marker"),
            pytest.param(
                "example-package==1.0 --hash=sha256:" + "0" * 64 + " \\", id="a continued line"),
            pytest.param(
                " example-package==1.0 --hash=sha256:" + "0" * 64, id="a blank in front"),
            pytest.param("--index-url https://pypi.org/simple", id="an option"),
            pytest.param("# a comment", id="a comment"),
            pytest.param("", id="a blank line"),
        ],
    )
    def test_a_lock_line_of_another_form(self, target, tmp_path, line):
        root = a_tree(tmp_path, target, layer=False)
        path = os.path.join(root, ENGINE_ENV_REL, target, PYPI_LOCK)
        # A line in the form of a lock is read, so the line after it is what is refused.
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("example-package==1.0 --hash=sha256:" + "0" * 64 + "\n")
        assert lock_entries(target, PYPI_LOCK, root)[-1] == ("example-package", "1.0")
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        with pytest.raises(AssertionError, match="is not `name==version --hash=sha256:"):
            lock_entries(target, PYPI_LOCK, root)
