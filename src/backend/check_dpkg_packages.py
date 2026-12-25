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
"""Compare the system packages of an image, as dpkg's status file names them,
with a list.

Each backend Dockerfile runs this once, after ``install_edgemlsdk.sh``, its
last step that installs a system package, and the image build stops when it
fails. The apt steps of the image read Ubuntu's snapshot service at the
timestamps of ``apt_snapshot/<variant>/snapshots``, and the list beside that
file, ``dpkg-packages.list``, says what the finished image then holds
(README.md, section 4.9). This check holds the image to the list: a package at
another version, a package with another status, a package that no line names
and a listed package that is missing each fail the build.

Usage::

    python3 check_dpkg_packages.py LIST [--status FILE]

LIST
    A file with one package per line, in three fields with one tab between
    them: ``<package>:<architecture>``, the version, and the status as dpkg
    writes it (``install ok installed``). Blank lines and lines that start
    with ``#`` are skipped. Nothing else is allowed, and a package may appear
    once. A version ``*`` is not compared: such a line holds the package and
    its status at whatever version the image has, and the check prints that
    version.
FILE
    The status file of dpkg. Default: ``/var/lib/dpkg/status``. An entry whose
    state is ``not-installed`` holds no file of its package and is not read.

Names, versions and statuses are compared as text. Every line printed starts
with ``check_dpkg_packages:``. A line for a package that the list does not
name, or that the image lacks, ends with the package as a line of LIST.

Exit code: 0 when FILE holds exactly the listed packages, 1 when it differs
(one line per difference), 2 when LIST or FILE cannot be read.

Standard library only: the script runs under the interpreter that the image
has and must not depend on what pip installed there.
"""
import argparse
import re
import sys

PREFIX = "check_dpkg_packages:"
DEFAULT_STATUS = "/var/lib/dpkg/status"
ANY_VERSION = "*"

# The three fields of a line of LIST. A package name and an architecture as
# dpkg accepts them, a version or `*`, and the three words of a status.
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9+._-]*:[a-z0-9][a-z0-9-]*")
_VERSION = re.compile(r"\*|[A-Za-z0-9][A-Za-z0-9.+~:-]*")
_STATUS = re.compile(
    r"(?:unknown|install|hold|deinstall|purge) (?:ok|reinstreq) "
    r"(?:config-files|half-installed|unpacked|half-configured|triggers-awaited|"
    r"triggers-pending|installed)"
)
_NOT_INSTALLED = "not-installed"

WHAT_TO_DO = (
    "The list in src/backend/apt_snapshot says which system packages the finished image holds,",
    "and the image build stops when the image holds anything else. The packages come from the",
    "base image, from Ubuntu's snapshot service at the timestamps of the file `snapshots`",
    "beside the list, and from the SDK builder. If the change is wanted, change the timestamps",
    "and the list together: README.md, section 4.9. If it is not, look for an apt step that",
    "runs before use_apt_snapshot.sh, for a source that the snapshot service does not hold,",
    "and for a base image that is not named by its digest.",
)


class ListError(Exception):
    """LIST cannot be read as a list of packages."""


class StatusError(Exception):
    """FILE cannot be read as a status file of dpkg."""


def entry(name, version, status):
    """A package as a line of LIST."""
    return "%s\t%s\t%s" % (name, version, status)


def read_list(path):
    """Return ``{"<package>:<architecture>": (version, status)}`` for the lines of the list
    at ``path``."""
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise ListError("cannot read %s: %s" % (path, error)) from error
    listed = {}
    first_line = {}
    for number, raw in enumerate(lines, start=1):
        if not raw.strip() or raw.startswith("#"):
            continue
        fields = raw.split("\t")
        if not (
            len(fields) == 3
            and _NAME.fullmatch(fields[0])
            and _VERSION.fullmatch(fields[1])
            and _STATUS.fullmatch(fields[2])
        ):
            raise ListError(
                "%s, line %d is not `<package>:<architecture>`, a version and a status with "
                "one tab between them: %r" % (path, number, raw)
            )
        name = fields[0]
        if name in listed:
            raise ListError(
                "%s, line %d names %s a second time (first on line %d)"
                % (path, number, name, first_line[name])
            )
        listed[name] = (fields[1], fields[2])
        first_line[name] = number
    return listed


def read_status(path):
    """Return ``{"<package>:<architecture>": (version, status)}`` for the entries of the
    status file at ``path``, without the entries whose state is ``not-installed``."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError as error:
        raise StatusError("cannot read %s: %s" % (path, error)) from error
    packages = {}
    for paragraph in re.split(r"\n\s*\n", text.strip("\n")):
        fields = {}
        for line in paragraph.split("\n"):
            if line[:1] in (" ", "\t") or ":" not in line:
                continue  # a continued field, as a description has them
            key, _, value = line.partition(":")
            fields.setdefault(key, value.strip())
        if not fields:
            continue
        package, status = fields.get("Package"), fields.get("Status")
        if not package or not status:
            raise StatusError(
                "%s holds an entry without a Package or without a Status field: %r"
                % (path, paragraph.split("\n", 1)[0])
            )
        if status.split()[-1] == _NOT_INSTALLED:
            continue
        architecture, version = fields.get("Architecture"), fields.get("Version")
        if not architecture or not version:
            raise StatusError(
                "%s: the entry of %s (%s) has no Architecture or no Version field"
                % (path, package, status)
            )
        name = "%s:%s" % (package, architecture)
        if name in packages:
            raise StatusError("%s holds %s a second time" % (path, name))
        packages[name] = (version, status)
    return packages


def compare(packages, listed):
    """Return one line per difference between what the status file holds and what is
    listed."""
    differences = []
    both = sorted(name for name in packages if name in listed)
    for name in both:
        version, wanted = packages[name][0], listed[name][0]
        if wanted != ANY_VERSION and version != wanted:
            differences.append(
                "other version: %s: %s in the image, %s listed" % (name, version, wanted)
            )
    for name in both:
        status, wanted = packages[name][1], listed[name][1]
        if status != wanted:
            differences.append(
                "other status: %s: `%s` in the image, `%s` listed" % (name, status, wanted)
            )
    for name in sorted(packages):
        if name not in listed:
            differences.append("in the image but not listed: %s" % entry(name, *packages[name]))
    for name in sorted(listed):
        if name not in packages:
            differences.append("listed but not in the image: %s" % entry(name, *listed[name]))
    return differences


def not_compared(packages, listed):
    """Return one line for each package of the image whose listed version is ``*``."""
    return [
        "version not compared, the list holds %s: %s %s" % (ANY_VERSION, name, packages[name][0])
        for name in sorted(listed)
        if listed[name][0] == ANY_VERSION and name in packages
    ]


def _count(number, noun):
    return "%d %s%s" % (number, noun, "" if number == 1 else "s")


def main(argv=None):
    """Run the check for the command line ``argv``; return the exit code."""
    parser = argparse.ArgumentParser(
        prog="check_dpkg_packages.py",
        description="Compare the system packages of an image with a list.",
    )
    parser.add_argument(
        "list", metavar="LIST", help="a file with one package, version and status per line"
    )
    parser.add_argument(
        "--status",
        metavar="FILE",
        default=DEFAULT_STATUS,
        help="the status file of dpkg (default: %s)" % DEFAULT_STATUS,
    )
    arguments = parser.parse_args(argv)

    try:
        listed = read_list(arguments.list)
        packages = read_status(arguments.status)
    except (ListError, StatusError) as error:
        print("%s ERROR: %s" % (PREFIX, error))
        return 2

    differences = compare(packages, listed)
    installed = _count(len(packages), "package")
    if not differences:
        print(
            "%s OK: %s: %s, as listed in %s"
            % (PREFIX, arguments.status, installed, arguments.list)
        )
        for line in not_compared(packages, listed):
            print("%s %s" % (PREFIX, line))
        return 0

    print("%s FAILED: %s differs from %s" % (PREFIX, arguments.status, arguments.list))
    print(
        "%s   %s in the image, %d listed, %s"
        % (PREFIX, installed, len(listed), _count(len(differences), "difference"))
    )
    for difference in differences:
        print("%s   %s" % (PREFIX, difference))
    for line in not_compared(packages, listed):
        print("%s %s" % (PREFIX, line))
    for line in WHAT_TO_DO:
        print("%s %s" % (PREFIX, line))
    return 1


if __name__ == "__main__":
    sys.exit(main())
