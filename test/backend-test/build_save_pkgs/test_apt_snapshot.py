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
"""Static pins for the pinned system packages of the five LocalServer backend
images (``src/backend/Dockerfile*``, ``src/backend/apt_snapshot``; README.md,
section 4.9).

An apt step installs what Ubuntu's archive offers on the day of the build,
which is how an image came to hold other system packages than the image
before it with no change to a file of the repository. Each backend Dockerfile
now points its apt steps at Ubuntu's snapshot service with
``apt_snapshot/use_apt_snapshot.sh``, at the timestamps of
``apt_snapshot/<variant>/snapshots``, and checks the finished image against
``apt_snapshot/<variant>/dpkg-packages.list``. A timestamp holds a package
only when the script has run before the apt step that installs it.

What is pinned, for each of the five images:

* every command of the Dockerfile that reads the apt sources or installs a
  system package stands after a call of the script, the calls of apt inside
  the install scripts included; the script is called for each group of the
  snapshots file, in the file's order, with this image's file;
* a source that a ``RUN`` adds is a PPA or Ubuntu's archive, and the script is
  called again before apt reads it;
* after the last step that installs a system package the script puts the
  sources back, and a ``RUN`` runs ``check_dpkg_packages.py`` with the image's
  list, which stops the image build when the image holds anything else;
* a changed Dockerfile is reported with the command: an apt step before the
  script, a source without it, a source of another host, a group that the
  file does not have, the file of another image, a step after the check, a
  new script with an apt call;
* the one Ubuntu package that the SDK builder hands over as a file is
  replaced by the snapshot's before ``install_edgemlsdk.sh`` installs it;
* the base image of each Dockerfile is named by digest, and
  ``src/backend/Dockerfile`` still takes the Ubuntu release from ``OS``;
* the form of the two files: the three kinds of line of a snapshots file,
  the image it is for, its groups and its timestamps; the three fields of a
  line of a list, sorted, with the version ``*`` on the two packages whose
  version is the day of a build and on nothing else;
* the names of the two files, which GitHub's dependency graph and Dependabot
  do not read: a line of a list is a Debian package, not a Python one;
* each file has the sha256 that its record holds,
  ``baselines/src_backend_apt_snapshot_<variant>.sha256.txt``. The
  timestamps and the list change together, with a build of the image, in a
  commit that also writes the record.

No version of any package and no timestamp is pinned here: a refresh changes
the two files and their record, and nothing in this file. Text-only, no
docker and no apt. Runs under ``--noconftest``.

Run (finite, non-watch):
    python3 -m pytest test/backend-test/build_save_pkgs/test_apt_snapshot.py \
        -p no:cacheprovider --noconftest -v
"""
import hashlib
import importlib.util
import os
import re
import shutil

import pytest

from _apt_snapshot_support import (
    BACKEND,
    CHECK_SCRIPT,
    LIST,
    MODES,
    RECORDS_REL,
    SCRIPT,
    SCRIPT_IN_IMAGE,
    SNAPSHOT_REL,
    SNAPSHOTS,
    VARIANTS,
    copies,
    list_in_image,
    read_dockerfile,
    read_snapshots,
    snapshots_in_image,
    steps,
    violations,
)
from _pip_constraints_support import instructions
from _save_support import REPO_ROOT

NAMES = sorted(VARIANTS)
TIMESTAMP = re.compile(r"[0-9]{8}T[0-9]{6}Z")
RECORD_LINE = re.compile(r"([0-9a-f]{64})  (\S+)")
DIGEST = r"@sha256:[0-9a-f]{64}"
#: The packages whose version is the day of a build: the product's own, and
#: the SDK builder's openssl.
NOT_COMPARED = ("openssl", "panorama")


def _load_check_script():
    path = os.path.join(BACKEND, CHECK_SCRIPT)
    spec = importlib.util.spec_from_file_location("check_dpkg_packages", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_script = _load_check_script()


def call(variant, mode):
    """The script's call as a Dockerfile writes it."""
    return "sh %s %s %s" % (SCRIPT_IN_IMAGE, snapshots_in_image(variant), mode)


def changed(variant, old, new):
    """The variant's Dockerfile with the one occurrence of ``old`` replaced by ``new``."""
    text = read_dockerfile(variant)
    assert text.count(old) == 1, "%r is in %s %d times, not once" % (
        old, VARIANTS[variant].dockerfile, text.count(old))
    return text.replace(old, new)


def line_with(variant, ending):
    """The one line of the variant's Dockerfile that begins an instruction and
    ends with ``ending``, with its line end. Found by its end, so that a
    variable in front of the command does not hide it."""
    lines = [
        line for line in read_dockerfile(variant).split("\n")
        if line.endswith(ending) and re.match(r"[A-Z]+ ", line)
    ]
    assert len(lines) == 1, (ending, lines)
    return lines[0] + "\n"


def new_violations(variant, text, **kwargs):
    """The violations of ``text`` that the Dockerfile as it is does not have."""
    def without_line(violation):
        return re.sub(r"\bline \d+", "line N", violation)

    known = {without_line(v) for v in violations(read_dockerfile(variant), variant, **kwargs)}
    return [v for v in violations(text, variant, **kwargs) if without_line(v) not in known]


def one_violation(variant, text, *parts, **kwargs):
    """``text`` has exactly one new violation, and it holds every one of ``parts``."""
    found = new_violations(variant, text, **kwargs)
    assert len(found) == 1, found
    for part in parts:
        assert part in found[0], (part, found[0])


SETUP = "COPY apt_snapshot/%s /apt_snapshot/%s\n" % (SCRIPT, SCRIPT)


@pytest.mark.parametrize("variant", NAMES)
class TestEveryAptStepIsHeld:
    def test_the_dockerfile_has_no_violation(self, variant):
        found = violations(read_dockerfile(variant), variant)
        assert not found, "%s: an apt step is not held by the snapshot:\n  %s" % (
            VARIANTS[variant].dockerfile, "\n  ".join(found))

    def test_the_scanner_finds_the_steps_that_are_there(self, variant):
        """Guards against a scanner that reads nothing and therefore reports nothing."""
        found = [
            step for step in steps(read_dockerfile(variant))
            if not (step.kind == "snapshot" and step.detail[1] == "applies")
        ]
        kinds = [step.kind for step in found]
        assert kinds[0] == "snapshot" and kinds[-1] == "check", kinds
        assert kinds[-2] == "snapshot" and found[-2].detail[1] == "restore", found[-2]
        assert kinds[-3] == "dpkg" and found[-3].text.endswith("/install_edgemlsdk.sh"), found[-3]
        assert kinds.count("source") == len(VARIANTS[variant].ppas), [
            step.text for step in found if step.kind == "source"]
        scripts = sorted(
            os.path.basename(word)
            for step in found if step.detail == "script"
            for word in step.words if word.endswith(".sh"))
        assert "install_aravis.sh" in scripts and "install_edgemlsdk.sh" in scripts, scripts
        assert len([step for step in found if step.kind == "apt"]) >= 15, kinds

    def test_the_scanner_finds_as_many_apt_commands_as_the_text_holds(self, variant):
        """An independent count: the apt commands in the joined text of the
        ``RUN`` instructions against the apt steps that the scanner returns."""
        text = read_dockerfile(variant)
        in_text = sum(
            len(re.findall(
                r"\bapt(?:-get)? +(?:-\S+ +)*(?:update|install|download)\b", instruction.body))
            for instruction in instructions(text)
            if instruction.keyword == "RUN"
        )
        found = [step for step in steps(text) if step.kind == "apt" and step.detail != "script"]
        assert in_text == len(found) > 0, (in_text, [step.text for step in found])

    def test_the_script_is_called_for_each_group_in_the_order_of_the_file(self, variant):
        text = read_dockerfile(variant)
        called = [
            step.detail[1] for step in steps(text)
            if step.kind == "snapshot" and step.detail[1] not in MODES
        ]
        in_order = [group for index, group in enumerate(called) if group not in called[:index]]
        in_file = [group for group, source, _ in read_snapshots(variant)[2] if source == "ubuntu"]
        assert in_order == in_file == list(VARIANTS[variant].groups), (called, in_file)
        assert called == sorted(called, key=in_file.index), (
            "the calls of %s stand in the order of the groups of the file: a step never reads "
            "an older archive than the step before it. Found: %s" % (SCRIPT, called))

    def test_the_setup_is_a_step_of_its_own_before_everything_that_apt_does(self, variant):
        text = read_dockerfile(variant)
        first = VARIANTS[variant].groups[0]
        runs = [i for i in instructions(text) if i.keyword == "RUN"]
        setup = [i for i in runs if i.body == call(variant, first)]
        assert len(setup) == 1, [i.body for i in runs if SCRIPT in i.body]
        assert steps(text)[0].lineno == setup[0].lineno
        for name in (SCRIPT, "%s/%s" % (variant, SNAPSHOTS)):
            lines = copies(text, "apt_snapshot/" + name, "/apt_snapshot/" + name)
            assert len(lines) == 1 and lines[0] < setup[0].lineno, (name, lines)
        assert not [i for i in instructions(text) if i.keyword == "WORKDIR"], (
            "a WORKDIR would move check_dpkg_packages.py, which is copied to `./`")

    def test_a_ppa_is_added_only_where_the_script_follows(self, variant):
        text = read_dockerfile(variant)
        found = steps(text)
        sources = [index for index, step in enumerate(found) if step.kind == "source"]
        for index in sources:
            after = found[index + 1]
            assert after.run == found[index].run and after.kind == "snapshot", (
                found[index].text, after.text)
            assert after.detail == (snapshots_in_image(variant), VARIANTS[variant].groups[0])
        named = sorted(
            match
            for index in sources
            for match in re.findall(
                r"(?:ppa:|ppa\.launchpadcontent\.net/)([a-z0-9.+-]+/[a-z0-9.+-]+)",
                found[index].text)
        )
        assert named == sorted(VARIANTS[variant].ppas), named


class TestAChangedDockerfileIsReported:
    @pytest.mark.parametrize("variant", NAMES)
    def test_an_apt_step_before_the_setup(self, variant):
        text = changed(variant, SETUP, "RUN apt-get install -y curl\n" + SETUP)
        one_violation(
            variant, text, "`apt-get install -y curl`",
            "before the first call of use_apt_snapshot.sh",
            "put `RUN %s` in front of it" % call(variant, "early"))

    @pytest.mark.parametrize("variant", NAMES)
    def test_the_setup_taken_away(self, variant):
        text = changed(variant, "RUN %s\n" % call(variant, "early"), "")
        found = new_violations(variant, text)
        assert found and all(
            "before the first call of use_apt_snapshot.sh" in v
            or "no RUN calls use_apt_snapshot.sh for the group `early`" in v
            for v in found), found
        assert any("`apt-get update` reads or changes the apt sources" in v for v in found), found

    @pytest.mark.parametrize("variant", ["jp5", "jp6", "jp7"])
    def test_an_apt_step_added_inside_an_existing_run_before_the_setup(self, variant):
        """The three Jetson Dockerfiles have a ``RUN`` before the setup."""
        first = [i for i in instructions(read_dockerfile(variant)) if i.keyword == "RUN"][0]
        assert SCRIPT not in first.body, first
        opening = read_dockerfile(variant).split("\n")[first.lineno - 1]
        text = changed(
            variant, opening + "\n", opening.replace("RUN ", "RUN apt update && ", 1) + "\n")
        one_violation(variant, text, "`apt update`", "before the first call")

    @pytest.mark.parametrize("variant, line", [
        ("jp6", "add-apt-repository -y ppa:deadsnakes/ppa"),
        ("jp7", "add-apt-repository -y ppa:deadsnakes/ppa"),
        ("amd64", "add-apt-repository ppa:ubuntu-toolchain-r/test -y"),
        ("jp5", "apt-key adv --keyserver keyserver.ubuntu.com --recv-keys 1E9377A2BA9EF27F"),
        ("jp6", "apt-key adv --keyserver keyserver.ubuntu.com --recv-keys 1E9377A2BA9EF27F"),
    ])
    def test_a_ppa_without_the_script_after_it(self, variant, line):
        with_script = "%s && \\\n    %s && \\\n" % (line, call(variant, "early"))
        text = changed(variant, with_script, "%s && \\\n" % line)
        one_violation(
            variant, text, "`apt-get update` reads the apt source that", "as it is today",
            "call `sh %s %s <group>` between the two" % (
                SCRIPT_IN_IMAGE, snapshots_in_image(variant)))

    @pytest.mark.parametrize("variant", NAMES)
    @pytest.mark.parametrize("added, what", [
        ('echo "deb https://download.docker.com/linux/ubuntu jammy stable" > '
         "/etc/apt/sources.list.d/docker.list", "adds an apt source of `download.docker.com`"),
        ('echo "deb [trusted=no] http://l4t-repo.nvidia.com/common r36.4 main" >> '
         "/etc/apt/sources.list", "adds an apt source of `l4t-repo.nvidia.com`"),
        ('echo "deb file:/var/local/mirror jammy main" > /etc/apt/sources.list.d/local.list',
         "adds an apt source of `file:`"),
        ('add-apt-repository -y "deb https://apt.kitware.com/ubuntu/ jammy main"',
         "adds an apt source that is not `ppa:<owner>/<name>`"),
        ("cp /tmp/example.list /etc/apt/sources.list.d/example.list",
         "writes an apt source that this test cannot read"),
    ])
    def test_a_source_of_another_host(self, variant, added, what):
        anchor = "RUN %s\n" % call(variant, "main")
        text = changed(
            variant, anchor,
            anchor + "RUN %s && %s && apt-get update\n" % (added, call(variant, "main")))
        one_violation(variant, text, what, "stops the build at any other source")

    @pytest.mark.parametrize("variant", NAMES)
    def test_a_ppa_added_after_the_setup_with_the_script_is_held(self, variant):
        anchor = "RUN %s\n" % call(variant, "main")
        added = (
            "RUN add-apt-repository -y ppa:example-owner/example && %s && apt-get update && "
            "apt-get install -y example\n" % call(variant, "main"))
        assert new_violations(variant, changed(variant, anchor, anchor + added)) == []

    @pytest.mark.parametrize("variant", NAMES)
    def test_a_group_that_the_file_does_not_have(self, variant):
        text = changed(
            variant, "RUN %s\n" % call(variant, "main"), "RUN %s\n" % call(variant, "later"))
        found = new_violations(variant, text)
        assert len(found) == 2, found
        assert "names the group `later`, which src/backend/apt_snapshot/%s/%s does not have" % (
            variant, SNAPSHOTS) in found[0], found
        assert "no RUN calls %s for the group `main`" % SCRIPT in found[1], found

    @pytest.mark.parametrize("variant", NAMES)
    def test_the_file_of_another_image(self, variant):
        other = "jp6" if variant != "jp6" else "jp7"
        text = changed(
            variant, "RUN %s\n" % call(variant, "main"), "RUN %s\n" % call(other, "main"))
        found = new_violations(variant, text)
        assert any(
            "calls %s with %s, but this image's timestamps are in %s" % (
                SCRIPT, snapshots_in_image(other), snapshots_in_image(variant)) in v
            for v in found), found

    @pytest.mark.parametrize("variant", NAMES)
    def test_the_check_before_the_last_step_that_installs(self, variant):
        """``install_edgemlsdk.sh`` moved behind the check: what it installs
        would not be compared."""
        install = line_with(variant, "/install_edgemlsdk.sh")
        text = changed(variant, install, "")
        text = text.replace("    exit $rc\n", "    exit $rc\n" + install)
        assert text.count(install) == 1
        found = new_violations(variant, text)
        assert any(
            "/install_edgemlsdk.sh` installs or changes a system package after the check" in v
            and "the image would hold what the list does not know" in v for v in found), found
        assert any("after the restore" in v for v in found), found

    @pytest.mark.parametrize("variant", NAMES)
    def test_an_apt_step_after_the_check(self, variant):
        text = read_dockerfile(variant) + "RUN apt-get update && apt-get install -y curl\n"
        found = new_violations(variant, text)
        assert len(found) == 4 and all("`apt-get " in v for v in found), found
        assert sum("after the restore" in v for v in found) == 2
        assert sum("after the check" in v for v in found) == 2

    @pytest.mark.parametrize("variant", NAMES)
    def test_the_restore_taken_away(self, variant):
        text = changed(variant, "RUN %s\n" % call(variant, "restore"), "")
        one_violation(
            variant, text, "`RUN %s` has to stand once" % call(variant, "restore"),
            "(found on: no line)")

    @pytest.mark.parametrize("variant", NAMES)
    def test_the_check_taken_away(self, variant):
        command = "%s %s || rc=1" % (CHECK_SCRIPT, list_in_image(variant))
        text = changed(variant, command, "--version || rc=1")
        one_violation(
            variant, text, "one RUN has to run `%s %s` after the restore" % (
                CHECK_SCRIPT, list_in_image(variant)), "(found: no command)")

    @pytest.mark.parametrize("variant", NAMES)
    def test_the_list_copied_with_the_timestamps(self, variant):
        """Copied before the installs, a corrected list would run them all again."""
        copy = "COPY apt_snapshot/%s/%s %s\n" % (variant, LIST, list_in_image(variant))
        text = changed(variant, copy, "")
        text = text.replace(SETUP, SETUP + copy)
        one_violation(
            variant, text, "`%s` has to stand once, before the check" % copy.strip(),
            "after the last step that installs a system package")

    @pytest.mark.parametrize("variant", NAMES)
    def test_a_new_script_with_an_apt_call_run_before_the_setup(self, variant, tmp_path):
        context = tmp_path / "backend"
        shutil.copytree(
            os.path.join(BACKEND, "edge_ml1_p_camera_management"),
            str(context / "edge_ml1_p_camera_management"))
        shutil.copytree(os.path.join(BACKEND, "apt_snapshot"), str(context / "apt_snapshot"))
        (context / "edge_ml1_p_camera_management" / "install_example.sh").write_text(
            "#!/bin/bash\nset -e\n# apt-get install in a comment does not count\n"
            "apt-get install -y --no-install-recommends example\n", encoding="utf-8")
        (context / "edge_ml1_p_camera_management" / "no_apt.sh").write_text(
            "#!/bin/bash\n# apt-get install only in a comment\necho done\n", encoding="utf-8")
        added = (
            "RUN ./edge_ml1_p_camera_management/no_apt.sh\n"
            "RUN bash ./edge_ml1_p_camera_management/install_example.sh\n")
        one_violation(
            variant, changed(variant, SETUP, added + SETUP),
            "`bash ./edge_ml1_p_camera_management/install_example.sh`",
            "before the first call of use_apt_snapshot.sh", context=str(context))
        # After the setup the same step is held, as the install scripts are.
        anchor = "RUN %s\n" % call(variant, "main")
        assert new_violations(
            variant, changed(variant, anchor, anchor + added), context=str(context)) == []

    @pytest.mark.parametrize("variant", NAMES)
    def test_a_here_document_is_reported_because_its_body_is_not_read(self, variant):
        anchor = "RUN %s\n" % call(variant, "main")
        text = changed(variant, anchor, anchor + "RUN <<EOF\napt-get install -y curl\nEOF\n")
        found = new_violations(variant, text)
        assert found and all("is not an instruction that this test reads" in v for v in found)
        assert any("`APT-GET install -y curl`" in violation for violation in found), found


@pytest.mark.parametrize("variant", NAMES)
class TestTheBuildChecksTheImage:
    def test_the_check_runs_last_and_fails_the_step_after_every_check_has_run(self, variant):
        text = read_dockerfile(variant)
        found = steps(text)
        check = [step for step in found if step.kind == "check"]
        assert len(check) == 1 and check[0].detail == (list_in_image(variant),), check
        body = [i for i in instructions(text) if i.lineno == check[0].lineno][0].body
        command = "%s %s || rc=1;" % (CHECK_SCRIPT, list_in_image(variant))
        assert body.startswith("rc=0;") and body.endswith("exit $rc") and command in body, (
            "the check RUN sets rc=0, lets each check set rc=1, and exits with rc at its end, "
            "so that one build reports every difference: %s" % body)
        assert 'echo "check_dpkg_packages: skipped' in body, (
            "a build whose switches change the set of packages skips the check and says so")
        assert check[0].words[0] in ("python${PYTHON_VERSION}", "python3.11"), check[0].words
        assert copies(text, CHECK_SCRIPT, "./") and os.path.isfile(
            os.path.join(BACKEND, CHECK_SCRIPT))

    def test_the_sdk_builders_ubuntu_package_is_the_snapshots(self, variant):
        """``install_edgemlsdk.sh`` installs ``edgemlsdk/liborc-0.4-0.deb`` with
        dpkg. The SDK builder took that file from the live archive."""
        text = read_dockerfile(variant)
        package = VARIANTS[variant].sdk_package
        downloads = [
            step for step in steps(text) if step.kind == "apt" and step.detail == "download"]
        assert [step.words for step in downloads] == [["apt-get", "download", package]], downloads
        body = [i for i in instructions(text) if i.lineno == downloads[0].lineno][0].body
        assert "mv /tmp/%s_*.deb /edgemlsdk/liborc-0.4-0.deb" % package in body, body
        copied = copies(text, "edgemlsdk", "./edgemlsdk")
        installs = [
            step.lineno for step in steps(text) if step.text.endswith("/install_edgemlsdk.sh")]
        assert len(copied) == 1 and len(installs) == 1, (copied, installs)
        assert copied[0] < downloads[0].lineno < installs[0], (copied, downloads, installs)

    def test_the_base_image_is_named_by_digest(self, variant):
        froms = [i.body for i in instructions(read_dockerfile(variant)) if i.keyword == "FROM"]
        assert froms and re.search(DIGEST + r"\}?(?: AS \w+)?$", froms[-1]), (
            "%s: the stage that the apt steps run in starts from an image without a digest. A "
            "tag moves to a newer image, and apt cannot install from a snapshot that is older "
            "than the base image's own packages: %s" % (VARIANTS[variant].dockerfile, froms))


class TestTheTwoDockerfilesWithoutAJetsonBase:
    def test_the_shared_dockerfile_takes_the_release_from_os_and_holds_ubuntu_2204(self):
        froms = [i.body for i in instructions(read_dockerfile("amd64")) if i.keyword == "FROM"]
        assert len(froms) == 1, froms
        assert re.fullmatch(
            r"public\.ecr\.aws/ubuntu/ubuntu:\$\{OS/22\.04/22\.04%s\}" % DIGEST, froms[0]), (
            "src/backend/Dockerfile builds the amd64 component and the generic arm64 component "
            "for the Ubuntu release that the build argument OS names. For 22.04 the base is "
            "named by digest; any other release keeps its tag: %s" % froms[0])

    def test_the_nvidia_dockerfile_names_its_base_by_tag_and_digest(self):
        froms = [
            i.body for i in instructions(read_dockerfile("amd64nvidia")) if i.keyword == "FROM"]
        assert len(froms) == 1 and re.fullmatch(
            r"nvidia/cuda:[A-Za-z0-9._-]+%s" % DIGEST, froms[0]), froms

    def test_the_shared_dockerfile_skips_its_snapshot_steps_in_any_other_build(self):
        """In a build for another architecture or release the script changes
        nothing by itself. The two steps that are not calls of the script
        stand behind ``applies``."""
        text = read_dockerfile("amd64")
        found = steps(text)
        applies = [
            step for step in found if step.kind == "snapshot" and step.detail[1] == "applies"]
        guarded = {step.run for step in applies}
        download = [step for step in found if step.kind == "apt" and step.detail == "download"]
        check = [step for step in found if step.kind == "check"]
        assert {download[0].run, check[0].run} <= guarded, (guarded, download, check)
        for step in (download[0], check[0]):
            body = [i for i in instructions(text) if i.lineno == step.lineno][0].body
            assert "if %s; then" % call("amd64", "applies") in body, body
        update = [
            step for step in found
            if step.run == download[0].run and step.kind == "apt" and step.detail == "update"]
        assert len(update) == 1


@pytest.mark.parametrize("variant", NAMES)
class TestTheFiles:
    def test_the_directory_holds_the_two_files_and_nothing_else(self, variant):
        directory = os.path.join(REPO_ROOT, SNAPSHOT_REL, variant)
        assert sorted(os.listdir(directory)) == sorted([LIST, SNAPSHOTS])

    def test_the_snapshots_file_has_three_kinds_of_line(self, variant):
        path = os.path.join(REPO_ROOT, SNAPSHOT_REL, variant, SNAPSHOTS)
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        assert text.endswith("\n") and "\r" not in text and "\t" not in text
        lines = text.splitlines()
        assert lines[0].startswith("# "), "%s starts with a comment that says what it is" % path
        entries = [line for line in lines if not line.startswith("#")]
        assert entries[0] == "architecture %s" % VARIANTS[variant].architecture, entries[0]
        assert entries[1] == "release %s" % VARIANTS[variant].release, entries[1]
        for line in entries[2:]:
            assert re.fullmatch(
                r"group [a-z][a-z0-9-]* (?:ubuntu|ppa:[a-z0-9.+-]+/[a-z0-9.+-]+) %s"
                % TIMESTAMP.pattern, line), (
                "%s/%s: %r is not `group <name> ubuntu|ppa:<owner>/<name> <timestamp>` with a "
                "timestamp of the form YYYYMMDDTHHMMSSZ. %s stops at any other line"
                % (variant, SNAPSHOTS, line, SCRIPT))
        architecture, release, groups = read_snapshots(variant)
        assert len(groups) == len(entries) - 2 and (architecture, release) == (
            VARIANTS[variant].architecture, VARIANTS[variant].release)

    def test_each_group_has_one_timestamp_for_ubuntu_and_none_goes_back(self, variant):
        groups = read_snapshots(variant)[2]
        names = [group for group, source, _ in groups if source == "ubuntu"]
        assert names == list(VARIANTS[variant].groups), names
        assert len({(group, source) for group, source, _ in groups}) == len(groups), groups
        ubuntu = [stamp for _, source, stamp in groups if source == "ubuntu"]
        assert ubuntu == sorted(ubuntu), (
            "a later group reads an older archive than the group before it: %s" % groups)
        for group, source, stamp in groups:
            if source != "ubuntu":
                assert source[len("ppa:"):] in VARIANTS[variant].ppas, (
                    "%s names %s, which %s does not add" % (
                        SNAPSHOTS, source, VARIANTS[variant].dockerfile))
                assert stamp >= ubuntu[names.index(group)], (group, source, stamp)

    def test_every_line_of_the_list_is_a_comment_or_one_package(self, variant):
        path = os.path.join(REPO_ROOT, SNAPSHOT_REL, variant, LIST)
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        assert text.endswith("\n") and "\r" not in text
        lines = text.splitlines()
        assert lines[0].startswith("# "), "%s starts with a comment that says what it is" % path
        entries = [line for line in lines if line and not line.startswith("#")]
        assert all(line.startswith("#") for line in lines[:len(lines) - len(entries)]), (
            "the comments of %s/%s stand at its head" % (variant, LIST))
        listed = check_script.read_list(path)  # stops at a line of another form
        names = [line.split("\t")[0] for line in entries]
        assert names == list(listed) == sorted(names), "%s/%s is not sorted by name" % (
            variant, LIST)
        assert len(names) > 700, len(names)
        architectures = {name.partition(":")[2] for name in names}
        assert architectures == {VARIANTS[variant].architecture, "all"}, architectures
        statuses = {status for _, status in listed.values()}
        assert statuses <= {
            "install ok installed", "hold ok installed", "deinstall ok config-files"}, statuses

    def test_the_version_that_is_not_compared_stands_on_two_packages(self, variant):
        path = os.path.join(REPO_ROOT, SNAPSHOT_REL, variant, LIST)
        listed = check_script.read_list(path)
        stars = sorted(name for name, (version, _) in listed.items() if version == "*")
        architecture = VARIANTS[variant].architecture
        assert stars == ["%s:%s" % (name, architecture) for name in NOT_COMPARED], (
            "%s/%s: the version `*` is not compared. It stands on the two packages whose "
            "version is the day of a build, and on nothing else: %s" % (variant, LIST, stars))

    @pytest.mark.parametrize("name", [SNAPSHOTS, LIST])
    def test_the_files_have_names_that_dependabot_does_not_read(self, variant, name):
        read_by_the_graph = (".txt", ".in", ".toml", ".lock")
        assert "requirements" not in name and not name.endswith(read_by_the_graph), (
            "%s: a file of %s must not be named so that GitHub's dependency graph or "
            "Dependabot reads it. Its lines are Debian packages and timestamps, and a pull "
            "request that changes one line would not be a build of the image" % (name, variant))

    def test_no_file_differs_from_its_record(self, variant):
        """The record holds the sha256 of each of the two files. A change of
        a file that leaves the record as it is, or of the record alone, fails
        here. A missing record fails too: this test never writes it."""
        directory = "%s/%s" % (SNAPSHOT_REL.replace(os.sep, "/"), variant)
        record = "%s/src_backend_apt_snapshot_%s.sha256.txt" % (
            RECORDS_REL.replace(os.sep, "/"), variant)
        how = (
            "\nThe two files say at which state of Ubuntu's archive this image's apt steps "
            "install, and what the finished image holds. They change together, with a build "
            "of the image and a check on a device, and the commit that changes them writes "
            "the record anew, from the repository root:\n  sha256sum %s/* > %s\n"
            "(README.md, section 4.9; .kiro/steering/builds.md)." % (directory, record))
        path = os.path.join(REPO_ROOT, record)
        assert os.path.isfile(path), "%s, the record of the two files, is missing.%s" % (
            record, how)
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
        for name in sorted(os.listdir(os.path.join(REPO_ROOT, directory))):
            with open(os.path.join(REPO_ROOT, directory, name), "rb") as handle:
                current["%s/%s" % (directory, name)] = hashlib.sha256(handle.read()).hexdigest()
        differences = []
        for listed in sorted(set(recorded) | set(current)):
            if listed not in recorded:
                differences.append("%s has no line in the record" % listed)
            elif listed not in current:
                differences.append("the record names %s, which is not there" % listed)
            elif recorded[listed] != current[listed]:
                differences.append("%s has the sha256 %s, and the record holds %s" % (
                    listed, current[listed], recorded[listed]))
        assert not differences, "%s does not agree with the files:\n  %s%s" % (
            record, "\n  ".join(differences), how)


class TestTheDirectory:
    def test_it_holds_the_script_and_one_directory_for_each_image(self):
        top = os.path.join(REPO_ROOT, SNAPSHOT_REL)
        assert sorted(os.listdir(top)) == sorted(NAMES + [SCRIPT])

    def test_it_holds_no_python_file(self):
        """A top-level directory of ``src/backend`` with a ``.py`` file is a
        backend package, and every backend Dockerfile must then copy it
        (``stream_ingest/test_backend_image_package_coverage.py``)."""
        top = os.path.join(REPO_ROOT, SNAPSHOT_REL)
        python_files = [
            os.path.join(root, name)
            for root, _, names in os.walk(top)
            for name in names
            if name.endswith(".py")
        ]
        assert not python_files, python_files

    def test_each_record_belongs_to_a_directory(self):
        records = sorted(
            name for name in os.listdir(os.path.join(REPO_ROOT, RECORDS_REL))
            if name.startswith("src_backend_apt_snapshot_"))
        assert records == ["src_backend_apt_snapshot_%s.sha256.txt" % name for name in NAMES]
