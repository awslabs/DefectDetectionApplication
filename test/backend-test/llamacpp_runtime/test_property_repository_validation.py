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
"""Property test for the device's ``model.json`` rules.

**Feature: llamacpp-engine-support, Property 2: Repository validation exactness**

**Validates: Requirements 3.4, 6.4, 17.4**

The device half of the property: ``parse_repository`` accepts a document
exactly when every rule holds, a rejection names the first violated field,
a document whose repository ID or file path contains ``..`` is always
rejected, and a document with one model file whose name has the form of a
shard is accepted exactly when that name is shard ``00001`` of ``00001``.
The other half, that the model preparation script gives the same verdict,
is in ``test_model_prep.py``, which generates its documents with the
strategies of this file.

How the two directions are generated. A valid document is built rule by
rule, over the whole accepted range: one model file with a plain name, one
that is shard 1 of 1, or a split set, with or without a projector, with or
without ``sizing``, null and integer settings, and keys the rules ignore.
An invalid document is a valid one with one to three faults, each of which
breaks one known rule and none that is checked before it. The faults are
applied from the last-checked rule to the first-checked one, so the
expected field is that of the fault whose rule is checked first.

Runs under ``--noconftest`` and needs only pytest and Hypothesis.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_property_repository_validation.py \
        -q -p no:cacheprovider --noconftest
"""
import copy
import dataclasses
import json
import os
import string
import tempfile
from typing import Any, Callable, NamedTuple, Tuple

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from llamacpp_runtime.repository import (
    RepositoryInvalid,
    parse_document,
    parse_repository,
)

ALNUM = string.ascii_letters + string.digits
NAME_CHARS = ALNUM + "._-"
HEX = "0123456789abcdef"
SETTINGS = ("ctx_size", "image_min_tokens", "image_max_tokens",
            "cache_ram_mib", "target_gpu_memory_mib")
SIZING_INTEGERS = ("trained_context", "gpu_weights_bytes",
                   "host_resident_bytes", "host_resident_small_bytes",
                   "mmproj_bytes", "kv_bytes_per_token")


# ---------------------------------------------------------------------------
# Parsing a document as the device does: from a staged directory
# ---------------------------------------------------------------------------


def parse_staged(document: Any, directory_name: str):
    """``parse_repository`` on ``document`` staged as ``directory_name``."""
    with tempfile.TemporaryDirectory() as root:
        staged = os.path.join(root, directory_name)
        os.mkdir(staged)
        with open(os.path.join(staged, "model.json"), "w",
                  encoding="utf-8") as handle:
            json.dump(document, handle)
        return parse_repository(staged)


# ---------------------------------------------------------------------------
# Valid documents
# ---------------------------------------------------------------------------


def _without_dot_dot(strategy):
    return strategy.filter(lambda text: ".." not in text)


#: A name that starts with a letter or a digit: a path segment, a model name.
segments = _without_dot_dot(st.builds(
    lambda first, rest: first + rest,
    st.sampled_from(ALNUM), st.text(NAME_CHARS, max_size=12)))

model_names = st.builds(
    lambda first, rest: first + rest,
    st.sampled_from(ALNUM), st.text(NAME_CHARS, max_size=40))

repositories = _without_dot_dot(st.builds(
    lambda owner, name: owner + "/" + name,
    segments, st.text(NAME_CHARS, min_size=1, max_size=20)))

revisions = st.text(HEX, min_size=40, max_size=40)
digests = st.text(HEX, min_size=64, max_size=64)
sizes = st.one_of(st.sampled_from([1, 2 ** 50]), st.integers(1, 2 ** 50))

directories = st.lists(segments, max_size=2).map(
    lambda parts: "".join(part + "/" for part in parts))

#: A file name without its extension. It does not end with a full stop,
#: which would make ``..`` with the extension.
stems = segments.filter(lambda text: not text.endswith("."))


def shard_path(stem, index, total):
    """The name of shard ``index`` of ``total`` of the model ``stem``."""
    return "{0}-{1:05d}-of-{2:05d}.gguf".format(stem, index, total)


@st.composite
def model_paths(draw):
    """The paths of a model's files: one file with a plain name, or the
    shards of a split set with shard 00001 first and the others in any
    order. A split set of one shard is one file, named as shard 00001 of
    00001."""
    stem = draw(directories) + draw(stems)
    shards = draw(st.integers(0, 6))
    if shards == 0:
        return [stem + ".gguf"]
    paths = [shard_path(stem, index, shards)
             for index in range(1, shards + 1)]
    return [paths[0]] + draw(st.permutations(paths[1:]))


#: The index and the total of a shard's name: any number of five digits,
#: the ends of the range and the numbers around 1 more often.
shard_numbers = st.one_of(
    st.sampled_from([0, 1, 2, 99999]), st.integers(0, 99999))

#: The names a single model file can have in the form of a shard, except
#: the one that is accepted, shard 00001 of 00001.
lone_shard_paths = st.builds(
    shard_path, st.builds(lambda directory, stem: directory + stem,
                          directories, stems),
    shard_numbers, shard_numbers).filter(
        lambda path: not path.endswith("-00001-of-00001.gguf"))


@st.composite
def file_entries(draw, role, path):
    entry = {"role": role, "path": path, "size": draw(sizes),
             "sha256": draw(digests)}
    if draw(st.booleans()):
        entry["note"] = "a key the rules ignore"
    return entry


@st.composite
def valid_documents(draw):
    """A ``model.json`` that keeps every rule, with its directory name."""
    name = draw(model_names)
    files = [draw(file_entries("model", path)) for path in draw(model_paths())]
    has_projector = draw(st.booleans())
    if has_projector:
        projector = draw(file_entries(
            "mmproj", draw(directories) + "mmproj-" + draw(stems) + ".gguf"))
        files.insert(draw(st.integers(0, len(files))), projector)

    image_min = draw(st.one_of(st.sampled_from([64, 8192]),
                               st.integers(64, 8192)))
    lowest_ctx = max(2048, image_min + 1024) if has_projector else 2048
    ctx_size = draw(st.one_of(st.sampled_from([lowest_ctx, 1048576]),
                              st.integers(lowest_ctx, 1048576)))
    configuration = {
        "ctx_size": ctx_size,
        "image_min_tokens": image_min,
        "image_max_tokens": draw(st.one_of(
            st.none(), st.sampled_from([image_min, 16384]),
            st.integers(image_min, 16384))),
        "cache_ram_mib": draw(st.one_of(
            st.sampled_from([0, 65536]), st.integers(0, 65536))),
        "target_gpu_memory_mib": draw(st.one_of(
            st.none(), st.sampled_from([1024, 1048576]),
            st.integers(1024, 1048576))),
    }

    document = {
        "schema_version": 1,
        "engine": "llamacpp",
        "model_name": name,
        "source": {
            "huggingface_repo": draw(repositories),
            "revision": draw(revisions),
            "files": files,
        },
        "engine_configuration": configuration,
    }
    if draw(st.booleans()):
        document["source"]["requested_revision"] = "main"
        document["comment"] = ["a key the rules ignore"]
    if draw(st.booleans()):
        sizing = {}
        # A trained context that is known, which means above zero, is at
        # least the configured context.
        trained_context = draw(st.sampled_from(["absent", "zero", "known"]))
        if trained_context == "zero":
            sizing["trained_context"] = 0
        elif trained_context == "known":
            sizing["trained_context"] = draw(st.integers(ctx_size, 2 ** 40))
        for key in SIZING_INTEGERS[1:]:
            if draw(st.booleans()):
                sizing[key] = draw(st.integers(0, 2 ** 40))
        # The two names are data: any value is accepted, a string is kept.
        if draw(st.booleans()):
            sizing["architecture"] = draw(st.sampled_from(["qwen4exp", 7]))
        if draw(st.booleans()):
            sizing["kv_source"] = draw(
                st.sampled_from(["measured", "upper-bound", None]))
        document["sizing"] = sizing
    return document


# ---------------------------------------------------------------------------
# Faults: each breaks one rule and none that is checked before it
# ---------------------------------------------------------------------------

#: A value that removes the key it is assigned to.
MISSING = object()


class Fault(NamedTuple):
    """One broken rule. ``rank`` is the rule's place in the order of
    checks, ``field`` the field a rejection must name, and ``apply`` takes
    the document and returns the faulty one."""

    rank: Tuple[Any, ...]
    field: str
    apply: Callable[[Any], Any]


class EntryFault(NamedTuple):
    """A fault in one file entry. The entry is chosen when the fault is
    applied, because a fault in the file set can change the list first."""

    selector: int
    part: int
    suffix: str
    apply: Callable[[Any], Any]

    def resolve(self, document) -> Fault:
        files = document["source"]["files"]
        index = self.selector % len(files)

        def apply(target):
            entries = target["source"]["files"]
            entries[index] = self.apply(entries[index])
            return target

        return Fault((8, index, self.part),
                     "source.files[{0}]{1}".format(index, self.suffix), apply)


def _set(path, value):
    """A function that sets (or, for ``MISSING``, removes) the key at
    ``path``, creating an absent ``sizing`` object on the way."""

    def apply(document):
        target = document
        for key in path[:-1]:
            target = target.setdefault(key, {})
        if value is MISSING:
            target.pop(path[-1], None)
        else:
            target[path[-1]] = value
        return document

    return apply


def _fault(rank, field, path, values):
    return st.sampled_from(values).map(
        lambda value: Fault(rank, field, _set(path, value)))


def _entry_fault(part, suffix, key, values):
    def build(selector, value):
        def apply(entry):
            if key is None:
                return value
            if value is MISSING:
                entry.pop(key, None)
            else:
                entry[key] = value
            return entry

        return EntryFault(selector, part, suffix, apply)

    return st.builds(build, st.integers(0, 99), st.sampled_from(values))


def _entry(role, path):
    return {"role": role, "path": path, "size": 1, "sha256": "0" * 64}


def _models(*paths):
    return [_entry("model", path) for path in paths]


#: File lists whose entries are each valid and that break a rule of the set.
BROKEN_FILE_SETS = [
    # no model file
    [_entry("mmproj", "mmproj.gguf")],
    # two projectors
    _models("model.gguf") + [_entry("mmproj", "a.gguf"),
                             _entry("mmproj", "b.gguf")],
    # several model files that are not a split set
    _models("a.gguf", "b.gguf"),
    _models("a.gguf", "a.gguf"),
    _models("a.gguf", "a-00001-of-00002.gguf", "a-00002-of-00002.gguf"),
    # a split set that shard 00001 does not lead
    _models("a-00002-of-00002.gguf", "a-00001-of-00002.gguf"),
    _models("a-00000-of-00002.gguf", "a-00001-of-00002.gguf"),
    # an incomplete split set
    _models("a-00001-of-00003.gguf", "a-00002-of-00003.gguf"),
    _models("a-00001-of-00003.gguf", "a-00003-of-00003.gguf"),
    _models("a-00001-of-00002.gguf", "a-00001-of-00002.gguf"),
    _models("a-00001-of-00003.gguf", "a-00002-of-00003.gguf",
            "a-00002-of-00003.gguf"),
    # shards of two models
    _models("a-00001-of-00002.gguf", "b-00002-of-00002.gguf"),
    _models("a-00001-of-00002.gguf", "x/a-00002-of-00002.gguf"),
    _models("a-00001-of-00002.gguf", "a-00002-of-00003.gguf"),
    _models("a-00001-of-00002.gguf", "a-2-of-2.gguf"),
    # more shards than the first name says
    _models("a-00001-of-00002.gguf", "a-00002-of-00002.gguf",
            "a-00003-of-00002.gguf"),
]

NOT_AN_OBJECT = [None, [], "text", 5]


def _cross_field(image_min, slack):
    """With a projector, a context below ``image_min_tokens`` plus 1024."""

    def apply(document):
        files = document["source"]["files"]
        if not any(entry["role"] == "mmproj" for entry in files):
            files.append(_entry("mmproj", "mmproj.gguf"))
        configuration = document["engine_configuration"]
        configuration["image_min_tokens"] = image_min
        configuration["image_max_tokens"] = None
        configuration["ctx_size"] = max(2048, image_min + 1023 - slack)
        return document

    return Fault((14,), "engine_configuration.ctx_size", apply)


def _trained_context(fraction):
    """A known trained context below the configured context."""

    def apply(document):
        ctx_size = document["engine_configuration"]["ctx_size"]
        trained = 1 + int(fraction * (ctx_size - 2))
        document.setdefault("sizing", {})["trained_context"] = trained
        return document

    return Fault((16,), "engine_configuration.ctx_size", apply)


def _image_max_below_min():
    def apply(document):
        configuration = document["engine_configuration"]
        configuration["image_max_tokens"] = (
            configuration["image_min_tokens"] - 1)
        return document

    return Fault((13, 2), "engine_configuration.image_max_tokens", apply)


#: A valid model name that no generated document is staged as: it is longer
#: than any generated name.
OTHER_MODEL_NAME = "another-model." + "0" * 50


def _setting_fault(index, values):
    key = SETTINGS[index]
    return _fault((13, index), "engine_configuration." + key,
                  ("engine_configuration", key), values)


static_faults = st.one_of(
    st.sampled_from(NOT_AN_OBJECT).map(
        lambda value: Fault((0,), "model.json", lambda document: value)),
    _fault((1,), "schema_version", ("schema_version",),
           [MISSING, 0, 2, "1", 1.0, True, None]),
    _fault((2,), "engine", ("engine",),
           [MISSING, "vllm", "LLAMACPP", "", "llamacpp\n", 5, None]),
    _fault((3,), "model_name", ("model_name",),
           [MISSING, 5, None, "", ".hidden", "-name", "a/b", "a" * 129,
            "name\n", "na\u00efve", "a b", OTHER_MODEL_NAME]),
    _fault((4,), "source", ("source",), [MISSING] + NOT_AN_OBJECT),
    _fault((5,), "source.huggingface_repo", ("source", "huggingface_repo"),
           [MISSING, 5, None, "noslash", "a/b/c", "/b", "a/", "-a/b",
            "org/na me", "org/name\n", "org/na..me", "../x", "a/..",
            "..a/b"]),
    _fault((6,), "source.revision", ("source", "revision"),
           [MISSING, 5, None, "main", "a" * 39, "a" * 41, "A" * 40,
            "g" * 40, "a" * 40 + "\n"]),
    _fault((7,), "source.files", ("source", "files"),
           [MISSING, {}, "text", None, [],
            [_entry("model", "model.gguf")] * 101]),
    st.sampled_from(BROKEN_FILE_SETS).map(
        lambda files: Fault((9,), "source.files",
                            _set(("source", "files"), copy.deepcopy(files)))),
    # one model file that is a shard of a split model, for every index and
    # total but shard 00001 of 00001
    lone_shard_paths.map(
        lambda path: Fault((9,), "source.files",
                           _set(("source", "files"), _models(path)))),
    _fault((10,), "engine_configuration", ("engine_configuration",),
           [MISSING] + NOT_AN_OBJECT),
    st.sampled_from(["enable_thinking", "n_gpu_layers", "", "CTX_SIZE",
                     "ctx-size"]).map(
        lambda key: Fault((11,), "engine_configuration",
                          _set(("engine_configuration", key), True))),
    st.sampled_from(range(len(SETTINGS))).map(
        lambda index: Fault(
            (12, index), "engine_configuration." + SETTINGS[index],
            _set(("engine_configuration", SETTINGS[index]), MISSING))),
    _setting_fault(0, [2047, 1048577, -1, "4096", 4096.0, True, None]),
    _setting_fault(1, [63, 8193, None, "64", 64.5, False]),
    _setting_fault(2, [16385, "1024", 1024.5, True]),
    st.just(_image_max_below_min()),
    _setting_fault(3, [-1, 65537, None, "0", 0.5, True]),
    _setting_fault(4, [1023, 1048577, 0, "32768", 1024.5, False]),
    st.builds(_cross_field, st.integers(1025, 8192), st.integers(0, 4096)),
    _fault((15,), "sizing", ("sizing",), NOT_AN_OBJECT),
    st.builds(
        lambda index, value: Fault(
            (15, index), "sizing." + SIZING_INTEGERS[index],
            _set(("sizing", SIZING_INTEGERS[index]), value)),
        st.sampled_from(range(len(SIZING_INTEGERS))),
        st.sampled_from([-1, 1.5, "1", True, None, [1]])),
    st.builds(_trained_context,
              st.floats(0, 1, allow_nan=False, exclude_max=True)),
)

entry_faults = st.one_of(
    _entry_fault(-1, "", None, NOT_AN_OBJECT),
    _entry_fault(0, ".role", "role",
                 [MISSING, "weights", "MODEL", "", 1, None]),
    _entry_fault(1, ".path", "path",
                 [MISSING, 5, None, "", "model.bin", "model.GGUF", "/abs.gguf",
                  "a//b.gguf", "../x.gguf", "x/../y.gguf", "a..b.gguf",
                  "x/..gguf", ".hidden.gguf", "dir/.hidden.gguf", "-x.gguf",
                  "a\\b.gguf", "a b.gguf", "\u00fc.gguf", "x.gguf\n",
                  "a" * 251 + ".gguf", ("a" * 99 + "/") * 3 + "x.gguf"]),
    _entry_fault(2, ".size", "size",
                 [MISSING, 0, -1, 2 ** 50 + 1, 1.5, "1", True, None]),
    _entry_fault(3, ".sha256", "sha256",
                 [MISSING, 5, None, "a" * 63, "a" * 65, "A" * 64, "g" * 64,
                  "a" * 64 + "\n"]),
)


def apply_faults(document, faults) -> Tuple[Any, Fault]:
    """``document`` with every fault applied, and the fault whose rule is
    checked first. Faults go in from the last-checked rule to the first."""
    static = [fault for fault in faults if isinstance(fault, Fault)]
    entries = [fault for fault in faults if isinstance(fault, EntryFault)]
    applied = []
    for fault in sorted((f for f in static if f.rank >= (9,)),
                        key=lambda f: f.rank, reverse=True):
        document = fault.apply(document)
        applied.append(fault)
    resolved = [fault.resolve(document) for fault in entries]
    for fault in sorted(resolved + [f for f in static if f.rank < (9,)],
                        key=lambda f: f.rank, reverse=True):
        document = fault.apply(document)
        applied.append(fault)
    return document, min(applied, key=lambda f: f.rank)


# ---------------------------------------------------------------------------
# Property 2
# ---------------------------------------------------------------------------


@settings(deadline=None)
@given(document=valid_documents())
def test_a_document_that_keeps_every_rule_is_accepted(document):
    """**Feature: llamacpp-engine-support, Property 2: Repository validation exactness**

    **Validates: Requirements 3.4, 6.4**

    For any document that keeps every rule, ``parse_repository`` returns a
    specification that holds the document's values: the files in list
    order, the first ``model`` file first among the model files, the
    projector exactly when one is listed, every setting, and ``sizing``
    exactly when the document has it.
    """
    spec = parse_staged(document, document["model_name"])

    source = document["source"]
    assert spec.model_name == document["model_name"]
    assert spec.huggingface_repo == source["huggingface_repo"]
    assert spec.revision == source["revision"]
    assert [dataclasses.asdict(entry) for entry in spec.files] == [
        {key: entry[key] for key in ("role", "path", "size", "sha256")}
        for entry in source["files"]]
    assert (dataclasses.asdict(spec.engine_configuration)
            == document["engine_configuration"])

    listed_models = [e["path"] for e in source["files"] if e["role"] == "model"]
    assert [entry.path for entry in spec.model_files] == listed_models
    projectors = [e["path"] for e in source["files"] if e["role"] == "mmproj"]
    if projectors:
        assert spec.mmproj_file.path == projectors[0]
    else:
        assert spec.mmproj_file is None

    if "sizing" not in document:
        assert spec.sizing is None
    else:
        sizing = document["sizing"]
        for key in SIZING_INTEGERS:
            assert getattr(spec.sizing, key) == sizing.get(key)
        for key in ("architecture", "kv_source"):
            value = sizing.get(key)
            assert getattr(spec.sizing, key) == (
                value if isinstance(value, str) else None)

    # The parsed form is the same from a file and from the document.
    assert parse_document(document, document["model_name"]) == spec


@settings(deadline=None)
@given(document=valid_documents(),
       faults=st.lists(st.one_of(static_faults, entry_faults),
                       min_size=1, max_size=3))
def test_a_rejection_names_the_first_violated_field(document, faults):
    """**Feature: llamacpp-engine-support, Property 2: Repository validation exactness**

    **Validates: Requirements 3.4, 6.4, 17.4**

    For any valid document with one to three faults, ``parse_repository``
    rejects it and names the field of the fault whose rule is checked
    first, with a reason.
    """
    directory_name = document["model_name"]
    faulty, first = apply_faults(document, faults)

    with pytest.raises(RepositoryInvalid) as raised:
        parse_staged(faulty, directory_name)

    error = raised.value
    assert error.field == first.field, error
    assert error.reason
    assert str(error) == "{0}: {1}".format(error.field, error.reason)
    assert len(error.reason) < 400


@settings(deadline=None)
@given(document=valid_documents(), index=shard_numbers, total=shard_numbers,
       stem=st.builds(lambda directory, stem: directory + stem,
                      directories, stems),
       data=st.data())
def test_a_single_model_file_named_as_a_shard_must_be_shard_1_of_1(
        document, index, total, stem, data):
    """**Feature: llamacpp-engine-support, Property 2: Repository validation exactness**

    **Validates: Requirements 3.4, 6.4**

    For any valid document and any index and total, the document with its
    model files replaced by one file whose name has the form of a shard is
    accepted exactly when that name is shard ``00001`` of ``00001``, and a
    rejection names ``source.files``. The engine is given the first model
    file and looks for every shard that its name counts, so shard 1 of 3
    alone, or shard 2 alone, could not be loaded.
    """
    path = shard_path(stem, index, total)
    files = [entry for entry in document["source"]["files"]
             if entry["role"] != "model"]
    files.insert(data.draw(st.integers(0, len(files)), label="position"),
                 _entry("model", path))
    document["source"]["files"] = files

    if (index, total) == (1, 1):
        spec = parse_staged(document, document["model_name"])
        assert [entry.path for entry in spec.model_files] == [path]
    else:
        with pytest.raises(RepositoryInvalid) as raised:
            parse_staged(document, document["model_name"])
        assert raised.value.field == "source.files"
        assert repr(path) in raised.value.reason


def _with_dot_dot(valid_value):
    """Texts that contain ``..``: the valid value with ``..`` put in at any
    place, which the field's pattern may still allow, and any text."""
    inserted = st.integers(0, len(valid_value)).map(
        lambda at: valid_value[:at] + ".." + valid_value[at:])
    anything = st.builds(lambda before, after: before + ".." + after,
                         st.text(max_size=20), st.text(max_size=20))
    return st.one_of(inserted, anything)


@settings(deadline=None)
@given(document=valid_documents(), data=st.data())
def test_dot_dot_is_always_rejected(document, data):
    """**Feature: llamacpp-engine-support, Property 2: Repository validation exactness**

    **Validates: Requirements 17.4**

    For any valid document, putting ``..`` into the repository ID or into
    the path of any file makes ``parse_repository`` reject it and name that
    field, whatever the rest of the value looks like.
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

    with pytest.raises(RepositoryInvalid) as raised:
        parse_staged(document, document["model_name"])

    assert raised.value.field == field
    assert ".." in raised.value.reason


# ---------------------------------------------------------------------------
# Fixed cases
# ---------------------------------------------------------------------------

#: The shape of a registered model with three shards and a projector. The
#: digests are made up.
EXAMPLE = {
    "schema_version": 1,
    "engine": "llamacpp",
    "model_name": "qwen4-35b-a3b-q4-k-m",
    "source": {
        "huggingface_repo": "ggml-org/Qwen4-35B-A3B-GGUF",
        "revision": "a13293c9b6e09d4a3d767b3f5cad8e0b8491eb11",
        "files": [
            {"role": "model", "size": 10948032, "sha256": "1" * 64,
             "path": "Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf"},
            {"role": "model", "size": 27989660224, "sha256": "2" * 64,
             "path": "Qwen4-35B-A3B-Q4_K_M-00002-of-00003.gguf"},
            {"role": "model", "size": 4897230240, "sha256": "3" * 64,
             "path": "Qwen4-35B-A3B-Q4_K_M-00003-of-00003.gguf"},
            {"role": "mmproj", "size": 614194208, "sha256": "4" * 64,
             "path": "mmproj-Qwen4-35B-A3B-Q8_0.gguf"},
        ],
    },
    "engine_configuration": {
        "ctx_size": 32768, "image_min_tokens": 1024, "image_max_tokens": None,
        "cache_ram_mib": 2048, "target_gpu_memory_mib": 32768,
    },
    "sizing": {
        "architecture": "qwen4exp", "trained_context": 1048576,
        "gpu_weights_bytes": 20826250281, "host_resident_bytes": 12060595323,
        "host_resident_small_bytes": 540341699, "mmproj_bytes": 614194208,
        "kv_bytes_per_token": 25600, "kv_source": "measured",
    },
}


def test_the_example_document_is_accepted():
    spec = parse_staged(EXAMPLE, "qwen4-35b-a3b-q4-k-m")

    assert spec.model_name == "qwen4-35b-a3b-q4-k-m"
    assert spec.model_files[0].path == "Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf"
    assert len(spec.model_files) == 3
    assert spec.mmproj_file.path == "mmproj-Qwen4-35B-A3B-Q8_0.gguf"
    assert spec.engine_configuration.ctx_size == 32768
    assert spec.engine_configuration.image_max_tokens is None
    assert spec.sizing.trained_context == 1048576
    assert spec.sizing.kv_source == "measured"


def test_the_specification_cannot_be_changed():
    spec = parse_staged(EXAMPLE, "qwen4-35b-a3b-q4-k-m")

    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.revision = "0" * 40
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.engine_configuration.ctx_size = 4096


def test_a_directory_staged_under_another_name_is_rejected():
    with pytest.raises(RepositoryInvalid) as raised:
        parse_staged(EXAMPLE, "another-name")

    assert raised.value.field == "model_name"
    assert "another-name" in raised.value.reason


@pytest.mark.parametrize("content", [
    None,                       # no model.json in the directory
    b"",                        # an empty file
    b"{",                       # not JSON
    b"\xff\xfe\x00",            # not text
    b"[" * 100000,              # nested too deeply to parse
    b"[1, 2]",                  # JSON, but not an object
])
def test_a_file_that_is_not_a_json_object_is_rejected(content):
    with tempfile.TemporaryDirectory() as root:
        staged = os.path.join(root, "model-a")
        os.mkdir(staged)
        if content is not None:
            with open(os.path.join(staged, "model.json"), "wb") as handle:
                handle.write(content)

        with pytest.raises(RepositoryInvalid) as raised:
            parse_repository(staged)

    assert raised.value.field == "model.json"
    assert raised.value.reason


def test_the_trailing_separator_of_the_directory_is_ignored():
    with tempfile.TemporaryDirectory() as root:
        staged = os.path.join(root, "qwen4-35b-a3b-q4-k-m")
        os.mkdir(staged)
        with open(os.path.join(staged, "model.json"), "w",
                  encoding="utf-8") as handle:
            json.dump(EXAMPLE, handle)

        assert (parse_repository(staged + os.sep)
                == parse_repository(staged))


@pytest.mark.parametrize("path", [
    "a-00001-of-00003.gguf",     # the first shard of three, alone
    "a-00002-of-00003.gguf",     # another shard, alone
    "a-00003-of-00003.gguf",
    "a-00002-of-00002.gguf",
    "a-00002-of-00001.gguf",     # more than the name's total
    "a-00000-of-00001.gguf",     # shards count from 1
    "a-00001-of-00000.gguf",
    "a-00000-of-00000.gguf",
    "a-00001-of-99999.gguf",
    "x/a-00001-of-00002.gguf",   # in a directory of the repository
])
def test_a_single_model_file_that_is_a_shard_of_a_split_model_is_rejected(
        path):
    """One model file whose name has the form of a shard is held to the
    split rule: the engine would look for the shards its name counts."""
    document = copy.deepcopy(EXAMPLE)
    document["source"]["files"] = [_entry("model", path),
                                   _entry("mmproj", "mmproj.gguf")]

    with pytest.raises(RepositoryInvalid) as raised:
        parse_staged(document, document["model_name"])

    assert raised.value.field == "source.files"
    assert repr(path) in raised.value.reason
    assert "\"model\" files" not in raised.value.reason


def test_a_single_model_file_named_as_shard_1_of_1_is_accepted():
    document = copy.deepcopy(EXAMPLE)
    document["source"]["files"] = [_entry("model", "a-00001-of-00001.gguf")]

    spec = parse_staged(document, document["model_name"])

    assert [entry.path for entry in spec.model_files] == [
        "a-00001-of-00001.gguf"]


@pytest.mark.parametrize("path", [
    "model.gguf",
    "a-0001-of-0003.gguf",        # four digits
    "a-000001-of-000003.gguf",    # six digits
    "a-00001-of-00003-q4.gguf",   # the counts are not the end of the name
    "a_00002-of-00003.gguf",      # no hyphen before the index
    "00002-of-00003.gguf",
    "a-00002_of_00003.gguf",
    "a-00002-OF-00003.gguf",
])
def test_a_single_model_file_with_a_plain_name_is_a_model_of_one_file(path):
    """A name that does not have the form of a shard is a plain name,
    whatever digits it holds."""
    document = copy.deepcopy(EXAMPLE)
    document["source"]["files"] = [_entry("model", path)]

    spec = parse_staged(document, document["model_name"])

    assert [entry.path for entry in spec.model_files] == [path]


def test_without_a_projector_the_context_may_be_below_the_image_rule():
    document = copy.deepcopy(EXAMPLE)
    document["source"]["files"] = [_entry("model", "model.gguf")]
    document["engine_configuration"].update(
        ctx_size=2048, image_min_tokens=8192)

    assert parse_staged(
        document, document["model_name"]).engine_configuration.ctx_size == 2048

    document["source"]["files"].append(_entry("mmproj", "mmproj.gguf"))
    with pytest.raises(RepositoryInvalid) as raised:
        parse_staged(document, document["model_name"])
    assert raised.value.field == "engine_configuration.ctx_size"
