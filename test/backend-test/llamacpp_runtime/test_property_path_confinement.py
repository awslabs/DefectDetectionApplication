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
"""Property test for the paths and the URLs of a model's weights.

**Feature: llamacpp-engine-support, Property 9: Path confinement**

**Validates: Requirements 17.3, 17.4**

For any repository ID, revision and file path, either validation rejects
the triple or ``local_path`` lies inside the weights store and the download
URL has host ``huggingface.co`` and scheme ``https``.

Validation is the parser of the staged ``model.json``. The weights step
confines the paths it builds a second time, so this file also holds what
that second line gives by itself: for any three strings, validated or not,
``local_path`` returns a path below the store or raises, and a weights step
that is handed a repository whose paths lead outside the store fails before
it reads, writes or requests anything.

The generated triples are those the patterns accept, and strings with
``..``, absolute paths, backslashes, empty parts, URL syntax and other
characters, alone and inside otherwise valid triples.

Runs under ``--noconftest`` and needs pytest, Hypothesis and Requests.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_property_path_confinement.py \
        -q -p no:cacheprovider --noconftest
"""
import os
import tempfile
import threading
import urllib.parse

from hypothesis import given, settings
from hypothesis import strategies as st

from llamacpp_runtime import repository, weights
from llamacpp_runtime.repository import (
    EngineConfiguration,
    RepositoryFile,
    RepositoryInvalid,
    RepositorySpec,
)

MODEL = "model-a"
#: A store that does not exist: no path of this file's first two
#: properties is ever opened.
STORE = "/nonexistent-dda-test/llamacpp/weights"

#: Strings that lead out of a directory, or change what a URL means, when
#: they are used as they are.
HOSTILE = (
    "..", "../..", "../../..", "/", "//", "/etc/passwd", "/etc", ".", "./",
    "a/..", "a/../..", "a/../../b", "../weights-2", "..\\..", "a\\..\\b",
    "%2e%2e", "%2e%2e/%2e%2e", "..%2f..", "a//b", "a/./b", "a/b/", " ",
    "", "\x00", "a\x00/b", "\n", "a\nb", "~", "~/x", "$HOME", "@evil.example",
    "evil.example", "//evil.example/x", "?x=1", "#fragment", ":8080",
    "http://evil.example", "https://evil.example", "org/../../..",
    "resolve/main", "..gguf", "x/../../y.gguf", "....//....//x.gguf",
)

hostile_strings = st.one_of(
    st.sampled_from(HOSTILE),
    st.text(max_size=40),
    st.text(alphabet="./\\%:@?#ab-_", max_size=30),
)

repositories = st.one_of(
    st.from_regex(repository.HUGGINGFACE_REPO_PATTERN, fullmatch=True),
    st.sampled_from(["org/model-a", "ggml-org/Qwen4-35B-A3B-GGUF", "a/b",
                     "org/..", "../x", "org/model/extra", "org"]),
    hostile_strings,
    st.builds("{0}/{1}".format, hostile_strings, hostile_strings),
)

revisions = st.one_of(
    st.text(alphabet="0123456789abcdef", min_size=40, max_size=40),
    st.sampled_from(["a" * 40, "main", "A" * 40, "a" * 39, "a" * 41,
                     "../" + "a" * 37, "a" * 38 + "/.", "a" * 37 + "/.."]),
    hostile_strings,
)

file_paths = st.one_of(
    st.from_regex(repository.FILE_PATH_PATTERN, fullmatch=True),
    st.sampled_from(["model-a.gguf", "q4/model-a.gguf",
                     "q4/model-a-00001-of-00003.gguf", "a/b/c/d.gguf",
                     "../model-a.gguf", "q4/../../model-a.gguf",
                     "/model-a.gguf", "model-a.gguf/..", "q4\\model-a.gguf",
                     ".hidden.gguf", "model-a.bin"]),
    hostile_strings,
    st.builds("{0}/{1}.gguf".format, hostile_strings, hostile_strings),
)


def validated(repo, revision, path):
    """Whether validation accepts the triple: the parser of ``model.json``
    with these three values in an otherwise valid document."""
    document = {
        "schema_version": 1, "engine": "llamacpp", "model_name": MODEL,
        "source": {"huggingface_repo": repo, "revision": revision,
                   "files": [{"role": "model", "path": path, "size": 1,
                              "sha256": "0" * 64}]},
        "engine_configuration": {
            "ctx_size": 4096, "image_min_tokens": 1024,
            "image_max_tokens": None, "cache_ram_mib": 0,
            "target_gpu_memory_mib": None},
    }
    try:
        repository.parse_document(document, MODEL)
    except RepositoryInvalid:
        return False
    return True


def is_below(path, directory):
    """Whether the path, as the file system resolves its names, is a path
    below the directory: ``..`` is resolved as a name is."""
    path = os.path.normpath(path)
    return path.startswith(directory.rstrip(os.sep) + os.sep)


@settings(deadline=None)
@given(repo=repositories, revision=revisions, path=file_paths)
def test_a_validated_triple_stays_in_the_store_and_at_huggingface(
        repo, revision, path):
    """**Feature: llamacpp-engine-support, Property 9: Path confinement**

    **Validates: Requirements 17.3, 17.4**

    For any repository ID, revision and file path that validation accepts:
    the local path is the store's directory of the repository at that
    revision and the file's path below it, with no ``..`` and no empty
    part; and the download URL has scheme ``https``, host
    ``huggingface.co`` with no port and no user, no query and no fragment,
    and the path of the file at that revision of the repository.
    """
    if not validated(repo, revision, path):
        return

    local = weights.local_path(STORE, repo, revision, path)

    owner, name = repo.split("/")
    assert local == "{0}/{1}--{2}/{3}/{4}".format(
        STORE, owner, name, revision, path)
    assert is_below(local, STORE)
    parts = local[len(STORE):].split("/")[1:]
    assert all(part not in ("", ".", "..") for part in parts)
    assert is_below(local, weights.model_directory(STORE, repo, revision))

    url = urllib.parse.urlsplit(weights.download_url(repo, revision, path))
    assert url.scheme == "https"
    assert url.netloc == url.hostname == "huggingface.co"
    assert url.path == "/{0}/resolve/{1}/{2}".format(repo, revision, path)
    assert url.query == "" and url.fragment == ""


@settings(deadline=None)
@given(repo=repositories, revision=revisions, path=file_paths)
def test_no_triple_gives_a_local_path_outside_the_store(
        repo, revision, path):
    """**Feature: llamacpp-engine-support, Property 9: Path confinement**

    **Validates: Requirements 17.3**

    For any three strings, validated or not: ``local_path`` raises
    ``WeightsUnavailable``, or returns a normalized path below the store
    and below the repository's directory there; every triple that
    validation accepts gets a path; and whatever the strings hold, the
    download URL keeps the scheme ``https`` and the host
    ``huggingface.co``.
    """
    url = urllib.parse.urlsplit(weights.download_url(repo, revision, path))
    assert url.scheme == "https"
    assert url.netloc == url.hostname == "huggingface.co"

    try:
        local = weights.local_path(STORE, repo, revision, path)
    except weights.WeightsUnavailable as error:
        assert not validated(repo, revision, path)
        assert str(error).startswith((
            "the weights of {0} at {1} are not below the weights store "
            "{2}".format(repo, revision, STORE),
            "the file {0} is not below ".format(path)))
        return

    assert local == os.path.normpath(local)
    assert is_below(local, STORE)
    assert is_below(local, weights.model_directory(STORE, repo, revision))


def refused(store, repo, revision, path):
    try:
        weights.local_path(store, repo, revision, path)
    except weights.WeightsUnavailable:
        return True
    return False


def plant_files_of_another_size(store, repo, revision, names):
    """Put a file of 8 bytes under each of the names into the store's
    directory of the repository, where that is a directory below the store
    that the file system can hold: a name with a NUL byte, or one that is
    too long, is not."""
    try:
        directory = weights.model_directory(store, repo, revision)
        os.makedirs(directory)
    except (weights.WeightsUnavailable, OSError, ValueError):
        return
    for name in names:
        with open(os.path.join(directory, name), "wb") as handle:
            handle.write(b"\0" * 8)


@settings(deadline=None)
@given(repo=repositories, revision=revisions, path=file_paths,
       position=st.integers(0, 2))
def test_a_weights_step_with_a_path_outside_the_store_touches_nothing(
        repo, revision, path, position):
    """**Feature: llamacpp-engine-support, Property 9: Path confinement**

    **Validates: Requirements 17.3**

    For any triple whose local path would lie outside the store, at any
    place among the model's files: the weights step raises
    ``WeightsUnavailable`` with the path's reason, makes no request, and
    leaves the store and the directory that holds it as they were. The
    model's other files lie in the store with another size than is
    registered, so the step would remove them if it examined a file
    before it had confined every path.
    """
    files = [RepositoryFile("model", "model-{0}.gguf".format(index), 3,
                            "0" * 64) for index in range(2)]
    files.insert(position, RepositoryFile("model", path, 3, "0" * 64))
    spec = RepositorySpec(
        model_name=MODEL, huggingface_repo=repo, revision=revision,
        files=tuple(files),
        engine_configuration=EngineConfiguration(4096, 1024, None, 0, None))
    requests = []

    def source(url, headers):
        requests.append(url)
        return 404, {}, iter(())

    with tempfile.TemporaryDirectory() as root:
        store = os.path.join(root, "llamacpp", "weights")
        os.makedirs(store)
        if not refused(store, repo, revision, path):
            return
        plant_files_of_another_size(
            store, repo, revision, ["model-0.gguf", "model-1.gguf"])

        def tree():
            return sorted(
                (directory, tuple(sorted(names)), tuple(sorted(entries)))
                for directory, names, entries in os.walk(root))

        before = tree()
        try:
            weights.ensure_files(
                spec, store, lambda downloaded, total: None,
                threading.Event(), source=source,
                wait=lambda seconds, cancel: None, clock=lambda: 0.0,
                free_space=lambda directory: 2 ** 40)
        except weights.WeightsUnavailable as error:
            assert " not below " in str(error)
        else:
            raise AssertionError("the weights step went on")

        assert requests == []
        assert tree() == before
