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
"""Property test for the engine's command line, environment and working
directory.

**Feature: llamacpp-engine-support, Property 3: Engine command construction**

**Validates: Requirements 1.6, 3.7, 5.1, 5.5, 7.6, 9.5, 17.1, 17.7, 17.9**

* The command. For any valid repository, port and key file, ``build_argv``
  is exactly the engine's command line: ``-c`` with the configured
  ``ctx_size``, ``-np 1``, ``--device CUDA0``, ``-ngl all``, ``--fit off``,
  ``--host 127.0.0.1``, ``--api-key-file``, ``--no-webui`` and
  ``--no-slots``; ``--mmproj`` and the image-token options exactly when the
  model has a projector; and never ``--tools``, ``--props``, ``--metrics``,
  ``--media-path`` or ``--models-dir``.
* The environment. For any backend environment, ``build_env`` returns
  exactly the allow-listed names that are set and the names it sets itself,
  with the chosen GPU as the only visible one, and holds no
  ``LD_LIBRARY_PATH`` and no variable of the backend's secrets.
* The ``PATH``. When the directory of the ``ffmpeg`` and ``ffprobe``
  programs that the image builds for the engine exists, the child's
  ``PATH`` starts with it: the backend's ``PATH`` follows, or the directory
  stands alone when the backend has none. While it does not exist, the
  child's ``PATH`` is the backend's. These tests point the directory's
  constant at a temporary place. The tests of the environment above read it
  as it is, so they hold where that directory does not exist, which is
  every host but the image.
* The working directory. For any list of directory entries and any run-as
  user, ``working_directory_refusal`` refuses exactly when the list is
  empty, the first entry is not a directory or is a symbolic link, an
  entry is owned by a user other than root and the run-as user, or an
  entry can be written by its group or by others. And the start passes the
  directory of the engine binary to the child as its working directory, and
  starts no child when that directory is refused or cannot be read.

No engine runs: the child is ``llamacpp_fakes.FakePopen`` and the directory
reader is injected, so the tests need no ``/opt`` and do not run as root.

Runs under ``--noconftest`` and needs pytest, Hypothesis and Requests.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_property_engine_command.py \
        -q -p no:cacheprovider --noconftest
"""
import os
import stat
import string
import tempfile
import types

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from llamacpp_fakes import ChildScript, FakePopen, free_port_range
from llamacpp_runtime import constants
from llamacpp_runtime.constants import ENGINE_UID
from llamacpp_runtime.engine_process import (
    EngineProcess,
    EngineStartError,
    build_argv,
    build_env,
    child_path,
    working_directory_refusal,
)
from llamacpp_runtime.repository import parse_document

SERVER_BIN = "/opt/dda/llama.cpp/bin/llama-server"
WORKING_DIRECTORY = "/opt/dda/llama.cpp/bin"
#: The working directory and its parents up to the root.
CHAIN = ["/opt/dda/llama.cpp/bin", "/opt/dda/llama.cpp", "/opt/dda", "/opt",
         "/"]
GPU_UUID = "GPU-00000000-0000-0000-0000-000000000002"

NEVER_PASSED = ("--tools", "--props", "--metrics", "--media-path",
                "--models-dir")
SECRET_MARKERS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL",
                  "PRIVATE_KEY", "SVCUID", "AUTH")
ALLOW_LIST = ("PATH", "LANG", "LC_ALL", "TZ", "TMPDIR")
SET_BY_BUILD_ENV = ("CUDA_VISIBLE_DEVICES", "CUDA_CACHE_PATH",
                    "CUDA_CACHE_MAXSIZE", "HOME")

ALNUM = string.ascii_letters + string.digits


# ---------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------

names = st.builds(lambda first, rest: first + rest, st.sampled_from(ALNUM),
                  st.text(ALNUM + "_-", max_size=12))


@st.composite
def repositories(draw):
    """A valid repository: a document that the device's own parser
    accepts, with one model file or a split set, with or without a
    projector, and any settings in their ranges."""
    name = draw(names)
    stem = draw(st.sampled_from(["", "q4/", "a/b/"])) + draw(names)
    shards = draw(st.integers(1, 4))
    if shards == 1:
        paths = [stem + ".gguf"]
    else:
        paths = ["{0}-{1:05d}-of-{2:05d}.gguf".format(stem, index, shards)
                 for index in range(1, shards + 1)]
    files = [{"role": "model", "path": path, "size": 1, "sha256": "0" * 64}
             for path in paths]
    has_projector = draw(st.booleans())
    if has_projector:
        files.insert(draw(st.integers(0, len(files))), {
            "role": "mmproj", "path": "mmproj-" + draw(names) + ".gguf",
            "size": 1, "sha256": "1" * 64})
    image_min = draw(st.integers(64, 8192))
    document = {
        "schema_version": 1, "engine": "llamacpp", "model_name": name,
        "source": {"huggingface_repo": "org/" + draw(names),
                   "revision": "a" * 40, "files": files},
        "engine_configuration": {
            "ctx_size": draw(st.integers(
                max(2048, image_min + 1024), 1048576)),
            "image_min_tokens": image_min,
            "image_max_tokens": draw(st.one_of(
                st.none(), st.integers(image_min, 16384))),
            "cache_ram_mib": draw(st.integers(0, 65536)),
            "target_gpu_memory_mib": draw(st.one_of(
                st.none(), st.integers(1024, 1048576))),
        },
    }
    return parse_document(document, name)


directories = st.sampled_from([
    "/aws_dda/llamacpp/weights/org--model/" + "a" * 40,
    "/weights", "/tmp/w e i g h t s"])


@settings(deadline=None)
@given(spec=repositories(), weights_dir=directories,
       port=st.integers(1, 65535),
       key_file=st.sampled_from(["/aws_dda/llamacpp/run/model.key",
                                 "/tmp/state dir/m.key"]),
       server_bin=st.sampled_from([SERVER_BIN, "/tmp/engine/llama-server"]))
def test_the_command_is_exactly_the_engines_command_line(
        spec, weights_dir, port, key_file, server_bin):
    """**Feature: llamacpp-engine-support, Property 3: Engine command construction**

    **Validates: Requirements 3.7, 5.1, 5.5, 17.1**

    For any valid repository, port and key file, ``build_argv`` is the
    engine binary followed by exactly the options of the engine's command
    line, in their order: the first model file, the projector and the
    image-token options exactly when the model has a projector, and none
    of the options that are never passed.
    """
    configuration = spec.engine_configuration
    projector = spec.mmproj_file

    argv = build_argv(spec, weights_dir, port, key_file, server_bin)

    expected = [server_bin, "-m", weights_dir + "/" + spec.model_files[0].path]
    if projector is not None:
        expected += ["--mmproj", weights_dir + "/" + projector.path]
    expected += ["-c", str(configuration.ctx_size), "-np", "1",
                 "--device", "CUDA0", "-ngl", "all", "--fit", "off"]
    if projector is not None:
        expected += ["--image-min-tokens", str(configuration.image_min_tokens)]
        if configuration.image_max_tokens is not None:
            expected += ["--image-max-tokens",
                         str(configuration.image_max_tokens)]
    expected += ["--cache-ram", str(configuration.cache_ram_mib),
                 "--host", "127.0.0.1", "--port", str(port),
                 "--alias", spec.model_name, "--api-key-file", key_file,
                 "--no-webui", "--no-slots"]
    assert argv == expected
    assert all(isinstance(argument, str) for argument in argv)

    # The same, as the property words it.
    def after(option):
        return argv[argv.index(option) + 1]

    assert after("-c") == str(configuration.ctx_size)
    assert after("-np") == "1"
    assert after("--device") == "CUDA0"
    assert after("-ngl") == "all"
    assert after("--fit") == "off"
    assert after("--host") == "127.0.0.1"
    assert after("--api-key-file") == key_file
    assert "--no-webui" in argv and "--no-slots" in argv
    assert ("--mmproj" in argv) == (projector is not None)
    assert ("--image-min-tokens" in argv) == (projector is not None)
    assert ("--image-max-tokens" in argv) == (
        projector is not None and configuration.image_max_tokens is not None)
    for option in NEVER_PASSED:
        assert option not in argv
    # Pure: the same arguments give the same command.
    assert build_argv(spec, weights_dir, port, key_file, server_bin) == argv


# ---------------------------------------------------------------------------
# The environment
# ---------------------------------------------------------------------------

#: Names a backend environment holds beside the allow-listed ones.
other_names = st.one_of(
    st.sampled_from([
        # what lets a process act as the LocalServer component
        "SVCUID", "AWS_GG_NUCLEUS_DOMAIN_SOCKET_FILEPATH_FOR_COMPONENT",
        "AWS_CONTAINER_AUTHORIZATION_TOKEN",
        "AWS_CONTAINER_CREDENTIALS_FULL_URI",
        # other AWS names
        "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_IOT_THING_NAME",
        # names the engine and its tensor library read options from
        "LLAMA_ARG_HOST", "LLAMA_ARG_API_KEY", "LLAMA_CACHE", "LLAMA_LOG_FILE",
        "GGML_BACKEND_PATH", "GGML_CUDA_ENABLE_UNIFIED_MEMORY",
        # names with a secret marker
        "HF_TOKEN", "DB_PASSWORD", "MYSQL_PASSWD", "CLIENT_SECRET",
        "GOOGLE_APPLICATION_CREDENTIALS", "SSH_PRIVATE_KEY", "BASIC_AUTH",
        "XAUTHORITY", "token_lower_case",
        # the rest of a backend's environment
        "LD_PRELOAD", "PYTHONPATH", "PYTHONHOME", "COMPONENT_WORK_PATH",
        "DDA_SYSTEM_USER_ID", "DDA_SYSTEM_GROUP_ID", "HOSTNAME", "USER",
        "NVIDIA_VISIBLE_DEVICES", "NVIDIA_DRIVER_CAPABILITIES",
        "CUDA_VISIBLE_DEVICES", "CUDA_CACHE_PATH", "CUDA_CACHE_MAXSIZE",
        "HOME", "path", "Lang", "PATH_INFO", "LC_CTYPE", "TZDIR",
    ]),
    st.builds(lambda prefix, rest: prefix + rest,
              st.sampled_from(["AWS_", "LLAMA_", "GGML_", "X_", ""]),
              st.text(string.ascii_uppercase + "_", min_size=1, max_size=10)),
).filter(lambda name: name not in ALLOW_LIST and name != "LD_LIBRARY_PATH")

#: Values of ``LD_LIBRARY_PATH`` with and without an empty entry, which
#: the loader reads as the working directory.
library_paths = st.sampled_from([
    "/usr/local/nvidia/lib:/usr/local/nvidia/lib64",
    ":/usr/local/nvidia/lib", "/opt/dda/llama.cpp/bin:", "/a::/b", ":", ""])

texts = st.text(max_size=20)


@st.composite
def backend_environments(draw):
    environment = draw(st.dictionaries(other_names, texts, max_size=12))
    for name in ALLOW_LIST:
        if draw(st.booleans()):
            environment[name] = draw(texts)
    if draw(st.booleans()):
        environment["LD_LIBRARY_PATH"] = draw(library_paths)
    return environment


@settings(deadline=None)
@given(base=backend_environments(),
       gpu_uuid=st.sampled_from([
           GPU_UUID, "GPU-00000000-0000-0000-0000-000000000001"]),
       state_dir=st.sampled_from(["/aws_dda/llamacpp/run", "/tmp/run"]),
       cuda_cache_dir=st.sampled_from([
           "/aws_dda/llamacpp/cuda_cache", "/tmp/cuda"]))
def test_the_environment_is_the_allow_list_and_what_the_engine_needs(
        base, gpu_uuid, state_dir, cuda_cache_dir):
    """**Feature: llamacpp-engine-support, Property 3: Engine command construction**

    **Validates: Requirements 5.1, 17.7, 17.9**

    For any backend environment, with the four Greengrass and AWS
    variables, other ``AWS_*``, ``LLAMA_*`` and ``GGML_*`` names, an
    ``LD_LIBRARY_PATH`` with or without an empty entry, and names with a
    secret marker: the child's environment holds exactly the allow-listed
    names that are set, with the backend's values, and the four names
    ``build_env`` sets, with the chosen GPU as the only visible one. It
    holds no ``LD_LIBRARY_PATH`` and no name that starts with ``AWS_``,
    ``LLAMA_`` or ``GGML_`` or contains a secret marker.
    """
    before = dict(base)

    environment = build_env(base, gpu_uuid, state_dir, cuda_cache_dir)

    copied = [name for name in ALLOW_LIST if name in base]
    assert sorted(environment) == sorted(copied + list(SET_BY_BUILD_ENV))
    for name in copied:
        assert environment[name] == base[name]
    assert environment["CUDA_VISIBLE_DEVICES"] == gpu_uuid
    assert environment["CUDA_CACHE_PATH"] == cuda_cache_dir
    assert environment["CUDA_CACHE_MAXSIZE"] == "1073741824"
    assert environment["HOME"] == state_dir

    assert "LD_LIBRARY_PATH" not in environment
    for name in environment:
        assert not name.startswith(("AWS_", "LLAMA_", "GGML_"))
        assert not any(marker in name for marker in SECRET_MARKERS)
    assert all(isinstance(value, str) for value in environment.values())
    # Pure: the backend's environment is left as it was.
    assert base == before


def test_the_default_directories_are_the_runtimes_own():
    environment = build_env({"PATH": "/usr/bin", "HOME": "/root"}, GPU_UUID)

    assert environment == {
        "PATH": "/usr/bin",
        "CUDA_VISIBLE_DEVICES": GPU_UUID,
        "CUDA_CACHE_PATH": "/aws_dda/llamacpp/cuda_cache",
        "CUDA_CACHE_MAXSIZE": "1073741824",
        "HOME": "/aws_dda/llamacpp/run",
    }


# ---------------------------------------------------------------------------
# The PATH
# ---------------------------------------------------------------------------

#: A backend with a ``PATH``, with an empty one and with none.
backend_paths = pytest.mark.parametrize(
    "backend_path", ["/usr/local/bin:/usr/bin", "", None],
    ids=["a-path", "an-empty-path", "no-path"])


def backend_environment(backend_path):
    """A backend environment with ``backend_path`` as its ``PATH``, or
    without a ``PATH`` when that is ``None``."""
    environment = {"LANG": "C.UTF-8", "HOME": "/root", "SVCUID": "ipc-token"}
    if backend_path is not None:
        environment["PATH"] = backend_path
    return environment


#: What ``build_env`` gives for ``backend_environment`` beside the ``PATH``.
BESIDE_THE_PATH = {
    "LANG": "C.UTF-8",
    "CUDA_VISIBLE_DEVICES": GPU_UUID,
    "CUDA_CACHE_PATH": "/aws_dda/llamacpp/cuda_cache",
    "CUDA_CACHE_MAXSIZE": "1073741824",
    "HOME": "/aws_dda/llamacpp/run",
}


def test_the_ffmpeg_directory_is_the_one_the_image_build_installs_into():
    assert constants.LLAMACPP_FFMPEG_BIN_DIR == "/opt/dda/llama.cpp/ffmpeg/bin"


@backend_paths
def test_the_ffmpeg_directory_comes_first_on_the_path_when_it_exists(
        backend_path, tmp_path, monkeypatch):
    """**Validates: Requirements 1.6, 9.5**

    When the directory of the engine's ``ffmpeg`` and ``ffprobe`` exists,
    the child's ``PATH`` is that directory followed by the backend's
    ``PATH``, an empty one included, or the directory alone when the
    backend has none. Every other name is as without the directory.
    """
    directory = tmp_path / "ffmpeg" / "bin"
    directory.mkdir(parents=True)
    monkeypatch.setattr(constants, "LLAMACPP_FFMPEG_BIN_DIR", str(directory))
    base = backend_environment(backend_path)
    before = dict(base)

    expected = (str(directory) if backend_path is None
                else str(directory) + os.pathsep + backend_path)
    assert child_path(base) == expected
    assert build_env(base, GPU_UUID) == dict(BESIDE_THE_PATH, PATH=expected)
    assert base == before


@backend_paths
@pytest.mark.parametrize("found", ["nothing", "a-file"])
def test_the_path_is_the_backends_while_the_ffmpeg_directory_does_not_exist(
        backend_path, found, tmp_path, monkeypatch):
    """**Validates: Requirements 1.6, 9.5**

    While nothing is at the directory's path, or something that is not a
    directory, the child's ``PATH`` is the backend's as it is, and the
    child has none when the backend has none.
    """
    path = tmp_path / "ffmpeg" / "bin"
    if found == "a-file":
        path.parent.mkdir()
        path.write_text("", encoding="utf-8")
    monkeypatch.setattr(constants, "LLAMACPP_FFMPEG_BIN_DIR", str(path))
    base = backend_environment(backend_path)

    assert child_path(base) == backend_path
    expected = dict(BESIDE_THE_PATH)
    if backend_path is not None:
        expected["PATH"] = backend_path
    assert build_env(base, GPU_UUID) == expected


# ---------------------------------------------------------------------------
# The working directory
# ---------------------------------------------------------------------------

file_types = st.sampled_from(
    [stat.S_IFDIR] * 6 + [stat.S_IFLNK, stat.S_IFREG, stat.S_IFSOCK])
permission_bits = st.one_of(
    st.sampled_from([0o755, 0o700, 0o555, 0o711, 0o750, 0o775, 0o757, 0o777,
                     0o1777, 0o1755, 0o2755, 0o020, 0o002]),
    st.integers(0, 0o7777))


def must_refuse(entries, run_as_uid):
    """The rule, written out: whether a start in the first entry's
    directory must be refused."""
    if not entries:
        return True
    _, first_mode, _ = entries[0]
    if stat.S_IFMT(first_mode) != stat.S_IFDIR:
        return True
    for _, mode, owner in entries:
        if owner != 0 and owner != run_as_uid:
            return True
        if mode & 0o020 or mode & 0o002:
            return True
    return False


@st.composite
def directory_lists(draw):
    """A run-as user and the entries of a directory and its parents: each
    a directory, a symbolic link or a file, owned by root, the run-as user
    or another user, with any mode bits. The empty list is among them.
    Half of the lists start from directories that only root and the run-as
    user can write, with up to two faults, so that each rule decides
    often."""
    run_as_uid = draw(st.sampled_from([0, 1000, 1001, 65534]))
    owners = st.sampled_from([0, 0, run_as_uid, run_as_uid, 1234, 4321])
    count = draw(st.integers(0, 6))
    paths = ["/" + "/".join("d{0}".format(level) for level in range(depth))
             for depth in range(count, 0, -1)]
    if draw(st.booleans()):
        entries = [
            [path,
             stat.S_IFDIR | draw(st.sampled_from([0o755, 0o700, 0o555])),
             draw(st.sampled_from([0, run_as_uid]))]
            for path in paths]
        for _ in range(draw(st.integers(0, 2)) if entries else 0):
            entry = draw(st.sampled_from(entries))
            fault = draw(st.sampled_from(["type", "owner", "mode"]))
            if fault == "type":
                entry[1] = (draw(st.sampled_from(
                    [stat.S_IFLNK, stat.S_IFREG, stat.S_IFSOCK]))
                    | stat.S_IMODE(entry[1]))
            elif fault == "owner":
                entry[2] = draw(st.sampled_from([1234, 4321]))
            else:
                entry[1] = stat.S_IFMT(entry[1]) | draw(st.sampled_from(
                    [0o775, 0o757, 0o777, 0o1777, 0o720, 0o702]))
        return [tuple(entry) for entry in entries], run_as_uid
    entries = [(path, draw(file_types) | draw(permission_bits), draw(owners))
               for path in paths]
    return entries, run_as_uid


@settings(deadline=None)
@given(case=directory_lists())
def test_the_working_directory_is_refused_exactly_as_the_rule_says(case):
    """**Feature: llamacpp-engine-support, Property 3: Engine command construction**

    **Validates: Requirements 17.9**

    For any list of directory entries from the working directory up to
    ``/`` and any run-as user, ``working_directory_refusal`` refuses
    exactly when the list is empty, the first entry is not a directory or
    is a symbolic link, an entry is owned by a user other than root and
    the run-as user, or an entry's mode grants write permission to its
    group or to others. A refusal of a list that is not empty names a
    path of the list with its owner and its mode.
    """
    entries, run_as_uid = case

    refusal = working_directory_refusal(entries, run_as_uid)

    assert (refusal is not None) == must_refuse(entries, run_as_uid)
    if refusal is not None and entries:
        assert any(
            path in refusal
            and "owner uid {0}".format(owner) in refusal
            and "mode {0}".format(oct(stat.S_IMODE(mode))) in refusal
            for path, mode, owner in entries)


@pytest.mark.parametrize("entries, named", [
    # a symbolic link in place of the directory
    ([("/opt/dda/llama.cpp/bin", stat.S_IFLNK | 0o777, 0),
      ("/", stat.S_IFDIR | 0o755, 0)], "/opt/dda/llama.cpp/bin"),
    # a parent that is a symbolic link: lstat reports its mode as 0777
    ([("/opt/dda/llama.cpp/bin", stat.S_IFDIR | 0o755, 0),
      ("/opt/dda", stat.S_IFLNK | 0o777, 0),
      ("/", stat.S_IFDIR | 0o755, 0)], "/opt/dda"),
    # another user's directory, a group-writable one, a world-writable one
    ([("/opt/dda/llama.cpp/bin", stat.S_IFDIR | 0o755, 1234)],
     "/opt/dda/llama.cpp/bin"),
    ([("/opt/dda/llama.cpp/bin", stat.S_IFDIR | 0o775, 0)],
     "/opt/dda/llama.cpp/bin"),
    ([("/opt/dda/llama.cpp/bin", stat.S_IFDIR | 0o755, 0),
      ("/tmp", stat.S_IFDIR | 0o1777, 0)], "/tmp"),
])
def test_a_refusal_names_the_entry_that_caused_it(entries, named):
    refusal = working_directory_refusal(entries, 1000)

    path, mode, owner = next(e for e in entries if e[0] == named)
    assert refusal.startswith(named + " ")
    assert "(owner uid {0}, mode {1})".format(
        owner, oct(stat.S_IMODE(mode))) in refusal


def test_directories_of_root_and_of_the_engines_user_are_accepted():
    entries = [("/opt/dda/llama.cpp/bin", stat.S_IFDIR | 0o755, 0),
               ("/opt/dda/llama.cpp", stat.S_IFDIR | 0o700, 1000),
               ("/opt/dda", stat.S_IFDIR | 0o755, 1000),
               ("/opt", stat.S_IFDIR | 0o755, 0),
               ("/", stat.S_IFDIR | 0o555, 0)]

    assert working_directory_refusal(entries, 1000) is None
    assert working_directory_refusal(entries, 1001) is not None
    assert "no directory was read" in working_directory_refusal([], 1000)


# ---------------------------------------------------------------------------
# The start and the working directory
# ---------------------------------------------------------------------------

SPEC = parse_document({
    "schema_version": 1, "engine": "llamacpp", "model_name": "model-a",
    "source": {
        "huggingface_repo": "org/model-a", "revision": "a" * 40,
        "files": [{"role": "model", "path": "model-a.gguf", "size": 1,
                   "sha256": "0" * 64}]},
    "engine_configuration": {
        "ctx_size": 4096, "image_min_tokens": 1024, "image_max_tokens": None,
        "cache_ram_mib": 0, "target_gpu_memory_mib": None},
}, "model-a")

#: The engine ports of this module's starts. No fake child of this module
#: listens, so every start takes the first.
PORT_RANGE = free_port_range(2)

read_errors = st.sampled_from([
    FileNotFoundError(2, "No such file or directory"),
    PermissionError(13, "Permission denied"),
    OSError(5, "Input/output error"),
    NotADirectoryError(20, "Not a directory"),
])


@st.composite
def directory_reads(draw):
    """What reading the engine's directory and its parents gives: for each
    path a mode and an owner, or an error. Half of the cases start from
    directories that only root can write, with up to two faults."""
    # No start is without a user of the engine's own: the device's, or
    # one that a test passes.
    run_as_uid = draw(st.sampled_from([ENGINE_UID, 1000]))
    owners = st.sampled_from([0, run_as_uid, run_as_uid + 4321])
    if draw(st.booleans()):
        results = {path: (stat.S_IFDIR | 0o755, 0) for path in CHAIN}
        faulty = draw(st.lists(st.sampled_from(CHAIN), max_size=2))
    else:
        results, faulty = {}, CHAIN
    for path in faulty:
        results[path] = draw(st.one_of(
            read_errors,
            st.tuples(st.builds(lambda kind, bits: kind | bits, file_types,
                                permission_bits), owners)))
    return results, run_as_uid


@settings(deadline=None)
@given(case=directory_reads())
def test_the_engine_starts_in_its_own_directory_or_not_at_all(case):
    """**Feature: llamacpp-engine-support, Property 3: Engine command construction**

    **Validates: Requirements 17.9**

    For any result of reading the engine's directory and its parents, and
    for the engine's user of a device as for another, the start passes
    the directory of the engine binary to the child as its working
    directory, with an environment without ``LD_LIBRARY_PATH`` and as the
    engine's user with no supplementary group, exactly when every entry
    was read and the rule accepts them. Otherwise no child is started and
    the reason, ``engine-start-failed:``, names the directory.
    """
    results, run_as_uid = case
    read = []

    def lstat(path):
        read.append(path)
        result = results[path]
        if isinstance(result, OSError):
            raise result
        return types.SimpleNamespace(st_mode=result[0], st_uid=result[1])

    environ = {"PATH": "/usr/bin", "LD_LIBRARY_PATH": ":/usr/local/nvidia/lib"}
    unreadable = any(isinstance(results[path], OSError) for path in CHAIN)
    refused = unreadable or must_refuse(
        [(path,) + results[path] for path in CHAIN], run_as_uid)

    popen = FakePopen(default=ChildScript(engine=False))
    with tempfile.TemporaryDirectory() as directory:
        # A start makes no directory: on a device the repair of the load
        # has made the one the key file goes into.
        os.mkdir(os.path.join(directory, "run"))
        process = EngineProcess(
            SPEC, os.path.join(directory, "weights"), GPU_UUID,
            engine_user=(run_as_uid, 1001),
            popen=popen, lstat=lstat, environ=environ, server_bin=SERVER_BIN,
            health_probe=lambda port: True,
            props_reader=lambda port, api_key: {},
            fchown=lambda descriptor, uid, gid: None,
            state_dir=os.path.join(directory, "run"),
            cuda_cache_dir=os.path.join(directory, "cuda_cache"),
            port_range=PORT_RANGE, poll_interval_s=0.01)
        try:
            if refused:
                with pytest.raises(EngineStartError) as raised:
                    process.start()
                assert raised.value.reason.startswith("engine-start-failed: ")
                assert WORKING_DIRECTORY in raised.value.reason
                assert popen.calls == []
                assert not os.path.exists(process.key_file)
            else:
                process.start()
                (argv, options), = popen.calls
                assert options["cwd"] == WORKING_DIRECTORY
                assert "LD_LIBRARY_PATH" not in options["env"]
                assert (options["user"], options["group"],
                        options["extra_groups"]) == (run_as_uid, 1001, [])
                assert argv[0] == SERVER_BIN
                assert read == CHAIN
        finally:
            process.stop()
            popen.close()
