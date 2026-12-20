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
"""Static pins for what the image builds leave out of a checkout: Python
bytecode (``src/backend/.dockerignore``, ``src/edgemlsdk/.dockerignore``).

A build sends a directory of the checkout to Docker as its build context:
``src/edgemlsdk`` for the SDK builder image (``src/edgemlsdk/build.sh``),
``src/backend`` for the backend image and ``src/frontend`` for the web UI
image (``src/docker-compose.yaml``). Tests that run on a checkout leave
``__pycache__`` directories beside the Python sources, and the test gate at
the end of every build is one of them. Git ignores those directories, so the
checkout of a build server keeps them. Without an ignore file the next
build's ``COPY`` of a directory takes them into the image. Its layer is then
another layer than the one kept from the build before, and that step and
every step after it run again: all installs, at the newest versions of that
day wherever no version is named.

What is pinned:

* each build context that holds Python sources has a ``.dockerignore`` with
  exactly the lines below, and no Dockerfile in it has an ignore file of its
  own (``Dockerfile.jp6.dockerignore``), which Docker would read in place of
  the context's;
* the lines keep bytecode out at every depth of the context, whichever
  interpreter or test tool wrote it. A line of ``.gitignore`` does not: in a
  ``.dockerignore`` a pattern without ``**/`` in front matches in the root of
  the context only;
* the lines keep nothing else out. What an ignore file keeps out of a build
  context is missing in the image, and no build step reports it. So every
  file found in a context is checked, and examples of the files that a build
  stages there for the image. One path besides bytecode is kept out, in the
  backend's context: the copy of the SDK builder's ``.dockerignore`` that
  ``build-custom.sh`` stages there with the rest of ``src/edgemlsdk``, so
  that no image holds it;
* the image builds still use the three build contexts above, and the one
  without an ignore file, ``src/frontend``, holds no Python source.

Text-only, no docker. The patterns are read with the rules of Docker's
matcher for the forms that the lines use. A line of another form fails, so
that no line is added whose effect this file cannot judge. Runs under
``--noconftest``.

Run (finite, non-watch):
    python3 -m pytest test/backend-test/build_save_pkgs/test_build_context_ignore.py \
        -p no:cacheprovider --noconftest -v
"""
import os
import re

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))

BYTECODE = ("**/__pycache__", "**/*.pyc")
#: Where build-custom.sh stages its copy of src/edgemlsdk/.dockerignore, in the
#: backend's build context.
STAGED_SDK_IGNORE = "edgemlsdk/edgemlsdk/.dockerignore"
#: Build context -> the lines of its .dockerignore.
IGNORE_LINES = {
    "src/backend": BYTECODE + (STAGED_SDK_IGNORE,),
    "src/edgemlsdk": BYTECODE,
}
#: Build context -> what its lines keep out besides bytecode.
ALSO_KEPT_OUT = {"src/backend": (STAGED_SDK_IGNORE,)}
#: The build context without an ignore file. It holds no Python source.
NOT_COVERED = ("src/frontend",)
COVERED = sorted(IGNORE_LINES)

#: Bytecode as it lies in a build context after tests ran on the checkout.
BYTECODE_PATHS = (
    "__pycache__",
    "__pycache__/app.cpython-310.pyc",
    "edge_ml1_p_camera_management/__pycache__",
    "edge_ml1_p_camera_management/__pycache__/aravis_functions.cpython-310.pyc",
    # the interpreter of the other variants
    "edge_ml1_p_camera_management/__pycache__/aravis_functions.cpython-311.pyc",
    # pytest's own, for a test file that lies beside the sources
    "stream_ingest/__pycache__/connection_test.cpython-310-pytest-9.2.0.pyc",
    "utils/__pycache__/constants.cpython-311.opt-1.pyc",
    # the SDK builder's context, and its staged copy in the backend's
    "src/test/longevity/__pycache__/deploy.cpython-310.pyc",
    "edgemlsdk/edgemlsdk/src/test/longevity/__pycache__/deploy.cpython-311.pyc",
    # bytecode beside its source, as `compileall -b` writes it
    "legacy.pyc",
    "dao/legacy.pyc",
    "a/b/c/d/e/legacy.pyc",
)
#: Names that only look like bytecode.
NOT_BYTECODE_PATHS = (
    "pycache",
    "my__pycache__/notes.py",
    "utils/__pycache__.py",
    "utils/constants.py",
    "utils/constants.pyc.txt",
    "utils/pyc",
)
#: Build context -> examples of what a build stages there for the image.
STAGED_BY_A_BUILD = {
    "src/backend": (
        "edgemlsdk/PanoramaSDK.deb",
        "edgemlsdk/panorama-1.0-py3-none-any.whl",
        "edgemlsdk/triton_installation_files.tar.gz",
        "edgemlsdk/edgemlsdk/src/conanfile.py",
        "edgemlsdk/edgemlsdk/src/test/longevity/deploy.py",
        "edgemlsdk/edgemlsdk/extracted-debs/debs/openssl.deb",
        "edge_ml1_p_camera_management/onnxruntime-wheels/"
        "onnxruntime_gpu-1.20.1-cp311-cp311-linux_aarch64.whl",
    ),
    "src/edgemlsdk": (
        "cached-debs/openssl.deb",
    ),
}

_NAME = r"(?:[A-Za-z0-9_.-]|\*(?!\*))+"
_READABLE = re.compile(r"(?:\*\*/)?%s(?:/%s)*" % (_NAME, _NAME))


def _read(relative):
    with open(os.path.join(REPO_ROOT, relative), encoding="utf-8") as handle:
        return handle.read()


def patterns_of(context):
    """The patterns of a build context's ``.dockerignore``, as Docker reads
    the file: a line that begins with ``#`` is a comment, an empty line counts
    for nothing, and blanks around a pattern are dropped."""
    relative = context + "/.dockerignore"
    assert os.path.isfile(os.path.join(REPO_ROOT, relative)), (
        "%s is missing. The image build with %s as its build context then takes the "
        "bytecode of a checkout into the image, and the steps after its COPY run again at "
        "every build (see the head of this file)." % (relative, context))
    lines = _read(relative).splitlines()
    return tuple(line.strip() for line in lines if not line.startswith("#") and line.strip())


def pattern_regex(pattern):
    """One pattern as a regular expression, by the rules of Docker's matcher
    for the forms that the lines use: a name stands for itself, ``*`` for any
    characters but ``/``, and ``**/`` in front for any number of directories,
    none included. Any other form is refused."""
    if not _READABLE.fullmatch(pattern) or {".", ".."} & set(pattern.split("/")):
        raise ValueError(
            "this file cannot judge the pattern %r: it reads names, `*` within a name and "
            "`**/` in front. Give pattern_regex Docker's rule for the new form first." % pattern)
    anywhere = pattern.startswith("**/")
    rest = pattern[3:] if anywhere else pattern
    body = "".join("[^/]*" if char == "*" else re.escape(char) for char in rest)
    return re.compile(("(?:.*/)?" if anywhere else "") + body)


def kept_out(patterns, path):
    """Whether ``patterns`` keep ``path`` out of a build context. Docker keeps
    a path out when a pattern matches it or a directory above it."""
    parts = path.split("/")
    path_and_above = ["/".join(parts[:end]) for end in range(1, len(parts) + 1)]
    return any(pattern_regex(pattern).fullmatch(candidate)
               for pattern in patterns for candidate in path_and_above)


def is_bytecode(path):
    return "__pycache__" in path.split("/") or path.endswith(".pyc")


def walk(context, enter=lambda path: True):
    """Every directory and file under a build context, as a path within it. A
    directory for which ``enter`` says no is listed and not entered."""
    top = os.path.join(REPO_ROOT, context)
    for folder, directories, files in os.walk(top):
        inside = os.path.relpath(folder, top).replace(os.sep, "/")
        prefix = "" if inside == "." else inside + "/"
        directories.sort()
        for name in directories + sorted(files):
            yield prefix + name
        directories[:] = [name for name in directories if enter(prefix + name)]


@pytest.mark.parametrize("context", COVERED)
class TestTheIgnoreFiles:
    def test_the_file_holds_exactly_its_lines(self, context):
        assert patterns_of(context) == IGNORE_LINES[context], (
            "%s/.dockerignore does not hold exactly its lines. A line less lets bytecode "
            "into the image build again. A line more keeps something out of the image "
            "without an error. An intended change goes into IGNORE_LINES as well, and "
            "every test of this file then judges it." % context)

    def test_no_dockerfile_has_an_ignore_file_of_its_own(self, context):
        """Docker looks for ``<name of the Dockerfile>.dockerignore`` beside
        the Dockerfile first, and reads the context's ``.dockerignore`` only
        when there is none. The Dockerfiles lie in the root of their
        context."""
        own = sorted(name for name in os.listdir(os.path.join(REPO_ROOT, context))
                     if name.endswith(".dockerignore") and name != ".dockerignore")
        assert not own, (
            "%s holds %s. Docker reads such a file in place of %s/.dockerignore for the "
            "Dockerfile it is named after, so that image build takes bytecode again. Put "
            "the lines into %s/.dockerignore." % (context, ", ".join(own), context, context))


@pytest.mark.parametrize("context", COVERED)
class TestBytecodeIsKeptOut:
    @pytest.mark.parametrize("path", BYTECODE_PATHS)
    def test_at_every_depth_and_from_every_writer(self, context, path):
        assert kept_out(patterns_of(context), path), (
            "%s/.dockerignore lets %s into the build context" % (context, path))

    @pytest.mark.parametrize("path", NOT_BYTECODE_PATHS)
    def test_a_name_that_only_looks_like_bytecode_stays(self, context, path):
        assert not kept_out(patterns_of(context), path)


class TestTheRulesOfDockersMatcher:
    def test_a_line_of_gitignore_matches_in_the_root_only(self):
        """Why each pattern has ``**/`` in front. ``.gitignore`` names the
        same files with ``__pycache__/`` and ``*.pyc``, and git applies such a
        line at every depth. Docker does not."""
        as_in_gitignore = ("__pycache__", "*.pyc")
        assert kept_out(as_in_gitignore, "__pycache__/app.cpython-310.pyc")
        assert kept_out(as_in_gitignore, "legacy.pyc")
        assert not kept_out(as_in_gitignore, "utils/__pycache__/constants.cpython-310.pyc")
        assert not kept_out(as_in_gitignore, "dao/legacy.pyc")

    def test_a_matched_directory_keeps_out_what_lies_below_it(self):
        assert kept_out(("**/__pycache__",), "dao/__pycache__/notes.txt")
        assert not kept_out(("**/*.pyc",), "dao/__pycache__/notes.txt")

    @pytest.mark.parametrize("line", [
        "!**/__pycache__/keep.pyc",
        "**",
        "dao/**/legacy.pyc",
        "__pycache__/",
        "/__pycache__",
        "./__pycache__",
        "?.pyc",
        "[ab].pyc",
        "# a comment that does not begin in the first column",
    ])
    def test_a_line_of_another_form_is_refused(self, line):
        with pytest.raises(ValueError):
            kept_out((line,), "dao/__pycache__/dao.cpython-310.pyc")


@pytest.mark.parametrize("context", COVERED)
class TestNothingElseIsKeptOut:
    def test_no_file_found_in_the_context(self, context):
        """Every directory and file that lies in the context now. In a
        checkout without bytecode nothing at all is kept out. After tests ran
        on the checkout, or after a build staged its files, only bytecode is,
        and the path of ALSO_KEPT_OUT."""
        patterns = patterns_of(context)
        walked = list(walk(context, enter=lambda path: not kept_out(patterns, path)))
        # Guards against a walk that reads nothing and therefore reports nothing.
        assert "Dockerfile" in walked and any(path.endswith(".py") for path in walked), (
            "%s was not read: %d paths" % (context, len(walked)))
        wrongly = [path for path in walked
                   if kept_out(patterns, path) and not is_bytecode(path)
                   and path not in ALSO_KEPT_OUT.get(context, ())]
        assert not wrongly, (
            "%s/.dockerignore keeps out of the image build what is not bytecode:\n  %s"
            % (context, "\n  ".join(wrongly)))

    def test_what_a_build_stages_for_the_image_stays(self, context):
        for path in STAGED_BY_A_BUILD[context]:
            assert not kept_out(patterns_of(context), path), (
                "%s/.dockerignore keeps %s out, which a build puts there for the image"
                % (context, path))


def test_the_copy_of_the_sdk_builders_ignore_file_stays_out_of_the_backend_image():
    """``build-custom.sh`` stages a copy of the whole of ``src/edgemlsdk`` in
    the backend's build context, and the backend's ``COPY edgemlsdk`` takes
    all of it. ``src/edgemlsdk/.dockerignore`` is copied with it. The last
    line of the backend's file keeps that copy out, so that the backend image
    holds what it held before the ignore files, less the bytecode."""
    assert "\ncp -r edgemlsdk backend/edgemlsdk " in _read("build-custom.sh"), (
        "build-custom.sh no longer stages its copy of src/edgemlsdk with "
        "`cp -r edgemlsdk backend/edgemlsdk`. Name the place where the copy of "
        "src/edgemlsdk/.dockerignore lies now, in src/backend/.dockerignore and in "
        "STAGED_SDK_IGNORE, or drop both when no copy is staged any more.")
    assert kept_out(patterns_of("src/backend"), STAGED_SDK_IGNORE)


class TestTheBuildContexts:
    def test_the_image_builds_use_the_three_contexts(self):
        """A new build context needs a decision: when it holds Python
        sources, an ignore file with the lines of BYTECODE."""
        compose = _read("src/docker-compose.yaml")
        named = (re.findall(r"^[ \t]*context:[ \t]*(\S+)[ \t]*$", compose, re.M)
                 + re.findall(r"^[ \t]*build:[ \t]*(\S+)[ \t]*$", compose, re.M))
        contexts = {os.path.normpath(os.path.join("src", name)).replace(os.sep, "/")
                    for name in named}
        assert contexts == {"src/backend", "src/frontend"}, sorted(contexts)

        # The SDK builder image: build.sh enters its own directory and builds with `.`.
        build_sh = _read("src/edgemlsdk/build.sh")
        statement = re.search(r"^docker build \\\n(?:.*\\\n)*.*$", build_sh, re.M)
        assert statement, "src/edgemlsdk/build.sh has no `docker build` statement"
        words = statement.group(0).replace("\\\n", " ").split("||")[0].split()
        assert words[-1] == ".", words
        assert "\npushd $rootDir\n" in build_sh[:statement.start()]
        contexts.add("src/edgemlsdk")

        assert contexts == set(IGNORE_LINES) | set(NOT_COVERED)

    @pytest.mark.parametrize("context", NOT_COVERED)
    def test_a_context_without_an_ignore_file_holds_no_python_source(self, context):
        """Only a Python source gets bytecode beside it. ``node_modules``,
        which git ignores, is not read."""
        def not_node_modules(path):
            return os.path.basename(path) != "node_modules"

        sources = [path for path in walk(context, enter=not_node_modules) if path.endswith(".py")]
        assert not sources, (
            "%s holds Python sources now: %s. Tests that run them leave bytecode in this "
            "build context too. Give it a .dockerignore with the lines of BYTECODE and "
            "name it in IGNORE_LINES." % (context, ", ".join(sources[:5])))
