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
"""FFmpeg layer of the amd64Nvidia image, built for the llama.cpp engine's
video input (llamacpp-engine-support).

Convention checks, read as text, over the three artifacts of the layer:

* ``src/backend/llamacpp_ffmpeg/ffmpeg.manifest``: one row per target with
  three columns, a release tag (``nX.Y`` or ``nX.Y.Z``) and a 40-hex commit.
  No test pins the tag or the commit, so a new FFmpeg version is a change of
  the manifest row alone;
* ``src/backend/Dockerfile.x86_64_nvidia``: one ``COPY`` of the layer's
  directory and one ``RUN`` that calls the script, gated on
  ``LLAMACPP_ENABLE`` alone and without ``|| true``, after the engine's
  ``RUN`` and before ``COPY app.py ./``; the four other backend Dockerfiles
  name neither the script nor the directory, which holds no Python file;
* ``src/backend/llamacpp_ffmpeg/install_ffmpeg_for_llamacpp.sh``: its one
  gate, no option that changes FFmpeg's licence, no ``pip``, executable, and
  parsed by ``bash -n``.

And the script's behaviour: a byte-identical copy runs through bash beside a
manifest, with ``LLAMACPP_PREFIX`` in a temporary directory and the umask of
an image build. Its ``PATH`` holds stub ``git``, ``make``, ``nasm`` and
``apt-get`` programs and links to the few file tools that the script and the
stubs call, and nothing else: no real ``git``, ``make``, assembler, compiler
or package manager can run, and nothing reaches the network. The stub ``git``
leaves a stub ``configure`` in the tree it checks out, and the stub ``make``
writes the two programs, which report the version and list the protocols
that a test gives them. The stub ``apt-get`` puts a program on ``PATH`` when
the script installs its package, takes it off when the script purges it, and
writes a package list into the directory that the script names.
Covered: the manifest reader (nothing runs on a bad row), the prerequisites,
the commit check, the removal of what the script installed and fetched for
the build, the gate, and a run that installs the two programs.

Runs under ``--noconftest`` and needs only pytest and bash.

**Validates: Requirements 1.4, 1.5, 1.6, 1.7, 9.5, 20.3**

Run (finite, non-watch):
    python3 -m pytest test/backend-test/llamacpp_runtime/test_ffmpeg_layer_conventions.py \
        -p no:cacheprovider --noconftest -q
"""
import collections
import hashlib
import os
import re
import shutil
import stat
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
BACKEND = os.path.join(REPO_ROOT, "src", "backend")
DIRECTORY_NAME = "llamacpp_ffmpeg"
SCRIPT_NAME = "install_ffmpeg_for_llamacpp.sh"
LAYER = os.path.join(BACKEND, DIRECTORY_NAME)
MANIFEST = os.path.join(LAYER, "ffmpeg.manifest")
SCRIPT = os.path.join(LAYER, SCRIPT_NAME)
DOCKERFILE = os.path.join(BACKEND, "Dockerfile.x86_64_nvidia")
OTHER_DOCKERFILES = tuple(
    os.path.join(BACKEND, name)
    for name in ("Dockerfile", "Dockerfile.jp5", "Dockerfile.jp6", "Dockerfile.jp7")
)

TARGET = "x86_64_nvidia"
RELEASE_TAG = re.compile(r"n\d+\.\d+(\.\d+)?", re.ASCII)
# A release tag, and tags made from it that are none: without the n, with
# another letter, with one number, with four, and with a suffix.
A_RELEASE_TAG = "n6.1.1"
NO_RELEASE_TAGS = (A_RELEASE_TAG[1:], "v" + A_RELEASE_TAG[1:], A_RELEASE_TAG[:2],
                   A_RELEASE_TAG + ".1", A_RELEASE_TAG + "-dev")
COMMIT_ID = re.compile(r"[0-9a-f]{40}")
# The script's one gate, and the two programs it installs and checks, in the
# order the gate runs them.
GATE = "ffmpeg"
PROGRAMS = ("ffmpeg", "ffprobe")
# The configure options, all of them: no documentation, no ffplay, no debug
# symbols, no network support, and nothing that changes the licence or asks
# for shared libraries.
CONFIGURE_OPTIONS = ("--disable-doc", "--disable-ffplay", "--disable-debug",
                     "--disable-network")
LICENCE_OPTIONS = ("--enable-gpl", "--enable-nonfree")
# The network protocols, of which the gate lets an installed program list
# none: the protocols that FFmpeg builds only with network support, and the
# protocols of external network libraries, as of the manifest's release.
NETWORK_PROTOCOLS = (
    "amqp", "ffrtmpcrypt", "ffrtmphttp", "ftp", "gopher", "gophers", "http", "httpproxy",
    "https", "icecast", "ipfs", "ipns", "mmsh", "mmst", "rist", "rtmp", "rtmpe", "rtmps",
    "rtmpt", "rtmpte", "rtmpts", "rtp", "sctp", "sftp", "smb", "srt", "srtp", "tcp", "tls",
    "udp", "udplite", "unix", "zmq")
# The protocols that a build of the manifest's release without network
# support lists: those it reads with, then those it writes with.
INPUT_PROTOCOLS = ("async", "cache", "concat", "concatf", "crypto", "data", "fd", "file",
                   "hls", "pipe", "subfile")
OUTPUT_PROTOCOLS = ("crypto", "fd", "file", "md5", "pipe", "prompeg", "tee")
ENABLE_CONDITION = '"$LLAMACPP_ENABLE" = "1"'
SOURCE_URL = "https://example.invalid/FFmpeg.git"
# The file tools that the script and the stubs call. A run's PATH holds the
# stubs and links to these, and nothing else.
HOST_TOOLS = ("awk", "cat", "chmod", "cp", "dirname", "ls", "mkdir", "mktemp", "rm")
BASH = shutil.which("bash")
# The umask of an image build, which gives the installed files their modes.
BUILD_UMASK = 0o022
# How every apt-get call of the script names the script's own directory of
# package lists, before the subcommand.
APT_LISTS_OPTION = re.compile(r"-o Dir::State::lists=(\S+?)/? ")


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _noncomment_lines(text):
    """The lines of ``text`` that are not comment lines (Dockerfile comments
    and shell comments both start the line with ``#``)."""
    return [line for line in text.splitlines() if not line.lstrip().startswith("#")]


def _logical_instructions(text):
    """Join backslash-continued physical lines into logical instructions
    (comment lines dropped), so a multi-line RUN can be inspected as one
    string."""
    logical = []
    buf = None
    for line in text.splitlines():
        if buf is None and line.lstrip().startswith("#"):
            continue
        buf = line if buf is None else buf + "\n" + line
        if line.rstrip().endswith("\\"):
            continue
        logical.append(buf)
        buf = None
    if buf is not None:
        logical.append(buf)
    return logical


def _is_release_tag(tag):
    return RELEASE_TAG.fullmatch(tag) is not None


def manifest_rows():
    """The manifest's data rows as lists of columns, in file order."""
    return [
        line.split() for line in _read(MANIFEST).splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def manifest_row(target=TARGET):
    rows = [row for row in manifest_rows() if row[0] == target]
    assert len(rows) == 1, f"ffmpeg.manifest: expected one row for {target}, found {len(rows)}"
    return rows[0]


def _single(instructions, what, predicate):
    found = [ins for ins in instructions if predicate(ins)]
    assert len(found) == 1, (
        f"Dockerfile.x86_64_nvidia: expected exactly one {what}, found {len(found)}")
    return found[0]


def _layer_copy(instructions):
    return _single(instructions, f"COPY of {DIRECTORY_NAME}",
                   lambda ins: ins.split()[:1] == ["COPY"] and DIRECTORY_NAME in ins)


def _layer_run(instructions):
    return _single(instructions, f"RUN invoking {SCRIPT_NAME}",
                   lambda ins: ins.lstrip().startswith("RUN") and SCRIPT_NAME in ins)


# ── Manifest ─────────────────────────────────────────────────────────────────

class TestManifest:
    def test_one_row_per_target_with_three_columns(self):
        rows = manifest_rows()
        for row in rows:
            assert len(row) == 3, (
                "ffmpeg.manifest: a row has three columns, <target> <release tag> "
                f"<commit>: {row!r}")
        targets = [row[0] for row in rows]
        assert len(targets) == len(set(targets)), f"ffmpeg.manifest: one row per target: {targets}"
        assert TARGET in targets, f"ffmpeg.manifest: no {TARGET} row: {targets}"

    def test_tag_is_a_release_tag(self):
        tag = manifest_row()[1]
        assert _is_release_tag(tag), (
            f"ffmpeg.manifest: tag {tag!r} is not a release tag (nX.Y or nX.Y.Z)")

    @pytest.mark.parametrize("tag", NO_RELEASE_TAGS + ("N6.1",))
    def test_release_tag_check_rejects(self, tag):
        assert not _is_release_tag(tag)

    @pytest.mark.parametrize("tag", [A_RELEASE_TAG, "n6.1", "n10.0"])
    def test_release_tag_check_accepts(self, tag):
        assert _is_release_tag(tag)

    def test_commit_is_40_hex(self):
        commit = manifest_row()[2]
        assert COMMIT_ID.fullmatch(commit), (
            f"ffmpeg.manifest: commit {commit!r} is not a 40-hex commit id")


# ── Dockerfile.x86_64_nvidia ────────────────────────────────────────────────

class TestDockerfile:
    def test_copies_the_layers_directory(self):
        copy = _layer_copy(_logical_instructions(_read(DOCKERFILE)))
        assert copy.split() == ["COPY", DIRECTORY_NAME, f"./{DIRECTORY_NAME}"], copy

    def test_one_run_calls_the_script_without_or_true(self):
        run = _layer_run(_logical_instructions(_read(DOCKERFILE)))
        assert "|| true" not in run, run
        assert f"./{DIRECTORY_NAME}/{SCRIPT_NAME} {TARGET};" in run, run
        assert 'echo "llama.cpp FFmpeg layer skipped (LLAMACPP_ENABLE=${LLAMACPP_ENABLE})"' in run, run

    def test_the_run_is_gated_on_the_enable_argument_alone(self):
        run = _layer_run(_logical_instructions(_read(DOCKERFILE)))
        conditions = re.findall(r"if\s+\[\s*(.*?)\s*\]\s*;", run)
        assert conditions == [ENABLE_CONDITION], (
            f"the FFmpeg RUN must gate on [ {ENABLE_CONDITION} ] alone, got {conditions!r}")

    def test_the_layer_follows_the_engines_and_precedes_the_application_code(self):
        instructions = _logical_instructions(_read(DOCKERFILE))
        argument = _single(instructions, "ARG LLAMACPP_ENABLE=1",
                           lambda ins: re.fullmatch(r"ARG LLAMACPP_ENABLE=1\s*", ins))
        engine = _single(instructions, "RUN invoking install_llamacpp_gpu.sh",
                         lambda ins: ins.lstrip().startswith("RUN") and "install_llamacpp_gpu.sh" in ins)
        application = _single(instructions, "COPY app.py ./",
                              lambda ins: ins.split() == ["COPY", "app.py", "./"])
        order = [instructions.index(ins) for ins in (
            argument, engine, _layer_copy(instructions), _layer_run(instructions), application)]
        assert order == sorted(order), (
            "expected ARG LLAMACPP_ENABLE=1, the engine RUN, COPY llamacpp_ffmpeg, the FFmpeg "
            f"RUN and COPY app.py ./ in this order, found them at {order}")


class TestOtherDockerfiles:
    @pytest.mark.parametrize("path", OTHER_DOCKERFILES, ids=os.path.basename)
    def test_names_neither_the_script_nor_the_directory(self, path):
        text = _read(path)
        for name in (SCRIPT_NAME, DIRECTORY_NAME):
            assert name not in text, f"{os.path.basename(path)} names {name}"

    def test_the_directory_holds_no_python_file(self):
        """Every backend image copies every directory of ``src/backend`` that
        holds Python code. This one goes into the amd64Nvidia image alone."""
        files = sorted(name for _, _, names in os.walk(LAYER) for name in names)
        assert files and not [name for name in files if name.endswith(".py")], files


# ── install_ffmpeg_for_llamacpp.sh, read as text ────────────────────────────

class TestScriptText:
    def test_gate_is_present(self):
        text = "\n".join(_noncomment_lines(_read(SCRIPT)))
        assert f"llama.cpp gate {GATE} passed" in text
        assert f"ERROR: llama.cpp gate {GATE} failed" in text

    @pytest.mark.parametrize("option", LICENCE_OPTIONS)
    def test_names_no_option_that_changes_the_licence(self, option):
        """Comments included: the whole file is read."""
        assert option not in _read(SCRIPT), option

    def test_no_pip(self):
        """Comments included."""
        offenders = [line for line in _read(SCRIPT).splitlines()
                     if re.search(r"\bpip[0-9.]*\b", line)]
        assert not offenders, offenders

    def test_stops_at_the_first_failed_command(self):
        assert "set -e" in _noncomment_lines(_read(SCRIPT))

    def test_no_command_names_the_images_own_package_lists(self):
        """The script fetches its package lists into a directory of its own
        and removes that one. ``/var/lib/apt/lists`` holds the image's."""
        offenders = [line for line in _noncomment_lines(_read(SCRIPT)) if "/var/lib/apt" in line]
        assert not offenders, offenders

    def test_the_default_prefix_is_the_engines(self):
        """The runtime looks for the two programs in ``ffmpeg/bin`` under the
        engine's prefix (``constants.LLAMACPP_FFMPEG_BIN_DIR``)."""
        lines = _noncomment_lines(_read(SCRIPT))
        assert 'LLAMACPP_PREFIX="${LLAMACPP_PREFIX:-/opt/dda/llama.cpp}"' in lines
        assert 'FFMPEG_BIN_DIR="${LLAMACPP_PREFIX}/ffmpeg/bin"' in lines

    def test_script_is_executable(self):
        assert os.access(SCRIPT, os.X_OK), f"{SCRIPT} is not executable"

    def test_script_parses(self):
        proc = subprocess.run(["bash", "-n", SCRIPT], capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr


# ── install_ffmpeg_for_llamacpp.sh, run with stub programs ──────────────────

# Every stub appends "<name> <arguments>" to $STUB_LOG, the two programs that
# the stub make writes included: those log the path they were run by.
STUBS = {
    # rev-parse prints $STUB_GIT_HEAD. checkout leaves a configure in the tree,
    # as the release's own tree holds one; every other command succeeds.
    "git": r'''#!/bin/bash
echo "git $*" >> "$STUB_LOG"
case "$1" in
    rev-parse)
        echo "${STUB_GIT_HEAD}"
        ;;
    checkout)
        cat > configure <<'EOF'
#!/bin/bash
echo "configure $*" >> "$STUB_LOG"
exit 0
EOF
        chmod 755 configure
        ;;
esac
exit 0
''',
    # Writes the two programs and, beside them, other files that a build
    # leaves in its tree. A program prints the version line of FFmpeg's
    # -version with $STUB_<PROGRAM>_VERSION in it, baked in when the stub is
    # written, and exits with $STUB_<PROGRAM>_EXIT. Run with -protocols, it
    # prints $STUB_<PROGRAM>_PROTOCOLS instead, baked in likewise, and exits
    # with $STUB_<PROGRAM>_PROTOCOLS_EXIT.
    "make": r'''#!/bin/bash
echo "make $*" >> "$STUB_LOG"
program() {
    cat > "$1" <<EOF
#!/bin/bash
echo "\$0 \$*" >> "\$STUB_LOG"
case " \$* " in
    *" -protocols "*)
        cat <<'LISTING'
$4
LISTING
        exit $5
        ;;
esac
echo "$1 version $2 Copyright (c) 2000-2023 the FFmpeg developers"
echo "built with gcc 11 (stub)"
exit $3
EOF
    chmod 755 "$1"
}
program ffmpeg "${STUB_FFMPEG_VERSION}" "${STUB_FFMPEG_EXIT:-0}" \
    "${STUB_FFMPEG_PROTOCOLS}" "${STUB_FFMPEG_PROTOCOLS_EXIT:-0}"
program ffprobe "${STUB_FFPROBE_VERSION}" "${STUB_FFPROBE_EXIT:-0}" \
    "${STUB_FFPROBE_PROTOCOLS}" "${STUB_FFPROBE_PROTOCOLS_EXIT:-0}"
cp ffmpeg ffmpeg_g
cp ffprobe ffprobe_g
mkdir -p libavcodec
echo "stub" > libavcodec/libavcodec.a
exit 0
''',
    "nasm": r'''#!/bin/bash
echo "nasm $*" >> "$STUB_LOG"
exit 0
''',
    # Takes the directory of package lists that a call names with
    # -o Dir::State::lists=<directory> before its subcommand. update writes a
    # list there, as apt does, and exits with $STUB_APT_UPDATE_EXIT. It
    # refuses a directory that other users cannot enter: apt fetches as a
    # user of its own, and where that user cannot enter it fetches as root.
    # install puts each named program that the test withheld onto PATH, from
    # $STUB_APT_PACKAGES, as the install of its package does, and exits with
    # $STUB_APT_INSTALL_EXIT. purge takes each such program off PATH again and
    # exits with $STUB_APT_PURGE_EXIT; it needs the directory of the lists to
    # be there still.
    "apt-get": r'''#!/bin/bash
echo "apt-get $*" >> "$STUB_LOG"
lists=""
while [ "$1" = "-o" ]; do
    case "$2" in
        Dir::State::lists=*) lists="${2#Dir::State::lists=}" ;;
    esac
    shift 2
done
case "$1" in
    update)
        if [ -n "${lists}" ]; then
            case "$(ls -ld "${lists%/}")" in
                drwxr-xr-x*) ;;
                *) exit 96 ;;
            esac
            echo "stub" > "${lists%/}/stub_dists_InRelease" || exit 98
        fi
        exit "${STUB_APT_UPDATE_EXIT:-0}"
        ;;
    install)
        for package in "$@"; do
            if [ -f "${STUB_APT_PACKAGES}/${package}" ]; then
                cp "${STUB_APT_PACKAGES}/${package}" "$(dirname "$0")/${package}"
            fi
        done
        exit "${STUB_APT_INSTALL_EXIT:-0}"
        ;;
    purge)
        if [ -n "${lists}" ] && [ ! -d "${lists}" ]; then
            exit 97
        fi
        if [ "${STUB_APT_PURGE_EXIT:-0}" = "0" ]; then
            for package in "$@"; do
                if [ -f "${STUB_APT_PACKAGES}/${package}" ]; then
                    rm -f "$(dirname "$0")/${package}"
                fi
            done
        fi
        exit "${STUB_APT_PURGE_EXIT:-0}"
        ;;
esac
exit 0
''',
}

ScriptRun = collections.namedtuple("ScriptRun", "returncode stdout stderr log prefix")


def _write_executable(path, text):
    path.write_text(text, encoding="utf-8")
    os.chmod(path, 0o755)


def protocol_listing(inputs=INPUT_PROTOCOLS, outputs=OUTPUT_PROTOCOLS):
    """What an FFmpeg program prints for ``-protocols``: a heading, then each
    protocol's name alone on an indented line under ``Input:`` or
    ``Output:``."""
    return "\n".join(["Supported file protocols:", "Input:"]
                     + [f"  {name}" for name in inputs]
                     + ["Output:"]
                     + [f"  {name}" for name in outputs])


def run_script(tmp_path, manifest_text=None, withheld=(), build_info=None, **scenario):
    """Run a byte-identical copy of the script for x86_64_nvidia beside
    ``manifest_text`` (default: the real manifest), with a PATH of the stubs
    and the file tools alone. The stubs named in ``withheld`` are not on PATH:
    the stub ``apt-get`` puts each there when the script installs it.
    ``build_info`` is what BUILD_INFO under the prefix holds before the run.
    Unless ``scenario`` overrides them, the stubs check out the manifest
    commit and build programs that report the manifest's tag and list no
    network protocol, so the gate passes."""
    layer = tmp_path / DIRECTORY_NAME
    layer.mkdir()
    script = layer / SCRIPT_NAME
    shutil.copyfile(SCRIPT, script)
    os.chmod(script, 0o755)
    assert _sha256(SCRIPT) == _sha256(script), "the script copy is not byte-identical"
    (layer / "ffmpeg.manifest").write_text(
        _read(MANIFEST) if manifest_text is None else manifest_text, encoding="utf-8")

    stubbin = tmp_path / "stubbin"
    packages = tmp_path / "apt-packages"
    toolbin = tmp_path / "toolbin"
    for directory in (stubbin, packages, toolbin, tmp_path / "tmp"):
        directory.mkdir()
    for name, text in STUBS.items():
        _write_executable((packages if name in withheld else stubbin) / name, text)
    for tool in HOST_TOOLS:
        found = shutil.which(tool)
        assert found, f"{tool} is not on PATH: the script and its stubs call it"
        os.symlink(found, toolbin / tool)
    prefix = tmp_path / "prefix"
    if build_info is not None:
        prefix.mkdir()
        (prefix / "BUILD_INFO").write_text(build_info, encoding="utf-8")
    stub_log = tmp_path / "stub.log"

    _, tag, commit = manifest_row()
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("LLAMACPP_", "FFMPEG_", "STUB_"))}
    env.update(
        PATH=f"{stubbin}{os.pathsep}{toolbin}",
        LLAMACPP_PREFIX=str(prefix),
        FFMPEG_SOURCE_REPO_URL=SOURCE_URL,
        FFMPEG_BUILD_JOBS="2",
        TMPDIR=str(tmp_path / "tmp"),
        STUB_LOG=str(stub_log),
        STUB_APT_PACKAGES=str(packages),
        STUB_GIT_HEAD=commit,
        STUB_FFMPEG_VERSION=tag,
        STUB_FFPROBE_VERSION=tag,
        STUB_FFMPEG_PROTOCOLS=protocol_listing(),
        STUB_FFPROBE_PROTOCOLS=protocol_listing(),
    )
    env.update(scenario)
    assert BASH, "bash is not on PATH"
    proc = subprocess.run([BASH, str(script), TARGET], capture_output=True, text=True,
                          env=env, timeout=60, umask=BUILD_UMASK)
    log = stub_log.read_text(encoding="utf-8") if stub_log.exists() else ""
    return ScriptRun(proc.returncode, proc.stdout, proc.stderr, log, prefix)


def apt_calls(run):
    """The apt-get calls of a run, in order and without the option that names
    the script's own directory of package lists, and that directory. Every
    call has to name it, and all of them the same one."""
    calls, directories = [], set()
    for line in run.log.splitlines():
        if not line.startswith("apt-get "):
            continue
        match = APT_LISTS_OPTION.match(line, len("apt-get "))
        assert match, f"an apt-get call that does not name the script's own package lists: {line}"
        directories.add(match.group(1))
        calls.append("apt-get " + line[match.end():])
    assert len(directories) <= 1, f"apt-get was given more than one directory of lists: {directories}"
    return calls, (directories.pop() if directories else None)


def _fixture_manifest(row):
    return "# fixture manifest\n# Columns: <target> <release tag> <commit>\n" + row + "\n"


class TestManifestReader:
    """A bad row fails before any other program runs, the fetch included."""

    @staticmethod
    def _assert_nothing_ran(run, message):
        assert run.returncode != 0, run
        assert message in run.stderr, run.stderr
        assert run.log == "", f"programs ran before the manifest check:\n{run.log}"
        assert not run.prefix.exists(), "the prefix was written before the manifest check"

    def test_missing_row(self, tmp_path):
        _, tag, commit = manifest_row()
        text = _fixture_manifest(f"# {TARGET} {tag} {commit}\nx86_64 {tag} {commit}")
        run = run_script(tmp_path, manifest_text=text)
        self._assert_nothing_ran(run, f"ERROR: ffmpeg.manifest has no row for target '{TARGET}'")

    @pytest.mark.parametrize("tag", NO_RELEASE_TAGS)
    def test_tag_that_is_no_release_tag(self, tmp_path, tag):
        commit = manifest_row()[2]
        run = run_script(tmp_path, manifest_text=_fixture_manifest(f"{TARGET} {tag} {commit}"))
        self._assert_nothing_ran(
            run, f"ERROR: ffmpeg.manifest: tag '{tag}' for {TARGET} is not a release tag "
                 "(nX.Y or nX.Y.Z)")

    @pytest.mark.parametrize("commit", [
        "0123456789abcdef0123456789abcdef0123456",
        "0123456789abcdef0123456789abcdef012345678",
        "g123456789abcdef0123456789abcdef01234567",
        "",
    ], ids=["39-digits", "41-digits", "not-hexadecimal", "no-commit"])
    def test_commit_that_is_not_40_hex(self, tmp_path, commit):
        tag = manifest_row()[1]
        row = f"{TARGET} {tag} {commit}".rstrip()
        run = run_script(tmp_path, manifest_text=_fixture_manifest(row))
        self._assert_nothing_ran(
            run, f"ERROR: ffmpeg.manifest: commit '{commit}' for {TARGET} is not a 40-hex commit id")


class TestPrerequisites:
    """nasm, and git with ca-certificates, come through apt when the image
    lacks them, after one ``apt-get update`` into a directory of the script's
    own. A prerequisite that is still missing stops the run by its name,
    before anything is fetched."""

    INSTALL = "apt-get install -y --no-install-recommends "
    PURGE = "apt-get purge -y nasm"

    @staticmethod
    def _assert_stopped_before_the_fetch(run, message):
        assert run.returncode != 0, run
        assert message in run.stderr, run.stderr
        others = [line for line in run.log.splitlines() if not line.startswith("apt-get ")]
        assert others == [], f"programs ran after the failed prerequisite:\n{run.log}"
        assert not run.prefix.exists()

    @pytest.mark.parametrize("withheld, installs", [
        (("nasm",), ["nasm"]),
        (("git",), ["git ca-certificates"]),
        (("nasm", "git"), ["nasm", "git ca-certificates"]),
    ], ids=["nasm", "git", "both"])
    def test_a_missing_prerequisite_is_installed_through_apt(self, tmp_path, withheld, installs):
        """One update, then the installs, and nothing else of apt but the
        purge of a nasm that the script installed."""
        run = run_script(tmp_path, withheld=withheld)
        assert run.returncode == 0, run.stderr
        log = run.log.splitlines()
        calls, _ = apt_calls(run)
        first = ["apt-get update -y"] + [self.INSTALL + packages for packages in installs]
        assert calls == first + ([self.PURGE] if "nasm" in withheld else []), log
        assert all(line.startswith("apt-get ") for line in log[:len(first)]), (
            f"the fetch began before the prerequisites were there:\n{run.log}")
        assert f"llama.cpp gate {GATE} passed" in run.stdout.splitlines(), run.stdout

    @pytest.mark.parametrize("program", ["nasm", "git"])
    def test_a_prerequisite_that_is_still_missing_stops_the_run(self, tmp_path, program):
        run = run_script(tmp_path, withheld=(program,), STUB_APT_PACKAGES=str(tmp_path / "none"))
        self._assert_stopped_before_the_fetch(
            run, f"ERROR: missing prerequisite: {program} (still not on PATH after the apt install)")

    @pytest.mark.parametrize("program, packages", [
        ("nasm", "nasm"), ("git", "git and ca-certificates")])
    @pytest.mark.parametrize("step", ["UPDATE", "INSTALL"])
    def test_a_failed_apt_call_stops_the_run(self, tmp_path, step, program, packages):
        run = run_script(tmp_path, withheld=(program,), **{f"STUB_APT_{step}_EXIT": "100"})
        self._assert_stopped_before_the_fetch(
            run, f"ERROR: missing prerequisite: {program} (apt-get could not install {packages})")


class TestRemoval:
    """What the script installed for the build alone, and what it fetched,
    is gone when the script ends: a nasm of its own, purged after the build
    and before the gate, and its package lists. A nasm that the image had
    stays, and so does git."""

    PURGE = TestPrerequisites.PURGE

    @pytest.mark.parametrize("withheld", [("nasm",), ("nasm", "git")], ids=["nasm", "both"])
    def test_a_nasm_that_the_script_installed_is_purged_between_the_build_and_the_gate(
            self, tmp_path, withheld):
        run = run_script(tmp_path, withheld=withheld)
        assert run.returncode == 0, run.stderr
        calls, _ = apt_calls(run)
        assert calls.count(self.PURGE) == 1 and calls[-1] == self.PURGE, run.log
        log = run.log.splitlines()
        purge = [index for index, line in enumerate(log) if line.endswith(" purge -y nasm")]
        build = log.index("make -j 2")
        gate = log.index(f"{run.prefix / 'ffmpeg' / 'bin' / PROGRAMS[0]} -version")
        assert len(purge) == 1 and build < purge[0] < gate, run.log
        assert not (tmp_path / "stubbin" / "nasm").exists(), "nasm is still on PATH after the run"
        assert f"llama.cpp gate {GATE} passed" in run.stdout.splitlines(), run.stdout

    @pytest.mark.parametrize("withheld", [(), ("git",)], ids=["nothing-installed", "git-installed"])
    def test_a_nasm_that_the_image_had_stays(self, tmp_path, withheld):
        run = run_script(tmp_path, withheld=withheld)
        assert run.returncode == 0, run.stderr
        calls, _ = apt_calls(run)
        assert not [call for call in calls if " purge " in call], run.log
        assert (tmp_path / "stubbin" / "nasm").exists(), "the image's own nasm was removed"

    @pytest.mark.parametrize("withheld", [("git",), ("nasm", "git")], ids=["git", "both"])
    def test_a_git_that_the_script_installed_stays(self, tmp_path, withheld):
        """As after the engine's script, which installs it the same way."""
        run = run_script(tmp_path, withheld=withheld)
        assert run.returncode == 0, run.stderr
        assert (tmp_path / "stubbin" / "git").exists(), "git was removed"

    @pytest.mark.parametrize("withheld", [("nasm",), ("git",), ("nasm", "git")],
                             ids=["nasm", "git", "both"])
    def test_the_package_lists_that_the_script_fetched_are_gone(self, tmp_path, withheld):
        """The update wrote them into a directory of the script's own, under
        ``TMPDIR``, and nothing of that directory is left."""
        run = run_script(tmp_path, withheld=withheld)
        assert run.returncode == 0, run.stderr
        _, lists = apt_calls(run)
        temporary = tmp_path / "tmp"
        assert lists and os.path.dirname(lists) == str(temporary), (
            f"the script's package lists belong in a directory of its own under TMPDIR: {lists}")
        assert not os.path.exists(lists), "the script's directory of package lists is still there"
        assert not list(temporary.iterdir()), list(temporary.iterdir())

    def test_a_purge_that_fails_stops_the_run_before_the_gate(self, tmp_path):
        run = run_script(tmp_path, withheld=("nasm",), STUB_APT_PURGE_EXIT="100")
        assert run.returncode != 0, run
        assert ("ERROR: could not remove nasm, which this script installed for the build "
                "(apt-get purge failed)") in run.stderr, run.stderr
        log = run.log.splitlines()
        assert log[-1].endswith(" purge -y nasm"), f"programs ran after the failed removal:\n{run.log}"
        assert f"llama.cpp gate {GATE} passed" not in run.stdout, run.stdout


class TestCommitCheck:
    def test_other_commit_fails_before_configure(self, tmp_path):
        _, tag, commit = manifest_row()
        other = "0123456789abcdef0123456789abcdef01234567"
        assert other != commit
        run = run_script(tmp_path, STUB_GIT_HEAD=other)
        assert run.returncode != 0, run
        assert (f"ERROR: FFmpeg source: tag {tag} checked out {other}, expected {commit} "
                "(ffmpeg.manifest)" in run.stderr), run.stderr
        log = run.log.splitlines()
        assert f"git fetch --depth 1 origin refs/tags/{tag}:refs/tags/{tag}" in log, run.log
        assert log[-1] == "git rev-parse HEAD", f"programs ran after the commit check:\n{run.log}"
        assert not [line for line in log if line.startswith(("configure", "make"))], run.log
        assert not run.prefix.exists(), "the prefix was written although the commit differs"


class TestGate:
    """The one gate: both installed programs run, report the manifest's
    release and list no network protocol. A failure names the gate and the
    program."""

    # How the gate asks a program for its protocols.
    PROTOCOLS = "-hide_banner -protocols"

    @staticmethod
    def _assert_gate_failed(run, program, options="-version"):
        assert run.returncode != 0, run
        assert f"ERROR: llama.cpp gate {GATE} failed: " in run.stderr, run.stderr
        assert f"'{run.prefix / 'ffmpeg' / 'bin' / program} {options}'" in run.stderr, run.stderr
        assert f"llama.cpp gate {GATE} passed" not in run.stdout, run.stdout

    @pytest.mark.parametrize("program", PROGRAMS)
    @pytest.mark.parametrize("other", [
        "{release}0", "{release}.2", "n{release}0", "n{release}.2", "9{release}", "{shorter}",
        "{undotted}"],
        ids=["a-digit-more", "a-number-more", "tag-and-a-digit-more", "tag-and-a-number-more",
             "another-release", "a-number-less", "digits-for-the-dots"])
    def test_a_program_that_reports_another_release(self, tmp_path, program, other):
        release = manifest_row()[1][1:]
        reported = other.format(release=release, shorter=release.rsplit(".", 1)[0],
                                undotted=release.replace(".", "0"))
        run = run_script(tmp_path, **{f"STUB_{program.upper()}_VERSION": reported})
        self._assert_gate_failed(run, program)
        assert f"expected release {release} in the first line of" in run.stderr, run.stderr
        assert f"got: {program} version {reported} Copyright" in run.stderr, run.stderr

    @pytest.mark.parametrize("program", PROGRAMS)
    def test_a_program_that_does_not_run(self, tmp_path, program):
        run = run_script(tmp_path, **{f"STUB_{program.upper()}_EXIT": "126"})
        self._assert_gate_failed(run, program)
        assert f"exited non-zero; expected release {manifest_row()[1][1:]}" in run.stderr, run.stderr

    def test_a_release_without_the_tags_prefix_passes(self, tmp_path):
        """A build from a release archive reports the release without the
        ``n`` that a build from the git tag puts before it."""
        release = manifest_row()[1][1:]
        run = run_script(tmp_path, STUB_FFMPEG_VERSION=release, STUB_FFPROBE_VERSION=release)
        assert run.returncode == 0, run.stderr
        assert f"llama.cpp gate {GATE} passed" in run.stdout.splitlines(), run.stdout

    @pytest.mark.parametrize("protocol", NETWORK_PROTOCOLS)
    def test_a_program_that_lists_a_network_protocol(self, tmp_path, protocol):
        """One network protocol after the others fails the gate, which names
        it. The first program has passed by then."""
        program = PROGRAMS[-1]
        listing = protocol_listing(inputs=INPUT_PROTOCOLS + (protocol,))
        run = run_script(tmp_path, **{f"STUB_{program.upper()}_PROTOCOLS": listing})
        self._assert_gate_failed(run, program, self.PROTOCOLS)
        assert (f"lists the network protocols: {protocol}; the build must have none"
                in run.stderr), run.stderr

    @pytest.mark.parametrize("program", PROGRAMS)
    @pytest.mark.parametrize("direction", ["inputs", "outputs"])
    def test_a_network_protocol_fails_either_program_in_either_direction(
            self, tmp_path, program, direction):
        """Whether the program reads with the protocol or writes with it, and
        here it stands before the others."""
        protocol = NETWORK_PROTOCOLS[0]
        others = {"inputs": INPUT_PROTOCOLS, "outputs": OUTPUT_PROTOCOLS}[direction]
        listing = protocol_listing(**{direction: (protocol,) + others})
        run = run_script(tmp_path, **{f"STUB_{program.upper()}_PROTOCOLS": listing})
        self._assert_gate_failed(run, program, self.PROTOCOLS)
        assert (f"lists the network protocols: {protocol}; the build must have none"
                in run.stderr), run.stderr

    def test_every_network_protocol_that_a_program_lists_is_named_once(self, tmp_path):
        program = PROGRAMS[0]
        listing = protocol_listing(inputs=INPUT_PROTOCOLS + NETWORK_PROTOCOLS,
                                   outputs=NETWORK_PROTOCOLS[::-1] + OUTPUT_PROTOCOLS)
        run = run_script(tmp_path, **{f"STUB_{program.upper()}_PROTOCOLS": listing})
        self._assert_gate_failed(run, program, self.PROTOCOLS)
        assert ("lists the network protocols: " + " ".join(NETWORK_PROTOCOLS)
                + "; the build must have none") in run.stderr, run.stderr

    def test_a_name_that_only_holds_a_network_protocols_name_passes(self, tmp_path):
        """Names are compared whole."""
        made_up = (tuple(f"x{name}" for name in NETWORK_PROTOCOLS)
                   + tuple(f"{name}x" for name in NETWORK_PROTOCOLS))
        assert not set(made_up) & set(NETWORK_PROTOCOLS)
        listing = protocol_listing(inputs=INPUT_PROTOCOLS + made_up)
        run = run_script(tmp_path, STUB_FFMPEG_PROTOCOLS=listing, STUB_FFPROBE_PROTOCOLS=listing)
        assert run.returncode == 0, run.stderr
        assert f"llama.cpp gate {GATE} passed" in run.stdout.splitlines(), run.stdout

    @pytest.mark.parametrize("program", PROGRAMS)
    @pytest.mark.parametrize("listing", ["", protocol_listing(inputs=(), outputs=())],
                             ids=["nothing", "the-headings-alone"])
    def test_a_program_that_lists_no_protocol(self, tmp_path, program, listing):
        """The gate cannot hold a list that it did not read."""
        run = run_script(tmp_path, **{f"STUB_{program.upper()}_PROTOCOLS": listing})
        self._assert_gate_failed(run, program, self.PROTOCOLS)
        assert "lists no protocol" in run.stderr, run.stderr

    @pytest.mark.parametrize("program", PROGRAMS)
    def test_a_program_that_does_not_print_its_protocols(self, tmp_path, program):
        run = run_script(tmp_path, **{f"STUB_{program.upper()}_PROTOCOLS_EXIT": "1"})
        self._assert_gate_failed(run, program, self.PROTOCOLS)
        assert "exited non-zero" in run.stderr, run.stderr


class TestSuccess:
    def test_the_two_programs_are_installed_and_recorded(self, tmp_path):
        _, tag, commit = manifest_row()
        # What the engine's layer has written before this one runs.
        engine_lines = "LLAMACPP_TAG=v1.1.1\nLLAMACPP_COMMIT=" + "1" * 40 + "\nMTMD_VIDEO=ON\n"
        run = run_script(tmp_path, build_info=engine_lines)
        assert run.returncode == 0, run.stderr
        passed = [line for line in run.stdout.splitlines() if line.startswith("llama.cpp gate ")]
        assert passed == [f"llama.cpp gate {GATE} passed"], run.stdout

        # The two programs and nothing else of the build tree, with the modes
        # that let a user who owns neither read and run them.
        bin_dir = run.prefix / "ffmpeg" / "bin"
        files = sorted(str(path.relative_to(run.prefix))
                       for path in run.prefix.rglob("*") if not path.is_dir())
        assert files == ["BUILD_INFO", "ffmpeg/bin/ffmpeg", "ffmpeg/bin/ffprobe"], files
        for path in (bin_dir / "ffmpeg", bin_dir / "ffprobe", bin_dir, bin_dir.parent):
            assert stat.S_IMODE(path.stat().st_mode) == 0o755, (path, oct(path.stat().st_mode))

        # BUILD_INFO keeps the lines it had and gains two.
        assert (run.prefix / "BUILD_INFO").read_text(encoding="utf-8") == (
            engine_lines + f"FFMPEG_TAG={tag}\nFFMPEG_COMMIT={commit}\n")

        assert not list((tmp_path / "tmp").iterdir()), "the source tree was not deleted"

        # Everything that ran, in order: the fetch of the tag, the commit
        # check, configure with its four options, make, and the gate on the
        # installed programs, each one's release and then its protocols. No
        # apt-get, because both prerequisites are there: nothing is installed
        # and nothing is removed.
        assert run.log.splitlines() == [
            "git init -q",
            f"git remote add origin {SOURCE_URL}",
            f"git fetch --depth 1 origin refs/tags/{tag}:refs/tags/{tag}",
            f"git checkout -q --detach {tag}",
            "git rev-parse HEAD",
            "configure " + " ".join(CONFIGURE_OPTIONS),
            "make -j 2",
            f"{bin_dir / 'ffmpeg'} -version",
            f"{bin_dir / 'ffmpeg'} -hide_banner -protocols",
            f"{bin_dir / 'ffprobe'} -version",
            f"{bin_dir / 'ffprobe'} -hide_banner -protocols",
        ], run.log

        # The gate prints what each program lists, as it read it.
        listed = " ".join(INPUT_PROTOCOLS + OUTPUT_PROTOCOLS)
        for program in PROGRAMS:
            assert (f"{program} lists no network protocol; its protocols: {listed}"
                    in run.stdout.splitlines()), run.stdout
