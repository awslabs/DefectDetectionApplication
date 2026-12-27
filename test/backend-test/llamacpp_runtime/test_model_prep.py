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
"""The model preparation script of a llama.cpp model component,
``src/backend/dda_triton/llamacpp_model_prep.py`` (llamacpp-engine-support).

**Feature: llamacpp-engine-support, Property 2: Repository validation exactness**

**Validates: Requirements 3.4, 3.11, 6.8, 6.9, 8.3, 8.4, 12.5, 17.4, 19.3**

On a device the script runs as root, on ``/aws_dda`` and against the
runtime's Control_Server. Here its own module-level names point it at a
temporary directory and at a Control_Server on a loopback port of the
test's process. The waits of the script and of ``wait_for_server`` are
those of a clock that a sleep moves on, so no test waits for one.

* The script half of Property 2: for the documents that
  ``test_property_repository_validation.py`` generates, the script's
  validator and the runtime's ``parse_repository`` give the same verdict,
  and for a rejected one the same first violated field and the same
  reason. The literals of the rules are the runtime's. A table breaks
  every rule by itself and every two rules together, so that both are
  held to the same rules in the same order in every run.
* What an artifact may hold: exactly ``{model_name}/model.json``.
* The exit codes, against a fake Control_Server that accepts the load,
  rejects it, answers nothing, or does not listen. Each classification and
  each reason of a rejection is logged.
* The requests under proxy variables: the load and the unload arrive at
  the Control_Server, and nothing arrives at the proxy.
* The staging: the validated file and the owner marker, renamed into
  place, in place of what an earlier Startup staged.
* Two components with one model name: the lock, the owner marker, and a
  cleanup by a component that is not the owner.
* The cleanup: the staged directory is gone and the exit code is 0
  whatever became of the unload, and the weights store is as it was.
* The longest runs, computed from the constants: 843 s and 225 s.
* The script with the real runtime: a Startup and a cleanup against the
  real Control_Server over the manager on the fakes.

Runs under ``--noconftest`` and needs pytest, Hypothesis, Requests,
FastAPI, uvicorn and httpx.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_model_prep.py \
        -q -p no:cacheprovider --noconftest
"""
import ast
import copy
import datetime
import errno
import fcntl
import inspect
import json
import logging
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
import requests
from hypothesis import given, settings
from hypothesis import strategies as st

from llamacpp_fakes import (
    Close,
    FakeEngine,
    Hold,
    Json,
    Raw,
    RuntimeHarness,
    free_port_range,
    repository_document,
    root_logger_kept,
    write_weights,
)
from llamacpp_runtime import constants, repository
from llamacpp_runtime.control_server import ControlServer
from test_property_repository_validation import (
    BROKEN_FILE_SETS,
    EXAMPLE,
    _entry,
    _models,
    _with_dot_dot,
    apply_faults,
    entry_faults,
    static_faults,
    valid_documents,
)

# The script and its helper configure logging when they are imported, as
# they do on the host.
with root_logger_kept():
    from dda_triton import llamacpp_model_prep as prep
    from dda_triton import model_autostart_utils

SCRIPT = Path(prep.__file__)
BACKEND_DIR = str(SCRIPT.parent.parent)

LOGGER = "llamacpp_model_prep"
MODEL = "model-a"
COMPONENT = "model-llamacpp-model-a-x86-64-cuda"
OTHER_COMPONENT = "model-llamacpp-model-a-copy-x86-64-cuda"

LOAD_PATH = "/v2/repository/models/{0}/load"
UNLOAD_PATH = "/v2/repository/models/{0}/unload"

#: What the Control_Server answers to a load request and to an unload
#: request that it carries out.
LOADING = Json({"name": MODEL, "state": "LOADING"}, 202)
READY = Json({"name": MODEL, "state": "READY"}, 200)
UNLOADED = Json({"name": MODEL, "unloaded": True}, 200)

#: The reason of an unload whose engine did not exit.
STOP_FAILED = (
    "the engine process 4242 of model-a is still running after SIGKILL")


# ---------------------------------------------------------------------------
# The device of a test
# ---------------------------------------------------------------------------


class FakeTime:
    """Stands in for the ``time`` module where the script and
    ``wait_for_server`` wait: ``sleep`` returns at once and moves
    ``monotonic`` on. ``sleeps`` holds every wait, and ``on_sleep``, when
    a test sets it, is called at each."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []
        self.on_sleep = None

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep()


class FakeControlServer(FakeEngine):
    """A Control_Server for the script: an HTTP server on a loopback port
    of the test's process. It answers each request with the next of
    ``answers``, of which the last repeats, and records the request. An
    answer is a ``Json``, a ``Raw`` or a ``Close`` of ``llamacpp_fakes``."""

    def __init__(self, *answers):
        super().__init__()
        self.answers = list(answers)

    def _answer(self, request):
        with self._lock:
            self.requests.append(request)
            if len(self.answers) > 1:
                return self.answers.pop(0)
            return self.answers[0]

    def calls(self):
        """The method and the path of every request, in order."""
        with self._lock:
            return [(request.method, request.path)
                    for request in self.requests]


class Device:
    """What the script works on, below a temporary directory: the
    directory of the staged repositories, which does not exist yet, the
    unarchived artifacts and two clocks. No Control_Server listens until a
    test starts one with :meth:`serve`.

    ``probes`` holds the arguments of every call of ``wait_for_server``,
    ``script_time`` the waits of the script and ``probe_time`` those of
    ``wait_for_server``.
    """

    def __init__(self, root, monkeypatch):
        self.root = str(root)
        self.aws_dda = os.path.join(self.root, "aws_dda")
        self.model_dir = os.path.join(
            self.aws_dda, "dda_triton", "llamacpp_model_repo")
        self.script_time = FakeTime()
        self.probe_time = FakeTime()
        self.probes = []
        self.servers = []
        self._monkeypatch = monkeypatch
        monkeypatch.setattr(prep, "LLAMACPP_MODEL_DIR", self.model_dir)
        monkeypatch.setattr(
            prep, "LLAMACPP_RUNTIME_PORT", free_port_range(1)[0])
        monkeypatch.setattr(prep, "time", self.script_time)
        monkeypatch.setattr(model_autostart_utils, "time", self.probe_time)
        wait_for_server = prep.wait_for_server

        def recording(*args, **kwargs):
            self.probes.append((args, kwargs))
            return wait_for_server(*args, **kwargs)

        monkeypatch.setattr(prep, "wait_for_server", recording)

    def serve(self, *answers):
        """Start a Control_Server with these answers on the port the
        script asks."""
        server = FakeControlServer(*answers)
        self.servers.append(server)
        self._monkeypatch.setattr(prep, "LLAMACPP_RUNTIME_PORT", server.port)
        return server

    def artifact(self, model_name=MODEL, document=None, name="artifact"):
        """An unarchived artifact: ``{name}/{model_name}/model.json`` with
        ``document``, a valid one unless a test gives another. A text or
        bytes are written as the file's content. Returns the directory."""
        if document is None:
            document = repository_document(model_name)
        directory = os.path.join(self.root, name)
        os.makedirs(os.path.join(directory, model_name))
        content = document
        if not isinstance(content, (bytes, str)):
            content = json.dumps(document, indent=2)
        if isinstance(content, str):
            content = content.encode("utf-8")
        with open(os.path.join(directory, model_name, "model.json"),
                  "wb") as handle:
            handle.write(content)
        return directory

    def startup(self, model_name=MODEL, component=COMPONENT, artifact=None):
        """Run the Startup path. Returns the exit code."""
        if artifact is None:
            artifact = os.path.join(self.root, "artifact")
            if not os.path.exists(artifact):
                self.artifact(model_name)
        arguments = ["--unarchived_repo_path", artifact,
                     "--model_name", model_name]
        if component is not None:
            arguments += ["--component_name", component]
        return prep.main(arguments)

    def cleanup(self, model_name=MODEL, component=COMPONENT):
        """Run the cleanup path. Returns the exit code."""
        arguments = ["--cleanup", "--model_name", model_name]
        if component is not None:
            arguments += ["--component_name", component]
        return prep.main(arguments)

    def staged(self, model_name=MODEL):
        """The directory the model is staged as."""
        return os.path.join(self.model_dir, model_name)

    def entries(self):
        """What the directory of the staged repositories holds."""
        return sorted(os.listdir(self.model_dir))

    def owner(self, model_name=MODEL):
        """The owner marker of the staged repository, parsed."""
        with open(os.path.join(self.staged(model_name),
                               prep.OWNER_MARKER_NAME),
                  encoding="utf-8") as handle:
            return json.load(handle)

    def close(self):
        for server in self.servers:
            server.stop()


@pytest.fixture
def device(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    device = Device(tmp_path, monkeypatch)
    yield device
    device.close()


def lines(caplog, level=None):
    """The script's log lines, those of one level when ``level`` is
    given."""
    return [record.getMessage() for record in caplog.records
            if record.name == LOGGER
            and (level is None or record.levelno == level)]


def tree(root):
    """Every entry below ``root`` with its kind, its mode, its
    modification time and, for a file, its content."""
    found = {}
    for directory, names, files in os.walk(root):
        for name in names + files:
            path = os.path.join(directory, name)
            status = os.lstat(path)
            content = None
            if stat.S_ISREG(status.st_mode):
                with open(path, "rb") as handle:
                    content = handle.read()
            elif stat.S_ISLNK(status.st_mode):
                content = os.readlink(path)
            found[os.path.relpath(path, root)] = (
                stat.S_IFMT(status.st_mode), stat.S_IMODE(status.st_mode),
                status.st_mtime_ns, content)
    return found


def read(path):
    with open(path, "rb") as handle:
        return handle.read()


# ---------------------------------------------------------------------------
# What the script shares with the runtime
# ---------------------------------------------------------------------------


def default_of_path_constant(name):
    """The default of a path constant of the runtime, read from the source
    of its constants: the constant itself can have an override in this
    process."""
    tree_ = ast.parse(Path(constants.__file__).read_text(encoding="utf-8"))
    [call] = [node.value for node in tree_.body
              if isinstance(node, ast.Assign)
              and [ast.unparse(target) for target in node.targets] == [name]]
    assert ast.unparse(call.func) == "_path"
    assert ast.literal_eval(call.args[0]) == name
    return ast.literal_eval(call.args[1])


def test_the_script_holds_the_literals_of_the_parsers_rules():
    """The script cannot import the runtime's package on the host, so it
    writes the literals of the rules out. Each is the runtime's."""
    shared = {name: value for name, value in vars(repository).items()
              if name.isupper()}

    assert {"MODEL_NAME_PATTERN", "FILE_PATH_PATTERN", "SPLIT_NAME_PATTERN",
            "ENGINE_CONFIGURATION_KEYS", "SIZING_INTEGER_KEYS",
            "CTX_SIZE_RANGE", "MAX_FILES"} <= set(shared)
    for name, value in sorted(shared.items()):
        assert getattr(prep, name) == value, name
        assert type(getattr(prep, name)) is type(value), name
    assert prep.MODEL_NAME_PATTERN == constants.MODEL_NAME_PATTERN


def test_the_script_has_the_runtimes_directory_address_and_marker_name():
    assert prep.LLAMACPP_MODEL_DIR == default_of_path_constant(
        "LLAMACPP_MODEL_DIR")
    assert prep.LLAMACPP_MODEL_DIR == (
        "/aws_dda/dda_triton/llamacpp_model_repo")
    assert prep.LLAMACPP_RUNTIME_HOST == constants.LLAMACPP_RUNTIME_HOST
    assert prep.LLAMACPP_RUNTIME_HOST == "127.0.0.1"
    assert (prep.LLAMACPP_RUNTIME_PORT
            == constants.DEFAULT_LLAMACPP_RUNTIME_PORT == 8902)
    assert prep.OWNER_MARKER_NAME == constants.STAGE_OWNER_MARKER_NAME
    assert prep.MODEL_JSON_NAME == repository.MODEL_JSON_NAME


def test_the_named_constants_have_their_values():
    assert prep.LOAD_RETRY_BACKOFF_SECONDS == (3, 6, 12, 24, 48)
    assert prep.STAGE_LOCK_TIMEOUT_SECONDS == 120
    assert prep.LOAD_REQUEST_TIMEOUT_SECONDS == 60
    assert prep.UNLOAD_REQUEST_TIMEOUT_SECONDS == 60
    assert (prep.LOAD_OK, prep.LOAD_HTTP_ERROR, prep.LOAD_UNREACHABLE) == (
        "LOAD_OK", "LOAD_HTTP_ERROR", "LOAD_UNREACHABLE")


def test_the_longest_runs_follow_from_the_constants():
    """A model component's recipe gives each lifecycle step a timeout that
    has to be longer than the step's longest run. The probes are those of
    ``wait_for_server``, which the script calls with its defaults."""
    parameters = inspect.signature(
        model_autostart_utils.wait_for_server).parameters
    retries = parameters["retries"].default
    delay = parameters["delay"].default
    probes = sum(delay * 2 ** attempt for attempt in range(retries - 1))
    attempts = len(prep.LOAD_RETRY_BACKOFF_SECONDS) + 1
    waits = sum(prep.LOAD_RETRY_BACKOFF_SECONDS)

    assert (retries, probes, attempts, waits) == (5, 45, 6, 93)
    # The lock, six attempts of probes and a request, and the waits.
    assert (prep.STAGE_LOCK_TIMEOUT_SECONDS
            + attempts * (probes + prep.LOAD_REQUEST_TIMEOUT_SECONDS)
            + waits) == 843
    # The lock, the probes and the request.
    assert (prep.STAGE_LOCK_TIMEOUT_SECONDS + probes
            + prep.UNLOAD_REQUEST_TIMEOUT_SECONDS) == 225


# ---------------------------------------------------------------------------
# The source: what the host's python3 runs
# ---------------------------------------------------------------------------


def imported_modules(path):
    """The modules a file imports, anywhere in it, with
    ``from package import name`` as ``package.name`` for ``dda_triton``."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "a relative import"
            found.add(node.module)
    return found


def beyond_the_standard_library(modules):
    return {module for module in modules
            if module.split(".")[0] not in sys.stdlib_module_names}


def test_the_script_parses_as_python_3_8():
    ast.parse(SCRIPT.read_text(encoding="utf-8"), filename=str(SCRIPT),
              feature_version=(3, 8))


def test_the_script_imports_what_the_vllm_script_imports():
    """The standard library, Requests and the helper that the LocalServer
    seeds beside the script, and nothing of the backend's packages."""
    imported = imported_modules(SCRIPT)

    assert beyond_the_standard_library(imported) == {
        "requests", "dda_triton.model_autostart_utils"}
    assert beyond_the_standard_library(imported) <= (
        beyond_the_standard_library(
            imported_modules(SCRIPT.with_name("vllm_model_prep.py"))))
    assert not [module for module in imported
                if module.split(".")[0] == "llamacpp_runtime"]


def run_script(*arguments):
    """Run the script as a program, as a recipe does."""
    environment = dict(os.environ, PYTHONPATH=BACKEND_DIR)
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPT)] + list(arguments),
        env=environment, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("arguments, code, line", [
    ((), 1, "ERROR:Invalid arguments: --model_name is required"),
    (("--cleanup",), 1, "ERROR:Invalid arguments: --model_name is required"),
    (("--cleanup", "--model_name", "../model-a"), 1,
     "ERROR:Invalid arguments: --model_name must match"),
    (("--model_name", MODEL), 1,
     "ERROR:Invalid arguments: --unarchived_repo_path is required"),
    (("--cleanup", "--model_name", MODEL, "--force"), 1, ""),
    (("--help",), 0, "--unarchived_repo_path"),
])
def test_the_program_exits_with_the_scripts_code(arguments, code, line):
    """None of these runs reaches a file of the host or the network: each
    ends at its arguments."""
    result = run_script(*arguments)

    assert result.returncode == code, result.stderr
    assert line in result.stdout


# ---------------------------------------------------------------------------
# Property 2, the script's half
# ---------------------------------------------------------------------------


def verdicts(document, directory_name):
    """What the runtime's parser and the script's validator say of
    ``document`` in one file: for each ``None`` when it accepts the
    document, else the field and the reason of its rejection."""
    with tempfile.TemporaryDirectory() as root:
        directory = os.path.join(root, directory_name)
        os.mkdir(directory)
        path = os.path.join(directory, "model.json")
        if isinstance(document, bytes):
            with open(path, "wb") as handle:
                handle.write(document)
        else:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(document, handle)
        parser = script = None
        try:
            repository.parse_repository(directory)
        except repository.RepositoryInvalid as error:
            parser = (error.field, error.reason)
        try:
            content = prep.validate_artifact(root, directory_name)
        except prep.RepositoryInvalid as error:
            script = (error.field, error.reason)
            assert str(error) == "{0}: {1}".format(error.field, error.reason)
        else:
            # What the script stages is the file it validated.
            assert content == read(path)
    return parser, script


@settings(deadline=None)
@given(document=valid_documents(),
       faults=st.lists(st.one_of(static_faults, entry_faults), max_size=3))
def test_the_script_and_the_parser_give_the_same_verdict(document, faults):
    """**Feature: llamacpp-engine-support, Property 2: Repository validation exactness**

    **Validates: Requirements 3.4, 6.4, 17.4**

    For any valid document with up to three faults, the script's validator
    accepts it exactly when ``parse_repository`` does, and for a rejected
    one both name the same first violated field, the field of the fault
    whose rule is checked first, with the same reason.
    """
    directory_name = document["model_name"]
    first = None
    if faults:
        document, first = apply_faults(document, faults)

    parser, script = verdicts(document, directory_name)

    assert script == parser
    if first is None:
        assert script is None
    else:
        assert script is not None and script[0] == first.field


@settings(deadline=None)
@given(document=valid_documents(), data=st.data())
def test_the_script_rejects_dot_dot_where_the_parser_does(document, data):
    """**Feature: llamacpp-engine-support, Property 2: Repository validation exactness**

    **Validates: Requirements 17.4**

    For any valid document, putting ``..`` into the repository ID or into
    the path of any file makes the script reject it as the parser does,
    naming that field, whatever the rest of the value looks like.
    """
    source = document["source"]
    target = data.draw(st.integers(-1, len(source["files"]) - 1))
    if target < 0:
        field = "source.huggingface_repo"
        source["huggingface_repo"] = data.draw(
            _with_dot_dot(source["huggingface_repo"]))
    else:
        field = "source.files[{0}].path".format(target)
        entry = source["files"][target]
        entry["path"] = data.draw(_with_dot_dot(entry["path"]))

    parser, script = verdicts(document, document["model_name"])

    assert script == parser
    assert script[0] == field
    assert ".." in script[1]


def test_both_accept_the_example_document():
    assert verdicts(EXAMPLE, EXAMPLE["model_name"]) == (None, None)


@pytest.mark.parametrize("path, accepted", [
    ("Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf", False),
    ("Qwen4-35B-A3B-Q4_K_M-00002-of-00003.gguf", False),
    ("Qwen4-35B-A3B-Q4_K_M-00001-of-00001.gguf", True),
    ("Qwen4-35B-A3B-Q4_K_M.gguf", True),
])
def test_both_hold_a_single_model_file_to_the_split_rule(path, accepted):
    """One model file that is shard 1 of 3 is refused by both, and one
    that is shard 1 of 1 is accepted by both."""
    document = copy.deepcopy(EXAMPLE)
    document["source"]["files"] = [
        _entry("model", path),
        _entry("mmproj", "mmproj-Qwen4-35B-A3B-Q8_0.gguf")]

    parser, script = verdicts(document, document["model_name"])

    assert script == parser
    if accepted:
        assert script is None
    else:
        assert script[0] == "source.files"
        assert repr(path) in script[1]


def test_both_reject_a_document_under_another_name():
    parser, script = verdicts(EXAMPLE, "another-name")

    assert script == parser
    assert script[0] == "model_name"


@pytest.mark.parametrize("content", [
    b"",                        # an empty file
    b"{",                       # not JSON
    b"\xff\xfe\x00",            # not text
    b"[" * 100000,              # nested too deeply to parse
    b"[1, 2]",                  # JSON, but not an object
    b"null",
])
def test_both_reject_a_file_that_is_not_a_json_object(content):
    parser, script = verdicts(content, MODEL)

    assert script == parser
    assert script[0] == "model.json"


# ---------------------------------------------------------------------------
# The rules one by one, and their order
# ---------------------------------------------------------------------------
#
# A generated document meets a given rule only now and then. The table
# below breaks each rule of the parser by itself, in the order in which the
# parser checks them. So a rule that the script drops, weakens or checks at
# another place fails a test in every run.


def put(*path_and_value):
    """A change that sets the member at a path of the document."""
    path, value = path_and_value[:-1], path_and_value[-1]

    def change(document):
        target = document
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = copy.deepcopy(value)
        return document

    return change


def drop(*path):
    """A change that removes the member at a path of the document."""

    def change(document):
        target = document
        for key in path[:-1]:
            target = target[key]
        del target[path[-1]]
        return document

    return change


def whole(value):
    """A change that puts ``value`` in the document's place."""
    return lambda document: value


def each(path, values):
    """One change for each of ``values``, which sets it at ``path``."""
    return [put(*(tuple(path) + (value,))) for value in values]


def context_below_the_image_rule(document):
    """With a projector, a context within its range and below
    ``image_min_tokens`` plus 1024."""
    document["engine_configuration"].update(
        ctx_size=3071, image_min_tokens=2048)
    return document


REPO = ("source", "huggingface_repo")
REVISION = ("source", "revision")
FILES = ("source", "files")
FIRST = FILES + (0,)
CONFIGURATION = ("engine_configuration",)

PROJECTORS = [_entry("mmproj", "a.gguf"), _entry("mmproj", "b.gguf")]
#: File lists of at least two valid entries that are not one complete split
#: set: those of the property test, and a single model file with the name
#: of a shard, beside a projector.
SPLIT_PROBLEMS = [
    files for files in BROKEN_FILE_SETS
    if [entry["role"] for entry in files].count("mmproj") <= 1
    and any(entry["role"] == "model" for entry in files)
] + [
    _models(path) + [_entry("mmproj", "mmproj.gguf")]
    for path in ("a-00001-of-00003.gguf", "a-00002-of-00003.gguf",
                 "a-00002-of-00001.gguf", "a-00000-of-00001.gguf",
                 "a-00001-of-00000.gguf", "x/a-00001-of-00002.gguf")
]

#: The rules in the order the parser checks them. Each is the field a
#: rejection names and the changes to the example document that break
#: this rule and none that is checked before it. The first change of a
#: rule stands for it where two rules are broken at once.
RULES = [
    ("model.json", [whole(None), whole([]), whole("text"), whole(5)]),
    ("schema_version", [drop("schema_version")] + each(
        ["schema_version"], [0, 2, "1", 1.0, True, None])),
    ("engine", [drop("engine")] + each(
        ["engine"], ["vllm", "LLAMACPP", "", "llamacpp\n", 5, None])),
    # The name's form, and then the name of the directory.
    ("model_name", [drop("model_name")] + each(
        ["model_name"], [5, None, "", ".hidden", "-name", "a/b", "a" * 129,
                         "name\n", "a b"])),
    ("model_name", each(["model_name"], ["another-name"])),
    ("source", [drop("source")] + each(["source"], [None, [], "text", 5])),
    # The repository ID: a text, without "..", of the pattern.
    ("source.huggingface_repo", [drop(*REPO)] + each(REPO, [5, None])),
    ("source.huggingface_repo", each(
        REPO, ["org/na..me", "../x", "a/..", "..a/b"])),
    ("source.huggingface_repo", each(
        REPO, ["noslash", "a/b/c", "/b", "a/", "-a/b", "org/na me",
               "org/name\n"])),
    ("source.revision", [drop(*REVISION)] + each(
        REVISION, [5, None, "main", "a" * 39, "a" * 41, "A" * 40, "g" * 40,
                   "a" * 40 + "\n"])),
    ("source.files", [drop(*FILES)] + each(
        FILES, [{}, "text", None, [],
                [_entry("model", "model.gguf")] * 101])),
    # The first entry, member by member: its path is a text, without
    # "..", of at most 255 characters, of the pattern.
    ("source.files[0]", each(FIRST, [None, [], "text", 5])),
    ("source.files[0].role", [drop(*FIRST + ("role",))] + each(
        FIRST + ("role",), ["weights", "MODEL", "", 1, None])),
    ("source.files[0].path", [drop(*FIRST + ("path",))] + each(
        FIRST + ("path",), [5, None])),
    ("source.files[0].path", each(
        FIRST + ("path",), ["../x.gguf", "x/../y.gguf", "a..b.gguf",
                            "x/..gguf"])),
    ("source.files[0].path", each(
        FIRST + ("path",), ["a" * 251 + ".gguf",
                            ("a" * 99 + "/") * 3 + "x.gguf"])),
    ("source.files[0].path", each(
        FIRST + ("path",), ["", "model.bin", "model.GGUF", "/abs.gguf",
                            "a//b.gguf", ".hidden.gguf", "dir/.hidden.gguf",
                            "-x.gguf", "a\\b.gguf", "a b.gguf", "\u00fc.gguf",
                            "x.gguf\n"])),
    ("source.files[0].size", [drop(*FIRST + ("size",))] + each(
        FIRST + ("size",), [0, -1, 2 ** 50 + 1, 1.5, "1", True, None])),
    ("source.files[0].sha256", [drop(*FIRST + ("sha256",))] + each(
        FIRST + ("sha256",), [5, None, "a" * 63, "a" * 65, "A" * 64,
                              "g" * 64, "a" * 64 + "\n"])),
    # The next entry comes after every member of the first.
    ("source.files[1]", each(FILES + (1,), [None, "text"])),
    ("source.files[1].sha256", each(FILES + (1, "sha256"), ["a" * 63])),
    # The entries as a set: a model file, at most one projector, and one
    # complete split set.
    ("source.files", each(FILES, [PROJECTORS, PROJECTORS[:1]])),
    ("source.files", each(FILES, [_models("model.gguf") + PROJECTORS])),
    ("source.files", each(FILES, SPLIT_PROBLEMS)),
    ("engine_configuration", [drop(*CONFIGURATION)] + each(
        CONFIGURATION, [None, [], "text", 5])),
    ("engine_configuration", [
        put(*(CONFIGURATION + (key, True)))
        for key in ("enable_thinking", "n_gpu_layers", "", "CTX_SIZE",
                    "ctx-size")]),
] + [
    # A setting that is missing, before the value of any setting.
    ("engine_configuration." + key, [drop(*(CONFIGURATION + (key,)))])
    for key in repository.ENGINE_CONFIGURATION_KEYS
] + [
    ("engine_configuration.ctx_size", each(
        CONFIGURATION + ("ctx_size",),
        [2047, 1048577, -1, "4096", 4096.0, True, None])),
    ("engine_configuration.image_min_tokens", each(
        CONFIGURATION + ("image_min_tokens",),
        [63, 8193, None, "64", 64.5, False])),
    # 1023 is one below the example's image_min_tokens.
    ("engine_configuration.image_max_tokens", each(
        CONFIGURATION + ("image_max_tokens",),
        [16385, 1023, "1024", 1024.5, True])),
    ("engine_configuration.cache_ram_mib", each(
        CONFIGURATION + ("cache_ram_mib",),
        [-1, 65537, None, "0", 0.5, True])),
    ("engine_configuration.target_gpu_memory_mib", each(
        CONFIGURATION + ("target_gpu_memory_mib",),
        [1023, 1048577, 0, "32768", 1024.5, False])),
    ("engine_configuration.ctx_size", [context_below_the_image_rule]),
    ("sizing", each(["sizing"], [None, [], "text", 5])),
] + [
    ("sizing." + key, each(
        ["sizing", key], [-1, 1.5, "1", True, None, [1]]))
    for key in repository.SIZING_INTEGER_KEYS
] + [
    # The example's context is 32768 tokens.
    ("engine_configuration.ctx_size", each(
        ["sizing", "trained_context"], [32767, 1])),
]

RULE_IDS = ["{0:02d}-{1}".format(index, field)
            for index, (field, _) in enumerate(RULES)]


def broken(rule, case=0, document=None):
    """The example document, or ``document``, with one change of a rule."""
    if document is None:
        document = copy.deepcopy(EXAMPLE)
    return RULES[rule][1][case](document)


@pytest.mark.parametrize("rule", range(len(RULES)), ids=RULE_IDS)
def test_both_reject_a_document_that_breaks_one_rule(rule):
    """Each change of the rule, by itself: the parser names the rule's
    field, and the script gives the parser's verdict, word for word."""
    field, changes = RULES[rule]
    assert changes

    for case in range(len(changes)):
        parser, script = verdicts(broken(rule, case), EXAMPLE["model_name"])

        assert parser is not None and parser[0] == field, (case, parser)
        assert script == parser, case


@pytest.mark.parametrize("first", range(len(RULES) - 1), ids=RULE_IDS[:-1])
def test_both_name_the_rule_that_is_checked_first(first):
    """The rule together with each rule that is checked after it: both
    name this rule's field, so the script checks its rules in the
    parser's order."""
    field = RULES[first][0]

    for second in range(first + 1, len(RULES)):
        document = broken(first, document=broken(second))

        parser, script = verdicts(document, EXAMPLE["model_name"])

        assert parser is not None and parser[0] == field, (second, parser)
        assert script == parser, second


def one_hundred_files(document):
    """A split set of 99 shards and a projector."""
    document["source"]["files"] = _models(*[
        "x-{0:05d}-of-00099.gguf".format(index) for index in range(1, 100)
    ]) + [_entry("mmproj", "mmproj.gguf")]
    return document


@pytest.mark.parametrize("change", [
    one_hundred_files,
    put(*FILES, [_entry("model", "a" * 250 + ".gguf")]),   # 255 characters
    put(*FIRST + ("size", 1)),
    put(*FIRST + ("size", 2 ** 50)),
    # 2048 is the lowest context, and the example's image_min_tokens plus
    # 1024. 1048576 is the highest, and the example's trained context.
    put(*CONFIGURATION + ("ctx_size", 2048)),
    put(*CONFIGURATION + ("ctx_size", 1048576)),
    put(*CONFIGURATION + ("image_min_tokens", 64)),
    put(*CONFIGURATION + ("image_min_tokens", 8192)),
    put(*CONFIGURATION + ("image_max_tokens", 1024)),
    put(*CONFIGURATION + ("image_max_tokens", 16384)),
    put(*CONFIGURATION + ("cache_ram_mib", 0)),
    put(*CONFIGURATION + ("cache_ram_mib", 65536)),
    put(*CONFIGURATION + ("target_gpu_memory_mib", 1024)),
    put(*CONFIGURATION + ("target_gpu_memory_mib", 1048576)),
    put(*CONFIGURATION + ("target_gpu_memory_mib", None)),
    drop("sizing"),
    put("sizing", {}),
    put("sizing", "trained_context", 32768),    # the configured context
    put("sizing", "trained_context", 0),        # not known
    put("sizing", "kv_bytes_per_token", 0),
    put("sizing", "architecture", 7),           # the two names are data
    put("sizing", "kv_source", None),
    # Keys that the rules do not name.
    put("comment", ["ignored"]),
    put("source", "requested_revision", "main"),
    put(*FIRST + ("note", "ignored")),
    put("sizing", "note", -1),
])
def test_both_accept_a_document_at_the_edge_of_a_rule(change):
    document = change(copy.deepcopy(EXAMPLE))

    assert verdicts(document, EXAMPLE["model_name"]) == (None, None)


# ---------------------------------------------------------------------------
# The artifact: exactly {model_name}/model.json
# ---------------------------------------------------------------------------


def no_directory(device):
    return os.path.join(device.root, "absent")


def a_file_for_the_directory(device):
    path = os.path.join(device.root, "artifact")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("{}")
    return path


def a_file_beside_the_model(device):
    artifact = device.artifact()
    with open(os.path.join(artifact, "README.md"), "w",
              encoding="utf-8") as handle:
        handle.write("a file the artifact must not hold")
    return artifact


def another_model_beside_the_model(device):
    artifact = device.artifact()
    os.mkdir(os.path.join(artifact, "model-b"))
    shutil.copy(os.path.join(artifact, MODEL, "model.json"),
                os.path.join(artifact, "model-b", "model.json"))
    return artifact


def another_models_directory(device):
    return device.artifact(model_name="model-b")


def an_empty_directory(device):
    artifact = os.path.join(device.root, "artifact")
    os.mkdir(artifact)
    return artifact


def a_file_for_the_model(device):
    artifact = an_empty_directory(device)
    with open(os.path.join(artifact, MODEL), "w", encoding="utf-8") as handle:
        json.dump(repository_document(MODEL), handle)
    return artifact


def a_link_for_the_model(device):
    elsewhere = device.artifact(name="elsewhere")
    artifact = an_empty_directory(device)
    os.symlink(os.path.join(elsewhere, MODEL), os.path.join(artifact, MODEL))
    return artifact


def a_second_file_in_the_model(name):
    def build(device):
        artifact = device.artifact()
        with open(os.path.join(artifact, MODEL, name), "w",
                  encoding="utf-8") as handle:
            handle.write("{}")
        return artifact

    return build


def a_directory_in_the_model(device):
    artifact = device.artifact()
    os.mkdir(os.path.join(artifact, MODEL, "1"))
    return artifact


def no_model_json(device):
    artifact = an_empty_directory(device)
    os.mkdir(os.path.join(artifact, MODEL))
    return artifact


def a_link_for_model_json(device):
    elsewhere = device.artifact(name="elsewhere")
    artifact = no_model_json(device)
    os.symlink(os.path.join(elsewhere, MODEL, "model.json"),
               os.path.join(artifact, MODEL, "model.json"))
    return artifact


def a_directory_for_model_json(device):
    artifact = no_model_json(device)
    os.mkdir(os.path.join(artifact, MODEL, "model.json"))
    return artifact


@pytest.mark.parametrize("build, field", [
    (no_directory, "artifact"),
    (a_file_for_the_directory, "artifact"),
    (a_file_beside_the_model, "artifact"),
    (another_model_beside_the_model, "artifact"),
    (another_models_directory, "artifact"),
    (an_empty_directory, "artifact"),
    (a_file_for_the_model, "artifact"),
    (a_link_for_the_model, "artifact"),
    (a_second_file_in_the_model("config.pbtxt"), "artifact"),
    (a_second_file_in_the_model(".dda_stage_owner.json"), "artifact"),
    (a_second_file_in_the_model(".dda_explicit_unload"), "artifact"),
    (a_directory_in_the_model, "artifact"),
    (no_model_json, "model.json"),
    (a_link_for_model_json, "model.json"),
    (a_directory_for_model_json, "model.json"),
], ids=lambda value: getattr(value, "__name__", None))
def test_an_artifact_that_is_not_exactly_the_model_json_stages_nothing(
        device, caplog, build, field):
    artifact = build(device)
    server = device.serve(LOADING)
    before = tree(device.root)

    with pytest.raises(prep.RepositoryInvalid) as raised:
        prep.validate_artifact(artifact, MODEL)
    assert raised.value.field == field
    assert device.startup(artifact=artifact) == 1

    # Nothing is staged, not even the directory of the repositories, and
    # the runtime is not asked.
    assert tree(device.root) == before
    assert not os.path.exists(device.aws_dda)
    assert device.probes == [] and server.calls() == []
    [error] = lines(caplog, logging.ERROR)
    assert MODEL in error and "nothing is staged" in error
    assert "{0}: {1}".format(field, raised.value.reason) in error


@pytest.mark.parametrize("change, field", [
    (lambda document: document.update(schema_version=2), "schema_version"),
    (lambda document: document.update(engine="vllm"), "engine"),
    (lambda document: document["source"].update(
        huggingface_repo="org/../model-a"), "source.huggingface_repo"),
    (lambda document: document["source"]["files"][0].update(
        path="../model-a.gguf"), "source.files[0].path"),
    (lambda document: document["source"]["files"][0].update(
        path="/weights/model-a.gguf"), "source.files[0].path"),
    (lambda document: document["source"]["files"][0].update(
        path="dir\\model-a.gguf"), "source.files[0].path"),
    (lambda document: document["source"]["files"][0].update(
        path="model-a-00001-of-00003.gguf"), "source.files"),
    (lambda document: document["engine_configuration"].pop("cache_ram_mib"),
     "engine_configuration.cache_ram_mib"),
    (lambda document: document.update(model_name="model-b"), "model_name"),
])
def test_a_model_json_that_breaks_a_rule_stages_nothing(
        device, caplog, change, field):
    """The script holds no default: a setting that is missing is a broken
    rule, as it is for the runtime."""
    document = repository_document(MODEL)
    change(document)
    artifact = device.artifact(document=document)
    server = device.serve(LOADING)

    assert device.startup(artifact=artifact) == 1

    assert not os.path.exists(device.aws_dda)
    assert device.probes == [] and server.calls() == []
    [error] = lines(caplog, logging.ERROR)
    assert "nothing is staged: {0}: ".format(field) in error


def test_what_is_staged_is_what_was_validated(device, monkeypatch):
    """The artifact's file is read once. A file that changes after the
    validation does not reach the staged repository."""
    artifact = device.artifact()
    source = os.path.join(artifact, MODEL, "model.json")
    validated = read(source)
    stage_repository = prep.stage_repository

    def staging(*args, **kwargs):
        with open(source, "w", encoding="utf-8") as handle:
            handle.write("{\"engine\": \"another\"}")
        return stage_repository(*args, **kwargs)

    monkeypatch.setattr(prep, "stage_repository", staging)
    device.serve(LOADING)

    assert device.startup(artifact=artifact) == 0

    assert read(os.path.join(device.staged(), "model.json")) == validated


# ---------------------------------------------------------------------------
# The arguments
# ---------------------------------------------------------------------------


NO_NAME = "--model_name is required"
NO_MODEL_NAME = "--model_name must match "
NO_PATH = "--unarchived_repo_path is required"
#: What argparse refuses itself, with a line on the error stream.
UNPARSED = None


@pytest.mark.parametrize("arguments, problem", [
    ([], NO_NAME),
    (["--cleanup"], NO_NAME),
    (["--model_name", ""], NO_NAME),
    (["--cleanup", "--model_name", ""], NO_NAME),
    (["--model_name", MODEL], NO_PATH),
    (["--model_name", MODEL, "--unarchived_repo_path", ""], NO_PATH),
    # Names that are not model names. Each would leave the directory of
    # the repositories, or name something else in it.
    (["--cleanup", "--model_name", ".."], NO_MODEL_NAME),
    (["--cleanup", "--model_name", "."], NO_MODEL_NAME),
    (["--cleanup", "--model_name", "../" + MODEL], NO_MODEL_NAME),
    (["--cleanup", "--model_name", MODEL + "/../model-b"], NO_MODEL_NAME),
    (["--cleanup", "--model_name", "/" + MODEL], NO_MODEL_NAME),
    (["--cleanup", "--model_name", ".staging-model-b~abcdefgh"],
     NO_MODEL_NAME),
    (["--cleanup", "--model_name", "model a"], NO_MODEL_NAME),
    (["--cleanup", "--model_name", MODEL + "\n"], NO_MODEL_NAME),
    (["--cleanup", "--model_name", "m" * 129], NO_MODEL_NAME),
    (["--model_name", "../" + MODEL, "--unarchived_repo_path", "ARTIFACT"],
     NO_MODEL_NAME),
    (["--cleanup", "--model_name", MODEL, "--force"], UNPARSED),
    (["--cleanup", "--model_name"], UNPARSED),
    (["--cleanup", MODEL], UNPARSED),
])
def test_invalid_arguments_exit_1_and_change_nothing(
        device, caplog, capsys, arguments, problem):
    server = device.serve(LOADING)
    assert device.startup() == 0
    assert device.startup(model_name="model-b",
                          artifact=device.artifact("model-b", name="b")) == 0
    caplog.clear()
    del device.probes[:]
    calls = server.calls()
    before = tree(device.root)
    arguments = [os.path.join(device.root, "artifact")
                 if argument == "ARTIFACT" else argument
                 for argument in arguments]

    assert prep.main(arguments) == 1

    assert tree(device.root) == before
    assert device.probes == [] and server.calls() == calls
    if problem is UNPARSED:
        assert lines(caplog) == []
        assert "error: " in capsys.readouterr().err
    else:
        [error] = lines(caplog)
        assert error.startswith("Invalid arguments: " + problem)
        assert lines(caplog, logging.ERROR) == [error]


def test_the_help_exits_0(device, capsys):
    assert prep.main(["--help"]) == 0

    assert "--unarchived_repo_path" in capsys.readouterr().out
    assert device.probes == []


# ---------------------------------------------------------------------------
# The exit codes of a Startup
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("answer", [LOADING, READY])
def test_a_load_that_the_runtime_accepts_exits_0(device, caplog, answer):
    server = device.serve(answer)

    assert device.startup() == 0

    # One request, with no body, after one call of wait_for_server with
    # its defaults.
    [request] = server.requests
    assert (request.method, request.path) == ("POST", LOAD_PATH.format(MODEL))
    assert request.body == b""
    assert device.probes == [
        ((prep.LLAMACPP_RUNTIME_HOST, server.port, "LlamaCppLoadModel"), {})]
    assert device.script_time.sleeps == []
    assert device.probe_time.sleeps == []
    [classified] = [line for line in lines(caplog) if "LOAD_" in line]
    assert [classified] == [line for line in lines(caplog, logging.INFO)
                            if "LOAD_" in line]
    assert "LOAD_OK" in classified and MODEL in classified
    assert "HTTP {0}, state {1}".format(
        answer.status, answer.body["state"]) in classified
    assert lines(caplog, logging.ERROR) == []
    assert lines(caplog, logging.WARNING) == []
    assert os.path.isfile(os.path.join(device.staged(), "model.json"))


def test_a_load_that_the_runtime_rejects_exits_0_with_the_reason(
        device, caplog):
    reason = ("repository-invalid: source.revision: must be a commit id of "
              "40 lower-case hexadecimal digits, not 'main'")
    server = device.serve(
        Json({"name": MODEL, "state": "FAILED", "reason": reason}, 409))

    assert device.startup() == 0

    # The answer is final: one request and no wait.
    assert server.calls() == [("POST", LOAD_PATH.format(MODEL))]
    assert device.script_time.sleeps == []
    rejected, explained = lines(caplog, logging.ERROR)
    assert rejected == (
        "LlamaCppLoadModel: LOAD_HTTP_ERROR: the Control_Server rejected the "
        "load of model model-a with HTTP 409: " + reason)
    assert "exiting 0" in explained and MODEL in explained
    # The repository stays staged.
    assert os.path.isfile(os.path.join(device.staged(), "model.json"))


@pytest.mark.parametrize("answer, shown", [
    (Json({"name": MODEL, "state": "UNKNOWN"}, 409),
     "the answer gives no reason; its body is "
     "{\"name\": \"model-a\", \"state\": \"UNKNOWN\"}"),
    (Json({"name": MODEL, "state": "FAILED", "reason": ""}, 409),
     "the answer gives no reason; its body is "),
    (Json({"name": MODEL, "state": "FAILED", "reason": ["a", "list"]}, 409),
     "the answer gives no reason; its body is "),
    (Json({"detail": "the model name must match the pattern"}, 422),
     "{\"detail\": \"the model name must match the pattern\"}"),
    (Json({"detail": "Not Found"}, 404), "{\"detail\": \"Not Found\"}"),
    (Raw(b"Internal Server Error", 500, "text/plain"),
     "its body is Internal Server Error"),
    (Raw(b"[1, 2]", 503), "its body is [1, 2]"),
    (Raw(b"", 503), "the answer has no body"),
    (Raw(b"", 204), "the answer has no body"),
    (Json({"name": MODEL, "state": "LOADING"}, 201), "its body is "),
])
def test_any_other_answer_is_a_rejection_and_exits_0(
        device, caplog, answer, shown):
    """An answer is data: its reason is used when it is a text, and the
    start of its body otherwise."""
    server = device.serve(answer)

    assert device.startup() == 0

    assert server.calls() == [("POST", LOAD_PATH.format(MODEL))]
    assert device.script_time.sleeps == []
    rejected = lines(caplog, logging.ERROR)[0]
    assert rejected.startswith(
        "LlamaCppLoadModel: LOAD_HTTP_ERROR: the Control_Server rejected the "
        "load of model model-a with HTTP {0}: ".format(answer.status))
    assert shown in rejected


def test_a_long_reason_is_cut(device, caplog):
    device.serve(Json({"reason": "preflight-refused: " + "x" * 5000}, 409))

    assert device.startup() == 0

    rejected = lines(caplog, logging.ERROR)[0]
    assert "preflight-refused: xxx" in rejected
    assert rejected.endswith("x...") and len(rejected) < 2200


def test_a_closed_port_is_unreachable_and_exits_1(device, caplog):
    port = prep.LLAMACPP_RUNTIME_PORT

    assert device.startup() == 1

    # wait_for_server is called once, with its defaults: five probes, with
    # 45 s of waits between them.
    assert device.probes == [
        ((prep.LLAMACPP_RUNTIME_HOST, port, "LlamaCppLoadModel"), {})]
    assert device.probe_time.sleeps == [3, 6, 12, 24]
    assert device.script_time.sleeps == []
    unreachable, cause = lines(caplog, logging.ERROR)
    assert "LOAD_UNREACHABLE" in unreachable and MODEL in unreachable
    assert "127.0.0.1:{0}".format(port) in unreachable
    assert "Likely cause" in cause and "Exiting 1" in cause
    # The repository stays staged, for the backend's reload.
    assert os.path.isfile(os.path.join(device.staged(), "model.json"))


def test_six_attempts_without_an_answer_are_unreachable_and_exit_1(
        device, caplog):
    server = device.serve(Close())

    assert device.startup() == 1

    assert server.calls() == [("POST", LOAD_PATH.format(MODEL))] * 6
    assert device.script_time.sleeps == [3, 6, 12, 24, 48]
    assert device.script_time.sleeps == list(prep.LOAD_RETRY_BACKOFF_SECONDS)
    # The port is probed before each attempt, and is open each time.
    assert device.probes == [
        ((prep.LLAMACPP_RUNTIME_HOST, server.port, "LlamaCppLoadModel"), {})
    ] * 6
    assert device.probe_time.sleeps == []
    errors = lines(caplog, logging.ERROR)
    assert len([line for line in errors
                if "ended without an HTTP answer: " in line]) == 6
    assert len([line for line in errors if "LOAD_UNREACHABLE" in line]) == 1
    assert "all 6 load requests" in errors[-2]
    assert "Exiting 1" in errors[-1]
    assert os.path.isfile(os.path.join(device.staged(), "model.json"))


@pytest.mark.parametrize("answer, code, classification", [
    (LOADING, 0, "LOAD_OK"),
    (Json({"name": MODEL, "state": "FAILED",
           "reason": "repository-invalid: engine: must be \"llamacpp\""},
          409), 0, "LOAD_HTTP_ERROR"),
])
def test_an_answer_after_attempts_without_one_is_final(
        device, caplog, answer, code, classification):
    server = device.serve(Close(), Close(), answer)

    assert device.startup() == code

    assert len(server.calls()) == 3
    assert device.script_time.sleeps == [3, 6]
    assert len(device.probes) == 3
    assert len([line for line in lines(caplog) if classification in line]) == 1
    assert not [line for line in lines(caplog) if "LOAD_UNREACHABLE" in line]


def test_a_port_that_closes_between_two_attempts_is_unreachable(
        device, caplog):
    server = device.serve(Close())
    # The backend goes away while the script waits for its second attempt.
    device.script_time.on_sleep = server.stop

    assert device.startup() == 1

    assert len(server.calls()) == 1
    assert device.script_time.sleeps == [3]
    assert len(device.probes) == 2
    assert device.probe_time.sleeps == [3, 6, 12, 24]
    assert len([line for line in lines(caplog, logging.ERROR)
                if "LOAD_UNREACHABLE" in line]) == 1


def test_each_request_has_the_limit_of_its_constant(device, monkeypatch):
    posted = []
    post = prep.post_to_runtime

    def recording(url, **options):
        posted.append((url, options))
        return post(url, **options)

    monkeypatch.setattr(prep, "post_to_runtime", recording)
    server = device.serve(LOADING, UNLOADED)

    assert device.startup() == 0
    assert device.cleanup() == 0

    base = "http://127.0.0.1:{0}".format(server.port)
    assert posted == [
        (base + LOAD_PATH.format(MODEL),
         {"timeout": prep.LOAD_REQUEST_TIMEOUT_SECONDS}),
        (base + UNLOAD_PATH.format(MODEL),
         {"timeout": prep.UNLOAD_REQUEST_TIMEOUT_SECONDS})]


# ---------------------------------------------------------------------------
# The requests under proxy variables
# ---------------------------------------------------------------------------

#: The variables that name a proxy by its URL.
URL_VARIABLES = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy",
                 "ALL_PROXY", "all_proxy")


def nucleus_variables(monkeypatch, proxy):
    """What a Greengrass nucleus with a network proxy gives a component's
    lifecycle step: the proxy's URL in the six variables, and ``localhost``
    as the one exempt address when its ``noProxyAddresses`` has no entry
    (``docs/multi-runtime-inference.md``, section 23.5)."""
    for name in URL_VARIABLES:
        monkeypatch.setenv(name, proxy.base_url)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "localhost")


def variables_from_elsewhere(monkeypatch, proxy):
    """Proxy variables that do not come from a nucleus: those for HTTP and
    HTTPS alone, and no exemption."""
    for name in URL_VARIABLES[:4]:
        monkeypatch.setenv(name, proxy.base_url)
    for name in URL_VARIABLES[4:] + ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)


VARIABLE_SETS = (nucleus_variables, variables_from_elsewhere)


@pytest.fixture
def proxy(device):
    """A stand-in for the proxy on a loopback port of its own. It answers
    every request with 503 and records it."""
    server = FakeControlServer(Raw(b"stand-in proxy", 503, "text/plain"))
    device.servers.append(server)
    return server


@pytest.mark.parametrize("variables", VARIABLE_SETS)
def test_the_load_and_the_unload_arrive_at_the_control_server(
        device, proxy, monkeypatch, variables):
    variables(monkeypatch, proxy)
    server = device.serve(LOADING, UNLOADED)

    assert device.startup() == 0
    assert device.cleanup() == 0

    assert server.calls() == [("POST", LOAD_PATH.format(MODEL)),
                              ("POST", UNLOAD_PATH.format(MODEL))]
    assert proxy.calls() == []


@pytest.mark.parametrize("variables", VARIABLE_SETS)
def test_a_plain_request_under_these_variables_goes_to_the_proxy(
        device, proxy, monkeypatch, variables):
    """The control of the test above: ``requests.post`` follows the
    variables, so that test tells a request that follows them from one
    that does not."""
    variables(monkeypatch, proxy)
    server = device.serve(LOADING)
    url = server.base_url + LOAD_PATH.format(MODEL)

    assert requests.post(url, timeout=10).status_code == 503

    assert proxy.calls() == [("POST", url)]
    assert server.calls() == []


# ---------------------------------------------------------------------------
# The staging
# ---------------------------------------------------------------------------


def test_a_startup_stages_the_validated_file_and_the_owner_marker(
        device, caplog):
    artifact = device.artifact()
    source = read(os.path.join(artifact, MODEL, "model.json"))
    before = tree(artifact)
    device.serve(LOADING)
    assert not os.path.exists(device.aws_dda)

    assert device.startup(artifact=artifact) == 0

    # The script made the directory of the repositories, and left no
    # temporary directory in it.
    assert device.entries() == [MODEL]
    assert sorted(os.listdir(device.staged())) == [
        ".dda_stage_owner.json", "model.json"]
    assert read(os.path.join(device.staged(), "model.json")) == source
    marker = device.owner()
    assert sorted(marker) == [
        "component_name", "marker_version", "model_name",
        "source_unarchived_path", "staged_at"]
    assert marker["component_name"] == COMPONENT
    assert marker["model_name"] == MODEL
    assert marker["source_unarchived_path"] == artifact
    assert marker["marker_version"] == 1
    datetime.datetime.strptime(marker["staged_at"], "%Y-%m-%dT%H:%M:%S.%fZ")
    # The runtime accepts what the script staged, and the artifact is as
    # it was.
    assert repository.parse_repository(device.staged()).model_name == MODEL
    assert tree(artifact) == before
    assert "Staged llama.cpp model model-a at " + device.staged() in lines(
        caplog, logging.INFO)


def test_the_temporary_directory_of_a_startup_is_no_repository(
        device, monkeypatch):
    """While a Startup stages, the directory of the repositories holds its
    temporary directory, whose name is no model name: the runtime lists
    no repository for it."""
    seen = []
    write_owner_marker = prep.write_owner_marker

    def recording(staged_dir, *args):
        seen.append((device.entries(), staged_dir))
        return write_owner_marker(staged_dir, *args)

    monkeypatch.setattr(prep, "write_owner_marker", recording)
    device.serve(LOADING)

    assert device.startup() == 0

    [([entry], staged_dir)] = seen
    assert entry.startswith(".staging-model-a~")
    assert re.fullmatch(constants.MODEL_NAME_PATTERN, entry) is None
    assert staged_dir == os.path.join(device.model_dir, entry, MODEL)
    assert device.entries() == [MODEL]


def test_a_startup_replaces_what_an_earlier_one_staged(device):
    device.serve(READY)
    assert device.startup() == 0
    # What the runtime and an operator can have left in the directory.
    for name in (".dda_explicit_unload", "notes.txt"):
        with open(os.path.join(device.staged(), name), "w",
                  encoding="utf-8") as handle:
            handle.write("left by an earlier run")
    document = repository_document(MODEL, ctx_size=8192)
    artifact = device.artifact(document=document, name="newer")

    assert device.startup(artifact=artifact) == 0

    assert device.entries() == [MODEL]
    assert sorted(os.listdir(device.staged())) == [
        ".dda_stage_owner.json", "model.json"]
    assert json.loads(read(os.path.join(device.staged(), "model.json"))) == (
        document)
    assert device.owner()["source_unarchived_path"] == artifact


def test_a_startup_follows_no_link_under_the_models_name(device):
    """Whatever has the model's name in the directory is replaced, and a
    symbolic link there is not followed."""
    outside = os.path.join(device.root, "outside")
    os.mkdir(outside)
    with open(os.path.join(outside, "kept.txt"), "w",
              encoding="utf-8") as handle:
        handle.write("not the script's")
    os.makedirs(device.model_dir)
    os.symlink(outside, device.staged())
    before = tree(outside)
    device.serve(LOADING)

    assert device.startup() == 0

    assert not os.path.islink(device.staged())
    assert sorted(os.listdir(device.staged())) == [
        ".dda_stage_owner.json", "model.json"]
    assert tree(outside) == before
    assert device.entries() == [MODEL]


def test_a_staging_that_fails_exits_1_and_requests_no_load(device, caplog):
    # A file where the directory of the repositories would be.
    os.makedirs(os.path.dirname(device.model_dir))
    with open(device.model_dir, "w", encoding="utf-8") as handle:
        handle.write("not a directory")
    server = device.serve(LOADING)

    assert device.startup() == 1

    assert os.path.isfile(device.model_dir)
    assert device.probes == [] and server.calls() == []
    [error] = lines(caplog, logging.ERROR)
    assert "could not be staged in " + device.model_dir in error


def test_a_rename_that_fails_leaves_nothing_staged(
        device, monkeypatch, caplog):
    server = device.serve(LOADING)
    assert device.startup() == 0
    del device.probes[:]
    calls = server.calls()
    caplog.clear()
    rename = os.rename

    def failing(source, target):
        if target == device.staged():
            raise OSError(errno.EIO, "Input/output error", target)
        return rename(source, target)

    monkeypatch.setattr(prep.os, "rename", failing)

    assert device.startup() == 1

    # The repository of the earlier Startup went with the temporary
    # directory: nothing is staged, and nothing is requested.
    assert device.entries() == []
    assert device.probes == [] and server.calls() == calls
    [error] = lines(caplog, logging.ERROR)
    assert "could not be staged" in error and "Input/output error" in error


# ---------------------------------------------------------------------------
# Two components with one model name: the owner
# ---------------------------------------------------------------------------


def test_another_component_may_stage_the_name_with_a_warning(device, caplog):
    device.serve(LOADING)
    assert device.startup(component=COMPONENT) == 0
    assert lines(caplog, logging.WARNING) == []

    assert device.startup(component=OTHER_COMPONENT) == 0

    [warning] = lines(caplog, logging.WARNING)
    assert warning.startswith(
        "Component {0} stages llama.cpp model model-a, which component {1} "
        "staged before.".format(OTHER_COMPONENT, COMPONENT))
    assert device.staged() in warning
    # The newest deployment owns the name.
    assert device.owner()["component_name"] == OTHER_COMPONENT


def test_the_owner_stages_again_without_a_warning(device, caplog):
    device.serve(LOADING)

    assert device.startup() == 0
    assert device.startup() == 0

    assert lines(caplog, logging.WARNING) == []
    assert device.owner()["component_name"] == COMPONENT


def test_a_cleanup_by_another_component_removes_nothing_and_exits_0(
        device, caplog):
    server = device.serve(LOADING, UNLOADED)
    assert device.startup(component=COMPONENT) == 0
    os.mkdir(os.path.join(device.model_dir, ".staging-model-a~leftover"))
    del device.probes[:]
    before = tree(device.model_dir)

    assert device.cleanup(component=OTHER_COMPONENT) == 0

    # Neither the unload nor the removal: the model of the owner stays
    # loaded and staged.
    assert tree(device.model_dir) == before
    assert device.probes == []
    assert server.calls() == [("POST", LOAD_PATH.format(MODEL))]
    [warning] = lines(caplog, logging.WARNING)
    assert warning.startswith(
        "Refusing the cleanup of llama.cpp model model-a: component {0} "
        "staged it, and the cleanup was requested by component {1}.".format(
            COMPONENT, OTHER_COMPONENT))
    assert lines(caplog, logging.ERROR) == []

    # The owner's cleanup does both.
    assert device.cleanup(component=COMPONENT) == 0
    assert device.entries() == []
    assert server.calls()[-1] == ("POST", UNLOAD_PATH.format(MODEL))


@pytest.mark.parametrize("staged_by, cleaned_by", [
    (COMPONENT, None),       # a cleanup that names no component
    (COMPONENT, ""),
    (None, OTHER_COMPONENT),  # a repository that records no owner
    ("", OTHER_COMPONENT),
    (None, None),
])
def test_without_a_component_name_no_owner_is_recorded_or_checked(
        device, caplog, staged_by, cleaned_by):
    server = device.serve(LOADING, UNLOADED)
    assert device.startup(component=staged_by) == 0
    assert os.path.exists(os.path.join(
        device.staged(), prep.OWNER_MARKER_NAME)) is bool(staged_by)

    assert device.cleanup(component=cleaned_by) == 0

    assert device.entries() == []
    assert server.calls()[-1] == ("POST", UNLOAD_PATH.format(MODEL))
    assert lines(caplog, logging.WARNING) == []


@pytest.mark.parametrize("content, warned", [
    (b"{", True),                                  # not JSON
    (b"\xff\xfe\x00", True),                       # not text
    (b"[\"" + COMPONENT.encode() + b"\"]", True),  # not an object
    (b"{\"component_name\": 5}", False),           # names no component
    (b"{}", False),
])
def test_a_marker_that_names_no_owner_blocks_nothing(
        device, caplog, content, warned):
    """Both guards fail open: a marker that cannot be read counts as
    none."""
    server = device.serve(LOADING, UNLOADED)
    assert device.startup(component=COMPONENT) == 0
    marker = os.path.join(device.staged(), prep.OWNER_MARKER_NAME)
    with open(marker, "wb") as handle:
        handle.write(content)

    assert device.startup(component=OTHER_COMPONENT) == 0
    with open(marker, "wb") as handle:
        handle.write(content)
    assert device.cleanup(component=COMPONENT) == 0

    assert device.entries() == []
    assert server.calls()[-1] == ("POST", UNLOAD_PATH.format(MODEL))
    warnings = lines(caplog, logging.WARNING)
    assert len(warnings) == (2 if warned else 0)
    assert all("counts as one without an owner" in line for line in warnings)


# ---------------------------------------------------------------------------
# Two components with one model name: the lock
# ---------------------------------------------------------------------------


def lock_state(model_name=MODEL):
    """Whether another process could take the model's lock now: ``free``
    or ``held``."""
    with open(prep.stage_lock_path(model_name), "a+") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            assert error.errno in (errno.EACCES, errno.EAGAIN)
            return "held"
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return "free"


class OtherProcess:
    """Holds the model's lock as another process would, on a descriptor of
    its own."""

    def __init__(self, model_name=MODEL):
        path = prep.stage_lock_path(model_name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._handle = open(path, "a+")
        fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def release(self):
        if self._handle is not None:
            self._handle.close()
            self._handle = None


def test_the_lock_file_is_beside_the_directory_of_the_repositories(device):
    device.serve(LOADING, UNLOADED)
    path = prep.stage_lock_path(MODEL)

    assert path == device.model_dir + ".locks/model-a.lock"
    assert device.startup() == 0
    assert os.path.isfile(path)
    assert device.cleanup() == 0

    # The lock file outlives the staged directory, and the runtime never
    # lists it.
    assert os.path.isfile(path)
    assert device.entries() == []
    assert sorted(os.listdir(os.path.dirname(device.model_dir))) == [
        "llamacpp_model_repo", "llamacpp_model_repo.locks"]


def test_the_staging_and_the_cleanup_hold_the_lock_and_the_load_does_not(
        device, monkeypatch):
    seen = []

    def observed(name):
        function = getattr(prep, name)

        def wrapper(*args, **kwargs):
            seen.append((name, lock_state()))
            return function(*args, **kwargs)

        monkeypatch.setattr(prep, name, wrapper)

    for name in ("stage_repository", "request_load", "request_unload",
                 "_remove"):
        observed(name)
    device.serve(LOADING, UNLOADED)

    assert device.startup() == 0
    assert device.cleanup() == 0

    # The load request can take as long as its limit, and must not keep
    # another component's cleanup waiting.
    assert seen == [
        ("stage_repository", "held"), ("request_load", "free"),
        ("request_unload", "held"), ("_remove", "held")]
    assert lock_state() == "free"


def test_a_startup_waits_for_the_lock_of_another_process(device, caplog):
    other = OtherProcess()
    staged_while_held = []

    def after_three_polls():
        staged_while_held.append(os.path.exists(device.staged()))
        if len(device.script_time.sleeps) == 3:
            other.release()

    device.script_time.on_sleep = after_three_polls
    device.serve(LOADING)

    assert device.startup() == 0

    assert device.script_time.sleeps == [prep.STAGE_LOCK_POLL_SECONDS] * 3
    assert staged_while_held == [False, False, False]
    assert os.path.isdir(device.staged())
    assert lines(caplog, logging.WARNING) == []


@pytest.mark.parametrize("path", ["startup", "cleanup"])
def test_a_lock_that_stays_held_stops_neither_path(device, caplog, path):
    server = device.serve(LOADING, UNLOADED)
    if path == "cleanup":
        assert device.startup() == 0
    other = OtherProcess()
    try:
        assert getattr(device, path)() == 0
    finally:
        other.release()

    # It waited for the limit, in polls, and went on without the lock.
    waited = device.script_time.sleeps
    assert set(waited) == {prep.STAGE_LOCK_POLL_SECONDS}
    assert sum(waited) == pytest.approx(
        prep.STAGE_LOCK_TIMEOUT_SECONDS, abs=2 * prep.STAGE_LOCK_POLL_SECONDS)
    [warning] = lines(caplog, logging.WARNING)
    assert warning == (
        "The lock of llama.cpp model model-a was still held by another "
        "process after 120 s; going on without it")
    if path == "startup":
        assert os.path.isdir(device.staged())
    else:
        assert device.entries() == []
        assert server.calls()[-1] == ("POST", UNLOAD_PATH.format(MODEL))


def test_a_lock_file_that_cannot_be_made_stops_no_startup(device, caplog):
    os.makedirs(os.path.dirname(device.model_dir))
    with open(device.model_dir + ".locks", "w", encoding="utf-8") as handle:
        handle.write("a file where the lock directory would be")
    device.serve(LOADING)

    assert device.startup() == 0

    assert os.path.isdir(device.staged())
    [warning] = lines(caplog, logging.WARNING)
    assert warning.startswith(
        "The lock of llama.cpp model model-a is not available (")
    assert "going on without it" in warning


def test_the_locks_of_two_models_are_two_files(device):
    other = OtherProcess("model-b")
    device.serve(LOADING)
    try:
        assert device.startup() == 0
    finally:
        other.release()

    # No wait: the lock of another model is another lock.
    assert device.script_time.sleeps == []
    assert prep.stage_lock_path("model-b") != prep.stage_lock_path(MODEL)


# ---------------------------------------------------------------------------
# The cleanup
# ---------------------------------------------------------------------------


def staged_device(device):
    """A device with the model staged by a Startup, and its
    Control_Server."""
    server = device.serve(LOADING)
    assert device.startup() == 0
    del device.probes[:]
    return server


def test_a_cleanup_unloads_the_model_and_removes_its_repository(
        device, caplog):
    server = staged_device(device)
    server.answers = [UNLOADED]
    caplog.clear()

    assert device.cleanup() == 0

    # One request with no body, after one call of wait_for_server with its
    # defaults.
    load, unload = server.requests
    assert (unload.method, unload.path) == (
        "POST", UNLOAD_PATH.format(MODEL))
    assert unload.body == b""
    assert device.probes == [
        ((prep.LLAMACPP_RUNTIME_HOST, server.port, "LlamaCppUnloadModel"),
         {})]
    assert device.entries() == []
    assert lines(caplog, logging.ERROR) == []
    assert lines(caplog, logging.WARNING) == []
    assert "Removed the staged repository " + device.staged() in lines(caplog)


@pytest.mark.parametrize("answer, parts", [
    (Json({"name": MODEL, "state": "UNLOADED", "reason": STOP_FAILED}, 500),
     ["answered the unload of model model-a with HTTP 500: " + STOP_FAILED]),
    (Json({"detail": "Not Found"}, 404),
     ["answered the unload of model model-a with HTTP 404: ",
      "{\"detail\": \"Not Found\"}"]),
    (Json({"name": MODEL, "unloaded": False}, 409),
     ["answered the unload of model model-a with HTTP 409: "]),
    (Raw(b"", 503),
     ["answered the unload of model model-a with HTTP 503: the answer has "
      "no body"]),
    (Json({"name": MODEL, "unloaded": True}, 200, hold=Hold()),
     ["the unload of model model-a was not answered within 0.2 s: "]),
    (Close(),
     ["the unload request for model model-a ended without an HTTP answer: "]),
])
def test_the_repository_is_removed_whatever_the_unload_is_answered(
        device, caplog, monkeypatch, answer, parts):
    """Requirement 6.9: an unload that is answered with an error, the one
    of an engine that did not exit among them, or is not answered at all,
    is logged, and the staged repository is removed all the same."""
    monkeypatch.setattr(prep, "UNLOAD_REQUEST_TIMEOUT_SECONDS", 0.2)
    server = staged_device(device)
    server.answers = [answer]
    caplog.clear()

    assert device.cleanup() == 0

    assert server.calls() == [("POST", LOAD_PATH.format(MODEL)),
                              ("POST", UNLOAD_PATH.format(MODEL))]
    assert len(device.probes) == 1
    assert device.entries() == []
    [error] = lines(caplog, logging.ERROR)
    assert error.startswith("LlamaCppUnloadModel: ")
    for part in parts:
        assert part in error
    assert "Removed the staged repository " + device.staged() in lines(caplog)


def test_the_repository_is_removed_when_the_port_is_closed(device, caplog):
    server = staged_device(device)
    server.stop()
    caplog.clear()

    assert device.cleanup() == 0

    # wait_for_server is called once, with its defaults: five probes, with
    # 45 s of waits between them. No unload is requested.
    assert device.probes == [
        ((prep.LLAMACPP_RUNTIME_HOST, server.port, "LlamaCppUnloadModel"),
         {})]
    assert device.probe_time.sleeps == [3, 6, 12, 24]
    assert server.calls() == [("POST", LOAD_PATH.format(MODEL))]
    assert device.entries() == []
    [error] = lines(caplog, logging.ERROR)
    assert error == (
        "LlamaCppUnloadModel: the Control_Server of the llama.cpp runtime "
        "at 127.0.0.1:{0} is not reachable; the unload of model model-a was "
        "not requested".format(server.port))


def test_a_cleanup_of_a_name_that_is_not_staged_asks_for_the_unload(device):
    server = device.serve(UNLOADED)

    assert device.cleanup() == 0

    assert server.calls() == [("POST", UNLOAD_PATH.format(MODEL))]
    assert not os.path.exists(device.model_dir)


def test_a_cleanup_removes_the_temporary_directories_of_its_model_alone(
        device):
    """A Startup that was interrupted leaves its temporary directory. The
    cleanup of ``model-a`` removes those of ``model-a``, and none of a
    model whose name begins with ``model-a``."""
    server = staged_device(device)
    server.answers = [LOADING, UNLOADED]
    assert device.startup(model_name="model-a-b", artifact=device.artifact(
        "model-a-b", name="b")) == 0
    for name in (".staging-model-a~abcd1234", ".staging-model-a~",
                 ".staging-model-a-b~abcd1234", ".staging-model-ab~abcd1234",
                 ".staging-model-a.b~abcd1234", ".staging-model~abcd1234"):
        os.makedirs(os.path.join(device.model_dir, name, "model-a"))

    assert device.cleanup() == 0

    assert device.entries() == [
        ".staging-model-a-b~abcd1234", ".staging-model-a.b~abcd1234",
        ".staging-model-ab~abcd1234", ".staging-model~abcd1234", "model-a-b"]


def test_a_cleanup_follows_no_link_under_the_models_name(device):
    """Whatever has the model's name in the directory is removed. A
    symbolic link there is removed and not followed."""
    outside = os.path.join(device.root, "outside")
    os.mkdir(outside)
    with open(os.path.join(outside, "kept.txt"), "w",
              encoding="utf-8") as handle:
        handle.write("not the script's")
    os.makedirs(device.model_dir)
    os.symlink(outside, device.staged())
    before = tree(outside)
    server = device.serve(UNLOADED)

    assert device.cleanup() == 0

    assert server.calls() == [("POST", UNLOAD_PATH.format(MODEL))]
    assert device.entries() == []
    assert tree(outside) == before and os.path.isdir(outside)


def test_a_cleanup_that_fails_itself_exits_1(device, caplog, monkeypatch):
    server = staged_device(device)
    server.answers = [UNLOADED]
    caplog.clear()

    def refuse(path):
        raise PermissionError(errno.EACCES, "Permission denied", path)

    monkeypatch.setattr(prep, "_remove", refuse)

    assert device.cleanup() == 1

    assert server.calls()[-1] == ("POST", UNLOAD_PATH.format(MODEL))
    [error] = lines(caplog, logging.ERROR)
    assert error.startswith("The cleanup of llama.cpp model model-a failed: ")
    assert "Permission denied" in error


def test_an_unload_request_that_raises_still_removes_the_repository(
        device, caplog, monkeypatch):
    staged_device(device)
    caplog.clear()

    def raising(model_name):
        raise RuntimeError("the request could not be made")

    monkeypatch.setattr(prep, "request_unload", raising)

    assert device.cleanup() == 1

    assert device.entries() == []
    [error] = lines(caplog, logging.ERROR)
    assert "the request could not be made" in error


def test_neither_path_touches_the_weights_store(device):
    """The component carries no weights, and removing it leaves the
    model's files where the runtime keeps them."""
    document = repository_document(MODEL)
    weights_dir = os.path.join(device.aws_dda, "llamacpp", "weights")
    directory = write_weights(weights_dir, document)
    for name, content in (("model-a.gguf.dda-verified.json", b"{}"),
                          ("mmproj-model-a.gguf.part", b"\0\0\0")):
        with open(os.path.join(directory, name), "wb") as handle:
            handle.write(content)
    before = tree(os.path.join(device.aws_dda, "llamacpp"))
    server = device.serve(LOADING, READY, UNLOADED)
    artifact = device.artifact(document=document)

    assert device.startup(artifact=artifact) == 0
    assert device.startup(artifact=artifact) == 0
    assert device.cleanup() == 0

    assert len(server.calls()) == 3
    assert tree(os.path.join(device.aws_dda, "llamacpp")) == before
    # All the script wrote is below the directory of the repositories and
    # the directory of its locks.
    assert sorted(os.listdir(device.aws_dda)) == ["dda_triton", "llamacpp"]
    assert sorted(os.listdir(os.path.join(device.aws_dda, "dda_triton"))) == [
        "llamacpp_model_repo", "llamacpp_model_repo.locks"]


# ---------------------------------------------------------------------------
# The script with the real runtime
# ---------------------------------------------------------------------------


@pytest.fixture
def runtime(tmp_path, device, monkeypatch):
    """The real manager on the fakes behind its real Control_Server, with
    the script pointed at both."""
    runtime = RuntimeHarness(tmp_path / "runtime")
    server = ControlServer(runtime.manager, port=free_port_range(1)[0])
    server.start()
    monkeypatch.setattr(prep, "LLAMACPP_MODEL_DIR", runtime.model_dir)
    monkeypatch.setattr(prep, "LLAMACPP_RUNTIME_PORT", server.port)
    yield runtime
    server.stop()
    runtime.close()


def test_a_startup_and_a_cleanup_against_the_runtime(device, runtime, caplog):
    document = repository_document(MODEL)
    write_weights(runtime.weights_dir, document)
    artifact = device.artifact(document=document)

    # The Startup: the runtime answers 202 at once and loads the model.
    assert device.startup(artifact=artifact) == 0
    assert runtime.wait_for_state(MODEL, "READY")
    child = runtime.child(MODEL)
    weights = tree(runtime.weights_dir)

    # A second Startup stages again and is answered 200: the model is
    # READY, and its engine stays.
    assert device.startup(artifact=artifact) == 0
    assert runtime.state(MODEL) == "READY"
    assert runtime.child(MODEL) is child and child.returncode is None
    assert [line for line in lines(caplog) if "LOAD_OK" in line] == [
        "LlamaCppLoadModel: LOAD_OK: the Control_Server accepted the load "
        "of model model-a (HTTP 202, state LOADING)",
        "LlamaCppLoadModel: LOAD_OK: the Control_Server accepted the load "
        "of model model-a (HTTP 200, state READY)"]

    # The cleanup: the engine is stopped, the repository is gone, and the
    # model's files stay in the weights store.
    assert device.cleanup() == 0
    assert child.received(signal.SIGTERM) and child.returncode is not None
    assert runtime.state(MODEL) == "UNKNOWN"
    assert os.listdir(runtime.model_dir) == []
    assert tree(runtime.weights_dir) == weights
    assert lines(caplog, logging.ERROR) == []
    assert runtime.weights_source.requests == []


def test_a_cleanup_of_a_staged_model_that_is_not_loaded(device, runtime):
    """What a model component's Shutdown meets after a LocalServer
    restart: the new backend has loaded nothing yet. The unload of the
    staged name answers 200, and the repository is removed, so the backend
    loads nothing that the component is about to stage again."""
    runtime.stage(MODEL)
    assert runtime.state(MODEL) == "STAGED"

    assert device.cleanup(component=None) == 0

    assert runtime.state(MODEL) == "UNKNOWN"
    assert os.listdir(runtime.model_dir) == []
    assert runtime.popen.children == []


def test_the_runtime_rejects_what_the_script_would_not_stage(device, runtime):
    """The two validators guard the same door: a repository that is put
    into place without the script is refused by the runtime with the
    field the script names."""
    document = repository_document(MODEL)
    document["source"]["files"][0]["path"] = "model-a-00001-of-00003.gguf"
    artifact = device.artifact(document=document)
    with pytest.raises(prep.RepositoryInvalid) as raised:
        prep.validate_artifact(artifact, MODEL)
    runtime.stage(MODEL, document=document, weights=False)

    status = runtime.manager.request_load(MODEL)

    assert status.state.value == "FAILED"
    assert status.reason == "repository-invalid: {0}".format(raised.value)
