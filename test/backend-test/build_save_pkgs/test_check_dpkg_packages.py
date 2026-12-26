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
"""Unit tests of ``src/backend/check_dpkg_packages.py``, the script that the
build of each backend image runs after its last step that installs a system
package, to compare what dpkg's status file names with the image's list
(``src/backend/apt_snapshot/<variant>/dpkg-packages.list``; README.md,
section 4.9).

What is pinned:

* a status file that holds exactly the listed packages passes with one ``OK``
  line and exit code 0;
* a package at another version, a package with another status, a package that
  the list does not name and a listed package that is missing each fail with
  exit code 1 and one line that names the package;
* a package is its name with its architecture, so the same name for two
  architectures is two packages;
* versions and statuses compare as text, an epoch, a ``~`` and a ``+``
  included;
* a version ``*`` is not compared. The package and its status still are, and
  the check prints the version that the image has;
* an entry of the status file whose state is ``not-installed`` is not read;
* a list that holds only comments fails and prints every package as a line
  of the list, sorted by name, and a list made of those lines passes: the two
  parts of the README's way to take the packages of a newer snapshot;
* a line that is not three fields with one tab between them, a field of
  another form and a name that appears twice give exit code 2 and name the
  line, and so does a status file that cannot be read;
* without ``--status`` the script reads ``/var/lib/dpkg/status``.

Each test writes its own status file with one paragraph per package, as dpkg
writes them. No image, no dpkg, no network. Runs under ``--noconftest``.

Run (finite, non-watch):
    python3 -m pytest test/backend-test/build_save_pkgs/test_check_dpkg_packages.py \
        -p no:cacheprovider --noconftest -v
"""
import importlib.util
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
SCRIPT = os.path.join(REPO_ROOT, "src", "backend", "check_dpkg_packages.py")


def _load_script():
    spec = importlib.util.spec_from_file_location("check_dpkg_packages", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = _load_script()
PREFIX = "check_dpkg_packages:"
INSTALLED = "install ok installed"
HELD = "hold ok installed"
CONFIG_FILES = "deinstall ok config-files"

_PARAGRAPH = (
    "Package: {package}\n"
    "Status: {status}\n"
    "Priority: optional\n"
    "Section: libs\n"
    "Installed-Size: 128\n"
    "Maintainer: Example Maintainers <maintainers@example.com>\n"
    "Architecture: {architecture}\n"
    "Multi-Arch: same\n"
    "Source: example (1.0-1)\n"
    "Version: {version}\n"
    "Depends: libc6 (>= 2.34)\n"
    "Description: an example package\n"
    " A description continues on lines that begin with a blank.\n"
    " .\n"
    " Version: 0.0 is text of the description and not a field.\n"
)


def status_file(path, *packages, extra=""):
    """Write a status file with one paragraph per ``(package, architecture,
    version, status)``, as dpkg writes it; ``extra`` is appended as it is."""
    paragraphs = [
        _PARAGRAPH.format(
            package=package, architecture=architecture, version=version, status=status
        )
        for package, architecture, version, status in packages
    ]
    path.write_text("\n".join(paragraphs) + extra, encoding="utf-8")
    return path


def line(name, version, status=INSTALLED):
    """A package as a line of the list."""
    return "%s\t%s\t%s" % (name, version, status)


def write_list(path, *lines):
    path.write_text("".join(text + "\n" for text in lines), encoding="utf-8")
    return path


def run(capsys, list_path, status_path):
    """Run the script's ``main``; return its exit code and the lines it printed."""
    code = check.main([str(list_path), "--status", str(status_path)])
    lines = capsys.readouterr().out.splitlines()
    assert lines and all(text.startswith(PREFIX) for text in lines), lines
    return code, lines


def differences(lines):
    """The difference lines of a FAILED report, without prefix and indent."""
    return [text[len(PREFIX) + 3:] for text in lines if text.startswith(PREFIX + "   ")][1:]


class TestEqualSets:
    def test_the_listed_packages_and_nothing_else_pass(self, tmp_path, capsys):
        status = status_file(
            tmp_path / "status",
            ("libssl3", "arm64", "3.0.2-0ubuntu1.31", INSTALLED),
            ("adduser", "all", "3.118ubuntu5", INSTALLED),
        )
        listed = write_list(
            tmp_path / "dpkg-packages.list",
            "# a comment",
            "",
            line("adduser:all", "3.118ubuntu5"),
            line("libssl3:arm64", "3.0.2-0ubuntu1.31"),
        )
        code, lines = run(capsys, listed, status)
        assert code == 0
        assert lines == [
            "{} OK: {}: 2 packages, as listed in {}".format(PREFIX, status, listed)
        ]

    def test_every_status_that_the_images_hold_compares(self, tmp_path, capsys):
        status = status_file(
            tmp_path / "status",
            ("libcublas-12-6", "amd64", "12.6.4.1-1", HELD),
            ("pkgconf", "amd64", "1.8.0-1", CONFIG_FILES),
            ("zlib1g", "amd64", "1:1.2.11.dfsg-2ubuntu9.2", INSTALLED),
        )
        listed = write_list(
            tmp_path / "dpkg-packages.list",
            line("libcublas-12-6:amd64", "12.6.4.1-1", HELD),
            line("pkgconf:amd64", "1.8.0-1", CONFIG_FILES),
            line("zlib1g:amd64", "1:1.2.11.dfsg-2ubuntu9.2"),
        )
        code, lines = run(capsys, listed, status)
        assert code == 0, lines

    def test_a_package_is_its_name_with_its_architecture(self, tmp_path, capsys):
        status = status_file(
            tmp_path / "status",
            ("libc6", "amd64", "2.35-0ubuntu3.18", INSTALLED),
            ("libc6", "i386", "2.35-0ubuntu3.18", INSTALLED),
        )
        both = write_list(
            tmp_path / "both.list",
            line("libc6:amd64", "2.35-0ubuntu3.18"),
            line("libc6:i386", "2.35-0ubuntu3.18"),
        )
        code, lines = run(capsys, both, status)
        assert code == 0, lines
        one = write_list(tmp_path / "one.list", line("libc6:amd64", "2.35-0ubuntu3.18"))
        code, lines = run(capsys, one, status)
        assert code == 1
        assert differences(lines) == [
            "in the image but not listed: " + line("libc6:i386", "2.35-0ubuntu3.18")
        ]

    @pytest.mark.parametrize(
        "version",
        [
            "1:2.34.1-1ubuntu1.15",
            "12.3.0-1ubuntu1~22.04.3",
            "2.23.4-1+cuda12.6",
            "20260816ubuntu0.22.04.2",
        ],
    )
    def test_a_version_compares_as_text(self, tmp_path, capsys, version):
        status = status_file(tmp_path / "status", ("example", "arm64", version, INSTALLED))
        same = write_list(tmp_path / "same.list", line("example:arm64", version))
        code, lines = run(capsys, same, status)
        assert code == 0, lines
        other = write_list(tmp_path / "other.list", line("example:arm64", version + "a"))
        code, lines = run(capsys, other, status)
        assert code == 1
        assert differences(lines) == [
            "other version: example:arm64: {} in the image, {}a listed".format(version, version)
        ]

    def test_an_entry_that_is_not_installed_is_not_read(self, tmp_path, capsys):
        gone = (
            "\nPackage: python3-six\nStatus: purge ok not-installed\nPriority: optional\n"
            "Section: python\nArchitecture: all\n"
        )
        status = status_file(
            tmp_path / "status", ("adduser", "all", "3.118ubuntu5", INSTALLED), extra=gone
        )
        listed = write_list(tmp_path / "dpkg-packages.list", line("adduser:all", "3.118ubuntu5"))
        code, lines = run(capsys, listed, status)
        assert code == 0, lines
        assert lines[0].endswith(": 1 package, as listed in {}".format(listed))


class TestAVersionThatIsNotCompared:
    def test_the_package_passes_at_any_version_and_the_version_is_printed(self, tmp_path, capsys):
        listed = write_list(
            tmp_path / "dpkg-packages.list",
            line("adduser:all", "3.118ubuntu5"),
            line("openssl:arm64", "*"),
            line("panorama:arm64", "*"),
        )
        for day in ("1.0.20261213", "1.0.20261219"):
            status = status_file(
                tmp_path / ("status-" + day),
                ("adduser", "all", "3.118ubuntu5", INSTALLED),
                ("openssl", "arm64", "20260904-1", INSTALLED),
                ("panorama", "arm64", day, INSTALLED),
            )
            code, lines = run(capsys, listed, status)
            assert code == 0, lines
            not_compared = PREFIX + " version not compared, the list holds *: "
            assert lines == [
                "{} OK: {}: 3 packages, as listed in {}".format(PREFIX, status, listed),
                not_compared + "openssl:arm64 20260904-1",
                not_compared + "panorama:arm64 " + day,
            ]

    def test_its_status_is_compared(self, tmp_path, capsys):
        status = status_file(
            tmp_path / "status", ("panorama", "arm64", "1.0.20261219", CONFIG_FILES)
        )
        listed = write_list(tmp_path / "dpkg-packages.list", line("panorama:arm64", "*"))
        code, lines = run(capsys, listed, status)
        assert code == 1
        assert differences(lines) == [
            "other status: panorama:arm64: `deinstall ok config-files` in the image, "
            "`install ok installed` listed"
        ]

    def test_the_package_has_to_be_there(self, tmp_path, capsys):
        status = status_file(tmp_path / "status", ("adduser", "all", "3.118ubuntu5", INSTALLED))
        listed = write_list(
            tmp_path / "dpkg-packages.list",
            line("adduser:all", "3.118ubuntu5"),
            line("panorama:arm64", "*"),
        )
        code, lines = run(capsys, listed, status)
        assert code == 1
        assert differences(lines) == ["listed but not in the image: " + line("panorama:arm64", "*")]


class TestDifferences:
    def test_another_version_fails_and_names_both_versions(self, tmp_path, capsys):
        status = status_file(
            tmp_path / "status",
            ("adduser", "all", "3.118ubuntu5", INSTALLED),
            ("libarchive13", "arm64", "3.6.0-1ubuntu1.6", INSTALLED),
        )
        listed = write_list(
            tmp_path / "dpkg-packages.list",
            line("adduser:all", "3.118ubuntu5"),
            line("libarchive13:arm64", "3.6.0-1ubuntu1.5"),
        )
        code, lines = run(capsys, listed, status)
        assert code == 1
        assert lines[0] == "{} FAILED: {} differs from {}".format(PREFIX, status, listed)
        assert lines[1] == PREFIX + "   2 packages in the image, 2 listed, 1 difference"
        assert differences(lines) == [
            "other version: libarchive13:arm64: 3.6.0-1ubuntu1.6 in the image, "
            "3.6.0-1ubuntu1.5 listed"
        ]

    def test_another_status_fails_and_names_both(self, tmp_path, capsys):
        status = status_file(
            tmp_path / "status", ("libnccl2", "amd64", "2.23.4-1+cuda12.6", INSTALLED)
        )
        listed = write_list(
            tmp_path / "dpkg-packages.list", line("libnccl2:amd64", "2.23.4-1+cuda12.6", HELD)
        )
        code, lines = run(capsys, listed, status)
        assert code == 1
        assert differences(lines) == [
            "other status: libnccl2:amd64: `install ok installed` in the image, "
            "`hold ok installed` listed"
        ]

    def test_a_package_that_is_not_listed_fails(self, tmp_path, capsys):
        status = status_file(
            tmp_path / "status",
            ("adduser", "all", "3.118ubuntu5", INSTALLED),
            ("git", "amd64", "1:2.34.1-1ubuntu1.15", INSTALLED),
        )
        listed = write_list(tmp_path / "dpkg-packages.list", line("adduser:all", "3.118ubuntu5"))
        code, lines = run(capsys, listed, status)
        assert code == 1
        assert differences(lines) == [
            "in the image but not listed: " + line("git:amd64", "1:2.34.1-1ubuntu1.15")
        ]

    def test_a_listed_package_that_is_missing_fails(self, tmp_path, capsys):
        status = status_file(tmp_path / "status", ("adduser", "all", "3.118ubuntu5", INSTALLED))
        listed = write_list(
            tmp_path / "dpkg-packages.list",
            line("adduser:all", "3.118ubuntu5"),
            line("gcc-10:arm64", "10.5.0-1ubuntu1~20.04"),
        )
        code, lines = run(capsys, listed, status)
        assert code == 1
        assert differences(lines) == [
            "listed but not in the image: " + line("gcc-10:arm64", "10.5.0-1ubuntu1~20.04")
        ]

    def test_one_run_reports_every_difference_and_says_what_to_do(self, tmp_path, capsys):
        status = status_file(
            tmp_path / "status",
            ("adduser", "all", "3.118ubuntu5", INSTALLED),
            ("libarchive13", "arm64", "3.6.0-1ubuntu1.6", INSTALLED),
            ("libnccl2", "arm64", "2.28.3-1+cuda13.0", INSTALLED),
            ("zeta", "arm64", "2.0-1", INSTALLED),
            ("git", "arm64", "1:2.34.1-1ubuntu1.15", INSTALLED),
            ("panorama", "arm64", "1.0.20261219", INSTALLED),
        )
        listed = write_list(
            tmp_path / "dpkg-packages.list",
            line("adduser:all", "3.118ubuntu5"),
            line("gcc-10:arm64", "10.5.0-1ubuntu1~20.04"),
            line("libarchive13:arm64", "3.6.0-1ubuntu1.5"),
            line("libnccl2:arm64", "2.28.3-1+cuda13.1", HELD),
            line("panorama:arm64", "*"),
        )
        code, lines = run(capsys, listed, status)
        assert code == 1
        assert lines[1] == PREFIX + "   6 packages in the image, 5 listed, 6 differences"
        assert differences(lines) == [
            "other version: libarchive13:arm64: 3.6.0-1ubuntu1.6 in the image, "
            "3.6.0-1ubuntu1.5 listed",
            "other version: libnccl2:arm64: 2.28.3-1+cuda13.0 in the image, "
            "2.28.3-1+cuda13.1 listed",
            "other status: libnccl2:arm64: `install ok installed` in the image, "
            "`hold ok installed` listed",
            "in the image but not listed: " + line("git:arm64", "1:2.34.1-1ubuntu1.15"),
            "in the image but not listed: " + line("zeta:arm64", "2.0-1"),
            "listed but not in the image: " + line("gcc-10:arm64", "10.5.0-1ubuntu1~20.04"),
        ]
        assert lines[8] == (
            PREFIX + " version not compared, the list holds *: panorama:arm64 1.0.20261219"
        )
        closing = " ".join(text[len(PREFIX) + 1:] for text in lines[9:])
        for part in (
            "src/backend/apt_snapshot",
            "README.md, section 4.9",
            "use_apt_snapshot.sh",
            "`snapshots`",
        ):
            assert part in closing, (part, closing)


class TestTakingTheSetAnew:
    def test_a_list_of_comments_prints_every_package_and_those_lines_make_a_list_that_passes(
        self, tmp_path, capsys
    ):
        status = status_file(
            tmp_path / "status",
            ("zlib1g", "arm64", "1:1.2.11.dfsg-2ubuntu9.2", INSTALLED),
            ("adduser", "all", "3.118ubuntu5", INSTALLED),
            ("pkgconf", "arm64", "1.8.0-1", CONFIG_FILES),
            ("libnccl2", "arm64", "2.28.3-1+cuda13.0", HELD),
        )
        empty = write_list(tmp_path / "empty.list", "# only a comment", "")
        code, lines = run(capsys, empty, status)
        assert code == 1
        marker = "in the image but not listed: "
        printed = differences(lines)
        assert all(text.startswith(marker) for text in printed), printed
        new_lines = [text[len(marker):] for text in printed]
        assert new_lines == [
            line("adduser:all", "3.118ubuntu5"),
            line("libnccl2:arm64", "2.28.3-1+cuda13.0", HELD),
            line("pkgconf:arm64", "1.8.0-1", CONFIG_FILES),
            line("zlib1g:arm64", "1:1.2.11.dfsg-2ubuntu9.2"),
        ]
        code, lines = run(capsys, write_list(tmp_path / "new.list", *new_lines), status)
        assert code == 0, lines


class TestUnreadableInput:
    @pytest.mark.parametrize(
        "bad",
        [
            "adduser:all 3.118ubuntu5 install ok installed",
            "adduser:all\t3.118ubuntu5",
            "adduser:all\t3.118ubuntu5\tinstall ok installed\t# held for the demo",
            "adduser:all\t\t3.118ubuntu5\tinstall ok installed",
            "adduser\t3.118ubuntu5\tinstall ok installed",
            "adduser:all\t>=3.118\tinstall ok installed",
            "adduser:all\t3.118*\tinstall ok installed",
            "adduser:all\t\tinstall ok installed",
            "adduser:all\t3.118ubuntu5\tinstalled",
            "adduser:all\t3.118ubuntu5\tinstall ok not-installed",
            "adduser:all\t3.118ubuntu5\tinstall ok installed ",
            " adduser:all\t3.118ubuntu5\tinstall ok installed",
            "adduser:all=3.118ubuntu5",
        ],
    )
    def test_a_line_of_another_form_gives_exit_code_2(self, tmp_path, capsys, bad):
        status = status_file(tmp_path / "status", ("adduser", "all", "3.118ubuntu5", INSTALLED))
        listed = write_list(
            tmp_path / "dpkg-packages.list", "# header", line("zlib1g:arm64", "1.2.11"), bad
        )
        code, lines = run(capsys, listed, status)
        assert code == 2
        assert lines == [
            "{} ERROR: {}, line 3 is not `<package>:<architecture>`, a version and a status "
            "with one tab between them: {!r}".format(PREFIX, listed, bad)
        ]

    def test_a_name_that_appears_twice_gives_exit_code_2(self, tmp_path, capsys):
        status = status_file(tmp_path / "status", ("adduser", "all", "3.118ubuntu5", INSTALLED))
        listed = write_list(
            tmp_path / "dpkg-packages.list",
            line("adduser:all", "3.118ubuntu5"),
            "",
            line("adduser:all", "3.118ubuntu2"),
        )
        code, lines = run(capsys, listed, status)
        assert code == 2
        assert lines == [
            "{} ERROR: {}, line 3 names adduser:all a second time (first on line 1)".format(
                PREFIX, listed
            )
        ]

    def test_a_list_that_does_not_exist_gives_exit_code_2(self, tmp_path, capsys):
        status = status_file(tmp_path / "status", ("adduser", "all", "3.118ubuntu5", INSTALLED))
        code, lines = run(capsys, tmp_path / "absent.list", status)
        assert code == 2
        assert len(lines) == 1 and "cannot read" in lines[0] and "absent.list" in lines[0]

    def test_a_status_file_that_does_not_exist_gives_exit_code_2(self, tmp_path, capsys):
        listed = write_list(tmp_path / "dpkg-packages.list", line("adduser:all", "3.118ubuntu5"))
        code, lines = run(capsys, listed, tmp_path / "absent")
        assert code == 2
        assert len(lines) == 1 and "cannot read" in lines[0], lines
        assert str(tmp_path / "absent") in lines[0], lines

    @pytest.mark.parametrize(
        "paragraph, what",
        [
            ("Package: broken\nStatus: install ok installed\nArchitecture: arm64\n",
             "the entry of broken (install ok installed) has no Architecture or no Version field"),
            ("Package: broken\nStatus: install ok installed\nVersion: 1.0\n",
             "the entry of broken (install ok installed) has no Architecture or no Version field"),
            ("Package: broken\nArchitecture: arm64\nVersion: 1.0\n",
             "holds an entry without a Package or without a Status field: 'Package: broken'"),
            ("Package: adduser\nStatus: install ok installed\nArchitecture: all\nVersion: 3.0\n",
             "holds adduser:all a second time"),
        ],
    )
    def test_a_status_file_that_dpkg_did_not_write_gives_exit_code_2(
        self, tmp_path, capsys, paragraph, what
    ):
        status = status_file(
            tmp_path / "status",
            ("adduser", "all", "3.118ubuntu5", INSTALLED),
            extra="\n" + paragraph,
        )
        listed = write_list(tmp_path / "dpkg-packages.list", line("adduser:all", "3.118ubuntu5"))
        code, lines = run(capsys, listed, status)
        assert code == 2
        assert len(lines) == 1 and lines[0].startswith("{} ERROR: {}".format(PREFIX, status))
        assert lines[0].endswith(what), lines[0]


class TestCommandLine:
    def test_the_script_runs_as_the_dockerfile_runs_it(self, tmp_path):
        status = status_file(tmp_path / "status", ("adduser", "all", "3.118ubuntu5", INSTALLED))
        good = write_list(tmp_path / "good.list", line("adduser:all", "3.118ubuntu5"))
        bad = write_list(tmp_path / "bad.list", line("adduser:all", "3.118ubuntu2"))
        for listed, code, word in ((good, 0, "OK:"), (bad, 1, "FAILED:")):
            done = subprocess.run(
                [sys.executable, SCRIPT, str(listed), "--status", str(status)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            assert done.returncode == code, done.stdout + done.stderr
            assert done.stdout.startswith("{} {}".format(PREFIX, word)), done.stdout
            assert done.stderr == ""

    def test_the_default_is_the_status_file_of_dpkg(self, tmp_path, capsys, monkeypatch):
        assert check.DEFAULT_STATUS == "/var/lib/dpkg/status"
        status = status_file(tmp_path / "status", ("adduser", "all", "3.118ubuntu5", INSTALLED))
        monkeypatch.setattr(check, "DEFAULT_STATUS", str(status))
        listed = write_list(tmp_path / "dpkg-packages.list", line("adduser:all", "3.118ubuntu5"))
        code = check.main([str(listed)])
        out = capsys.readouterr().out
        assert code == 0, out
        assert out == "{} OK: {}: 1 package, as listed in {}\n".format(PREFIX, status, listed)

    def test_the_script_needs_nothing_but_the_standard_library(self):
        with open(SCRIPT, encoding="utf-8") as handle:
            imports = [
                text.split()[1].split(".")[0]
                for text in handle.read().splitlines()
                if text.startswith(("import ", "from "))
            ]
        assert sorted(imports) == ["argparse", "re", "sys"], imports
