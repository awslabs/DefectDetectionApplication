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
"""Shared helpers for the tests of the pinned system packages of the five
LocalServer backend images (``src/backend/Dockerfile*``,
``src/backend/apt_snapshot``; README.md, section 4.9).

``apt_snapshot/use_apt_snapshot.sh`` points the apt sources of an image that
is being built at Ubuntu's snapshot service, at the timestamps of
``apt_snapshot/<variant>/snapshots``. That holds a package only when the
script has run before the apt step that installs it. This module reads a
Dockerfile as text, finds every command that reads the apt sources or
changes a system package, and says what breaks the rules below.

What a command is (``steps``):

* a call of the script: a word ``/apt_snapshot/use_apt_snapshot.sh``, with
  the snapshots file and a group, ``restore`` or ``applies`` after it;
* a command that adds an apt source: ``add-apt-repository``, or any command
  with a word that begins with ``/etc/apt/sources.list`` (the target of an
  ``echo "deb ..." >``);
* an apt step: ``apt-get``, ``apt`` or ``aptitude`` with a subcommand that
  reads the sources or changes a package (``update``, ``install``,
  ``download``, ``remove`` and the like; not ``clean``);
* a dpkg step: ``dpkg`` with an option that changes a package (``-i``,
  ``--purge``, ``--configure`` and the like);
* a script of the build context (``./<path>.sh``, also when ``bash``, ``sh``,
  ``env`` or the like runs it) whose own text holds an apt step or a dpkg
  step outside its comment lines. The script is read to decide, so a new
  script with an apt call is found without a change here;
* the check: a command that runs ``check_dpkg_packages.py``.

The rules (``violations``):

* the script and the variant's snapshots file are copied, and the script is
  called for a group, before the first apt step, and every call names the
  variant's file and a group that the file has;
* a source that a ``RUN`` adds is one that the script rewrites: Ubuntu's
  archive or a PPA. After the line that adds it the script is called again
  before the next apt step, so that apt never installs from the new source
  as it is today;
* after the last apt or dpkg step a ``RUN`` calls the script with
  ``restore``, and after that a ``RUN`` runs ``check_dpkg_packages.py`` with
  the variant's list. The list is copied after the last apt or dpkg step, so
  that a corrected list does not run the installs again;
* every line is an instruction that this module reads. The body of a
  here-document is not, so an apt command there would go unseen.

Text only: no docker, no apt, no network. The instructions and the commands
of a ``RUN`` are read with ``_pip_constraints_support``.
"""
import os
import re
from collections import namedtuple

from _pip_constraints_support import KEYWORDS, instructions, run_commands
from _save_support import REPO_ROOT

BACKEND = os.path.join(REPO_ROOT, "src", "backend")
SNAPSHOT_REL = os.path.join("src", "backend", "apt_snapshot")
RECORDS_REL = os.path.join("test", "backend-test", "build_save_pkgs", "baselines")

SCRIPT = "use_apt_snapshot.sh"
SCRIPT_IN_CONTEXT = "apt_snapshot/" + SCRIPT
SCRIPT_IN_IMAGE = "/apt_snapshot/" + SCRIPT
CHECK_SCRIPT = "check_dpkg_packages.py"
SNAPSHOTS = "snapshots"
LIST = "dpkg-packages.list"
MODES = ("restore", "applies")

Variant = namedtuple("Variant", "name dockerfile architecture release groups ppas sdk_package")
#: The five images: the Dockerfile, the image that the snapshots file is for,
#: the groups of apt steps that the Dockerfile has a boundary for, in its
#: order, the PPAs that it adds, and the one Ubuntu package that the SDK
#: builder hands over as a file.
VARIANTS = {
    variant.name: variant
    for variant in (
        Variant("jp5", "Dockerfile.jp5", "arm64", "20.04", ("early", "main", "onnxruntime"),
                ("ubuntu-toolchain-r/test",), "liborc-0.4-0"),
        Variant("jp6", "Dockerfile.jp6", "arm64", "22.04", ("early", "main"),
                ("deadsnakes/ppa", "ubuntu-toolchain-r/test"), "liborc-0.4-0"),
        Variant("jp7", "Dockerfile.jp7", "arm64", "24.04", ("early", "main"),
                ("deadsnakes/ppa",), "liborc-0.4-0t64"),
        Variant("amd64", "Dockerfile", "amd64", "22.04", ("early", "main", "late"),
                ("ubuntu-toolchain-r/test",), "liborc-0.4-0"),
        Variant("amd64nvidia", "Dockerfile.x86_64_nvidia", "amd64", "22.04",
                ("early", "main", "late"), (), "liborc-0.4-0"),
    )
}

Step = namedtuple("Step", "run lineno kind text words detail")

_APT = frozenset({"apt", "apt-get", "aptitude"})
#: The subcommands of apt that neither read the sources nor change a package.
_APT_HARMLESS = frozenset(
    {"clean", "autoclean", "list", "show", "policy", "search", "help", "moo", "check"})
#: Options of apt that take their value as the next word.
_APT_VALUE_OPTIONS = frozenset({"-o", "-c", "-t", "--option", "--config-file", "--target-release"})
_DPKG_CHANGES = frozenset(
    {"-i", "--install", "--unpack", "--configure", "-r", "--remove", "-P", "--purge",
     "--triggers-only", "--set-selections", "--clear-selections", "--add-architecture"})
_SOURCES = "/etc/apt/sources.list"
_RUNNERS = frozenset(
    {"bash", "sh", "dash", "source", ".", "env", "exec", "command", "time", "nice", "sudo"})
_SCRIPT_APT = re.compile(
    r"(?:^|[\s;&|({])(?:apt-get|apt|aptitude)\s+(?:\S+\s+)*?"
    r"(?:update|install|upgrade|dist-upgrade|full-upgrade|download|source|build-dep|satisfy|"
    r"reinstall|remove|purge|autoremove|autopurge)(?:\s|$)"
    r"|(?:^|[\s;&|({])add-apt-repository\s")
_SCRIPT_DPKG = re.compile(
    r"(?:^|[\s;&|({])dpkg\s+(?:\S+\s+)*?"
    r"(?:-i|--install|--unpack|--configure|-r|--remove|-P|--purge)(?:\s|$)")
_PPA = re.compile(r"ppa:[a-z0-9][a-z0-9+.-]*/[a-z0-9][a-z0-9+.-]*")
_URI = re.compile(r"\b([a-z][a-z0-9+.-]*):/+([^/\s\"'\]]*)")
#: The hosts of a source that a RUN may add: the ones that the script
#: rewrites. NVIDIA's repositories come with a base image only.
_REWRITTEN_HOSTS = re.compile(
    r"(?:[a-z0-9.-]+\.)?archive\.ubuntu\.com|security\.ubuntu\.com|ports\.ubuntu\.com"
    r"|ppa\.launchpadcontent\.net|ppa\.launchpad\.net")


def read_dockerfile(variant):
    with open(os.path.join(BACKEND, VARIANTS[variant].dockerfile), encoding="utf-8") as handle:
        return handle.read()


def snapshots_in_image(variant):
    return "/apt_snapshot/%s/%s" % (variant, SNAPSHOTS)


def list_in_image(variant):
    return "/apt_snapshot/%s/%s" % (variant, LIST)


def read_snapshots(variant):
    """The entries of a variant's snapshots file: ``(architecture, release,
    [(group, source, timestamp)])``, with the lines that are neither a
    comment nor one of the three kinds of entry left out."""
    architecture = release = None
    groups = []
    path = os.path.join(REPO_ROOT, SNAPSHOT_REL, variant, SNAPSHOTS)
    with open(path, encoding="utf-8") as handle:
        for line in handle.read().splitlines():
            words = line.split()
            if not words or words[0].startswith("#"):
                continue
            if words[0] == "architecture" and len(words) == 2:
                architecture = words[1]
            elif words[0] == "release" and len(words) == 2:
                release = words[1]
            elif words[0] == "group" and len(words) == 4:
                groups.append(tuple(words[1:]))
    return architecture, release, groups


def _apt_subcommand(words):
    """The subcommand of the first apt command among ``words``, None when no
    word is apt, and ``""`` when apt has no subcommand."""
    for index, word in enumerate(words):
        if os.path.basename(word) not in _APT:
            continue
        skip = False
        for later in words[index + 1:]:
            if skip:
                skip = False
            elif later in _APT_VALUE_OPTIONS:
                skip = True
            elif not later.startswith("-"):
                return later
        return ""
    return None


def _script_kind(words, context):
    """``apt`` or ``dpkg`` when the command runs a script of the build context
    whose text holds such a step, else None."""
    candidates = words[:1]
    if os.path.basename(words[0]) in _RUNNERS:
        candidates = words[1:]
    for word in candidates:
        path = os.path.join(context, re.sub(r"^(?:\./|/)+", "", word))
        if not (word.endswith(".sh") and os.path.isfile(path)):
            continue
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = [line for line in handle if not line.lstrip().startswith("#")]
        if any(_SCRIPT_APT.search(line) for line in lines):
            return "apt"
        if any(_SCRIPT_DPKG.search(line) for line in lines):
            return "dpkg"
    return None


def _kind(words, context):
    """``(kind, detail)`` of a command, or None when it is none of this
    module's kinds."""
    if SCRIPT_IN_IMAGE in words:
        return "snapshot", tuple(words[words.index(SCRIPT_IN_IMAGE) + 1:][:2])
    if any(os.path.basename(word) == CHECK_SCRIPT for word in words[1:]):
        return "check", tuple(word for word in words[1:] if word.startswith("/apt_snapshot/"))
    if any(os.path.basename(word) == "add-apt-repository" for word in words):
        return "source", "add-apt-repository"
    if any(word.startswith(_SOURCES) for word in words):
        return "source", [word for word in words if word.startswith(_SOURCES)][0]
    subcommand = _apt_subcommand(words)
    if subcommand is not None:
        return ("apt", subcommand) if subcommand not in _APT_HARMLESS else None
    for index, word in enumerate(words):
        if os.path.basename(word) == "dpkg" and _DPKG_CHANGES & set(words[index + 1:]):
            return "dpkg", sorted(_DPKG_CHANGES & set(words[index + 1:]))[0]
    script = _script_kind(words, context)
    if script:
        return script, "script"
    return None


def steps(text, context=BACKEND):
    """Every command of the Dockerfile ``text`` that this module has a kind
    for, in the file's order. ``context`` is the build context in which a
    script that a command runs is looked up. ``run`` counts the ``RUN``
    instructions from 1 and ``lineno`` is the first line of the step's
    ``RUN``."""
    found = []
    run = 0
    for instruction in instructions(text):
        if instruction.keyword != "RUN":
            continue
        run += 1
        for command in run_commands(instruction.body):
            kind = _kind(command.words, context)
            if kind:
                written = ["%s=%s" % pair for pair in command.assignments] + command.words
                found.append(
                    Step(run, instruction.lineno, kind[0], " ".join(written), command.words,
                         kind[1]))
    return found


def copies(text, source, target):
    """The line numbers of the ``COPY source target`` instructions."""
    return [
        instruction.lineno
        for instruction in instructions(text)
        if instruction.keyword == "COPY" and instruction.body.split() == [source, target]
    ]


def _where(step):
    return "line %d: `%s`" % (step.lineno, step.text)


def _source_problem(step):
    """What is wrong with the source that ``step`` adds, or None."""
    if step.detail == "add-apt-repository":
        named = [
            word for word in step.words[1:]
            if not word.startswith("-") and os.path.basename(word) != "add-apt-repository"
        ]
        if named and all(_PPA.fullmatch(word) for word in named):
            return None
        return "adds an apt source that is not `ppa:<owner>/<name>`"
    uris = [match for word in step.words for match in _URI.findall(word)]
    if not uris:
        return (
            "writes an apt source that this test cannot read: write the `deb` line on the RUN "
            "line, with its address")
    for scheme, host in uris:
        if scheme not in ("http", "https"):
            return "adds an apt source of `%s:`" % scheme
        if not _REWRITTEN_HOSTS.fullmatch(host):
            return "adds an apt source of `%s`" % host
    return None


def violations(text, variant, context=BACKEND, groups=None):
    """What in the Dockerfile ``text`` breaks the rules of this module's
    docstring for ``variant``: one sentence each, naming the line of the
    instruction and the command. Empty when every apt step is held.
    ``groups`` are the names of the groups that the variant's snapshots file
    has (default: read from the file)."""
    if groups is None:
        groups = sorted({group for group, _, _ in read_snapshots(variant)[2]})
    data = snapshots_in_image(variant)
    listed = list_in_image(variant)
    found = []
    for instruction in instructions(text):
        if instruction.keyword not in KEYWORDS:
            found.append(
                "line %d: `%s %s` is not an instruction that this test reads (the body of a "
                "here-document?). An apt command there would go unseen: write the commands on "
                "the RUN line" % (instruction.lineno, instruction.keyword, instruction.body[:60]))
    every = steps(text, context)
    calls = [step for step in every if step.kind == "snapshot"]
    group_calls = [step for step in calls if step.detail[1:] and step.detail[1] not in MODES]
    installs = [step for step in every if step.kind in ("apt", "dpkg", "source")]

    # Every call names the variant's file, and a group that the file has.
    for step in calls:
        if step.detail[:1] != (data,):
            found.append(
                "%s calls %s with %s, but this image's timestamps are in %s"
                % (_where(step), SCRIPT, step.detail[0] if step.detail else "no file", data))
        elif len(step.detail) < 2:
            found.append("%s names no group, `restore` or `applies`" % _where(step))
        elif step.detail[1] not in MODES and step.detail[1] not in groups:
            found.append(
                "%s names the group `%s`, which src/backend/apt_snapshot/%s/%s does not have "
                "(it has: %s)" % (_where(step), step.detail[1], variant, SNAPSHOTS,
                                  ", ".join(groups)))
    for group in groups:
        if not any(step.detail[1] == group for step in group_calls):
            found.append(
                "no RUN calls %s for the group `%s` of src/backend/apt_snapshot/%s/%s: its "
                "timestamp would never be used" % (SCRIPT, group, variant, SNAPSHOTS))

    # The setup stands before the first apt step.
    position = {id(step): index for index, step in enumerate(every)}
    first_call = group_calls[0] if group_calls else None
    if first_call is None:
        found.append(
            "no RUN calls `sh %s %s <group>`: every apt step installs from the live archive"
            % (SCRIPT_IN_IMAGE, data))
    for step in installs:
        if step.kind == "dpkg":
            continue
        if first_call is None or position[id(step)] < position[id(first_call)]:
            found.append(
                "%s reads or changes the apt sources before the first call of %s: put "
                "`RUN sh %s %s %s` in front of it"
                % (_where(step), SCRIPT, SCRIPT_IN_IMAGE, data, groups[0] if groups else "<group>"))
    if first_call is not None:
        for source, target in (
            (SCRIPT_IN_CONTEXT, SCRIPT_IN_IMAGE),
            ("apt_snapshot/%s/%s" % (variant, SNAPSHOTS), data),
        ):
            lines = copies(text, source, target)
            if len(lines) != 1 or lines[0] > first_call.lineno:
                found.append(
                    "`COPY %s %s` has to stand once, before the first call of %s on line %d "
                    "(found on: %s)"
                    % (source, target, SCRIPT, first_call.lineno, lines or "no line"))

    # A source that a RUN adds is one that the script rewrites, and the
    # script is called again before the next apt step.
    added = None
    for step in every:
        if step.kind == "source":
            problem = _source_problem(step)
            if problem:
                found.append(
                    "%s %s. %s points Ubuntu's archive and PPAs at the snapshot service and "
                    "stops the build at any other source, because its packages would not be held"
                    % (_where(step), problem, SCRIPT))
            added = step
        elif step.kind == "snapshot" and step in group_calls:
            added = None
        elif step.kind == "apt" and added is not None:
            found.append(
                "%s reads the apt source that `%s` added on line %d as it is today: call "
                "`sh %s %s <group>` between the two, which points the new source at the snapshot"
                % (_where(step), added.text[:80], added.lineno, SCRIPT_IN_IMAGE, data))
            added = None

    # The restore and the check stand after the last step that installs.
    restores = [step for step in calls if step.detail[1:] == ("restore",)]
    checks = [step for step in every if step.kind == "check"]
    if len(restores) != 1:
        found.append(
            "`RUN sh %s %s restore` has to stand once, after the last step that installs a "
            "system package (found on: %s)"
            % (SCRIPT_IN_IMAGE, data, [step.lineno for step in restores] or "no line"))
    if len(checks) != 1 or checks[0].detail != (listed,):
        found.append(
            "one RUN has to run `%s %s` after the restore (found: %s)"
            % (CHECK_SCRIPT, listed, [step.text for step in checks] or "no command"))
    for step in installs:
        for later, what in ((restores, "the restore"), (checks, "the check")):
            if len(later) == 1 and position[id(step)] > position[id(later[0])]:
                found.append(
                    "%s installs or changes a system package after %s on line %d: %s"
                    % (_where(step), what, later[0].lineno,
                       "the image would hold what the list does not know"
                       if what == "the check" else
                       "it would install from the live archive"))
    if (len(restores) == 1 and len(checks) == 1
            and position[id(checks[0])] < position[id(restores[0])]):
        found.append(
            "%s runs before the restore on line %d: the check is the last of the three"
            % (_where(checks[0]), restores[0].lineno))
    if len(checks) == 1:
        # A step behind the check is reported above; the copy is judged by
        # the steps in front of it.
        last_line = max(
            (step.lineno for step in installs if position[id(step)] < position[id(checks[0])]),
            default=0)
        for source, target, after in (
            ("apt_snapshot/%s/%s" % (variant, LIST), listed, True),
            (CHECK_SCRIPT, "./", False),
        ):
            lines = copies(text, source, target)
            if len(lines) != 1 or lines[0] > checks[0].lineno or (after and lines[0] < last_line):
                found.append(
                    "`COPY %s %s` has to stand once, before the check on line %d%s (found on: %s)"
                    % (source, target, checks[0].lineno,
                       " and after the last step that installs a system package, so that a "
                       "corrected list does not run the installs again" if after else "",
                       lines or "no line"))
    return found
