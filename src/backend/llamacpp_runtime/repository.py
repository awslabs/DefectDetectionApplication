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
"""The staged repository of a llama.cpp model: ``{model_name}/model.json``
(llamacpp-engine-support).

:func:`parse_repository` reads the ``model.json`` of one staged directory
and returns a :class:`RepositorySpec`, or raises :class:`RepositoryInvalid`
naming the first violated field. The device validates the file although the
Portal wrote it, because on the device the component artifact is the trust
boundary. Nothing here touches the network, the weights or a process.

The rules, in the order they are checked. The first one that fails is the
one reported:

1. ``model.json`` can be read and holds a JSON object.
2. ``schema_version`` is the integer 1.
3. ``engine`` is ``"llamacpp"``.
4. ``model_name`` matches the model-name pattern and equals the name of
   the staged directory.
5. ``source`` is an object.
6. ``source.huggingface_repo`` holds no ``..`` and matches the repository
   pattern.
7. ``source.revision`` is a commit id: 40 lower-case hexadecimal digits.
8. ``source.files`` is a list of 1 to 100 entries.
9. Each entry, in list order, is an object (``source.files[i]``) with a
   ``role`` of ``model`` or ``mmproj``; a ``path`` of at most 255
   characters that holds no ``..`` and matches the file pattern; a ``size``
   from 1 to 2**50; and a ``sha256`` of 64 lower-case hexadecimal digits.
10. The entries as a set, reported on ``source.files``: at least one
    ``model`` file, at most one ``mmproj`` file, and several ``model``
    files form one complete split set that the first of them, shard
    ``00001``, leads. A single ``model`` file whose name has the form of
    a shard is held to the same rule, so it is accepted only as shard
    ``00001`` of ``00001``.
11. ``engine_configuration`` is an object, with no unknown setting (both
    reported on ``engine_configuration``) and with every setting present.
12. ``ctx_size``, ``image_min_tokens``, ``image_max_tokens``,
    ``cache_ram_mib`` and ``target_gpu_memory_mib`` are within their
    ranges, each reported as ``engine_configuration.<setting>``.
13. With an ``mmproj`` file, ``ctx_size`` is at least ``image_min_tokens``
    plus 1024 (``engine_configuration.ctx_size``).
14. ``sizing``, when present, is an object whose byte and token counts are
    non-negative integers (``sizing.<member>``).
15. ``ctx_size`` is at most ``sizing.trained_context`` when that is known,
    which means present and above zero
    (``engine_configuration.ctx_size``).

A key the rules do not name is ignored, except inside
``engine_configuration``. A device holds no default for a setting: the
stored configuration always carries every key.
"""
import json
import os
import re
from dataclasses import dataclass
from typing import Any, List, Mapping, Optional, Tuple

from llamacpp_runtime.constants import MODEL_NAME_PATTERN

#: The file a staged repository consists of.
MODEL_JSON_NAME = "model.json"

SCHEMA_VERSION = 1
ENGINE_NAME = "llamacpp"

#: A Hugging Face repository ID, ``owner/name``. The Portal applies the same
#: pattern when a model is registered.
HUGGINGFACE_REPO_PATTERN = r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*)/[A-Za-z0-9._-]+$"
#: A commit id of the repository.
REVISION_PATTERN = r"^[0-9a-f]{40}$"
#: A GGUF file path inside the repository.
FILE_PATH_PATTERN = (
    r"^(?:[A-Za-z0-9][A-Za-z0-9._-]*/)*[A-Za-z0-9][A-Za-z0-9._-]*\.gguf$")
FILE_PATH_MAX_LENGTH = 255
SHA256_PATTERN = r"^[0-9a-f]{64}$"
#: The name of one shard of a split model: ``<prefix>-00001-of-00003.gguf``.
SPLIT_NAME_PATTERN = (
    r"^(?P<prefix>.*)-(?P<index>[0-9]{5})-of-(?P<total>[0-9]{5})\.gguf$")

ROLE_MODEL = "model"
ROLE_MMPROJ = "mmproj"
FILE_ROLES = (ROLE_MODEL, ROLE_MMPROJ)
MIN_FILES = 1
MAX_FILES = 100
MIN_FILE_SIZE = 1
MAX_FILE_SIZE = 2 ** 50

#: The settings of an Engine_Configuration, in the order they are checked,
#: each with its inclusive range. ``image_max_tokens`` starts at the
#: configured ``image_min_tokens``.
CTX_SIZE_RANGE = (2048, 1048576)
IMAGE_MIN_TOKENS_RANGE = (64, 8192)
IMAGE_MAX_TOKENS_MAXIMUM = 16384
CACHE_RAM_MIB_RANGE = (0, 65536)
TARGET_GPU_MEMORY_MIB_RANGE = (1024, 1048576)
ENGINE_CONFIGURATION_KEYS = (
    "ctx_size", "image_min_tokens", "image_max_tokens", "cache_ram_mib",
    "target_gpu_memory_mib")
#: With a projector, the context must hold the smallest image and this many
#: tokens more.
IMAGE_CONTEXT_HEADROOM_TOKENS = 1024

#: The members of ``sizing`` that must be non-negative integers when present.
SIZING_INTEGER_KEYS = (
    "trained_context", "gpu_weights_bytes", "host_resident_bytes",
    "host_resident_small_bytes", "mmproj_bytes", "kv_bytes_per_token")


class RepositoryInvalid(Exception):
    """A staged repository broke a rule. ``field`` names the first violated
    field and ``reason`` says what is wrong with it."""

    def __init__(self, field: str, reason: str):
        self.field = field
        self.reason = reason
        super().__init__("{0}: {1}".format(field, reason))


@dataclass(frozen=True)
class RepositoryFile:
    """One file of the model's file set."""

    role: str
    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class EngineConfiguration:
    """The model's engine settings. Every setting is always present."""

    ctx_size: int
    image_min_tokens: int
    image_max_tokens: Optional[int]
    cache_ram_mib: int
    target_gpu_memory_mib: Optional[int]


@dataclass(frozen=True)
class Sizing:
    """What the Portal read from the GGUF headers. A member the document
    does not hold is ``None``."""

    architecture: Optional[str] = None
    trained_context: Optional[int] = None
    gpu_weights_bytes: Optional[int] = None
    host_resident_bytes: Optional[int] = None
    host_resident_small_bytes: Optional[int] = None
    mmproj_bytes: Optional[int] = None
    kv_bytes_per_token: Optional[int] = None
    kv_source: Optional[str] = None


@dataclass(frozen=True)
class RepositorySpec:
    """A validated ``model.json``."""

    model_name: str
    huggingface_repo: str
    revision: str
    files: Tuple[RepositoryFile, ...]
    engine_configuration: EngineConfiguration
    sizing: Optional[Sizing] = None

    @property
    def model_files(self) -> Tuple[RepositoryFile, ...]:
        """The ``model`` files in list order. The first is the file the
        engine is given; llama.cpp finds the other shards beside it."""
        return tuple(f for f in self.files if f.role == ROLE_MODEL)

    @property
    def mmproj_file(self) -> Optional[RepositoryFile]:
        """The vision projector file, or ``None`` for a model without one."""
        for entry in self.files:
            if entry.role == ROLE_MMPROJ:
                return entry
        return None


def parse_repository(repository_dir: str) -> RepositorySpec:
    """The validated ``model.json`` of the staged directory
    ``repository_dir``. Raises :class:`RepositoryInvalid` for the first rule
    the file breaks (module docstring)."""
    path = os.path.join(repository_dir, MODEL_JSON_NAME)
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
    directory_name = os.path.basename(os.path.normpath(repository_dir))
    return parse_document(document, directory_name)


def parse_document(document: Any, directory_name: str) -> RepositorySpec:
    """The validated form of a parsed ``model.json`` that was staged in a
    directory called ``directory_name``. Pure: it reads no file."""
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

    files = _parse_files(_required(source, "files", "source.files"))
    has_projector = any(entry.role == ROLE_MMPROJ for entry in files)

    configuration = _parse_engine_configuration(
        _required(document, "engine_configuration", "engine_configuration"),
        has_projector)

    sizing = None
    if "sizing" in document:
        sizing = _parse_sizing(document["sizing"])
        trained_context = sizing.trained_context
        if trained_context and configuration.ctx_size > trained_context:
            raise RepositoryInvalid(
                "engine_configuration.ctx_size",
                "is {0}, more than the model's trained context of "
                "{1}".format(configuration.ctx_size, trained_context))

    return RepositorySpec(
        model_name=model_name, huggingface_repo=huggingface_repo,
        revision=revision, files=files, engine_configuration=configuration,
        sizing=sizing)


# ---------------------------------------------------------------- files


def _parse_files(value: Any) -> Tuple[RepositoryFile, ...]:
    if not isinstance(value, list):
        raise RepositoryInvalid("source.files", "must be a list")
    if not MIN_FILES <= len(value) <= MAX_FILES:
        raise RepositoryInvalid(
            "source.files", "must hold {0} to {1} files, not {2}".format(
                MIN_FILES, MAX_FILES, len(value)))
    files = tuple(_parse_file(entry, "source.files[{0}]".format(index))
                  for index, entry in enumerate(value))
    _check_file_set(files)
    return files


def _parse_file(entry: Any, field: str) -> RepositoryFile:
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

    return RepositoryFile(role=role, path=path, size=size, sha256=sha256)


def _check_file_set(files: Tuple[RepositoryFile, ...]) -> None:
    """The rules for the entries as a set, all reported on ``source.files``."""
    model_paths = [entry.path for entry in files if entry.role == ROLE_MODEL]
    projectors = sum(1 for entry in files if entry.role == ROLE_MMPROJ)
    if not model_paths:
        raise RepositoryInvalid(
            "source.files", "must hold at least one \"model\" file")
    if projectors > 1:
        raise RepositoryInvalid(
            "source.files", "must hold at most one \"mmproj\" file, not "
            "{0}".format(projectors))
    # One model file with a plain name is a model of one file. Several
    # model files, and one whose name has the form of a shard, are a
    # split set: the engine is given the first file and looks for every
    # shard that its name counts.
    if (len(model_paths) > 1
            or re.fullmatch(SPLIT_NAME_PATTERN, model_paths[0]) is not None):
        problem = _split_set_problem(model_paths)
        if problem is not None:
            raise RepositoryInvalid("source.files", problem)


def _split_set_problem(model_paths: List[str]) -> Optional[str]:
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


# ------------------------------------------------- engine configuration


def _parse_engine_configuration(value: Any,
                                has_projector: bool) -> EngineConfiguration:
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
    image_max_tokens = _setting(
        value, "image_max_tokens",
        (image_min_tokens, IMAGE_MAX_TOKENS_MAXIMUM), nullable=True)
    cache_ram_mib = _setting(value, "cache_ram_mib", CACHE_RAM_MIB_RANGE)
    target_gpu_memory_mib = _setting(
        value, "target_gpu_memory_mib", TARGET_GPU_MEMORY_MIB_RANGE,
        nullable=True)

    if (has_projector
            and ctx_size < image_min_tokens + IMAGE_CONTEXT_HEADROOM_TOKENS):
        raise RepositoryInvalid(
            "engine_configuration.ctx_size",
            "is {0}, but a model with a projector needs at least "
            "image_min_tokens plus {1}, which is {2}".format(
                ctx_size, IMAGE_CONTEXT_HEADROOM_TOKENS,
                image_min_tokens + IMAGE_CONTEXT_HEADROOM_TOKENS))

    return EngineConfiguration(
        ctx_size=ctx_size, image_min_tokens=image_min_tokens,
        image_max_tokens=image_max_tokens, cache_ram_mib=cache_ram_mib,
        target_gpu_memory_mib=target_gpu_memory_mib)


def _setting(configuration: Mapping[str, Any], key: str,
             limits: Tuple[int, int], nullable: bool = False) -> Any:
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


# --------------------------------------------------------------- sizing


def _parse_sizing(value: Any) -> Sizing:
    if not isinstance(value, dict):
        raise RepositoryInvalid("sizing", "must be an object")
    members = {}
    for key in SIZING_INTEGER_KEYS:
        if key not in value:
            continue
        member = value[key]
        if not _is_integer(member) or member < 0:
            raise RepositoryInvalid(
                "sizing." + key, "must be a non-negative integer, not "
                "{0}".format(_shown(member)))
        members[key] = member
    # The two names are read as data and kept only when they are strings.
    for key in ("architecture", "kv_source"):
        if isinstance(value.get(key), str):
            members[key] = value[key]
    return Sizing(**members)


# -------------------------------------------------------------- helpers


def _required(mapping: Mapping[str, Any], key: str, field: str) -> Any:
    if key not in mapping:
        raise RepositoryInvalid(field, "is missing")
    return mapping[key]


def _string(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise RepositoryInvalid(
            field, "must be a string, not {0}".format(_shown(value)))
    return value


def _reject_dot_dot(value: str, field: str) -> None:
    """Refuse ``..`` anywhere in a repository ID or a file path, whatever
    the pattern of the field allows."""
    if ".." in value:
        raise RepositoryInvalid(
            field, "must not contain \"..\", which {0} does".format(
                _shown(value)))


def _match(value: str, pattern: str, field: str) -> None:
    if re.fullmatch(pattern, value) is None:
        raise RepositoryInvalid(
            field, "must match {0}, which {1} does not".format(
                pattern, _shown(value)))


def _is_integer(value: Any) -> bool:
    """A JSON integer: ``true`` and ``false`` are not."""
    return isinstance(value, int) and not isinstance(value, bool)


def _shown(value: Any) -> str:
    """``value`` for a reason: its ``repr``, cut to 80 characters, so that
    a reason stays short whatever the document holds."""
    try:
        text = repr(value)
    except Exception:  # noqa: BLE001 - e.g. an integer too long to print
        text = "<{0}>".format(type(value).__name__)
    return text if len(text) <= 80 else text[:77] + "..."
