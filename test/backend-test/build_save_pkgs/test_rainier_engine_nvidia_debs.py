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
"""Static pins for the locks of the NVIDIA packages of the Python environment
of the Rainier-VL engine
(``src/backend/rainier_engine_env/<jp6|jp7>/nvidia-debs.lock``;
rainier-vl-engine-support).

The engine's ``torch`` needs shared libraries that the backend image of its
target does not hold where a second environment can load them: cuDSS on
JetPack 6, and cuDSS and the two NVPL libraries on JetPack 7. They come as
packages of NVIDIA's package server. The layer that builds the engine's
environment downloads each package by its address, compares the file with
the SHA-256 of its lock line and unpacks it with ``dpkg-deb -x`` into a
directory of the environment's own. No package is installed, so the
backend's environment and the loader's cache stay as they are. The locks are
the layer's inputs and come before it.

A lock line names one package: its name, its version, the address of its
file and the SHA-256 of that file, with one blank between them. The name and
the version are those of the package in the index of its repository on the
server, ``Packages`` under the repository's address, and the SHA-256 is the
one that this index gives for that version. NVIDIA signs the repository's
``Release`` file, which holds the SHA-256 of the index, so a new version
takes its line from there.

What is pinned:

* the form of a lock. Every line is ``<name> <version> <address> <sha256>``
  and nothing else: no comment, no blank line and no tab, and every line
  ends in a line feed;
* the address of a line is the file of that name and version for arm64 in
  the repository of the target, which is the repository of the Ubuntu
  release of the target's image on NVIDIA's package server, over HTTPS. So a
  line cannot say one version and fetch another, and no file of another host
  is fetched;
* a lock names a package once;
* the lock of JetPack 6 names the cuDSS package for CUDA 12, and the lock of
  JetPack 7 the cuDSS package for CUDA 13 and the two NVPL packages, and no
  other: these are the libraries that the engine's ``torch`` needs and the
  images lack;
* a lock or a line of another form is refused, on a lock of the test's own.

No version and no digest is pinned here: a refresh changes the lock and
nothing in this file. Text-only, no docker, no download and no network. Runs
under ``--noconftest``.

**Validates: Requirements 6.2, 7.2, 17.7**

Run (finite, non-watch):
    python3 -m pytest test/backend-test/build_save_pkgs/test_rainier_engine_nvidia_debs.py \
        -p no:cacheprovider --noconftest -v
"""
import os
import re
from collections import namedtuple

import pytest

from _save_support import REPO_ROOT

#: The directory of the inputs of the engine's environment, as a path of the
#: repository.
ENGINE_ENV = "src/backend/rainier_engine_env"
LOCK = "nvidia-debs.lock"

#: The engine's targets, by the name of their directory of locks: the
#: repository of NVIDIA's package server from which a target's packages
#: come, and the packages.
REPOSITORIES = {
    "jp6": "https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2204/arm64/",
    "jp7": "https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa/",
}
PACKAGES = {
    "jp6": {"libcudss0-cuda-12"},
    "jp7": {"libcudss0-cuda-13", "libnvpl-blas0", "libnvpl-lapack0"},
}
TARGETS = sorted(REPOSITORIES)

#: A Debian package name, and a Debian version without an epoch.
_NAME = r"[a-z0-9][a-z0-9+.-]+"
_VERSION = r"[0-9][A-Za-z0-9.+~-]*"
LOCK_LINE = re.compile(r"(%s) (%s) ([^ \t]+) ([0-9a-f]{64})" % (_NAME, _VERSION))

Entry = namedtuple("Entry", "name version address sha256")


def lock_rel(target):
    """A target's lock, as a path of the repository."""
    return "%s/%s/%s" % (ENGINE_ENV, target, LOCK)


def lock_entries(target, root=REPO_ROOT):
    """The packages of a target's lock in the file's order. A lock or a line
    of another form than a lock's fails the test that reads the lock."""
    rel = lock_rel(target)
    with open(os.path.join(root, *rel.split("/")), encoding="utf-8", newline="") as handle:
        text = handle.read()
    assert text, "%s names no package" % rel
    assert text.endswith("\n") and "\r" not in text, (
        "%s: every line of a lock ends in a line feed, the last one as well, and in nothing "
        "else" % rel)
    entries = []
    for number, line in enumerate(text[:-1].split("\n"), start=1):
        match = LOCK_LINE.fullmatch(line)
        assert match, (
            "%s, line %d: %r is not `<name> <version> <address> <sha256>`. A lock holds one "
            "package on a line: its name and its version as the index of its repository "
            "gives them, the address of its file and the SHA-256 of that file, 64 hexadecimal "
            "digits in lower case, with one blank between them, and nothing else"
            % (rel, number, line))
        entry = Entry(*match.groups())
        wanted = "%s%s_%s_arm64.deb" % (REPOSITORIES[target], entry.name, entry.version)
        assert entry.address == wanted, (
            "%s, line %d: the address of %s %s is %s, and not %s. A package comes from the "
            "repository of its target on NVIDIA's package server, over HTTPS, and its file is "
            "named after its name and its version: the line says which version the image "
            "gets, and the index of that repository gives the SHA-256 for it"
            % (rel, number, entry.name, entry.version, entry.address, wanted))
        entries.append(entry)
    return entries


@pytest.mark.parametrize("target", TARGETS)
class TestTheLock:
    def test_every_line_is_one_package_with_its_version_its_address_and_one_sha256(self, target):
        assert lock_entries(target)

    def test_the_lock_names_a_package_once(self, target):
        names = [entry.name for entry in lock_entries(target)]
        twice = sorted(name for name in set(names) if names.count(name) > 1)
        assert not twice, (
            "%s names a package twice: %s. The files of both would be unpacked into one "
            "directory, and the later one would replace the files of the earlier"
            % (lock_rel(target), twice))

    def test_the_lock_names_the_packages_of_its_target(self, target):
        names = {entry.name for entry in lock_entries(target)}
        assert names == PACKAGES[target], (
            "%s names %s, and not %s. The lock names the packages of the libraries that the "
            "engine's torch needs and the image of the target lacks: cuDSS, and on JetPack 7 "
            "the two NVPL libraries. Where that set changes, PACKAGES of this test changes "
            "with the lock" % (lock_rel(target), sorted(names), sorted(PACKAGES[target])))


def own_line(target, name="example-package", version="1.0-1"):
    """A line in the form of a lock, for a lock of the test's own: the
    package and the digest are made up."""
    return "%s %s %s%s_%s_arm64.deb %s" % (
        name, version, REPOSITORIES[target], name, version, "0" * 64)


def own_lock(tmp_path, target, text):
    """A tree of the test's own that holds the target's lock with the
    content ``text``. Gives the tree's root."""
    root = str(tmp_path)
    directory = os.path.join(root, *ENGINE_ENV.split("/"), target)
    os.makedirs(directory)
    with open(os.path.join(directory, LOCK), "w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    return root


def other(target):
    """The engine's other target."""
    return next(name for name in TARGETS if name != target)


#: What a refusal says of a line that is no lock line, and of a lock line
#: whose address is not the one of its package.
NOT_A_LINE = "is not `<name> <version> <address> <sha256>`"
NOT_THE_ADDRESS = "and not https://developer.download.nvidia.com/compute/cuda/repos/"
#: Lines of another form than a lock's, each as a function of the target,
#: with what the refusal says.
OTHER_FORMS = [
    pytest.param(lambda t: own_line(t)[:-65], NOT_A_LINE, id="no digest"),
    pytest.param(lambda t: own_line(t)[:-1], NOT_A_LINE, id="a short digest"),
    pytest.param(lambda t: own_line(t)[:-64] + "A" * 64, NOT_A_LINE, id="a digest in upper case"),
    pytest.param(lambda t: own_line(t) + " " + "1" * 64, NOT_A_LINE, id="two digests"),
    pytest.param(lambda t: own_line(t).replace(" ", "  ", 1), NOT_A_LINE, id="two blanks"),
    pytest.param(lambda t: own_line(t).replace(" ", "\t", 1), NOT_A_LINE, id="a tab"),
    pytest.param(lambda t: " " + own_line(t), NOT_A_LINE, id="a blank in front"),
    pytest.param(lambda t: own_line(t) + " ", NOT_A_LINE, id="a blank behind"),
    pytest.param(lambda t: own_line(t).replace(" 1.0-1 ", " "), NOT_A_LINE, id="no version"),
    pytest.param(
        lambda t: own_line(t).replace(" 1.0-1 ", " 1:1.0-1 "), NOT_A_LINE,
        id="a version with an epoch"),
    pytest.param(
        lambda t: "example-package==1.0-1 --hash=sha256:" + "0" * 64, NOT_A_LINE,
        id="the form of a pip lock"),
    pytest.param(lambda t: "# a comment", NOT_A_LINE, id="a comment"),
    pytest.param(lambda t: "", NOT_A_LINE, id="a blank line"),
    pytest.param(
        lambda t: own_line(t).replace("https://", "http://"), NOT_THE_ADDRESS,
        id="not over HTTPS"),
    pytest.param(
        lambda t: own_line(t).replace("developer.download.nvidia.com", "packages.example.com"),
        NOT_THE_ADDRESS, id="another host"),
    pytest.param(
        lambda t: own_line(t).replace(REPOSITORIES[t], REPOSITORIES[other(t)]), NOT_THE_ADDRESS,
        id="the repository of the other target"),
    pytest.param(
        lambda t: own_line(t).replace("_1.0-1_arm64.deb", "_1.1-1_arm64.deb"), NOT_THE_ADDRESS,
        id="the file of another version"),
    pytest.param(
        lambda t: own_line(t).replace("example-package_", "other-package_"), NOT_THE_ADDRESS,
        id="the file of another package"),
    pytest.param(
        lambda t: own_line(t).replace("_arm64.deb", "_amd64.deb"), NOT_THE_ADDRESS,
        id="the file of another architecture"),
    pytest.param(
        lambda t: own_line(t).replace("_arm64.deb", "_arm64.deb?download=1"), NOT_THE_ADDRESS,
        id="a query behind the file"),
]


@pytest.mark.parametrize("target", TARGETS)
class TestAnotherFormIsRefused:
    def test_lines_in_the_form_of_a_lock_are_read(self, target, tmp_path):
        """Guards against a reader that refuses every line."""
        text = own_line(target) + "\n" + own_line(target, "other-package", "2.0~rc1+b2-3") + "\n"
        assert lock_entries(target, own_lock(tmp_path, target, text)) == [
            Entry(
                "example-package", "1.0-1",
                REPOSITORIES[target] + "example-package_1.0-1_arm64.deb", "0" * 64),
            Entry(
                "other-package", "2.0~rc1+b2-3",
                REPOSITORIES[target] + "other-package_2.0~rc1+b2-3_arm64.deb", "0" * 64),
        ]

    @pytest.mark.parametrize("line, refusal", OTHER_FORMS)
    def test_a_line_of_another_form(self, target, tmp_path, line, refusal):
        # A line in the form of a lock is read, so the line after it is what is refused.
        root = own_lock(tmp_path, target, own_line(target) + "\n" + line(target) + "\n")
        with pytest.raises(AssertionError, match="line 2: .*" + re.escape(refusal)):
            lock_entries(target, root)

    @pytest.mark.parametrize(
        "text, refusal",
        [
            pytest.param(lambda t: "", "names no package", id="an empty lock"),
            pytest.param(lambda t: own_line(t), "ends in a line feed", id="no last line end"),
            pytest.param(
                lambda t: own_line(t) + "\r\n", "ends in a line feed",
                id="a carriage return before the line feed"),
        ],
    )
    def test_a_lock_of_another_form(self, target, tmp_path, text, refusal):
        with pytest.raises(AssertionError, match=refusal):
            lock_entries(target, own_lock(tmp_path, target, text(target)))
