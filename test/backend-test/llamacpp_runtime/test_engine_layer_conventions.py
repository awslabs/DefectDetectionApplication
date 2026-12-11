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
"""llama.cpp engine layer of the amd64Nvidia image (llamacpp-engine-support).

Convention checks, read as text, over the three artifacts of the layer:

* ``src/backend/edge_ml1_p_camera_management/llamacpp.manifest``: one row per
  target with four columns, a release tag (``vX.Y.Z``, never a prerelease
  build name), a 40-hex commit, and an architecture list with compiled Volta
  device code (``70-real``, no ``70-virtual``). No test pins the tag or the
  commit, so a new engine version is a change of the manifest row alone;
* ``src/backend/Dockerfile.x86_64_nvidia``: one engine ``RUN`` without
  ``|| true``, ``ARG LLAMACPP_ENABLE=1`` gating it and the ``ffmpeg`` /
  ``ffprobe`` ``RUN`` that follows the ``ffmpeg`` install, on a CUDA 12 base;
  the four other backend Dockerfiles name neither the script nor the argument;
* ``src/backend/edge_ml1_p_camera_management/install_llamacpp_gpu.sh``: the
  six gates of its step 6, both UI options off on the configure line, no
  ``pip``, executable, and parsed by ``bash -n``.

And the script's behaviour: a byte-identical copy runs through bash beside a
manifest, with stub ``git``, ``cmake``, ``readelf``, ``ldd``, ``c++``,
``apt-get`` and ``nvcc`` programs first on ``PATH``, ``LLAMACPP_PREFIX`` in a
temporary directory and no ``LD_LIBRARY_PATH``. The stub ``cmake`` writes into
each file it builds the search paths CMake would link: the
``-DCMAKE_INSTALL_RPATH`` value with ``-DCMAKE_BUILD_WITH_INSTALL_RPATH=ON``,
and otherwise the build tree followed by an empty entry. The stub ``readelf``
prints them, and the stub ``llama-server`` and ``ldd`` find the installed
libraries through an ``$ORIGIN`` entry, or through ``LD_LIBRARY_PATH``, as the
loader does. Covered: the manifest reader (nothing runs on a bad row), the
commit check, the runpath gate, each build-cache gate, and a run that passes
every gate.

Runs under ``--noconftest`` and needs only pytest and bash.

**Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.9, 20.1, 20.2,
20.3**

Run (finite, non-watch):
    python3 -m pytest test/backend-test/llamacpp_runtime/test_engine_layer_conventions.py \
        -p no:cacheprovider --noconftest -q
"""
import collections
import hashlib
import os
import re
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
BACKEND = os.path.join(REPO_ROOT, "src", "backend")
MGMT = os.path.join(BACKEND, "edge_ml1_p_camera_management")
MANIFEST = os.path.join(MGMT, "llamacpp.manifest")
SCRIPT = os.path.join(MGMT, "install_llamacpp_gpu.sh")
DOCKERFILE = os.path.join(BACKEND, "Dockerfile.x86_64_nvidia")
OTHER_DOCKERFILES = tuple(
    os.path.join(BACKEND, name)
    for name in ("Dockerfile", "Dockerfile.jp5", "Dockerfile.jp6", "Dockerfile.jp7")
)

TARGET = "x86_64_nvidia"
RELEASE_TAG = re.compile(r"v\d+\.\d+\.\d+", re.ASCII)
COMMIT_ID = re.compile(r"[0-9a-f]{40}")
# The gates of the script's step 6, in the order it runs them.
GATES = ("runpath", "version", "cuda-backend", "cuda-architectures", "video", "shared-libraries")
# The one search path every installed file may carry.
ENGINE_RUNPATH = "$ORIGIN"
ENABLE_CONDITION = '"$LLAMACPP_ENABLE" = "1"'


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
    (comment lines dropped), so a multi-line RUN or shell command can be
    inspected as one string."""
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
    assert len(rows) == 1, f"llamacpp.manifest: expected one row for {target}, found {len(rows)}"
    return rows[0]


def _single_run(instructions, what, predicate):
    runs = [ins for ins in instructions if ins.lstrip().startswith("RUN") and predicate(ins)]
    assert len(runs) == 1, (
        f"Dockerfile.x86_64_nvidia: expected exactly one RUN {what}, found {len(runs)}")
    return runs[0]


def _engine_run(instructions):
    return _single_run(instructions, "invoking install_llamacpp_gpu.sh",
                       lambda ins: "install_llamacpp_gpu.sh" in ins)


def _media_tools_run(instructions):
    return _single_run(instructions, "checking ffmpeg and ffprobe",
                       lambda ins: "command -v ffmpeg" in ins and "command -v ffprobe" in ins)


# ── Manifest ─────────────────────────────────────────────────────────────────

class TestManifest:
    def test_one_row_per_target_with_four_columns(self):
        rows = manifest_rows()
        for row in rows:
            assert len(row) == 4, (
                "llamacpp.manifest: a row has four columns, <target> <release tag> "
                f"<commit> <CMAKE_CUDA_ARCHITECTURES>: {row!r}")
        targets = [row[0] for row in rows]
        assert len(targets) == len(set(targets)), f"llamacpp.manifest: one row per target: {targets}"
        assert TARGET in targets, f"llamacpp.manifest: no {TARGET} row: {targets}"

    def test_tag_is_a_release_tag(self):
        tag = manifest_row()[1]
        assert _is_release_tag(tag), (
            f"llamacpp.manifest: tag {tag!r} is not a release tag (vX.Y.Z)")

    @pytest.mark.parametrize("tag", ["b13083", "v1.1", "v1.1.1-rc1"])
    def test_release_tag_check_rejects(self, tag):
        assert not _is_release_tag(tag)

    def test_commit_is_40_hex(self):
        commit = manifest_row()[2]
        assert COMMIT_ID.fullmatch(commit), (
            f"llamacpp.manifest: commit {commit!r} is not a 40-hex commit id")

    def test_architectures_compile_volta_device_code(self):
        archs = manifest_row()[3].split(";")
        assert "70-real" in archs, f"llamacpp.manifest: no 70-real in {archs}"
        assert "70-virtual" not in archs, f"llamacpp.manifest: 70-virtual in {archs}"


# ── Dockerfile.x86_64_nvidia ────────────────────────────────────────────────

class TestDockerfile:
    def test_one_engine_run_without_or_true(self):
        run = _engine_run(_logical_instructions(_read(DOCKERFILE)))
        assert "|| true" not in run, run
        assert "./edge_ml1_p_camera_management/install_llamacpp_gpu.sh x86_64_nvidia;" in run, run
        assert 'echo "llama.cpp engine layer skipped (LLAMACPP_ENABLE=${LLAMACPP_ENABLE})"' in run, run

    def test_enable_argument_defaults_to_1(self):
        assert re.search(r"(?m)^ARG LLAMACPP_ENABLE=1\s*$", _read(DOCKERFILE)), (
            "Dockerfile.x86_64_nvidia: missing 'ARG LLAMACPP_ENABLE=1'")

    def test_argument_gates_both_runs(self):
        instructions = _logical_instructions(_read(DOCKERFILE))
        engine = _engine_run(instructions)
        media = _media_tools_run(instructions)
        for name, run in (("engine", engine), ("ffmpeg/ffprobe", media)):
            conditions = re.findall(r"if\s+\[\s*(.*?)\s*\]\s*;", run)
            assert conditions == [ENABLE_CONDITION], (
                f"the {name} RUN must gate on [ {ENABLE_CONDITION} ] alone, got {conditions!r}")
        arg = [i for i, ins in enumerate(instructions)
               if re.fullmatch(r"ARG LLAMACPP_ENABLE=1\s*", ins)]
        assert arg and arg[0] < instructions.index(engine) < instructions.index(media), (
            "ARG LLAMACPP_ENABLE=1 must precede the engine RUN, and the engine RUN the "
            "ffmpeg/ffprobe RUN")

    def test_ffmpeg_gate_follows_the_ffmpeg_install(self):
        instructions = _logical_instructions(_read(DOCKERFILE))
        media = _media_tools_run(instructions)
        installs = [i for i, ins in enumerate(instructions)
                    if ins.startswith("RUN") and re.search(r"\bapt(-get)? install\b", ins)
                    and re.search(r"\bffmpeg\b", ins)]
        assert installs, "Dockerfile.x86_64_nvidia: no apt install of ffmpeg"
        assert installs[0] < instructions.index(media), (
            "the ffmpeg/ffprobe RUN must come after the apt install of ffmpeg")
        assert "|| true" not in media, media
        for program in ("ffmpeg", "ffprobe"):
            assert f"ERROR: {program} is not on PATH" in media, (program, media)

    def test_base_image_is_cuda_12(self):
        froms = [line for line in _noncomment_lines(_read(DOCKERFILE)) if line.startswith("FROM ")]
        assert froms and froms[-1].split()[1].startswith("nvidia/cuda:12."), froms


class TestOtherDockerfiles:
    @pytest.mark.parametrize("path", OTHER_DOCKERFILES, ids=os.path.basename)
    def test_names_neither_the_script_nor_the_argument(self, path):
        text = _read(path)
        for name in ("install_llamacpp_gpu.sh", "LLAMACPP_ENABLE"):
            assert name not in text, f"{os.path.basename(path)} names {name}"


# ── install_llamacpp_gpu.sh, read as text ───────────────────────────────────

class TestScriptText:
    @pytest.mark.parametrize("gate", GATES)
    def test_gate_is_present(self, gate):
        text = "\n".join(_noncomment_lines(_read(SCRIPT)))
        assert f"llama.cpp gate {gate} passed" in text, gate
        assert f"ERROR: llama.cpp gate {gate} failed" in text, gate

    def test_configure_line_turns_both_ui_options_off(self):
        configure = [ins for ins in _logical_instructions(_read(SCRIPT))
                     if ins.lstrip().startswith("cmake -S . -B build")]
        assert len(configure) == 1, configure
        for option in ("-DLLAMA_BUILD_UI=OFF", "-DLLAMA_USE_PREBUILT_UI=OFF"):
            assert option in configure[0], (option, configure[0])

    def test_no_pip(self):
        offenders = [line for line in _noncomment_lines(_read(SCRIPT))
                     if re.search(r"\bpip[0-9.]*\b", line)]
        assert not offenders, offenders

    def test_script_is_executable(self):
        assert os.access(SCRIPT, os.X_OK), f"{SCRIPT} is not executable"

    def test_script_parses(self):
        proc = subprocess.run(["bash", "-n", SCRIPT], capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr


# ── install_llamacpp_gpu.sh, run with stub programs ─────────────────────────

# Every stub but the stub-resolves helper appends "<name> <args>" to $STUB_LOG.
STUBS = {
    # rev-parse prints $STUB_GIT_HEAD; every other command succeeds.
    "git": r'''#!/bin/bash
echo "git $*" >> "$STUB_LOG"
if [ "$1" = "rev-parse" ]; then
    echo "${STUB_GIT_HEAD}"
fi
exit 0
''',
    # Configure writes the cache and the search paths CMake would link, one
    # "<RPATH|RUNPATH> <value>" line per entry: with BUILD_WITH_INSTALL_RPATH
    # the install RUNPATH, otherwise the build tree followed by an empty entry.
    # $STUB_SEARCH_PATHS replaces them for every file, $STUB_CUDA_SEARCH_PATHS
    # for libggml-cuda.so alone; an empty value means none. Build writes
    # llama-server and the libraries, each holding its lines as
    # "# stub-dynamic: <line>". llama-server prints its version line to
    # stderr, as the real one does, with the commit baked in when the stub is
    # written, and loads only when stub-resolves finds its libraries.
    "cmake": r'''#!/bin/bash
echo "cmake $*" >> "$STUB_LOG"
mark() {
    printf '%s\n' "$1" | sed -e '/^$/d' -e 's/^/# stub-dynamic: /'
}
case "$1" in
    --version)
        echo "cmake version 3.22.1"
        ;;
    -S)
        archs=""
        with_install_rpath=OFF
        install_rpath=""
        for arg in "$@"; do
            case "$arg" in
                -DCMAKE_CUDA_ARCHITECTURES=*) archs="${arg#-DCMAKE_CUDA_ARCHITECTURES=}" ;;
                -DCMAKE_BUILD_WITH_INSTALL_RPATH=*) with_install_rpath="${arg#-DCMAKE_BUILD_WITH_INSTALL_RPATH=}" ;;
                -DCMAKE_INSTALL_RPATH=*) install_rpath="${arg#-DCMAKE_INSTALL_RPATH=}" ;;
            esac
        done
        mkdir -p build
        {
            echo "CMAKE_CUDA_ARCHITECTURES:STRING=${STUB_CACHE_ARCHS:-$archs}"
            echo "MTMD_VIDEO:BOOL=${STUB_MTMD_VIDEO:-ON}"
        } > build/CMakeCache.txt
        if [ "$with_install_rpath" = "ON" ]; then
            search_paths="${install_rpath:+RUNPATH ${install_rpath}}"
        else
            search_paths="RUNPATH ${PWD}/build/bin:"
        fi
        printf '%s\n' "${STUB_SEARCH_PATHS-$search_paths}" > build/search-paths
        ;;
    --build)
        mkdir -p build/bin
        search_paths=$(cat build/search-paths)
        cat > build/bin/llama-server <<EOF
#!/bin/bash
if ! stub-resolves "\$0"; then
    echo "\$0: error while loading shared libraries: libllama.so.1: cannot open shared object file" >&2
    exit 127
fi
echo "version: 1.1.1-dev (build 1, commit ${STUB_VERSION_COMMIT})" >&2
echo "built with stub for x86_64-linux-gnu" >&2
exit 0
EOF
        mark "$search_paths" >> build/bin/llama-server
        chmod 755 build/bin/llama-server
        if [ "${STUB_NO_CUDA_LIB:-0}" != "1" ]; then
            mark "${STUB_CUDA_SEARCH_PATHS-$search_paths}" > build/bin/libggml-cuda.so
        fi
        mark "$search_paths" > build/bin/libllama.so.1.1.1
        ln -s libllama.so.1.1.1 build/bin/libllama.so.1
        ln -s libllama.so.1 build/bin/libllama.so
        ;;
esac
exit 0
''',
    # readelf -d <file>: a dynamic section with the file's stub-dynamic lines.
    "readelf": r'''#!/bin/bash
echo "readelf $*" >> "$STUB_LOG"
file="${!#}"
if [ ! -e "$file" ]; then
    echo "readelf: Error: '$file': No such file" >&2
    exit 1
fi
echo
echo "Dynamic section at offset 0x2d3e8 contains 3 entries:"
echo "  Tag        Type                         Name/Value"
echo " 0x0000000000000001 (NEEDED)             Shared library: [libc.so.6]"
sed -n 's/^# stub-dynamic: //p' "$file" | while read -r tag value; do
    case "$tag" in
        RUNPATH) echo " 0x000000000000001d (RUNPATH)            Library runpath: [$value]" ;;
        RPATH) echo " 0x000000000000000f (RPATH)              Library rpath: [$value]" ;;
    esac
done
exit 0
''',
    # stub-resolves <file>: exit 0 when the libraries beside <file> load, that
    # is when its RPATH or RUNPATH has an entry $ORIGIN or its directory is on
    # LD_LIBRARY_PATH. Not a real program: the stub llama-server and ldd call it.
    "stub-resolves": r'''#!/bin/bash
case ":${LD_LIBRARY_PATH}:" in
    *":$(dirname "$1"):"*) exit 0 ;;
esac
for entries in $(sed -n 's/^# stub-dynamic: [A-Z]* //p' "$1"); do
    case ":${entries}:" in
        *':$ORIGIN:'*) exit 0 ;;
    esac
done
exit 1
''',
    # The installed libraries resolve as stub-resolves says. The CUDA backend
    # misses the driver libraries the NVIDIA Container Toolkit injects at run
    # time; $STUB_LDD_MISSING is missing everywhere.
    "ldd": r'''#!/bin/bash
echo "ldd $*" >> "$STUB_LOG"
if ! stub-resolves "$1"; then
    printf '\tlibllama.so.1 => not found\n'
fi
case "$1" in
    *ggml-cuda*)
        printf '\tlibcuda.so.1 => not found\n'
        printf '\tlibnvidia-ml.so.1 => not found\n'
        ;;
esac
if [ -n "${STUB_LDD_MISSING}" ]; then
    printf '\t%s => not found\n' "${STUB_LDD_MISSING}"
fi
printf '\tlibc.so.6 => /lib/x86_64-linux-gnu/libc.so.6 (0x00007f0000000000)\n'
exit 0
''',
    "c++": r'''#!/bin/bash
echo "c++ $*" >> "$STUB_LOG"
echo "c++ (stub) 11.4.0"
echo "Copyright (C) 2021 Free Software Foundation, Inc."
''',
    "apt-get": r'''#!/bin/bash
echo "apt-get $*" >> "$STUB_LOG"
exit 0
''',
}
NVCC_STUB = r'''#!/bin/bash
echo "nvcc $*" >> "$STUB_LOG"
echo "nvcc: NVIDIA (R) Cuda compiler driver"
echo "Cuda compilation tools, release 12.6, V12.6.85"
echo "Build cuda_12.6.r12.6/compiler.00000000_0"
'''

ScriptRun = collections.namedtuple("ScriptRun", "returncode stdout stderr log")


def _write_executable(path, text):
    path.write_text(text, encoding="utf-8")
    os.chmod(path, 0o755)


def run_script(tmp_path, manifest_text=None, **scenario):
    """Run a byte-identical copy of the script for x86_64_nvidia beside
    ``manifest_text`` (default: the real manifest), with the stubs first on
    PATH and no LD_LIBRARY_PATH. Unless ``scenario`` overrides them, the stubs
    check out the manifest commit, report its short commit and link what the
    configure line asks for, so every gate passes."""
    mgmt = tmp_path / "mgmt"
    mgmt.mkdir()
    script = mgmt / "install_llamacpp_gpu.sh"
    shutil.copyfile(SCRIPT, script)
    os.chmod(script, 0o755)
    assert _sha256(SCRIPT) == _sha256(script), "the script copy is not byte-identical"
    (mgmt / "llamacpp.manifest").write_text(
        _read(MANIFEST) if manifest_text is None else manifest_text, encoding="utf-8")

    stubbin = tmp_path / "stubbin"
    stubbin.mkdir()
    for name, text in STUBS.items():
        _write_executable(stubbin / name, text)
    (tmp_path / "cuda" / "bin").mkdir(parents=True)
    _write_executable(tmp_path / "cuda" / "bin" / "nvcc", NVCC_STUB)
    (tmp_path / "tmp").mkdir()
    stub_log = tmp_path / "stub.log"

    commit = manifest_row()[2]
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("LLAMACPP_", "STUB_")) and key not in ("CXX", "LD_LIBRARY_PATH")}
    env.update(
        PATH=f"{stubbin}{os.pathsep}{os.environ.get('PATH', '')}",
        CUDA_HOME=str(tmp_path / "cuda"),
        LLAMACPP_PREFIX=str(tmp_path / "prefix"),
        LLAMACPP_SOURCE_REPO_URL="https://example.invalid/llama.cpp.git",
        LLAMACPP_BUILD_JOBS="2",
        TMPDIR=str(tmp_path / "tmp"),
        STUB_LOG=str(stub_log),
        STUB_GIT_HEAD=commit,
        STUB_VERSION_COMMIT=commit[:9],
    )
    env.update(scenario)
    proc = subprocess.run(["bash", str(script), TARGET], capture_output=True, text=True,
                          env=env, timeout=60)
    log = stub_log.read_text(encoding="utf-8") if stub_log.exists() else ""
    return ScriptRun(proc.returncode, proc.stdout, proc.stderr, log)


def _fixture_manifest(row):
    return "# fixture manifest\n# Columns: <target> <release tag> <commit> <CMAKE_CUDA_ARCHITECTURES>\n" + row + "\n"


class TestManifestReader:
    """A bad row fails before any other program runs, the fetch included."""

    def _assert_nothing_ran(self, run, message):
        assert run.returncode != 0, run
        assert message in run.stderr, run.stderr
        assert run.log == "", f"programs ran before the manifest check:\n{run.log}"

    def test_missing_row(self, tmp_path):
        _, tag, commit, archs = manifest_row()
        text = _fixture_manifest(f"# {TARGET} {tag} {commit} {archs}\nx86_64 {tag} {commit} {archs}")
        run = run_script(tmp_path, manifest_text=text)
        self._assert_nothing_ran(run, f"ERROR: llamacpp.manifest has no row for target '{TARGET}'")

    def test_prerelease_tag(self, tmp_path):
        _, _, commit, archs = manifest_row()
        run = run_script(tmp_path, manifest_text=_fixture_manifest(f"{TARGET} b13083 {commit} {archs}"))
        self._assert_nothing_ran(
            run, f"ERROR: llamacpp.manifest: tag 'b13083' for {TARGET} is not a release tag (vX.Y.Z)")

    def test_short_commit(self, tmp_path):
        _, tag, commit, archs = manifest_row()
        short = commit[:39]
        run = run_script(tmp_path, manifest_text=_fixture_manifest(f"{TARGET} {tag} {short} {archs}"))
        self._assert_nothing_ran(
            run, f"ERROR: llamacpp.manifest: commit '{short}' for {TARGET} is not a 40-hex commit id")


class TestCommitCheck:
    def test_other_commit_fails_before_configure(self, tmp_path):
        _, tag, commit, _ = manifest_row()
        other = "0123456789abcdef0123456789abcdef01234567"
        assert other != commit
        run = run_script(tmp_path, STUB_GIT_HEAD=other)
        assert run.returncode != 0, run
        assert (f"ERROR: llama.cpp source: tag {tag} checked out {other}, expected {commit}"
                in run.stderr), run.stderr
        assert (f"git fetch --depth 1 origin refs/tags/{tag}:refs/tags/{tag}"
                in run.log.splitlines()), run.log
        assert "cmake -S" not in run.log, run.log


class TestRunpathGate:
    """The first gate: one search path, RUNPATH $ORIGIN, in the executable and
    in every installed library. Anything else fails it before llama-server
    runs."""

    @staticmethod
    def _assert_runpath_failed(run):
        assert run.returncode != 0, run
        assert (f"ERROR: llama.cpp gate runpath failed: expected RUNPATH [{ENGINE_RUNPATH}] "
                "and nothing else, got:" in run.stderr), run.stderr
        gates_passed = [line for line in run.stdout.splitlines() if line.startswith("llama.cpp gate ")]
        assert gates_passed == [], run.stdout
        assert "llama.cpp gate version" not in run.stderr, run.stderr

    @pytest.mark.parametrize("search_paths", [
        # The 1.0.6 build's: the deleted build tree, then an empty entry.
        "RUNPATH /tmp/llamacpp-src.MxF7lv/build/bin:",
        "RUNPATH $ORIGIN:",
        "RUNPATH $ORIGIN:/usr/local/cuda/lib64",
        "RPATH $ORIGIN",
        "RUNPATH $ORIGIN\nRPATH /opt/dda/llama.cpp/bin",
        "RUNPATH $ORIGIN\nRUNPATH $ORIGIN",
        "",
    ], ids=["build-tree", "empty-entry", "other-directory", "rpath", "runpath-and-rpath",
            "two-runpaths", "none"])
    def test_other_search_paths(self, tmp_path, search_paths):
        run = run_script(tmp_path, STUB_SEARCH_PATHS=search_paths)
        self._assert_runpath_failed(run)
        bin_dir = tmp_path / "prefix" / "bin"
        found = ", ".join(f"{tag} [{value}]" for tag, value in
                          (line.split(" ", 1) for line in search_paths.splitlines()))
        for name in ("llama-server", "libggml-cuda.so", "libllama.so.1.1.1"):
            assert f" {bin_dir / name}: {found or 'no RUNPATH'};" in run.stderr, (name, run.stderr)

    def test_one_library_with_another_entry(self, tmp_path):
        run = run_script(tmp_path, STUB_CUDA_SEARCH_PATHS="RUNPATH $ORIGIN:/usr/local/cuda/lib64")
        self._assert_runpath_failed(run)
        bin_dir = tmp_path / "prefix" / "bin"
        assert (f" {bin_dir / 'libggml-cuda.so'}: RUNPATH [$ORIGIN:/usr/local/cuda/lib64];"
                in run.stderr), run.stderr
        assert str(bin_dir / "llama-server") not in run.stderr, run.stderr
        assert str(bin_dir / "libllama.so") not in run.stderr, run.stderr


class TestBuildCacheGates:
    """Each gate fails the run with a message that names it."""

    @staticmethod
    def _assert_gate_failed(run, gate):
        assert run.returncode != 0, run
        assert f"ERROR: llama.cpp gate {gate} failed" in run.stderr, run.stderr
        assert f"llama.cpp gate {gate} passed" not in run.stdout, run.stdout

    def test_other_architecture_list(self, tmp_path):
        archs = manifest_row()[3]
        other = archs.replace("70-real", "70-virtual")
        run = run_script(tmp_path, STUB_CACHE_ARCHS=other)
        self._assert_gate_failed(run, "cuda-architectures")
        assert other in run.stderr and archs in run.stderr, run.stderr

    def test_video_off(self, tmp_path):
        run = run_script(tmp_path, STUB_MTMD_VIDEO="OFF")
        self._assert_gate_failed(run, "video")
        assert "'OFF'" in run.stderr, run.stderr

    def test_no_cuda_backend_library(self, tmp_path):
        run = run_script(tmp_path, STUB_NO_CUDA_LIB="1")
        self._assert_gate_failed(run, "cuda-backend")
        assert "libggml-cuda.so" in run.stderr, run.stderr

    def test_version_without_the_commit(self, tmp_path):
        commit = manifest_row()[2]
        run = run_script(tmp_path, STUB_VERSION_COMMIT="deadbee")
        self._assert_gate_failed(run, "version")
        assert commit[:7] in run.stderr, run.stderr
        assert "version: 1.1.1-dev (build 1, commit deadbee)" in run.stderr, run.stderr

    def test_unresolved_library(self, tmp_path):
        run = run_script(tmp_path, STUB_LDD_MISSING="libfoo.so.1")
        self._assert_gate_failed(run, "shared-libraries")
        assert "libfoo.so.1" in run.stderr, run.stderr
        assert "libcuda.so.1" not in run.stderr and "libnvidia-ml.so.1" not in run.stderr, run.stderr


class TestSuccess:
    def test_every_gate_passes_and_the_engine_is_installed(self, tmp_path):
        _, tag, commit, archs = manifest_row()
        run = run_script(tmp_path, STUB_GIT_HEAD=commit, STUB_VERSION_COMMIT=commit[:9])
        assert run.returncode == 0, run.stderr
        passed = [line for line in run.stdout.splitlines() if line.startswith("llama.cpp gate ")]
        assert passed == [f"llama.cpp gate {gate} passed" for gate in GATES], run.stdout

        bin_dir = tmp_path / "prefix" / "bin"
        assert (bin_dir / "llama-server").is_file()
        assert (bin_dir / "libggml-cuda.so").is_file()
        assert (bin_dir / "libllama.so").is_symlink()

        build_info = dict(
            line.split("=", 1)
            for line in (tmp_path / "prefix" / "BUILD_INFO").read_text(encoding="utf-8").splitlines())
        assert build_info == {
            "LLAMACPP_TAG": tag,
            "LLAMACPP_COMMIT": commit,
            "CMAKE_CUDA_ARCHITECTURES": archs,
            "MTMD_VIDEO": "ON",
            "CUDA_TOOLKIT": "Cuda compilation tools, release 12.6, V12.6.85",
            "CXX_COMPILER": "c++ (stub) 11.4.0",
        }, build_info

        assert not list((tmp_path / "tmp").glob("llamacpp-src.*")), "the source tree was not deleted"

        log = run.log.splitlines()
        configure = [line for line in log if line.startswith("cmake -S . -B build")]
        assert len(configure) == 1, log
        for option in ("-DLLAMA_BUILD_UI=OFF", "-DLLAMA_USE_PREBUILT_UI=OFF",
                       "-DCMAKE_BUILD_WITH_INSTALL_RPATH=ON",
                       f"-DCMAKE_INSTALL_RPATH={ENGINE_RUNPATH}"):
            assert option in configure[0].split(), (option, configure[0])
        installed = sorted(str(path) for path in [bin_dir / "llama-server", *bin_dir.glob("*.so*")])
        read = sorted(line[len("readelf -d "):] for line in log if line.startswith("readelf -d "))
        assert read == installed, (read, installed)
        build = [line for line in log if line.startswith("cmake --build build")]
        assert len(build) == 1, log
        assert "--target llama-server" in build[0] and "-j 2" in build[0], build[0]
        assert not [line for line in log if line.startswith("apt-get")], log
