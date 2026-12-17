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
"""Unit tests of ``src/backend/check_pip_constraints.py``, the script that the
JetPack 6 backend image's build runs after its last pip step to compare what
pip installed for each interpreter with that interpreter's list
(``src/backend/pip_constraints/jp6``; README.md, section 4.8).

What is pinned:

* a directory that holds exactly the listed packages passes with one ``OK``
  line and exit code 0;
* a package at another version, a package that the list does not name and a
  listed package that is missing each fail with exit code 1 and one line that
  names the package and its versions;
* names compare as pip compares them (case, ``-``, ``_`` and ``.``), versions as
  text, a local version such as ``0.9.3+cu126`` included;
* a package that the directory holds twice and an entry without readable
  metadata are reported as differences, not raised;
* a list that holds only comments fails and prints every installed package as
  ``name==version``, sorted by name, and a list made of those lines passes:
  the two parts of the README's way to take newer versions;
* a line that is not ``name==version`` and a name that appears twice give exit
  code 2 and name the line;
* without ``--site-dir`` the script reads the directory into which pip installs
  for the interpreter that runs it.

Each test makes its own directory with one ``<name>-<version>.dist-info`` per
package, as pip leaves them. No image, no pip, no network. Runs under
``--noconftest``.

Run (finite, non-watch):
    python3 -m pytest test/backend-test/build_save_pkgs/test_check_pip_constraints.py \
        -p no:cacheprovider --noconftest -v
"""
import importlib.util
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
SCRIPT = os.path.join(REPO_ROOT, "src", "backend", "check_pip_constraints.py")


def _load_script():
    spec = importlib.util.spec_from_file_location("check_pip_constraints", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = _load_script()
PREFIX = "check_pip_constraints:"


def install(site_dir, *packages):
    """Write one ``.dist-info`` directory per ``(name, version)`` into ``site_dir``."""
    site_dir.mkdir(exist_ok=True)
    for name, version in packages:
        info = site_dir / "{}-{}.dist-info".format(name.replace("-", "_"), version)
        info.mkdir()
        (info / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: {}\nVersion: {}\n".format(name, version),
            encoding="utf-8",
        )
    return site_dir


def write_list(path, *lines):
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return path


def run(capsys, list_path, site_dir):
    """Run the script's ``main``; return its exit code and the lines it printed."""
    code = check.main([str(list_path), "--site-dir", str(site_dir)])
    lines = capsys.readouterr().out.splitlines()
    assert lines and all(line.startswith(PREFIX) for line in lines), lines
    return code, lines


def differences(lines):
    """The difference lines of a FAILED report, without prefix and indent."""
    return [line[len(PREFIX) + 3:] for line in lines if line.startswith(PREFIX + "   ")][1:]


class TestEqualSets:
    def test_the_listed_packages_and_nothing_else_pass(self, tmp_path, capsys):
        site = install(tmp_path / "site", ("numpy", "1.26.4"), ("requests", "2.34.2"))
        listed = write_list(
            tmp_path / "list.txt", "# a comment", "", "numpy==1.26.4", "requests==2.34.2"
        )
        code, lines = run(capsys, listed, site)
        assert code == 0
        assert lines == [
            "{} OK: Python {}.{}, {}: 2 packages, as listed in {}".format(
                PREFIX, sys.version_info[0], sys.version_info[1], site, listed
            )
        ]

    def test_names_compare_as_pip_compares_them(self, tmp_path, capsys):
        site = install(
            tmp_path / "site",
            ("Jetson.GPIO", "2.0.21"),
            ("PyGObject", "3.42.2"),
            ("pydantic_core", "2.50.5"),
            ("typing-extensions", "4.16.0"),
        )
        listed = write_list(
            tmp_path / "list.txt",
            "jetson-gpio==2.0.21",
            "pygobject==3.42.2",
            "pydantic-core==2.50.5",
            "Typing_Extensions==4.16.0",
        )
        code, lines = run(capsys, listed, site)
        assert code == 0, lines

    def test_a_local_version_compares(self, tmp_path, capsys):
        site = install(tmp_path / "site", ("vllm", "0.9.3+cu126"))
        code, lines = run(capsys, write_list(tmp_path / "a.txt", "vllm==0.9.3+cu126"), site)
        assert code == 0, lines
        code, lines = run(capsys, write_list(tmp_path / "b.txt", "vllm==0.9.3"), site)
        assert code == 1
        assert differences(lines) == ["other version: vllm: installed 0.9.3+cu126, listed 0.9.3"]


class TestDifferences:
    def test_another_version_fails_and_names_both_versions(self, tmp_path, capsys):
        site = install(tmp_path / "site", ("numpy", "1.26.4"), ("pybase64", "1.5.4"))
        listed = write_list(tmp_path / "list.txt", "numpy==1.26.4", "pybase64==1.5.3")
        code, lines = run(capsys, listed, site)
        assert code == 1
        assert lines[0] == "{} FAILED: Python {}.{}, {} differs from {}".format(
            PREFIX, sys.version_info[0], sys.version_info[1], site, listed
        )
        assert lines[1] == PREFIX + "   2 packages installed, 2 listed, 1 difference"
        assert differences(lines) == ["other version: pybase64: installed 1.5.4, listed 1.5.3"]

    def test_a_package_that_is_not_listed_fails(self, tmp_path, capsys):
        site = install(tmp_path / "site", ("numpy", "1.26.4"), ("example-package", "0.1.0"))
        code, lines = run(capsys, write_list(tmp_path / "list.txt", "numpy==1.26.4"), site)
        assert code == 1
        assert differences(lines) == ["installed but not listed: example-package==0.1.0"]

    def test_a_listed_package_that_is_missing_fails(self, tmp_path, capsys):
        site = install(tmp_path / "site", ("numpy", "1.26.4"))
        listed = write_list(tmp_path / "list.txt", "numpy==1.26.4", "panorama==1.0")
        code, lines = run(capsys, listed, site)
        assert code == 1
        assert differences(lines) == ["listed but not installed: panorama==1.0"]

    def test_one_run_reports_every_difference_and_says_what_to_do(self, tmp_path, capsys):
        site = install(
            tmp_path / "site",
            ("numpy", "1.26.4"),
            ("pybase64", "1.5.4"),
            ("zeta", "2.0"),
            ("example-package", "0.1.0"),
        )
        listed = write_list(
            tmp_path / "list.txt", "numpy==1.26.4", "panorama==1.0", "pybase64==1.5.3"
        )
        code, lines = run(capsys, listed, site)
        assert code == 1
        assert lines[1] == PREFIX + "   4 packages installed, 3 listed, 4 differences"
        assert differences(lines) == [
            "other version: pybase64: installed 1.5.4, listed 1.5.3",
            "installed but not listed: example-package==0.1.0",
            "installed but not listed: zeta==2.0",
            "listed but not installed: panorama==1.0",
        ]
        closing = " ".join(line[len(PREFIX) + 1:] for line in lines[6:])
        assert "src/backend/pip_constraints" in closing and "README.md" in closing, closing

    def test_a_package_installed_twice_fails_and_names_both_versions(self, tmp_path, capsys):
        site = install(tmp_path / "site", ("numpy", "1.24.3"), ("numpy", "1.26.4"))
        code, lines = run(capsys, write_list(tmp_path / "list.txt", "numpy==1.26.4"), site)
        assert code == 1
        assert differences(lines) == [
            "installed more than once: numpy: 1.24.3 and 1.26.4, listed 1.26.4"
        ]

    def test_an_entry_without_metadata_is_a_difference_not_an_exception(self, tmp_path, capsys):
        site = install(tmp_path / "site", ("numpy", "1.26.4"))
        broken = site / "broken-1.0.dist-info"
        broken.mkdir()
        code, lines = run(capsys, write_list(tmp_path / "list.txt", "numpy==1.26.4"), site)
        assert code == 1
        assert differences(lines) == ["no name or no version in its metadata: {}".format(broken)]


class TestTakingNewVersions:
    def test_a_list_of_comments_prints_every_package_and_those_lines_make_a_list_that_passes(
        self, tmp_path, capsys
    ):
        site = install(
            tmp_path / "site",
            ("urllib3", "2.8.0"),
            ("Jetson.GPIO", "2.0.21"),
            ("vllm", "0.9.3+cu126"),
            ("pydantic_core", "2.50.5"),
        )
        empty = write_list(tmp_path / "empty.txt", "# only a comment", "")
        code, lines = run(capsys, empty, site)
        assert code == 1
        marker = "installed but not listed: "
        printed = differences(lines)
        assert all(line.startswith(marker) for line in printed), printed
        new_lines = [line[len(marker):] for line in printed]
        assert new_lines == [
            "jetson-gpio==2.0.21",
            "pydantic-core==2.50.5",
            "urllib3==2.8.0",
            "vllm==0.9.3+cu126",
        ]
        code, lines = run(capsys, write_list(tmp_path / "new.txt", *new_lines), site)
        assert code == 0, lines


class TestUnreadableInput:
    @pytest.mark.parametrize(
        "bad",
        [
            "numpy>=1.26",
            "numpy",
            "numpy == 1.26.4",
            "numpy==1.*",
            'numpy==1.26.4; python_version < "3.11"',
            "numpy==1.26.4  # held for scikit-learn",
            "-r other.txt",
            "--only-binary :all:",
        ],
    )
    def test_a_line_that_is_not_name_and_version_gives_exit_code_2(self, tmp_path, capsys, bad):
        site = install(tmp_path / "site", ("numpy", "1.26.4"))
        listed = write_list(tmp_path / "list.txt", "# header", "requests==2.34.2", bad)
        code, lines = run(capsys, listed, site)
        assert code == 2
        assert lines == [
            "{} ERROR: {}, line 3 is not `name==version`: {!r}".format(PREFIX, listed, bad)
        ]

    def test_a_name_that_appears_twice_gives_exit_code_2(self, tmp_path, capsys):
        site = install(tmp_path / "site", ("numpy", "1.26.4"))
        listed = write_list(tmp_path / "list.txt", "numpy==1.26.4", "", "NumPy==1.24.3")
        code, lines = run(capsys, listed, site)
        assert code == 2
        assert lines == [
            "{} ERROR: {}, line 3 names numpy a second time (first on line 1)".format(
                PREFIX, listed
            )
        ]

    def test_a_list_that_does_not_exist_gives_exit_code_2(self, tmp_path, capsys):
        site = install(tmp_path / "site", ("numpy", "1.26.4"))
        code, lines = run(capsys, tmp_path / "absent.txt", site)
        assert code == 2
        assert len(lines) == 1 and "cannot read" in lines[0] and "absent.txt" in lines[0]

    def test_a_directory_that_does_not_exist_gives_exit_code_2(self, tmp_path, capsys):
        listed = write_list(tmp_path / "list.txt", "numpy==1.26.4")
        code, lines = run(capsys, listed, tmp_path / "absent")
        assert code == 2
        assert lines == ["{} ERROR: {} is not a directory".format(PREFIX, tmp_path / "absent")]


class TestCommandLine:
    def test_the_script_runs_as_the_dockerfile_runs_it(self, tmp_path):
        site = install(tmp_path / "site", ("numpy", "1.26.4"))
        good = write_list(tmp_path / "good.txt", "numpy==1.26.4")
        bad = write_list(tmp_path / "bad.txt", "numpy==1.24.3")
        for listed, code, word in ((good, 0, "OK:"), (bad, 1, "FAILED:")):
            done = subprocess.run(
                [sys.executable, SCRIPT, str(listed), "--site-dir", str(site)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            assert done.returncode == code, done.stdout + done.stderr
            assert done.stdout.startswith("{} {}".format(PREFIX, word)), done.stdout
            assert done.stderr == ""

    def test_the_default_directory_is_where_pip_installs_for_this_interpreter(
        self, tmp_path, capsys, monkeypatch
    ):
        site = install(tmp_path / "site", ("numpy", "1.26.4"))
        real_get_path = check.sysconfig.get_path

        def get_path(name, *args, **kwargs):
            return str(site) if name == "purelib" else real_get_path(name, *args, **kwargs)

        monkeypatch.setattr(check.sysconfig, "get_path", get_path)
        listed = write_list(tmp_path / "list.txt", "numpy==1.26.4")
        code = check.main([str(listed)])
        out = capsys.readouterr().out
        assert code == 0, out
        assert out.startswith("{} OK:".format(PREFIX)) and ", {}: 1 package,".format(site) in out
