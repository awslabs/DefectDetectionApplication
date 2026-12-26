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
"""The model preparation script of a llama.cpp model component
(llamacpp-engine-support).

The LocalServer seeds this file to ``/aws_dda`` on an image that has the
llama.cpp engine. A model component's recipe runs it there as root, with
the host's ``python3``:

    Startup:  python3 /aws_dda/llamacpp_model_prep.py
                  --unarchived_repo_path {artifacts:decompressedPath}/{repo}/
                  --model_name {name} --component_name {component}
    Shutdown: python3 /aws_dda/llamacpp_model_prep.py --cleanup
                  --model_name {name} --component_name {component}

So it keeps to Python 3.8 syntax and imports the standard library,
``requests`` and ``dda_triton.model_autostart_utils``, which is what
``vllm_model_prep.py`` imports. It imports nothing of the backend's
``llamacpp_runtime`` package, which the host does not have. What the two
share is written out here: the directory of the staged repositories, the
Control_Server's address, the name of the owner marker and the rules of
``model.json``. ``test/backend-test/llamacpp_runtime/test_model_prep.py``
holds each of them equal to the runtime's.

**Startup**

1. Validate the unarchived artifact. It holds exactly
   ``{model_name}/model.json``, and the file keeps the rules of the
   runtime's parser (``llamacpp_runtime.repository``). The rules are
   checked in the parser's order, so both name the same first violated
   field. As the parser, the script holds no default: a setting that is
   missing breaks a rule.
2. Stage the repository as ``{LLAMACPP_MODEL_DIR}/{model_name}``: write the
   validated ``model.json`` and the owner marker into a temporary sibling
   directory and rename that, under the model's lock. The script makes
   ``LLAMACPP_MODEL_DIR`` when it is absent.
3. Ask the runtime's Control_Server for the load:
   ``POST http://127.0.0.1:8902/v2/repository/models/{model_name}/load``.
   Before each attempt ``wait_for_server`` probes the port, five times
   over at most 45 s. A request that ends without an HTTP answer is
   repeated after the waits of ``LOAD_RETRY_BACKOFF_SECONDS``, six attempts
   in all.

The component carries no weights. The runtime downloads the model's files
during the load, and the Control_Server answers the load request without
waiting for the load. So the script's run time does not depend on the size
of the model.

**Exit codes.** The exit code is the component's. The model's state is
reported by the runtime, on the device's model status surfaces.

====================  ====  ==========================================
Classification        Exit  Outcome
====================  ====  ==========================================
``LOAD_OK``           0     The Control_Server answered 200 or 202.
``LOAD_HTTP_ERROR``   0     It answered 409, or any other status.
``LOAD_UNREACHABLE``  1     The port was closed, or all six attempts
                            ended without an HTTP answer.
(nothing is staged)   1     The arguments or the artifact are invalid,
                            or the staging failed.
====================  ====  ==========================================

An answer of the Control_Server is authoritative. A rejected model is
``FAILED`` with its reason on the status surfaces, and the component does
not fail for it: one model's failure fails neither its component nor the
deployment, nor the components and workflows that depend on it. Only when
the Control_Server was never reached is a retry of the component the
recovery. Each classification and each reason of a rejection is logged.

**Cleanup** (``--cleanup``). Under the model's lock: check the owner, ask
the Control_Server for the unload, and remove the staged directory and the
temporary directories that an interrupted Startup left. The staged
directory is removed whatever became of the unload, because the component
is being removed or restarted: a removed component must leave nothing that
the next backend start would load, and a restarted one stages its
repository again. An unload that is answered with another status than 200,
is not answered within ``UNLOAD_REQUEST_TIMEOUT_SECONDS``, or cannot be
requested because the port is closed, is logged at ERROR, and the exit code
is still 0. It is 1 only when the cleanup itself fails. The cleanup never
touches the model's weights, which stay in the runtime's weights store.

**Two components with one model name** stage the same directory. The
staging and the cleanup of a name therefore run under an advisory lock on
a file beside the repository directory, and a staged repository records
the component that staged it (``OWNER_MARKER_NAME``). A Startup by another
component is allowed, with a warning: the newest deployment takes the name
over. A cleanup by a component that is not the owner removes nothing,
requests no unload and exits 0. Both guards fail open: a lock that stays
held for ``STAGE_LOCK_TIMEOUT_SECONDS``, a lock file that cannot be made
and a marker that cannot be read are logged, and the work goes on. Without
``--component_name`` no owner is recorded and none is checked.

**The longest runs**, which the recipe's timeouts have to cover. Startup:
120 s for the lock, six attempts of 45 s of probes and 60 s for the
request, and 93 s of waits between them, 843 s. Cleanup: 120 s for the
lock, 45 s of probes and 60 s for the request, 225 s.
"""
import argparse
import contextlib
import datetime
import errno
import fcntl
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time

import requests
from dda_triton.model_autostart_utils import wait_for_server

logging.basicConfig(
    format="%(levelname)s:%(message)s",
    level=logging.DEBUG,
    handlers=[logging.StreamHandler(sys.stdout)],
)

logger = logging.getLogger("llamacpp_model_prep")

# --- what the script shares with the runtime --------------------------------

#: Root of every staged llama.cpp repository on the device, which the
#: runtime scans (``llamacpp_runtime.constants.LLAMACPP_MODEL_DIR``).
LLAMACPP_MODEL_DIR = "/aws_dda/dda_triton/llamacpp_model_repo"

#: The runtime's Control_Server, which listens on loopback only.
LLAMACPP_RUNTIME_HOST = "127.0.0.1"
LLAMACPP_RUNTIME_PORT = 8902

#: The file a repository consists of.
MODEL_JSON_NAME = "model.json"

#: The marker file of a staged repository that names the component that
#: staged it, with the name the vLLM script uses. The runtime reads
#: ``model.json`` alone, and the marker is never part of an artifact.
OWNER_MARKER_NAME = ".dda_stage_owner.json"

# The rules of ``model.json``: the literals of
# ``llamacpp_runtime.repository``.
MODEL_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
SCHEMA_VERSION = 1
ENGINE_NAME = "llamacpp"
HUGGINGFACE_REPO_PATTERN = r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*)/[A-Za-z0-9._-]+$"
REVISION_PATTERN = r"^[0-9a-f]{40}$"
FILE_PATH_PATTERN = (
    r"^(?:[A-Za-z0-9][A-Za-z0-9._-]*/)*[A-Za-z0-9][A-Za-z0-9._-]*\.gguf$")
FILE_PATH_MAX_LENGTH = 255
SHA256_PATTERN = r"^[0-9a-f]{64}$"
SPLIT_NAME_PATTERN = (
    r"^(?P<prefix>.*)-(?P<index>[0-9]{5})-of-(?P<total>[0-9]{5})\.gguf$")
ROLE_MODEL = "model"
ROLE_MMPROJ = "mmproj"
FILE_ROLES = (ROLE_MODEL, ROLE_MMPROJ)
MIN_FILES = 1
MAX_FILES = 100
MIN_FILE_SIZE = 1
MAX_FILE_SIZE = 2 ** 50
CTX_SIZE_RANGE = (2048, 1048576)
IMAGE_MIN_TOKENS_RANGE = (64, 8192)
IMAGE_MAX_TOKENS_MAXIMUM = 16384
CACHE_RAM_MIB_RANGE = (0, 65536)
TARGET_GPU_MEMORY_MIB_RANGE = (1024, 1048576)
ENGINE_CONFIGURATION_KEYS = (
    "ctx_size", "image_min_tokens", "image_max_tokens", "cache_ram_mib",
    "target_gpu_memory_mib")
IMAGE_CONTEXT_HEADROOM_TOKENS = 1024
SIZING_INTEGER_KEYS = (
    "trained_context", "gpu_weights_bytes", "host_resident_bytes",
    "host_resident_small_bytes", "mmproj_bytes", "kv_bytes_per_token")

# --- the script's own constants ---------------------------------------------

#: What a rejection names when the artifact holds a file or a directory
#: that it must not hold, where a rule of ``model.json`` names its field.
ARTIFACT = "artifact"

#: The lock files are in ``{LLAMACPP_MODEL_DIR}{STAGE_LOCK_DIR_SUFFIX}``,
#: beside the repository directory and not inside it: a lock file outlives
#: the staged directory that a cleanup removes, and the runtime never
#: lists it.
STAGE_LOCK_DIR_SUFFIX = ".locks"

#: How long a Startup or a cleanup waits for the model's lock. After that
#: it goes on without the lock.
STAGE_LOCK_TIMEOUT_SECONDS = 120

#: The interval at which the lock is tried.
STAGE_LOCK_POLL_SECONDS = 0.05

#: The waits between two attempts of the load request, the vLLM script's
#: schedule. During a deployment the backend container is replaced while
#: the model components restart, so a first attempt can meet a backend
#: that is going away.
LOAD_RETRY_BACKOFF_SECONDS = (3, 6, 12, 24, 48)

#: The limit of one load request. The Control_Server answers at once and
#: does not wait for the load.
LOAD_REQUEST_TIMEOUT_SECONDS = 60

#: The limit of the unload request, above the longest unload of about
#: 36 s: up to 26 s for a load that is ending, 5 s after SIGKILL for the
#: model's engine, and 5 s for processes that an earlier stop left running.
UNLOAD_REQUEST_TIMEOUT_SECONDS = 60

#: The classifications of a load request (module docstring).
LOAD_OK = "LOAD_OK"
LOAD_HTTP_ERROR = "LOAD_HTTP_ERROR"
LOAD_UNREACHABLE = "LOAD_UNREACHABLE"

#: A temporary directory of a Startup is
#: ``{LLAMACPP_MODEL_DIR}/.staging-{model_name}~{random}``. No model name
#: starts with a full stop or holds a tilde, so the runtime takes none of
#: them for a repository, and the prefix of one model's directories is
#: never the start of another model's.
_STAGING_PREFIX = ".staging-"
_STAGING_SEPARATOR = "~"

#: Where a Startup moves the repository it replaces, inside its temporary
#: directory. No model name starts with a full stop.
_REPLACED_NAME = ".replaced"

#: The longest texts of an answer that a log line holds.
_REASON_MAX_CHARS = 2000
_BODY_MAX_CHARS = 300

parser = argparse.ArgumentParser(
    description="Stages the repository of a llama.cpp model and asks the "
    "llama.cpp runtime to load it, or with --cleanup asks for the unload "
    "and removes the staged repository."
)
parser.add_argument(
    "--unarchived_repo_path",
    help="The directory into which the component's artifact was unarchived",
)
parser.add_argument("--model_name", help="The model's name")
parser.add_argument(
    "--component_name",
    help="The name of the Greengrass component. It is recorded as the owner "
    "of the staged repository, and a cleanup by another component is "
    "refused. Without it no owner is recorded and none is checked",
)
parser.add_argument(
    "--cleanup",
    action="store_true",
    help="Ask for the unload of the model and remove its staged repository",
)


# --- 1. validation ----------------------------------------------------------


class RepositoryInvalid(Exception):
    """The artifact broke a rule. ``field`` names the first violated field
    of ``model.json``, as the runtime's parser names it, or is ``artifact``
    for something the artifact must not hold. ``reason`` says what is
    wrong."""

    def __init__(self, field, reason):
        self.field = field
        self.reason = reason
        super().__init__("{0}: {1}".format(field, reason))


def validate_artifact(unarchived_repo_path, model_name):
    """The content of the artifact's ``model.json``, once the artifact is
    found valid. Raises :class:`RepositoryInvalid` for the first rule that
    is broken.

    The unarchived directory holds the directory ``{model_name}`` and
    nothing else, that directory holds the file ``model.json`` and nothing
    else, neither is a symbolic link, and the file keeps the rules of
    :func:`validate_document`. The file is read once: what is returned is
    what was validated, and it is what the script stages.
    """
    if (not unarchived_repo_path
            or not os.path.isdir(unarchived_repo_path)):
        raise RepositoryInvalid(
            ARTIFACT, "the unarchived path {0} is not a directory".format(
                _shown(unarchived_repo_path)))
    model_dir = os.path.join(unarchived_repo_path, model_name)
    try:
        entries = sorted(os.listdir(unarchived_repo_path))
        if entries != [model_name]:
            raise RepositoryInvalid(
                ARTIFACT, "{0} must hold the directory {1} and nothing "
                "else, but it holds {2}".format(
                    unarchived_repo_path, model_name, _shown(entries)))
        if os.path.islink(model_dir) or not os.path.isdir(model_dir):
            raise RepositoryInvalid(
                ARTIFACT, "{0} must be a directory".format(model_dir))
        unexpected = sorted(
            set(os.listdir(model_dir)) - set([MODEL_JSON_NAME]))
    except OSError as error:
        raise RepositoryInvalid(
            ARTIFACT, "cannot be read: {0}".format(error)) from None
    if unexpected:
        raise RepositoryInvalid(
            ARTIFACT, "{0} must hold {1} and nothing else, but it also "
            "holds {2}".format(model_dir, MODEL_JSON_NAME, _shown(unexpected)))

    path = os.path.join(model_dir, MODEL_JSON_NAME)
    if os.path.lexists(path) and (
            os.path.islink(path) or not os.path.isfile(path)):
        raise RepositoryInvalid(MODEL_JSON_NAME, "must be a regular file")
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError as error:
        raise RepositoryInvalid(
            MODEL_JSON_NAME, "cannot be read: {0}".format(error)) from None
    try:
        document = json.loads(raw)
    except (ValueError, RecursionError) as error:
        raise RepositoryInvalid(
            MODEL_JSON_NAME, "is not valid JSON: {0}".format(error)) from None
    validate_document(document, model_name)
    return raw


def validate_document(document, directory_name):
    """Hold a parsed ``model.json`` that is staged as ``directory_name``
    to the rules of the runtime's parser,
    ``llamacpp_runtime.repository.parse_document``, in the parser's order.
    Raises :class:`RepositoryInvalid` for the first rule that is broken.

    1. ``model.json`` holds a JSON object.
    2. ``schema_version`` is the integer 1.
    3. ``engine`` is ``"llamacpp"``.
    4. ``model_name`` matches the model-name pattern and equals
       ``directory_name``.
    5. ``source`` is an object.
    6. ``source.huggingface_repo`` holds no ``..`` and matches the
       repository pattern.
    7. ``source.revision`` is a commit id: 40 lower-case hexadecimal digits.
    8. ``source.files`` is a list of 1 to 100 entries.
    9. Each entry, in list order, is an object with a ``role`` of ``model``
       or ``mmproj``; a ``path`` of at most 255 characters that holds no
       ``..`` and matches the file pattern; a ``size`` from 1 to 2**50; and
       a ``sha256`` of 64 lower-case hexadecimal digits.
    10. The entries as a set, reported on ``source.files``: at least one
        ``model`` file, at most one ``mmproj`` file, and several ``model``
        files, or one whose name has the form of a shard, are one complete
        split set that shard ``00001`` leads.
    11. ``engine_configuration`` is an object, with no unknown setting and
        with every setting present.
    12. Every setting is within its range.
    13. With an ``mmproj`` file, ``ctx_size`` is at least
        ``image_min_tokens`` plus 1024.
    14. ``sizing``, when present, is an object whose byte and token counts
        are non-negative integers.
    15. ``ctx_size`` is at most ``sizing.trained_context`` when that is
        present and above zero.

    A key the rules do not name is ignored, except inside
    ``engine_configuration``.
    """
    if not isinstance(document, dict):
        raise RepositoryInvalid(MODEL_JSON_NAME, "must hold a JSON object")

    schema_version = _required(document, "schema_version", "schema_version")
    if not _is_integer(schema_version) or schema_version != SCHEMA_VERSION:
        raise RepositoryInvalid(
            "schema_version", "must be {0}, not {1}".format(
                SCHEMA_VERSION, _shown(schema_version)))

    engine = _required(document, "engine", "engine")
    if not isinstance(engine, str) or engine != ENGINE_NAME:
        raise RepositoryInvalid(
            "engine", "must be \"{0}\", not {1}".format(
                ENGINE_NAME, _shown(engine)))

    model_name = _required(document, "model_name", "model_name")
    if (not isinstance(model_name, str)
            or re.fullmatch(MODEL_NAME_PATTERN, model_name) is None):
        raise RepositoryInvalid(
            "model_name", "must match {0}, which {1} does not".format(
                MODEL_NAME_PATTERN, _shown(model_name)))
    if model_name != directory_name:
        raise RepositoryInvalid(
            "model_name", "is {0}, but the repository is staged as "
            "{1}".format(_shown(model_name), _shown(directory_name)))

    source = _required(document, "source", "source")
    if not isinstance(source, dict):
        raise RepositoryInvalid("source", "must be an object")

    huggingface_repo = _string(
        _required(source, "huggingface_repo", "source.huggingface_repo"),
        "source.huggingface_repo")
    _reject_dot_dot(huggingface_repo, "source.huggingface_repo")
    _match(huggingface_repo, HUGGINGFACE_REPO_PATTERN,
           "source.huggingface_repo")

    revision = _string(
        _required(source, "revision", "source.revision"), "source.revision")
    if re.fullmatch(REVISION_PATTERN, revision) is None:
        raise RepositoryInvalid(
            "source.revision", "must be a commit id of 40 lower-case "
            "hexadecimal digits, not {0}".format(_shown(revision)))

    roles = _validate_files(_required(source, "files", "source.files"))
    has_projector = ROLE_MMPROJ in roles

    ctx_size = _validate_engine_configuration(
        _required(document, "engine_configuration", "engine_configuration"),
        has_projector)

    if "sizing" in document:
        trained_context = _validate_sizing(document["sizing"])
        if trained_context and ctx_size > trained_context:
            raise RepositoryInvalid(
                "engine_configuration.ctx_size",
                "is {0}, more than the model's trained context of "
                "{1}".format(ctx_size, trained_context))


def _validate_files(value):
    """Hold ``source.files`` to its rules. Returns the roles of the
    entries, in list order."""
    if not isinstance(value, list):
        raise RepositoryInvalid("source.files", "must be a list")
    if not MIN_FILES <= len(value) <= MAX_FILES:
        raise RepositoryInvalid(
            "source.files", "must hold {0} to {1} files, not {2}".format(
                MIN_FILES, MAX_FILES, len(value)))
    files = [_validate_file(entry, "source.files[{0}]".format(index))
             for index, entry in enumerate(value)]
    _check_file_set(files)
    return [role for role, _ in files]


def _validate_file(entry, field):
    """Hold one entry of ``source.files`` to its rules. Returns its role
    and its path."""
    if not isinstance(entry, dict):
        raise RepositoryInvalid(field, "must be an object")

    role_field = field + ".role"
    role = _required(entry, "role", role_field)
    if not isinstance(role, str) or role not in FILE_ROLES:
        raise RepositoryInvalid(
            role_field, "must be \"{0}\" or \"{1}\", not {2}".format(
                ROLE_MODEL, ROLE_MMPROJ, _shown(role)))

    path_field = field + ".path"
    path = _string(_required(entry, "path", path_field), path_field)
    _reject_dot_dot(path, path_field)
    if len(path) > FILE_PATH_MAX_LENGTH:
        raise RepositoryInvalid(
            path_field, "must be at most {0} characters long, not "
            "{1}".format(FILE_PATH_MAX_LENGTH, len(path)))
    _match(path, FILE_PATH_PATTERN, path_field)

    size_field = field + ".size"
    size = _required(entry, "size", size_field)
    if not _is_integer(size) or not MIN_FILE_SIZE <= size <= MAX_FILE_SIZE:
        raise RepositoryInvalid(
            size_field, "must be an integer from {0} to 2**50, not "
            "{1}".format(MIN_FILE_SIZE, _shown(size)))

    sha256_field = field + ".sha256"
    sha256 = _string(_required(entry, "sha256", sha256_field), sha256_field)
    if re.fullmatch(SHA256_PATTERN, sha256) is None:
        raise RepositoryInvalid(
            sha256_field, "must be 64 lower-case hexadecimal digits, not "
            "{0}".format(_shown(sha256)))

    return role, path


def _check_file_set(files):
    """The rules for the entries as a set, all reported on
    ``source.files``. ``files`` holds the role and the path of each."""
    model_paths = [path for role, path in files if role == ROLE_MODEL]
    projectors = sum(1 for role, _ in files if role == ROLE_MMPROJ)
    if not model_paths:
        raise RepositoryInvalid(
            "source.files", "must hold at least one \"model\" file")
    if projectors > 1:
        raise RepositoryInvalid(
            "source.files", "must hold at most one \"mmproj\" file, not "
            "{0}".format(projectors))
    if (len(model_paths) > 1
            or re.fullmatch(SPLIT_NAME_PATTERN, model_paths[0]) is not None):
        problem = _split_set_problem(model_paths)
        if problem is not None:
            raise RepositoryInvalid("source.files", problem)


def _split_set_problem(model_paths):
    """Why the model files are not one complete split set led by shard
    00001, or ``None`` when they are. For several model files, and for a
    single one whose name has the form of a shard."""
    single = len(model_paths) == 1
    first = re.fullmatch(SPLIT_NAME_PATTERN, model_paths[0])
    if first is None or int(first.group("index")) != 1:
        if single:
            return ("holds one \"model\" file with the name of a shard, so "
                    "it must be shard 00001 of a split model, which {0} is "
                    "not".format(_shown(model_paths[0])))
        return ("holds {0} \"model\" files, so the first of them must be "
                "shard 00001 of a split model, which {1} is not".format(
                    len(model_paths), _shown(model_paths[0])))
    total = int(first.group("total"))
    if total != len(model_paths):
        return ("holds {0}, but {1} names a split model of {2} "
                "shards".format(
                    "one \"model\" file" if single
                    else "{0} \"model\" files".format(len(model_paths)),
                    _shown(model_paths[0]), total))
    expected = [
        "{0}-{1:05d}-of-{2}.gguf".format(
            first.group("prefix"), index, first.group("total"))
        for index in range(1, total + 1)]
    listed = set(model_paths)
    for path in expected:
        if path not in listed:
            return "does not hold the shard {0}".format(_shown(path))
    return None


def _validate_engine_configuration(value, has_projector):
    """Hold ``engine_configuration`` to its rules. Returns ``ctx_size``."""
    if not isinstance(value, dict):
        raise RepositoryInvalid("engine_configuration", "must be an object")
    unknown = sorted(str(key) for key in value
                     if key not in ENGINE_CONFIGURATION_KEYS)
    if unknown:
        raise RepositoryInvalid(
            "engine_configuration",
            "holds the unknown setting {0}".format(_shown(unknown[0])))
    for key in ENGINE_CONFIGURATION_KEYS:
        _required(value, key, "engine_configuration." + key)

    ctx_size = _setting(value, "ctx_size", CTX_SIZE_RANGE)
    image_min_tokens = _setting(
        value, "image_min_tokens", IMAGE_MIN_TOKENS_RANGE)
    _setting(value, "image_max_tokens",
             (image_min_tokens, IMAGE_MAX_TOKENS_MAXIMUM), nullable=True)
    _setting(value, "cache_ram_mib", CACHE_RAM_MIB_RANGE)
    _setting(value, "target_gpu_memory_mib", TARGET_GPU_MEMORY_MIB_RANGE,
             nullable=True)

    if (has_projector
            and ctx_size < image_min_tokens + IMAGE_CONTEXT_HEADROOM_TOKENS):
        raise RepositoryInvalid(
            "engine_configuration.ctx_size",
            "is {0}, but a model with a projector needs at least "
            "image_min_tokens plus {1}, which is {2}".format(
                ctx_size, IMAGE_CONTEXT_HEADROOM_TOKENS,
                image_min_tokens + IMAGE_CONTEXT_HEADROOM_TOKENS))
    return ctx_size


def _setting(configuration, key, limits, nullable=False):
    """The setting ``key`` as an integer within the inclusive ``limits``,
    or ``None`` for a ``nullable`` setting that is null."""
    value = configuration[key]
    if value is None and nullable:
        return None
    if not _is_integer(value) or not limits[0] <= value <= limits[1]:
        raise RepositoryInvalid(
            "engine_configuration." + key,
            "must be {0}an integer from {1} to {2}, not {3}".format(
                "null or " if nullable else "", limits[0], limits[1],
                _shown(value)))
    return value


def _validate_sizing(value):
    """Hold ``sizing`` to its rules. Returns ``trained_context``, or
    ``None`` when the object does not hold it."""
    if not isinstance(value, dict):
        raise RepositoryInvalid("sizing", "must be an object")
    for key in SIZING_INTEGER_KEYS:
        if key not in value:
            continue
        member = value[key]
        if not _is_integer(member) or member < 0:
            raise RepositoryInvalid(
                "sizing." + key, "must be a non-negative integer, not "
                "{0}".format(_shown(member)))
    return value.get("trained_context")


def _required(mapping, key, field):
    if key not in mapping:
        raise RepositoryInvalid(field, "is missing")
    return mapping[key]


def _string(value, field):
    if not isinstance(value, str):
        raise RepositoryInvalid(
            field, "must be a string, not {0}".format(_shown(value)))
    return value


def _reject_dot_dot(value, field):
    """Refuse ``..`` anywhere in a repository ID or a file path, whatever
    the pattern of the field allows."""
    if ".." in value:
        raise RepositoryInvalid(
            field, "must not contain \"..\", which {0} does".format(
                _shown(value)))


def _match(value, pattern, field):
    if re.fullmatch(pattern, value) is None:
        raise RepositoryInvalid(
            field, "must match {0}, which {1} does not".format(
                pattern, _shown(value)))


def _is_integer(value):
    """A JSON integer: ``true`` and ``false`` are not."""
    return isinstance(value, int) and not isinstance(value, bool)


def _shown(value):
    """``value`` for a reason: its ``repr``, cut to 80 characters, so that
    a reason stays short whatever the document holds."""
    try:
        text = repr(value)
    except Exception:  # noqa: BLE001 - e.g. an integer too long to print
        text = "<{0}>".format(type(value).__name__)
    return text if len(text) <= 80 else text[:77] + "..."


# --- 2. staging, the model's lock and the owner marker ----------------------


def _staging_prefix(model_name):
    """The start of the name of every temporary directory of a Startup of
    this model."""
    return "{0}{1}{2}".format(_STAGING_PREFIX, model_name, _STAGING_SEPARATOR)


def stage_repository(model_name, model_json, component, source_path):
    """Stage a validated repository as ``{LLAMACPP_MODEL_DIR}/{model_name}``
    and return that directory.

    ``model_json`` is the content of ``model.json``. It is written into a
    temporary directory inside ``LLAMACPP_MODEL_DIR``, with the owner
    marker when ``component`` is not empty, and that directory is renamed
    to the model's name. A repository that an earlier Startup staged under
    the name is moved into the temporary directory first, and goes with
    it. So the runtime sees the name with the old repository, without one
    for the moment between the two renames, or with the new one whole, and
    never a repository that is half written. Raises ``OSError`` when a
    step fails.
    """
    os.makedirs(LLAMACPP_MODEL_DIR, exist_ok=True)
    staging_root = tempfile.mkdtemp(
        prefix=_staging_prefix(model_name), dir=LLAMACPP_MODEL_DIR)
    try:
        staged = os.path.join(staging_root, model_name)
        os.mkdir(staged)
        with open(os.path.join(staged, MODEL_JSON_NAME), "wb") as handle:
            handle.write(model_json)
        if component:
            write_owner_marker(staged, model_name, component, source_path)
        final_dir = os.path.join(LLAMACPP_MODEL_DIR, model_name)
        if os.path.lexists(final_dir):
            os.rename(final_dir, os.path.join(staging_root, _REPLACED_NAME))
        os.rename(staged, final_dir)
        return final_dir
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)


def stage_lock_path(model_name):
    """The lock file of ``model_name``, in a directory beside
    ``LLAMACPP_MODEL_DIR``."""
    lock_dir = "{0}{1}".format(
        LLAMACPP_MODEL_DIR.rstrip("/"), STAGE_LOCK_DIR_SUFFIX)
    return os.path.join(lock_dir, "{0}.lock".format(model_name))


@contextlib.contextmanager
def stage_lock(model_name):
    """Hold the lock of ``model_name`` for the staging or the cleanup of
    its repository.

    Greengrass runs each lifecycle script as a process of its own, so the
    lock is an advisory lock of the operating system (``fcntl.flock``) on
    the model's lock file. It is tried every ``STAGE_LOCK_POLL_SECONDS``
    for at most ``STAGE_LOCK_TIMEOUT_SECONDS``. When it is still held
    then, or the lock file cannot be made, a WARNING is logged and the
    block runs without the lock: a lock that is stuck must not fail a
    deployment. Yields whether the lock is held.
    """
    path = stage_lock_path(model_name)
    handle = None
    acquired = False
    try:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            handle = open(path, "a+")
        except OSError as error:
            logger.warning(
                "The lock of llama.cpp model %s is not available (%s: %s); "
                "going on without it. A Startup or a cleanup of another "
                "component with the same model name can run at the same "
                "time", model_name, path, error)
        if handle is not None:
            deadline = time.monotonic() + STAGE_LOCK_TIMEOUT_SECONDS
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN):
                        logger.warning(
                            "The lock of llama.cpp model %s could not be "
                            "taken (%s); going on without it",
                            model_name, error)
                        break
                    if time.monotonic() >= deadline:
                        logger.warning(
                            "The lock of llama.cpp model %s was still held "
                            "by another process after %s s; going on "
                            "without it", model_name,
                            STAGE_LOCK_TIMEOUT_SECONDS)
                        break
                    time.sleep(STAGE_LOCK_POLL_SECONDS)
        yield acquired
    finally:
        if handle is not None:
            if acquired:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                handle.close()
            except OSError:
                pass


def write_owner_marker(staged_dir, model_name, component, source_path):
    """Record ``component`` as the owner of the repository in
    ``staged_dir``, which is not the model's directory yet."""
    marker = {
        "component_name": component,
        "model_name": model_name,
        "source_unarchived_path": source_path or "",
        "staged_at": datetime.datetime.now(datetime.timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "marker_version": 1,
    }
    path = os.path.join(staged_dir, OWNER_MARKER_NAME)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(marker, handle, indent=2, sort_keys=True)


def read_owner_marker(model_name):
    """The owner marker of the model's staged repository as an object, or
    ``None`` when the repository has none. A marker that cannot be read,
    is not JSON or is not an object is logged and counts as none, so that
    it blocks neither a Startup nor a cleanup."""
    path = os.path.join(LLAMACPP_MODEL_DIR, model_name, OWNER_MARKER_NAME)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            marker = json.load(handle)
    except (ValueError, OSError, RecursionError) as error:
        logger.warning(
            "The owner marker of llama.cpp model %s cannot be read (%s: "
            "%s); the staged repository counts as one without an owner",
            model_name, path, error)
        return None
    if not isinstance(marker, dict):
        logger.warning(
            "The owner marker of llama.cpp model %s is not a JSON object "
            "(%s); the staged repository counts as one without an owner",
            model_name, path)
        return None
    return marker


def marker_owner(marker):
    """The component that ``marker`` names, or ``""`` when there is no
    marker or it names none."""
    if not isinstance(marker, dict):
        return ""
    owner = marker.get("component_name")
    return owner if isinstance(owner, str) else ""


# --- 3. the requests to the Control_Server ----------------------------------


def _url(model_name, action):
    return "http://{0}:{1}/v2/repository/models/{2}/{3}".format(
        LLAMACPP_RUNTIME_HOST, LLAMACPP_RUNTIME_PORT, model_name, action)


def _clipped(text, limit):
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _answer_body(response):
    """The JSON object in the body of an answer, or ``None`` when the body
    holds none. An answer is data: nothing in it is trusted."""
    try:
        body = response.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def answer_reason(response):
    """What an answer of the Control_Server says besides its status, for a
    log line: the ``reason`` of the JSON object in its body when it has
    one, else the start of the body."""
    body = _answer_body(response)
    reason = body.get("reason") if body is not None else None
    if isinstance(reason, str) and reason:
        return _clipped(reason, _REASON_MAX_CHARS)
    text = response.text.strip()
    if not text:
        return "the answer has no body"
    return "the answer gives no reason; its body is {0}".format(
        _clipped(text, _BODY_MAX_CHARS))


def post_to_runtime(url, timeout):
    """POST ``url`` with no body and return the answer.

    The request goes to the Control_Server on this device, so it is sent
    without the proxy settings of the environment: a session with
    ``trust_env`` off reads none of them.
    """
    with requests.Session() as session:
        session.trust_env = False
        return session.post(url, timeout=timeout)


def request_load(model_name):
    """Ask the Control_Server to load the staged model, and return the
    classification of the outcome (module docstring), which is logged.

    Before each attempt ``wait_for_server`` probes the port, with its own
    schedule. A port that stays closed ends the attempts at once. A
    request that ends without an HTTP answer is repeated after the next
    wait of ``LOAD_RETRY_BACKOFF_SECONDS``. Any HTTP answer is final.
    """
    url = _url(model_name, "load")
    attempts = len(LOAD_RETRY_BACKOFF_SECONDS) + 1
    for attempt in range(1, attempts + 1):
        if not wait_for_server(
                LLAMACPP_RUNTIME_HOST, LLAMACPP_RUNTIME_PORT,
                "LlamaCppLoadModel"):
            logger.error(
                "LlamaCppLoadModel: %s: the Control_Server of the llama.cpp "
                "runtime at %s:%s is not reachable; the load of model %s "
                "was not requested", LOAD_UNREACHABLE, LLAMACPP_RUNTIME_HOST,
                LLAMACPP_RUNTIME_PORT, model_name)
            return LOAD_UNREACHABLE
        logger.info(
            "LlamaCppLoadModel: requesting the load of model %s (attempt "
            "%s of %s)", model_name, attempt, attempts)
        try:
            response = post_to_runtime(
                url, timeout=LOAD_REQUEST_TIMEOUT_SECONDS)
        except requests.RequestException as error:
            logger.error(
                "LlamaCppLoadModel: the load request for model %s ended "
                "without an HTTP answer: %s", model_name, error)
            if attempt < attempts:
                delay = LOAD_RETRY_BACKOFF_SECONDS[attempt - 1]
                logger.info(
                    "LlamaCppLoadModel: the next attempt starts in %s s; "
                    "the backend may be restarting during a deployment",
                    delay)
                time.sleep(delay)
            continue
        if response.status_code in (200, 202):
            body = _answer_body(response)
            state = body.get("state") if body is not None else None
            logger.info(
                "LlamaCppLoadModel: %s: the Control_Server accepted the "
                "load of model %s (HTTP %s%s)", LOAD_OK, model_name,
                response.status_code,
                ", state {0}".format(_clipped(state, _BODY_MAX_CHARS))
                if isinstance(state, str) else "")
            return LOAD_OK
        logger.error(
            "LlamaCppLoadModel: %s: the Control_Server rejected the load of "
            "model %s with HTTP %s: %s", LOAD_HTTP_ERROR, model_name,
            response.status_code, answer_reason(response))
        return LOAD_HTTP_ERROR
    logger.error(
        "LlamaCppLoadModel: %s: all %s load requests for model %s ended "
        "without an HTTP answer", LOAD_UNREACHABLE, attempts, model_name)
    return LOAD_UNREACHABLE


def request_unload(model_name):
    """Ask the Control_Server to unload the model. Returns whether it
    answered 200. Every other outcome is logged at ERROR with what was
    received: another status with the reason of the answer, no answer
    within ``UNLOAD_REQUEST_TIMEOUT_SECONDS``, or a port that
    ``wait_for_server`` did not find open."""
    if not wait_for_server(
            LLAMACPP_RUNTIME_HOST, LLAMACPP_RUNTIME_PORT,
            "LlamaCppUnloadModel"):
        logger.error(
            "LlamaCppUnloadModel: the Control_Server of the llama.cpp "
            "runtime at %s:%s is not reachable; the unload of model %s was "
            "not requested", LLAMACPP_RUNTIME_HOST, LLAMACPP_RUNTIME_PORT,
            model_name)
        return False
    try:
        response = post_to_runtime(
            _url(model_name, "unload"),
            timeout=UNLOAD_REQUEST_TIMEOUT_SECONDS)
    except requests.Timeout as error:
        logger.error(
            "LlamaCppUnloadModel: the unload of model %s was not answered "
            "within %s s: %s", model_name, UNLOAD_REQUEST_TIMEOUT_SECONDS,
            error)
        return False
    except requests.RequestException as error:
        logger.error(
            "LlamaCppUnloadModel: the unload request for model %s ended "
            "without an HTTP answer: %s", model_name, error)
        return False
    if response.status_code == 200:
        logger.info(
            "LlamaCppUnloadModel: the Control_Server unloaded model %s",
            model_name)
        return True
    logger.error(
        "LlamaCppUnloadModel: the Control_Server answered the unload of "
        "model %s with HTTP %s: %s", model_name, response.status_code,
        answer_reason(response))
    return False


# --- the two paths ----------------------------------------------------------


def prepare(args):
    """The Startup path: validate the artifact, stage the repository and
    ask for the load. Returns the exit code."""
    model_name = args.model_name
    component = args.component_name or ""
    logger.info(
        "Preparing llama.cpp model %s (component %s) from %s", model_name,
        component or "not named", args.unarchived_repo_path)

    try:
        model_json = validate_artifact(args.unarchived_repo_path, model_name)
    except RepositoryInvalid as error:
        logger.error(
            "The artifact of llama.cpp model %s is invalid, and nothing is "
            "staged: %s", model_name, error)
        return 1

    # The lock is held for the staging alone, not for the load request.
    try:
        with stage_lock(model_name):
            owner = marker_owner(read_owner_marker(model_name))
            if component and owner and owner != component:
                logger.warning(
                    "Component %s stages llama.cpp model %s, which "
                    "component %s staged before. Both components have the "
                    "model name %s and so share the directory %s: the "
                    "repository of the component that stages last is the "
                    "one that is loaded. Publish the two models under "
                    "different names, or remove the component that is no "
                    "longer wanted", component, model_name, owner,
                    model_name, os.path.join(LLAMACPP_MODEL_DIR, model_name))
            staged_dir = stage_repository(
                model_name, model_json, component, args.unarchived_repo_path)
    except OSError as error:
        logger.error(
            "llama.cpp model %s could not be staged in %s: %s", model_name,
            LLAMACPP_MODEL_DIR, error)
        return 1
    logger.info("Staged llama.cpp model %s at %s", model_name, staged_dir)

    outcome = request_load(model_name)
    if outcome == LOAD_OK:
        return 0
    if outcome == LOAD_HTTP_ERROR:
        logger.error(
            "llama.cpp model %s is staged, and the runtime rejected its "
            "load; the line above has the status and the reason. The "
            "runtime reports the model's state and reason on the model "
            "status surfaces. The component does not fail for it: exiting "
            "0, so that the components and workflows that depend on this "
            "one stay available", model_name)
        return 0
    logger.error(
        "llama.cpp model %s is staged, but the llama.cpp runtime at %s:%s "
        "was never reached. Likely cause: the LocalServer backend container "
        "is not running or is still starting, or its image has no llama.cpp "
        "engine. Check it with 'sudo docker ps -a' and the LocalServer "
        "component's log. Exiting 1, so that the component is started "
        "again", model_name, LLAMACPP_RUNTIME_HOST, LLAMACPP_RUNTIME_PORT)
    return 1


def _remove(path):
    """Remove a directory with what it holds, or whatever else has taken
    its name, without following a symbolic link."""
    if os.path.islink(path) or not os.path.isdir(path):
        os.unlink(path)
    else:
        shutil.rmtree(path)


def cleanup(args):
    """The cleanup path (module docstring). Returns the exit code: 0 when
    the cleanup did its work or was refused to a component that is not the
    owner, whatever became of the unload, and 1 when it failed itself."""
    model_name = args.model_name
    component = args.component_name or ""
    staged_dir = os.path.join(LLAMACPP_MODEL_DIR, model_name)
    try:
        with stage_lock(model_name):
            owner = marker_owner(read_owner_marker(model_name))
            if component and owner and owner != component:
                logger.warning(
                    "Refusing the cleanup of llama.cpp model %s: component "
                    "%s staged it, and the cleanup was requested by "
                    "component %s. No unload is requested and %s is not "
                    "removed. Exiting 0", model_name, owner, component,
                    staged_dir)
                return 0
            try:
                request_unload(model_name)
            finally:
                # Whatever became of the unload.
                if os.path.lexists(staged_dir):
                    _remove(staged_dir)
                    logger.info(
                        "Removed the staged repository %s", staged_dir)
                if os.path.isdir(LLAMACPP_MODEL_DIR):
                    prefix = _staging_prefix(model_name)
                    for entry in sorted(os.listdir(LLAMACPP_MODEL_DIR)):
                        if entry.startswith(prefix):
                            shutil.rmtree(
                                os.path.join(LLAMACPP_MODEL_DIR, entry),
                                ignore_errors=True)
                            logger.info(
                                "Removed the temporary directory %s that a "
                                "Startup left", entry)
            logger.info("The cleanup of llama.cpp model %s is done",
                        model_name)
            return 0
    except Exception as error:  # noqa: BLE001 - the exit code says so
        logger.error(
            "The cleanup of llama.cpp model %s failed: %s", model_name,
            error, exc_info=True)
        return 1


def argument_problem(args):
    """What is wrong with the arguments, or ``None``. The model name
    becomes part of paths and of a URL, so it must be a model name."""
    name = args.model_name
    if not name:
        return "--model_name is required"
    if re.fullmatch(MODEL_NAME_PATTERN, name) is None:
        return "--model_name must match {0}, which {1} does not".format(
            MODEL_NAME_PATTERN, _shown(name))
    if not args.cleanup and not args.unarchived_repo_path:
        return "--unarchived_repo_path is required"
    return None


def main(argv=None):
    """Run the script with the arguments ``argv``, the command line's
    when ``None``. Returns the exit code."""
    try:
        try:
            args = parser.parse_args(argv)
        except SystemExit as stop:
            # argparse has written its help, or what it cannot parse.
            return 0 if not stop.code else 1
        problem = argument_problem(args)
        if problem is not None:
            logger.error("Invalid arguments: %s", problem)
            return 1
        if args.cleanup:
            return cleanup(args)
        return prepare(args)
    except Exception as error:  # noqa: BLE001 - the exit code says so
        logger.error(
            "The preparation of the llama.cpp model failed: %s", error,
            exc_info=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
