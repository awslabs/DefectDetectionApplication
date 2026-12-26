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
"""Tests of ``src/backend/apt_snapshot/use_apt_snapshot.sh``, the script that
points the apt steps of a backend image build at Ubuntu's snapshot service
(README.md, section 4.9).

The script rewrites the apt sources of the image that is being built, so
that every apt call after it reads Ubuntu's archive and each PPA as they
were at a timestamp of ``apt_snapshot/<variant>/snapshots``, and puts the
sources back at the end of the build.

What is pinned:

* the snapshots file: its three kinds of line, and that anything else stops
  the script and names the line;
* ``applies``: exit code 0 in an image of the file's architecture and
  release, 1 in any other, and no output;
* each kind of entry is rewritten: the one-line form and the deb822 form,
  Ubuntu's archive under its three hosts, a PPA under its two, an entry that
  is rewritten already; a PPA takes the timestamp of its own line when the
  group has one; NVIDIA's repositories stay as they are; everything else in
  a file stays as it is, byte for byte;
* an entry of any other host stops the script before a file is changed, and
  the message names the entry and its file;
* ``restore`` gives every file back byte for byte and removes the kept
  originals; a file that another step changed after the script had kept its
  original stops the script, because ``restore`` would lose that change;
* a snapshots file for another architecture or release changes nothing;
* the one fetch without the check of the server's TLS certificate stays
  narrow. The two options that switch the check off stand in this script
  only, on two commands, name the host of the snapshot service, and stand
  behind the test for the certificate file. No backend Dockerfile and no
  script of the build context switches off a check of apt.

The script runs under ``sh`` with ``APT_SNAPSHOT_ROOT`` set to a directory of
the test, where it works on copies of sources files and runs no ``apt-get``.
No image, no network. Runs under ``--noconftest``.

Run (finite, non-watch):
    python3 -m pytest test/backend-test/build_save_pkgs/test_use_apt_snapshot_script.py \
        -p no:cacheprovider --noconftest -v
"""
import os
import re
import subprocess

import pytest

from _save_support import REPO_ROOT, logical_lines, split_segments, tokenize

BACKEND = os.path.join(REPO_ROOT, "src", "backend")
SCRIPT_REL = "src/backend/apt_snapshot/use_apt_snapshot.sh"
SCRIPT = os.path.join(REPO_ROOT, *SCRIPT_REL.split("/"))
PREFIX = "use_apt_snapshot:"
DOCKERFILES = (
    "Dockerfile", "Dockerfile.jp5", "Dockerfile.jp6", "Dockerfile.jp7", "Dockerfile.x86_64_nvidia",
)

EARLY = "20260904T174022Z"
MAIN = "20261214T053929Z"
PPA_EARLY = "20261213T184706Z"
UBUNTU = "https://snapshot.ubuntu.com/ubuntu/%s/"
PPA = "https://snapshot.ppa.launchpadcontent.net/%s/ubuntu/%s/"

SNAPSHOTS = (
    "# The timestamps of a test.\n"
    "architecture arm64\n"
    "release 22.04\n"
    "\n"
    "group early ubuntu %s\n"
    "group early ppa:deadsnakes/ppa %s\n"
    "group main ubuntu %s\n"
) % (EARLY, PPA_EARLY, MAIN)

PORTS_LIST = (
    "# See http://help.ubuntu.com/community/UpgradeNotes\n"
    "deb http://ports.ubuntu.com/ubuntu-ports/ jammy main restricted\n"
    "# deb-src http://ports.ubuntu.com/ubuntu-ports/ jammy main restricted\n"
    "\n"
    "deb http://ports.ubuntu.com/ubuntu-ports/ jammy-updates main restricted\n"
    "deb http://ports.ubuntu.com/ubuntu-ports/ jammy-security universe\n"
)


class Image:
    """A directory that stands for the image: ``etc/apt`` with sources files."""

    def __init__(self, tmp_path, architecture="arm64", release="22.04"):
        self.root = tmp_path / "image"
        self.apt = self.root / "etc" / "apt"
        (self.apt / "sources.list.d").mkdir(parents=True)
        self.architecture, self.release = architecture, release
        self.data = tmp_path / "snapshots"
        self.data.write_text(SNAPSHOTS, encoding="utf-8")
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        # An apt-get that leaves a mark, first on the PATH: the script must not run it.
        self.mark = tmp_path / "apt-get-was-run"
        fake = self.bin / "apt-get"
        fake.write_text("#!/bin/sh\necho run >> '%s'\n" % self.mark, encoding="utf-8")
        fake.chmod(0o755)

    def write(self, name, text):
        """Write a sources file; ``name`` is relative to ``etc/apt``."""
        path = self.apt / name
        path.write_bytes(text.encode("utf-8"))
        return path

    def read(self, name):
        return (self.apt / name).read_bytes().decode("utf-8")

    def files(self):
        """``{path relative to etc/apt: bytes}`` of every file under it."""
        found = {}
        for directory, _, names in os.walk(str(self.apt)):
            for name in names:
                path = os.path.join(directory, name)
                with open(path, "rb") as handle:
                    found[os.path.relpath(path, str(self.apt))] = handle.read()
        return found

    def originals(self):
        return self.root / "apt_snapshot" / "original"

    def run(self, mode, data=None):
        """Run the script; return its exit code and the lines of its two outputs."""
        environment = {
            "PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", ""),
            "APT_SNAPSHOT_ROOT": str(self.root),
            "APT_SNAPSHOT_ARCH": self.architecture,
            "APT_SNAPSHOT_RELEASE": self.release,
        }
        done = subprocess.run(
            ["sh", SCRIPT, str(data or self.data), mode],
            env=environment, capture_output=True, text=True, timeout=120,
        )
        assert not self.mark.exists(), "the script ran apt-get although APT_SNAPSHOT_ROOT is set"
        return done.returncode, done.stdout.splitlines(), done.stderr.splitlines()

    def group(self, name):
        """Run a group, which has to succeed; return the one line it prints."""
        code, out, err = self.run(name)
        assert code == 0 and not err and len(out) == 1, (code, out, err)
        assert out[0].startswith("%s group %s: " % (PREFIX, name)), out
        return out[0]


@pytest.fixture
def image(tmp_path):
    return Image(tmp_path)


def entries(text):
    """The lines of a sources file that are entries or ``URIs:`` fields."""
    return [line for line in text.splitlines() if re.match(r"(deb|deb-src|URIs:)\s", line)]


class TestTheSnapshotsFile:
    def test_comments_blank_lines_and_a_last_line_without_a_line_end_are_read(self, image):
        image.write("sources.list", PORTS_LIST)
        image.data.write_text(
            "\n#architecture amd64\narchitecture arm64\n  release   22.04  \n"
            "group main ubuntu %s" % MAIN, encoding="utf-8")
        assert image.run("applies") == (0, [], [])
        assert "Ubuntu's archive as of %s" % MAIN in image.group("main")

    @pytest.mark.parametrize(
        "line, what",
        [
            ("snapshot 20260904T174022Z", "is not an entry that this script reads"),
            ("group early ubuntu", "is not `group <name> ubuntu|ppa:<owner>/<name> <timestamp>`"),
            ("group early ubuntu 20260904T174022Z # the reference's first layer",
             "is not `group <name> ubuntu|ppa:<owner>/<name> <timestamp>`"),
            ("group early ubuntu 2026-09-04", "`2026-09-04` is not a timestamp of the form"),
            ("group early ubuntu 20260904T174022", "is not a timestamp of the form"),
            ("group early ubuntu 20260904t174022z", "is not a timestamp of the form"),
            ("group early ubuntu latest", "`latest` is not a timestamp of the form"),
            ("group restore ubuntu 20260904T174022Z", "`restore` cannot be the name of a group"),
            ("group applies ubuntu 20260904T174022Z", "`applies` cannot be the name of a group"),
            ("group Early ubuntu 20260904T174022Z", "`Early` cannot be the name of a group"),
            ("group early debian 20260904T174022Z",
             "`debian` is neither `ubuntu` nor `ppa:<owner>/<name>`"),
            ("group early ppa:deadsnakes 20260904T174022Z",
             "`ppa:deadsnakes` is neither `ubuntu` nor `ppa:<owner>/<name>`"),
            ("group early ppa:a/b/c 20260904T174022Z", "is neither `ubuntu` nor"),
            ("group early ubuntu 20260904T174023Z",
             "names `ubuntu` of the group `early` a second time"),
            ("architecture amd64", "names the architecture a second time"),
            ("architecture", "is not `architecture <name>`"),
            ("release 24.04", "names the release a second time"),
            ("release 22.04 jammy", "is not `release <version>`"),
        ],
    )
    def test_any_other_line_stops_the_script_and_is_named(self, image, line, what):
        image.write("sources.list", PORTS_LIST)
        before = image.files()
        image.data.write_text(SNAPSHOTS + line + "\n", encoding="utf-8")
        for mode in ("early", "restore", "applies"):
            code, out, err = image.run(mode)
            assert code == 2 and not out, (mode, code, out)
            assert len(err) == 1 and err[0].startswith(
                "%s ERROR: %s, line 8" % (PREFIX, image.data)), err
            assert what in err[0], err[0]
        assert image.files() == before

    @pytest.mark.parametrize("missing", ["architecture", "release"])
    def test_a_file_without_its_architecture_or_release_stops_the_script(self, image, missing):
        image.write("sources.list", PORTS_LIST)
        kept = [line for line in SNAPSHOTS.splitlines() if not line.startswith(missing)]
        image.data.write_text("\n".join(kept) + "\n", encoding="utf-8")
        code, out, err = image.run("early")
        assert code == 2 and not out
        assert err == ["%s ERROR: %s names no %s" % (PREFIX, image.data, missing)]

    def test_a_group_that_the_file_does_not_name_stops_the_script(self, image):
        image.write("sources.list", PORTS_LIST)
        before = image.files()
        code, out, err = image.run("late")
        assert code == 2 and not out
        assert err == [
            "%s ERROR: %s has no line `group late ubuntu <timestamp>`" % (PREFIX, image.data)]
        assert image.files() == before

    def test_a_file_that_is_not_there_stops_the_script(self, image, tmp_path):
        code, out, err = image.run("early", data=tmp_path / "absent")
        assert code == 2 and not out
        assert err == ["%s ERROR: there is no file %s" % (PREFIX, tmp_path / "absent")]

    def test_the_script_takes_two_arguments(self, image):
        done = subprocess.run(
            ["sh", SCRIPT, str(image.data)], capture_output=True, text=True, timeout=120,
            env={"PATH": os.environ.get("PATH", ""), "APT_SNAPSHOT_ROOT": str(image.root)})
        assert done.returncode == 2 and done.stderr.startswith(PREFIX + " ERROR: usage: ")


class TestApplies:
    @pytest.mark.parametrize(
        "architecture, release, code",
        [
            ("arm64", "22.04", 0),
            ("amd64", "22.04", 1),
            ("arm64", "24.04", 1),
            ("amd64", "20.04", 1),
        ],
    )
    def test_the_exit_code_says_whether_the_file_is_for_this_image(
        self, tmp_path, architecture, release, code
    ):
        image = Image(tmp_path, architecture, release)
        image.write("sources.list", PORTS_LIST)
        before = image.files()
        assert image.run("applies") == (code, [], [])
        assert image.files() == before and not image.originals().exists()


class TestEachKindOfEntryIsRewritten:
    def test_the_one_line_form_and_nothing_else_in_the_file(self, image):
        image.write("sources.list", PORTS_LIST)
        line = image.group("early")
        assert line == (
            "%s group early: the sources name Ubuntu's archive as of %s (1 of 1 sources files "
            "rewritten). APT_SNAPSHOT_ROOT is set: apt-get was not run." % (PREFIX, EARLY))
        assert image.read("sources.list") == PORTS_LIST.replace(
            "deb http://ports.ubuntu.com/ubuntu-ports/", "deb " + UBUNTU % EARLY)
        assert image.read("sources.list").count("# deb-src http://ports.ubuntu.com/") == 1

    @pytest.mark.parametrize(
        "entry",
        [
            "deb http://archive.ubuntu.com/ubuntu/ jammy main restricted",
            "deb http://archive.ubuntu.com/ubuntu jammy main",
            "deb https://us.archive.ubuntu.com/ubuntu/ jammy-updates universe",
            "deb http://nova.clouds.archive.ubuntu.com/ubuntu/ jammy multiverse",
            "deb http://security.ubuntu.com/ubuntu/ jammy-security main restricted",
            "deb http://ports.ubuntu.com/ubuntu-ports jammy-backports main",
            "deb http://ports.ubuntu.com/ jammy main",
            "deb-src http://archive.ubuntu.com/ubuntu/ jammy main",
            "deb [arch=arm64] http://ports.ubuntu.com/ubuntu-ports/ jammy main",
            "deb [ arch=arm64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg ] "
            "http://ports.ubuntu.com/ubuntu-ports/ jammy main",
            "  deb\thttp://archive.ubuntu.com/ubuntu/\tjammy main",
            "deb https://snapshot.ubuntu.com/ubuntu/20260101T000000Z/ jammy main",
        ],
    )
    def test_ubuntus_archive_under_each_of_its_hosts(self, image, entry):
        image.write("sources.list", entry + "\n")
        image.group("early")
        uri = [word for word in entry.split() if "://" in word][0]
        assert image.read("sources.list") == entry.replace(uri, UBUNTU % EARLY) + "\n"

    @pytest.mark.parametrize(
        "uri",
        [
            "https://ppa.launchpadcontent.net/ubuntu-toolchain-r/test/ubuntu",
            "https://ppa.launchpadcontent.net/ubuntu-toolchain-r/test/ubuntu/",
            "http://ppa.launchpad.net/ubuntu-toolchain-r/test/ubuntu",
            "https://snapshot.ppa.launchpadcontent.net/ubuntu-toolchain-r/test/ubuntu/"
            "20260101T000000Z/",
        ],
    )
    def test_a_ppa_takes_the_timestamp_of_ubuntus_archive(self, image, uri):
        image.write("sources.list", PORTS_LIST)
        image.write("sources.list.d/ubuntu-toolchain-r-test.list", "deb %s jammy main\n" % uri)
        line = image.group("early")
        assert "Ubuntu's archive as of %s, ppa:ubuntu-toolchain-r/test as of %s (2 of 2" % (
            EARLY, EARLY) in line, line
        assert image.read("sources.list.d/ubuntu-toolchain-r-test.list") == (
            "deb %s jammy main\n" % (PPA % ("ubuntu-toolchain-r/test", EARLY)))

    def test_a_ppa_that_the_group_names_takes_its_own_timestamp(self, image):
        image.write("sources.list", PORTS_LIST)
        image.write(
            "sources.list.d/deadsnakes-ubuntu-ppa-jammy.list",
            "deb https://ppa.launchpadcontent.net/deadsnakes/ppa/ubuntu/ jammy main\n"
            "# deb-src https://ppa.launchpadcontent.net/deadsnakes/ppa/ubuntu/ jammy main\n")
        line = image.group("early")
        assert "Ubuntu's archive as of %s, ppa:deadsnakes/ppa as of %s (2 of 2" % (
            EARLY, PPA_EARLY) in line, line
        assert image.read("sources.list.d/deadsnakes-ubuntu-ppa-jammy.list") == (
            "deb %s jammy main\n"
            "# deb-src https://ppa.launchpadcontent.net/deadsnakes/ppa/ubuntu/ jammy main\n"
            % (PPA % ("deadsnakes/ppa", PPA_EARLY)))
        # The group `main` names no PPA: every source takes its one timestamp.
        line = image.group("main")
        assert "Ubuntu's archive as of %s, ppa:deadsnakes/ppa as of %s (2 of 2" % (
            MAIN, MAIN) in line, line
        assert entries(image.read("sources.list.d/deadsnakes-ubuntu-ppa-jammy.list")) == [
            "deb %s jammy main" % (PPA % ("deadsnakes/ppa", MAIN))]

    def test_the_deb822_form(self, image):
        image.release = "24.04"
        image.data.write_text(SNAPSHOTS.replace("22.04", "24.04"), encoding="utf-8")
        ubuntu = (
            "# Ubuntu sources have moved to this file.\n"
            "Types: deb\n"
            "URIs: http://ports.ubuntu.com/ubuntu-ports/\n"
            "Suites: noble noble-updates noble-backports\n"
            "Components: main universe restricted multiverse\n"
            "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n"
            "\n"
            "Types: deb\n"
            "URIs:   http://archive.ubuntu.com/ubuntu/   http://security.ubuntu.com/ubuntu/\n"
            " http://ports.ubuntu.com/ubuntu-ports/\n"
            "Suites: noble-security\n"
            "Components: main universe restricted multiverse\n"
            "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n"
        )
        deadsnakes = (
            "Types: deb\n"
            "URIs: https://ppa.launchpadcontent.net/deadsnakes/ppa/ubuntu/\n"
            "Suites: noble\n"
            "Components: main\n"
            "Signed-By: \n"
            " -----BEGIN PGP PUBLIC KEY BLOCK-----\n"
            " .\n"
            " mQINBFl8fYEBEADQmGR6pDB1+Q==\n"
            " -----END PGP PUBLIC KEY BLOCK-----\n"
        )
        image.write("sources.list", "")
        image.write("sources.list.d/ubuntu.sources", ubuntu)
        image.write("sources.list.d/deadsnakes-ubuntu-ppa-noble.sources", deadsnakes)
        line = image.group("early")
        assert "(2 of 3 sources files rewritten)" in line, line
        new = UBUNTU % EARLY
        assert image.read("sources.list.d/ubuntu.sources") == ubuntu.replace(
            "URIs: http://ports.ubuntu.com/ubuntu-ports/", "URIs: " + new
        ).replace(
            "URIs:   http://archive.ubuntu.com/ubuntu/   http://security.ubuntu.com/ubuntu/",
            "URIs: %s %s" % (new, new)
        ).replace(" http://ports.ubuntu.com/ubuntu-ports/", " " + new)
        assert image.read("sources.list.d/deadsnakes-ubuntu-ppa-noble.sources") == (
            deadsnakes.replace(
                "https://ppa.launchpadcontent.net/deadsnakes/ppa/ubuntu/",
                PPA % ("deadsnakes/ppa", PPA_EARLY)))

    def test_nvidias_repositories_stay_as_they_are(self, image):
        nvidia = (
            "deb http://ports.ubuntu.com/ubuntu-ports/ focal main\n"
            "deb https://repo.download.nvidia.com/jetson/common r35.4 main\n")
        cuda = (
            "deb [signed-by=/usr/share/keyrings/cuda-archive-keyring.gpg] "
            "https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa /\n")
        image.write("sources.list", nvidia)
        image.write("sources.list.d/cuda.list", cuda)
        line = image.group("early")
        assert line == (
            "%s group early: the sources name Ubuntu's archive as of %s; left as they are, the "
            "snapshot service does not keep them: developer.download.nvidia.com "
            "repo.download.nvidia.com (1 of 2 sources files rewritten). APT_SNAPSHOT_ROOT is "
            "set: apt-get was not run." % (PREFIX, EARLY))
        assert image.read("sources.list") == nvidia.replace(
            "http://ports.ubuntu.com/ubuntu-ports/", UBUNTU % EARLY)
        assert image.read("sources.list.d/cuda.list") == cuda
        assert sorted(os.listdir(str(image.originals()))) == ["sources.list", "sources.list.d"]
        assert os.listdir(str(image.originals() / "sources.list.d")) == []

    def test_a_group_whose_timestamps_are_in_place_changes_nothing_and_says_so(self, image):
        image.write("sources.list", PORTS_LIST)
        image.group("early")
        after = image.files()
        line = image.group("early")
        assert line == (
            "%s group early: nothing to do, the sources carry its timestamps already "
            "(Ubuntu's archive as of %s)" % (PREFIX, EARLY))
        assert image.files() == after

    def test_the_next_group_gives_every_entry_its_timestamp(self, image):
        image.write("sources.list", PORTS_LIST)
        image.group("early")
        image.group("main")
        assert image.read("sources.list") == PORTS_LIST.replace(
            "deb http://ports.ubuntu.com/ubuntu-ports/", "deb " + UBUNTU % MAIN)

    def test_a_last_line_without_a_line_end_stays_without_one(self, image):
        image.write("sources.list", PORTS_LIST)
        image.write(
            "sources.list.d/ubuntu-toolchain-r-test.list",
            "deb https://ppa.launchpadcontent.net/ubuntu-toolchain-r/test/ubuntu jammy main")
        image.group("early")
        assert image.read("sources.list.d/ubuntu-toolchain-r-test.list") == (
            "deb %s jammy main" % (PPA % ("ubuntu-toolchain-r/test", EARLY)))

    def test_no_apt_get_runs_under_the_root_of_a_test(self, image):
        image.write("sources.list", PORTS_LIST)
        assert "APT_SNAPSHOT_ROOT is set: apt-get was not run." in image.group("early")
        assert not image.mark.exists()


class TestAnEntryOfAnotherHostStopsTheScript:
    @pytest.mark.parametrize(
        "uri",
        [
            "https://download.docker.com/linux/ubuntu",
            "http://old-releases.ubuntu.com/ubuntu/",
            "http://archive.ubuntu.com/debian/",
            "http://ports.ubuntu.com/ubuntu/",
            "http://archive.canonical.com/ubuntu",
            "https://esm.ubuntu.com/apps/ubuntu",
            "https://ppa.launchpadcontent.net/deadsnakes/ppa",
            "https://ppa.launchpadcontent.net/deadsnakes/ubuntu",
            "https://snapshot.ubuntu.com/ubuntu/",
            "https://snapshot.ppa.launchpadcontent.net/deadsnakes/ppa/ubuntu/",
            "http://l4t-repo.nvidia.com/common",
            "file:/var/local/mirror",
            "cdrom:[Ubuntu]/",
        ],
    )
    @pytest.mark.parametrize("form", ["one-line", "deb822"])
    def test_the_entry_and_its_file_are_named_and_nothing_is_changed(self, image, uri, form):
        image.write("sources.list", PORTS_LIST)
        if form == "one-line":
            other = image.write(
                "sources.list.d/other.list", "deb [arch=arm64] %s jammy stable\n" % uri)
        else:
            other = image.write(
                "sources.list.d/other.sources",
                "Types: deb\nURIs: %s\nSuites: jammy\nComponents: stable\n" % uri)
        before = image.files()
        code, out, err = image.run("early")
        assert code == 2 and not out, (code, out, err)
        assert err[0] == "%s ERROR: %s names a source that this script does not know: %s" % (
            PREFIX, other, uri), err
        assert len(err) == 2 and "would not be held" in err[1], err
        assert image.files() == before
        assert not image.originals().exists()

    def test_sources_without_ubuntus_archive_stop_the_script(self, image):
        image.write("sources.list", "# nothing\n")
        image.write(
            "sources.list.d/cuda.list",
            "deb https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2204/arm64 /\n")
        before = image.files()
        code, out, err = image.run("early")
        assert code == 2 and not out
        assert err == [
            "%s ERROR: no file of %s names Ubuntu's archive: there is nothing to point at the "
            "snapshot" % (PREFIX, image.apt)]
        assert image.files() == before


class TestRestore:
    def test_every_file_is_given_back_byte_for_byte(self, image):
        """The sequence of a build: the first call, a PPA added by a step, the
        same group again, the next group, the restore."""
        image.write("sources.list", PORTS_LIST)
        image.write("sources.list.d/cuda.list", "deb https://repo.download.nvidia.com/x r35 main\n")
        image.group("early")
        image.write(
            "sources.list.d/deadsnakes-ubuntu-ppa-jammy.list",
            "deb https://ppa.launchpadcontent.net/deadsnakes/ppa/ubuntu/ jammy main\n"
            "# deb-src https://ppa.launchpadcontent.net/deadsnakes/ppa/ubuntu/ jammy main\n")
        image.write(
            "sources.list.d/ubuntu-toolchain-r-test.list",
            "deb https://ppa.launchpadcontent.net/ubuntu-toolchain-r/test/ubuntu jammy main")
        as_the_steps_wrote_them = dict(image.files(), **{"sources.list": PORTS_LIST.encode()})
        image.group("early")
        image.group("main")
        assert image.files() != as_the_steps_wrote_them
        assert sorted(os.listdir(str(image.originals() / "sources.list.d"))) == [
            "deadsnakes-ubuntu-ppa-jammy.list", "ubuntu-toolchain-r-test.list"]
        code, out, err = image.run("restore")
        assert (code, err) == (0, [])
        assert out == [
            "%s restored: the sources files of %s are as they were before this script changed "
            "them (files put back: 3). apt reads the live archive again." % (PREFIX, image.apt)]
        assert image.files() == as_the_steps_wrote_them
        assert not image.originals().exists()

    def test_a_second_restore_finds_nothing_to_do(self, image):
        image.write("sources.list", PORTS_LIST)
        image.group("early")
        assert image.run("restore")[0] == 0
        before = image.files()
        code, out, err = image.run("restore")
        assert (code, err) == (0, [])
        assert out == [
            "%s nothing to restore: this script has kept no original of a file of %s" % (
                PREFIX, image.apt)]
        assert image.files() == before

    def test_a_file_that_a_later_step_removed_stays_removed(self, image):
        image.write("sources.list", PORTS_LIST)
        ppa = image.write(
            "sources.list.d/ubuntu-toolchain-r-test.list",
            "deb https://ppa.launchpadcontent.net/ubuntu-toolchain-r/test/ubuntu jammy main\n")
        image.group("early")
        ppa.unlink()
        code, out, err = image.run("restore")
        assert (code, err) == (0, [])
        assert len(out) == 1 and "(files put back: 1)" in out[0], out
        assert image.files() == {"sources.list": PORTS_LIST.encode()}

    def test_a_file_that_another_step_changed_after_its_original_was_kept_stops_the_script(
        self, image
    ):
        """``restore`` puts the kept original back. An entry that a step
        appends to a file after the script has rewritten it would be lost."""
        image.write("sources.list", PORTS_LIST)
        image.group("early")
        with open(str(image.apt / "sources.list"), "a", encoding="utf-8") as handle:
            handle.write("deb http://ports.ubuntu.com/ubuntu-ports/ jammy-backports main\n")
        before = image.files()
        code, out, err = image.run("early")
        assert code == 2 and not out
        assert len(err) == 1 and err[0].startswith(
            "%s ERROR: %s was changed by another step after this script had kept its original"
            % (PREFIX, image.apt / "sources.list")), err
        assert "in a file of its own under %s" % (image.apt / "sources.list.d") in err[0]
        assert image.files() == before

    @pytest.mark.parametrize("architecture, release", [("amd64", "22.04"), ("arm64", "20.04")])
    def test_a_file_for_another_image_changes_nothing(self, tmp_path, architecture, release):
        image = Image(tmp_path, architecture, release)
        image.write("sources.list", PORTS_LIST)
        before = image.files()
        said = (
            "%s not used: %s is for arm64 and Ubuntu 22.04, and this image is %s and Ubuntu %s. "
            "apt reads its sources as they are." % (PREFIX, image.data, architecture, release))
        for mode in ("early", "main", "restore"):
            assert image.run(mode) == (0, [said], []), mode
        assert image.run("applies") == (1, [], [])
        assert image.files() == before and not image.originals().exists()


def _read(*parts):
    with open(os.path.join(REPO_ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


def script_commands():
    """The simple commands of the script, each with the number of its first
    line and its words. Comments are not commands."""
    found = []
    for lineno, pieces in logical_lines(_read(*SCRIPT_REL.split("/"))):
        for segment in split_segments(tokenize(pieces)):
            words = [token.text for token in segment if not token.op]
            if words:
                found.append((lineno, words))
    return found


def build_context_texts():
    """``{path relative to the repository: text}`` of the files that say how a
    backend image installs: the five Dockerfiles, every shell script of the
    build context, and what stands beside this script. Not read: the copy of
    the SDK builder's sources that a build stages in ``src/backend/edgemlsdk``,
    which git ignores and no step of a backend image runs."""
    paths = [os.path.join(BACKEND, name) for name in DOCKERFILES]
    for directory, directories, names in os.walk(BACKEND):
        if directory == BACKEND and "edgemlsdk" in directories:
            directories.remove("edgemlsdk")
        for name in names:
            path = os.path.join(directory, name)
            if name.endswith(".sh") or os.path.dirname(path).startswith(
                    os.path.join(BACKEND, "apt_snapshot")):
                paths.append(path)
    texts = {}
    for path in sorted(set(paths)):
        with open(path, encoding="utf-8", errors="replace") as handle:
            texts[os.path.relpath(path, REPO_ROOT).replace(os.sep, "/")] = handle.read()
    return texts


PEER = "Acquire::https::snapshot.ubuntu.com::Verify-Peer=false"
HOST = "Acquire::https::snapshot.ubuntu.com::Verify-Host=false"
FETCH_OPTIONS = [
    "-o", PEER,
    "-o", HOST,
    "-o", "Dir::Etc::sourcelist=$bootstrap",
    "-o", "Dir::Etc::sourceparts=-",
]
#: What switches off a check that apt makes of a repository or of a package.
#: Compared without regard to case, as apt reads its options.
SWITCHES_A_CHECK_OFF = (
    "trusted=yes", "allow-insecure", "allow-weak", "allow-downgrade-to-insecure",
    "AllowUnauthenticated", "--allow-unauthenticated", "--force-yes",
    "AllowInsecureRepositories", "AllowWeakRepositories", "AllowDowngradeToInsecureRepositories",
)


class TestTheOneFetchWithoutTheCertificateCheckStaysNarrow:
    def test_the_two_options_stand_on_two_commands_of_this_script_and_nowhere_else(self):
        found = {
            path: re.findall(r"\S*Verify-\S*", text)
            for path, text in build_context_texts().items()
        }
        found = {path: words for path, words in found.items() if words}
        assert found == {SCRIPT_REL: [PEER, HOST, PEER, HOST]}, (
            "the options that switch off the check of a server's TLS certificate stand on the "
            "two commands of use_apt_snapshot.sh that fetch ca-certificates into an image "
            "without certificates, with the host of the snapshot service in their name, and "
            "nowhere else, not in a comment either. Found: %s" % found)

    def test_the_two_commands_are_the_update_and_the_install_of_ca_certificates(self):
        fetch = [words for _, words in script_commands() if any("Verify-" in w for w in words)]
        assert fetch == [
            ["apt-get"] + FETCH_OPTIONS + ["update"],
            ["apt-get"] + FETCH_OPTIONS + ["install", "-y", "--no-install-recommends",
                                           "ca-certificates"],
        ], fetch

    def test_every_other_apt_command_of_the_script_checks_the_certificate(self):
        apt = [
            (lineno, words) for lineno, words in script_commands()
            if re.fullmatch(r"(?:[^=]*/)?apt(-[a-z]+)?", words[0])
        ]
        assert len(apt) == 3, apt
        assert [words for _, words in apt if not any("Verify-" in w for w in words)] == [
            ["apt-get", "update"]], apt
        assert apt[-1][1] == ["apt-get", "update"], (
            "the update that the apt steps of the build rely on runs after the fetch, "
            "with no option")

    def test_the_fetch_stands_behind_the_test_for_the_certificate_file(self):
        lines = _read(*SCRIPT_REL.split("/")).split("\n")
        assert "CERTIFICATES=$ROOT/etc/ssl/certs/ca-certificates.crt" in lines
        assert "SERVICE=snapshot.ubuntu.com" in lines
        test = 'if [ ! -e "$CERTIFICATES" ]; then'
        opening = [n for n, line in enumerate(lines, 1) if line == test]
        assert len(opening) == 1, opening
        closing = min(n for n, line in enumerate(lines, 1) if n > opening[0] and line == "fi")
        fetch = [n for n, words in script_commands() if any("Verify-" in w for w in words)]
        assert len(fetch) == 2 and all(opening[0] < n < closing for n in fetch), (
            opening, fetch, closing)
        # The sources of the fetch: the `main` component of the release, of
        # -updates and of -security, from the snapshot, and nothing else.
        block = lines[opening[0]:closing - 1]
        sources = [line.strip() for line in block if line.strip().startswith('echo "deb ')]
        assert sources == [
            'echo "deb https://$SERVICE/ubuntu/$UBUNTU_TS/ $codename main"',
            'echo "deb https://$SERVICE/ubuntu/$UBUNTU_TS/ $codename-updates main"',
            'echo "deb https://$SERVICE/ubuntu/$UBUNTU_TS/ $codename-security main"',
        ], sources
        # After it the script stops unless the certificates are there.
        assert any('[ -e "$CERTIFICATES" ] ||' in line for line in block), block

    def test_the_head_of_the_script_says_what_is_switched_off_and_what_still_vouches(self):
        head = []
        for line in _read(*SCRIPT_REL.split("/")).split("\n")[1:]:
            if not line.startswith("#"):
                break
            head.append(line[1:].strip())
        said = " ".join(head)
        for part in (
            "the check of the server's TLS certificate",
            "for the host snapshot.ubuntu.com and no other",
            "has no file /etc/ssl/certs/ca-certificates.crt, and only then",
            "the package `ca-certificates` and the one package it depends on, `openssl`",
            "the signature of Ubuntu's archive key on each index",
            "the SHA256 of each package against that signed index",
            "Neither check is switched off here or anywhere else",
        ):
            assert part in said, "the head of %s no longer says: %s" % (SCRIPT_REL, part)

    def test_nothing_switches_off_a_check_of_apt(self):
        found = []
        for path, text in build_context_texts().items():
            for number, line in enumerate(text.split("\n"), start=1):
                for word in SWITCHES_A_CHECK_OFF:
                    if word.lower() in line.lower():
                        found.append("%s, line %d: %s" % (path, number, word))
                for match in re.finditer(r"Verify-(?:Peer|Host)", line, re.I):
                    before = line[:match.start()]
                    if not before.endswith("Acquire::https::snapshot.ubuntu.com::"):
                        found.append("%s, line %d: %s that names no host or another host" % (
                            path, number, match.group(0)))
        assert not found, (
            "apt checks the signature of each index and the hash of each package, and the "
            "pinned system packages rest on both. These lines switch a check off:\n  %s"
            % "\n  ".join(found))


class TestTheScriptItself:
    def test_it_is_a_script_for_sh_that_stops_at_the_first_failure(self):
        lines = _read(*SCRIPT_REL.split("/")).split("\n")
        assert lines[0] == "#!/bin/sh"
        assert "set -eu" in lines
        done = subprocess.run(["sh", "-n", SCRIPT], capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stderr

    def test_it_changes_the_image_only_under_its_root(self):
        """Every path that the script writes to starts with ``$ROOT``, the
        directory of a test, which is empty in a build."""
        lines = _read(*SCRIPT_REL.split("/")).split("\n")
        for name in ("APT_DIR", "LISTS", "CERTIFICATES", "STATE"):
            assert any(line.startswith("%s=$ROOT/" % name) for line in lines), name
        assert "SAVED=$STATE/original" in lines
        assert "ROOT=${APT_SNAPSHOT_ROOT:-}" in lines
