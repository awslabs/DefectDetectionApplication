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
"""Compare the Python packages that pip installed for one interpreter with a list.

``Dockerfile.jp6`` runs this once for each of the image's two interpreters,
after its last pip step, and the image build stops when it fails. The lists in
``pip_constraints/jp6`` fix the version of every package that pip installs into
that image (README.md, section 4.8). This check holds the image to them: a
package at another version, a package that no line names and a listed package
that is missing each fail the build.

Usage::

    pythonX.Y check_pip_constraints.py LIST [--site-dir DIR]

LIST
    A file with one ``name==version`` per line. Blank lines and lines that
    start with ``#`` are skipped. Nothing else is allowed, and a name may
    appear once.
DIR
    The directory to read. Default: the directory into which pip installs for
    the interpreter that runs this script (``sysconfig.get_path("purelib")``).
    Packages that the operating system provides in another directory are not
    read.

Names are compared as pip compares them: case and ``-``, ``_``, ``.`` make no
difference. Versions are compared as text. Every line printed starts with
``check_pip_constraints:``.

Exit code: 0 when DIR holds exactly the listed packages, 1 when it differs
(one line per difference), 2 when LIST or DIR cannot be read.

Standard library only: the script runs under each interpreter of the image and
must not depend on what pip installed there.
"""
import argparse
import importlib.metadata
import os
import re
import sys
import sysconfig

PREFIX = "check_pip_constraints:"

# A project name, `==`, a version. No range, no marker, no option, no comment after it.
_LINE = re.compile(r"([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)==([A-Za-z0-9][A-Za-z0-9.!+_-]*)")

WHAT_TO_DO = (
    "The lists in src/backend/pip_constraints fix every Python package that pip installs into",
    "this image, and the image build stops when the image holds anything else. If the change",
    'is wanted, change the lists: README.md, "Pinned Python packages in the JetPack 6 image".',
    "If it is not, look for a pip step that names no list or the wrong one, and for a package",
    "that no list names: pip installs the newest version of such a package.",
)


class ListError(Exception):
    """LIST cannot be read as a list of ``name==version`` lines."""


def normalize(name):
    """The form in which pip compares project names."""
    return re.sub(r"[-_.]+", "-", name).lower()


def read_list(path):
    """Return ``{normalized name: version}`` for the lines of the list at ``path``."""
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise ListError("cannot read %s: %s" % (path, error)) from error
    listed = {}
    first_line = {}
    for number, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _LINE.fullmatch(line)
        if not match:
            raise ListError("%s, line %d is not `name==version`: %r" % (path, number, raw))
        name = normalize(match.group(1))
        if name in listed:
            raise ListError(
                "%s, line %d names %s a second time (first on line %d)"
                % (path, number, name, first_line[name])
            )
        listed[name] = match.group(2)
        first_line[name] = number
    return listed


def read_installed(site_dir):
    """Return ``(packages, unreadable)`` for the distributions in ``site_dir``.

    ``packages`` maps each normalized name to the list of its installed
    versions, which has one entry unless the directory holds the package more
    than once. ``unreadable`` lists the entries whose metadata gives no name or
    no version.
    """
    packages = {}
    unreadable = []
    for distribution in importlib.metadata.distributions(path=[site_dir]):
        try:
            metadata = distribution.metadata
            name, version = metadata.get("Name"), metadata.get("Version")
        except Exception:  # a broken entry is a difference to report, not a reason to stop
            name = version = None
        if name and version:
            packages.setdefault(normalize(name), []).append(version)
        else:
            unreadable.append(str(getattr(distribution, "_path", distribution)))
    for versions in packages.values():
        versions.sort()
    return packages, sorted(unreadable)


def compare(packages, unreadable, listed):
    """Return one line per difference between what is installed and what is listed."""
    differences = []
    once = {name: versions[0] for name, versions in packages.items() if len(versions) == 1}
    for name in sorted(once):
        if name in listed and once[name] != listed[name]:
            differences.append(
                "other version: %s: installed %s, listed %s" % (name, once[name], listed[name])
            )
    for name in sorted(once):
        if name not in listed:
            differences.append("installed but not listed: %s==%s" % (name, once[name]))
    for name in sorted(listed):
        if name not in packages:
            differences.append("listed but not installed: %s==%s" % (name, listed[name]))
    for name in sorted(packages):
        if name not in once:
            differences.append(
                "installed more than once: %s: %s, %s"
                % (
                    name,
                    " and ".join(packages[name]),
                    "listed %s" % listed[name] if name in listed else "not listed",
                )
            )
    for entry in unreadable:
        differences.append("no name or no version in its metadata: %s" % entry)
    return differences


def _count(number, noun):
    return "%d %s%s" % (number, noun, "" if number == 1 else "s")


def main(argv=None):
    """Run the check for the command line ``argv``; return the exit code."""
    parser = argparse.ArgumentParser(
        prog="check_pip_constraints.py",
        description="Compare the Python packages that pip installed with a list.",
    )
    parser.add_argument("list", metavar="LIST", help="a file with one name==version per line")
    parser.add_argument(
        "--site-dir",
        metavar="DIR",
        help="the directory to read (default: where pip installs for this interpreter)",
    )
    arguments = parser.parse_args(argv)
    site_dir = arguments.site_dir or sysconfig.get_path("purelib")
    python = "Python %d.%d" % sys.version_info[:2]

    try:
        listed = read_list(arguments.list)
    except ListError as error:
        print("%s ERROR: %s" % (PREFIX, error))
        return 2
    if not os.path.isdir(site_dir):
        print("%s ERROR: %s is not a directory" % (PREFIX, site_dir))
        return 2

    packages, unreadable = read_installed(site_dir)
    differences = compare(packages, unreadable, listed)
    installed = _count(len(packages), "package")
    if not differences:
        print(
            "%s OK: %s, %s: %s, as listed in %s"
            % (PREFIX, python, site_dir, installed, arguments.list)
        )
        return 0

    print("%s FAILED: %s, %s differs from %s" % (PREFIX, python, site_dir, arguments.list))
    print(
        "%s   %s installed, %d listed, %s"
        % (PREFIX, installed, len(listed), _count(len(differences), "difference"))
    )
    for difference in differences:
        print("%s   %s" % (PREFIX, difference))
    for line in WHAT_TO_DO:
        print("%s %s" % (PREFIX, line))
    return 1


if __name__ == "__main__":
    sys.exit(main())
