"""
Vocabulary coverage guard for ``arm64_nvidia`` (spec arm64-nvidia-support,
task 13).

**Property 5: Mirrored maps stay in step**

``arm64_nvidia`` is the Target_Architecture of an arm64 host with an NVIDIA
GPU and no Jetson Linux. Its LocalServer runs the image of the JetPack 7
target, so the Portal names it wherever it names ``arm64_jp7``: in the fixed
sets of architectures, in the maps keyed by an architecture, and in the maps
keyed by a Publish_Target. The values are matched by exact name, so a set
that names ``arm64_jp7`` and not ``arm64_nvidia`` leaves the new architecture
out without any error. This suite reads the first-party sources and fails
when one of them does that.

**Validates: Requirements 7.1, 8.2, 13.5**

What is read (``SCANNED_DIRECTORIES`` and ``SCANNED_FILES``)
    The backend's Lambda functions, the workflow_core layer and the
    first-party modules of the shared layer (Python); the infrastructure
    (TypeScript); the frontend without its tests and fixtures (TypeScript);
    the script that builds the plugin build images (shell); and the module
    of the device that names the device's own architecture (Python).

A site
    A line of code that names a JetPack 7 id of ``ID_PAIRS``. Comments are
    not code. Neither is a Python documentation string (an expression
    statement that is only a string): it is to Python what a ``/** */``
    comment is to TypeScript, and a docstring that names both ids would
    hide the removal of ``arm64_nvidia`` from the code below it.

The rule
    Every JetPack 7 id that a site names needs its arm64 NVIDIA counterpart
    in the same block. A block is a run of lines that no blank line
    interrupts: a set or a map and what is written directly against it. A
    comment line does not end a block, so an entry stays in the block of its
    neighbours when a comment stands between them.

    A fixed number of lines does not work as the block. The entries of
    ``BUILD_PLATFORMS`` for the two architectures stand almost as many lines
    apart as the stream camera floor of ``compute-stack.ts``, which has no
    ``arm64_nvidia`` entry on purpose, stands below the ``arm64_nvidia``
    entry of the map before it: a window wide enough for the first would
    come to cover the second. A blank line separates the two maps.

JetPack-only sites (``JETPACK_ONLY_SITES``)
    A site that names a JetPack 7 id without the counterpart on purpose is
    listed there, by file and by the text of the line, with the reason. An
    entry that matches no site, or whose block has gained the counterpart,
    fails: the list holds what is JetPack-only today and nothing else.

The maps
    The last tests read the two publish-target maps of the model publisher
    and the maps that lead to them from an architecture, as literals out of
    the sources, and check that ``arm64-cuda`` and ``onnx-arm64-cuda``
    resolve to ``aws.edgeml.dda.LocalServer.arm64Nvidia`` and ``aarch64``.

What the scan does not see
    It follows the JetPack 7 ids. A set that never named ``arm64_jp7`` is
    not a site, and neither is code that takes an id apart (a regular
    expression over ``jp5``, ``jp6`` and ``jp7``). When two sets stand in one
    block, the counterpart of one also covers the other.

No module of the Portal is imported, so the suite needs no AWS stand-in. It
runs from edge-cv-portal/backend, with or without conftest:

    python3 -m pytest tests/test_arm64_nvidia_vocabulary_coverage.py \\
        -q -p no:cacheprovider
"""
import ast
import io
import os
import re
import tokenize
from collections import namedtuple

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
#: The repository root: this file is in edge-cv-portal/backend/tests.
REPO_ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))


# --------------------------------------------------------------------------
# The vocabulary
# --------------------------------------------------------------------------

#: ``site`` finds the JetPack 7 id in a line of code, ``counterpart`` the
#: arm64 NVIDIA id that has to stand in the same block.
IdPair = namedtuple("IdPair", "kind jetpack7 site counterpart wanted")

ID_PAIRS = (
    IdPair("catalog constant", "ARCH_ARM64_JP7",
           re.compile(r"ARCH_ARM64_JP7"),
           re.compile(r"ARCH_ARM64_NVIDIA"),
           "ARCH_ARM64_NVIDIA"),
    IdPair("Target_Architecture", "arm64_jp7",
           re.compile(r"arm64_jp7"),
           re.compile(r"arm64_nvidia"),
           "arm64_nvidia"),
    # greengrass_publish.py holds the name of the arm64Nvidia LocalServer in
    # a constant and writes the constant into its map.
    IdPair("LocalServer component", "arm64JP7",
           re.compile(r"arm64JP7"),
           re.compile(r"arm64Nvidia|_ARM64_NVIDIA_LOCAL_SERVER"),
           "arm64Nvidia (or the constant _ARM64_NVIDIA_LOCAL_SERVER)"),
    IdPair("compiled-ONNX Publish_Target", "onnx-jetson-xavier-jp7",
           re.compile(r"onnx-jetson-xavier-jp7"),
           re.compile(r"onnx-arm64-cuda"),
           "onnx-arm64-cuda"),
    # The plain target, not the tail of the compiled-ONNX one.
    IdPair("Publish_Target", "jetson-xavier-jp7",
           re.compile(r"(?<!onnx-)jetson-xavier-jp7"),
           re.compile(r"(?<!onnx-)arm64-cuda"),
           "arm64-cuda"),
    # A quoted JP7 is the Build_Target, or the token a component name is
    # searched for ('jp7' in a lower-cased name). The counterpart is the
    # Build_Target ARM64_NVIDIA, or the token arm64Nvidia.
    IdPair("Build_Target, or the token a component name is searched for",
           "'JP7'",
           re.compile(r"""(['"])(?:JP7|jp7)\1"""),
           re.compile(r"""(['"])(?:ARM64_NVIDIA|arm64Nvidia|arm64nvidia)\1"""),
           "'ARM64_NVIDIA' (or 'arm64Nvidia')"),
    IdPair("Build_Target constant", "TARGET_JP7",
           re.compile(r"TARGET_JP7"),
           re.compile(r"TARGET_ARM64_NVIDIA"),
           "TARGET_ARM64_NVIDIA"),
)


# --------------------------------------------------------------------------
# The sources
# --------------------------------------------------------------------------

#: (area, directory, with its subdirectories, file suffixes). The shared
#: layer's directory also holds the packages vendored for the Lambda runtime,
#: in subdirectories: only the modules directly in it are first-party.
SCANNED_DIRECTORIES = (
    ("backend", "edge-cv-portal/backend/functions", True, (".py",)),
    ("layer",
     "edge-cv-portal/backend/layers/workflow_core/python/workflow_core",
     True, (".py",)),
    ("layer", "edge-cv-portal/backend/layers/shared/python", False, (".py",)),
    ("infrastructure", "edge-cv-portal/infrastructure/lib", True, (".ts",)),
    ("frontend", "edge-cv-portal/frontend/src", True, (".ts", ".tsx")),
)

#: (area, file)
SCANNED_FILES = (
    ("plugin build images",
     "edge-cv-portal/plugin-build-images/build-and-push.sh"),
    ("device", "src/backend/workflow_engine/environment.py"),
)

#: The frontend's test setup: not part of the application.
_FRONTEND_TEST_SETUP = "edge-cv-portal/frontend/src/test/"

#: Sites the scan has to find: one fixed set or map of each area. A scan
#: that loses one of them reads the wrong files or drops code as comment,
#: and its silence would mean nothing.
ANCHOR_SITES = (
    ("backend", "edge-cv-portal/backend/functions/devices.py", "arm64_jp7"),
    ("backend", "edge-cv-portal/backend/functions/greengrass_publish.py",
     "onnx-jetson-xavier-jp7"),
    ("backend", "edge-cv-portal/backend/functions/build_domain.py",
     "TARGET_JP7"),
    ("layer",
     "edge-cv-portal/backend/layers/workflow_core/python/workflow_core/"
     "catalog/models.py", "ARCH_ARM64_JP7"),
    ("infrastructure", "edge-cv-portal/infrastructure/lib/context-helpers.ts",
     "arm64_jp7"),
    ("infrastructure",
     "edge-cv-portal/infrastructure/lib/node-designer-stack.ts", "arm64_jp7"),
    ("frontend",
     "edge-cv-portal/frontend/src/pages/node-designer/types.ts", "arm64_jp7"),
    ("frontend", "edge-cv-portal/frontend/src/pages/builds/types.ts", "'JP7'"),
    ("frontend",
     "edge-cv-portal/frontend/src/pages/deployments/vllmArchGate.ts",
     "jetson-xavier-jp7"),
    ("plugin build images",
     "edge-cv-portal/plugin-build-images/build-and-push.sh", "arm64_jp7"),
    ("device", "src/backend/workflow_engine/environment.py",
     "ARCH_ARM64_JP7"),
)


# --------------------------------------------------------------------------
# JetPack-only sites
# --------------------------------------------------------------------------

#: (file, the code of the line with its whitespace collapsed) -> the reason
#: the line names a JetPack 7 id without the arm64 NVIDIA counterpart.
JETPACK_ONLY_SITES = {
    ("edge-cv-portal/backend/functions/vllm_fit_check.py",
     "'arm64_jp7': 120 * GIB,"):
        "DEVICE_MEMORY_PROFILE_BYTES holds the device memory the fit check "
        "assumes per architecture. No device of the arm64_nvidia target "
        "has been measured, so it has no entry: the fit check then gives no "
        "verdict for the architecture and blocks nothing (design, component "
        "10).",
    ("edge-cv-portal/backend/functions/vllm_fit_check.py",
     "'arm64_jp7': 8 * GIB,"):
        "CO_TENANCY_RESERVATION_BYTES is the memory the fit check assumes "
        "other consumers hold, per architecture. It is read for an "
        "architecture that has a memory profile, and arm64_nvidia has none "
        "(design, component 10).",
    ("edge-cv-portal/infrastructure/lib/compute-stack.ts",
     "arm64_jp7: '1.0.52',"):
        "The stream camera feature floor. A feature floor gets its "
        "arm64_nvidia entry in the change that names the run of the feature "
        "on the Reference_Device (Requirements 9.2 and 9.5); until then the "
        "packager refuses such a workflow for arm64_nvidia, and "
        "test_stream_camera_feature_floor_coverage.py lists the "
        "architecture as unverified.",
}


# --------------------------------------------------------------------------
# Reading a source: its lines of code and its blocks
# --------------------------------------------------------------------------

def _read(relative_path, root=REPO_ROOT):
    path = os.path.join(root, relative_path)
    with io.open(path, encoding="utf-8") as handle:
        return handle.read()


def scanned_sources(root=REPO_ROOT):
    """(area, path relative to the repository root) of every source the
    scan reads, in a fixed order."""
    sources = []
    for area, directory, recursive, suffixes in SCANNED_DIRECTORIES:
        top = os.path.join(root, directory)
        for current, directories, names in os.walk(top):
            directories[:] = sorted(
                name for name in directories
                if recursive and name not in ("__pycache__", "__fixtures__",
                                              "node_modules"))
            for name in sorted(names):
                relative = os.path.relpath(
                    os.path.join(current, name), root).replace(os.sep, "/")
                if not name.endswith(suffixes) or name.endswith(".d.ts"):
                    continue
                if re.search(r"\.test\.tsx?$", name):
                    continue
                if relative.startswith(_FRONTEND_TEST_SETUP):
                    continue
                sources.append((area, relative))
    sources.extend(SCANNED_FILES)
    return sources


def python_code(text):
    """The lines of a Python source without its comments and without its
    documentation strings (expression statements that are only a string)."""
    lines = text.split("\n")
    #: line number -> the (start, end) character spans to take out
    spans = {}
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type == tokenize.COMMENT:
            row, column = token.start
            spans.setdefault(row, []).append((column, len(lines[row - 1])))
    for node in ast.walk(ast.parse(text)):
        if not (isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            continue
        for row in range(node.lineno, node.end_lineno + 1):
            # ast counts columns in UTF-8 bytes
            encoded = lines[row - 1].encode("utf-8")
            first = node.col_offset if row == node.lineno else 0
            last = node.end_col_offset if row == node.end_lineno \
                else len(encoded)
            spans.setdefault(row, []).append((
                len(encoded[:first].decode("utf-8")),
                len(encoded[:last].decode("utf-8"))))
    code = []
    for row, line in enumerate(lines, 1):
        for start, end in sorted(spans.get(row, ()), reverse=True):
            line = line[:start] + line[end:]
        code.append(line)
    return code


def _without_trailing_line_comment(line):
    """A TypeScript line without its ``//`` comment. The comment starts at
    a ``//`` that follows white space outside a string literal: the ``//``
    of a URL follows a colon, and is inside a string."""
    quote = None
    index = 0
    while index < len(line):
        character = line[index]
        if quote:
            if character == "\\":
                index += 2
                continue
            if character == quote:
                quote = None
        elif character in "'\"`":
            quote = character
        elif line.startswith("//", index) and index > 0 \
                and line[index - 1].isspace():
            return line[:index]
        index += 1
    return line


def typescript_code(text):
    """The lines of a TypeScript or TSX source without its comments.

    A comment is a line that starts with ``//``, a block that starts a line
    with ``/*`` or with the ``{/*`` of JSX and runs to its ``*/``, and the
    ``//`` end of a line of code. A ``/*`` inside a line is left as code:
    ``image/*`` and ``src/**/*.ts`` are written in strings.
    """
    code = []
    in_block_comment = False
    for line in text.split("\n"):
        if in_block_comment:
            end = line.find("*/")
            if end < 0:
                code.append("")
            else:
                in_block_comment = False
                code.append(line[end + 2:])
            continue
        stripped = line.lstrip()
        if stripped.startswith("//"):
            code.append("")
        elif stripped.startswith(("/*", "{/*")):
            end = stripped.find("*/", stripped.index("/*") + 2)
            if end < 0:
                in_block_comment = True
                code.append("")
            else:
                code.append(stripped[end + 2:])
        else:
            code.append(_without_trailing_line_comment(line))
    return code


def shell_code(text):
    """The lines of a shell script without its comment lines."""
    return ["" if line.lstrip().startswith("#") else line
            for line in text.split("\n")]


def code_lines(relative_path, text):
    if relative_path.endswith(".py"):
        return python_code(text)
    if relative_path.endswith((".ts", ".tsx")):
        return typescript_code(text)
    if relative_path.endswith(".sh"):
        return shell_code(text)
    raise AssertionError("no reader for %s" % relative_path)


def block_numbers(text):
    """The number of the block of each line: a blank line ends a block."""
    numbers = []
    current = 0
    for line in text.split("\n"):
        if not line.strip():
            current += 1
        numbers.append(current)
    return numbers


# --------------------------------------------------------------------------
# The scan
# --------------------------------------------------------------------------

#: One JetPack 7 id on one line of code. ``text`` is the code of the line
#: with its whitespace collapsed, ``covered`` whether the block of the line
#: names the counterpart.
Site = namedtuple("Site", "area path line pair text covered")


def scan_source(area, relative_path, text):
    """Every site of one source."""
    code = code_lines(relative_path, text)
    blocks = block_numbers(text)
    code_of_block = {}
    for number, line in zip(blocks, code):
        code_of_block.setdefault(number, []).append(line)
    sites = []
    for index, line in enumerate(code):
        if not line.strip():
            continue
        for pair in ID_PAIRS:
            if not pair.site.search(line):
                continue
            covered = any(pair.counterpart.search(other)
                          for other in code_of_block[blocks[index]])
            sites.append(Site(area, relative_path, index + 1, pair,
                              " ".join(line.split()), covered))
    return sites


def scan(root=REPO_ROOT):
    """Every site of every scanned source."""
    sites = []
    for area, relative_path in scanned_sources(root):
        sites.extend(
            scan_source(area, relative_path, _read(relative_path, root)))
    return sites


def describe(site):
    return "%s:%d names %s (%s) without %s in its block: %s" % (
        site.path, site.line, site.pair.jetpack7, site.pair.kind,
        site.pair.wanted, site.text)


@pytest.fixture(scope="module")
def sites():
    return scan()


# --------------------------------------------------------------------------
# 1. The scan reads what it is meant to read
# --------------------------------------------------------------------------

class TestTheScanReadsTheSources:

    def test_every_directory_and_file_of_the_scope_is_there(self):
        sources = scanned_sources()
        for area, directory, _, _ in SCANNED_DIRECTORIES:
            assert any(path.startswith(directory + "/")
                       for _, path in sources), (
                "no source found under %s: the scan of the %s has moved"
                % (directory, area))
        for area, path in SCANNED_FILES:
            assert os.path.isfile(os.path.join(REPO_ROOT, path)), (
                "%s is missing: the scan of the %s has moved" % (path, area))

    def test_tests_fixtures_and_vendored_packages_are_left_out(self):
        paths = [path for _, path in scanned_sources()]
        assert not [path for path in paths if ".test." in path]
        assert not [path for path in paths if "__fixtures__" in path]
        assert not [path for path in paths
                    if path.startswith(_FRONTEND_TEST_SETUP)]
        shared = "edge-cv-portal/backend/layers/shared/python/"
        assert [path for path in paths if path.startswith(shared)]
        assert not [path for path in paths
                    if path.startswith(shared) and "/" in path[len(shared):]]

    @pytest.mark.parametrize("area,path,jetpack7", ANCHOR_SITES)
    def test_a_known_set_of_each_area_is_seen(self, sites, area, path,
                                              jetpack7):
        found = [site for site in sites
                 if site.path == path and site.pair.jetpack7 == jetpack7]
        assert found, (
            "the scan no longer sees %s in %s: it reads the wrong files or "
            "takes code for comment" % (jetpack7, path))
        assert all(site.area == area for site in found)

    def test_every_area_has_sites(self, sites):
        areas = {area for area, _, _, _ in SCANNED_DIRECTORIES}
        areas.update(area for area, _ in SCANNED_FILES)
        assert {site.area for site in sites} == areas


# --------------------------------------------------------------------------
# 2. Property 5: every JetPack 7 id has its counterpart in its block
# --------------------------------------------------------------------------

class TestMirroredSetsAndMaps:

    def test_every_jetpack_7_id_has_its_arm64_nvidia_counterpart(self, sites):
        """**Property 5: Mirrored maps stay in step**

        **Validates: Requirements 7.1, 8.2, 13.5**
        """
        uncovered = [site for site in sites
                     if not site.covered
                     and (site.path, site.text) not in JETPACK_ONLY_SITES]
        assert not uncovered, (
            "%d site(s) name a JetPack 7 id without its arm64 NVIDIA "
            "counterpart. Name the counterpart in the same block (no blank "
            "line between the two), or, when the site is JetPack-only on "
            "purpose, list it in JETPACK_ONLY_SITES with the reason:\n  %s"
            % (len(uncovered), "\n  ".join(describe(s) for s in uncovered)))

    @pytest.mark.parametrize(
        "entry", sorted(JETPACK_ONLY_SITES),
        ids=["%s: %s" % (os.path.basename(path), text)
             for path, text in sorted(JETPACK_ONLY_SITES)])
    def test_a_jetpack_only_entry_is_a_site_without_its_counterpart(
            self, sites, entry):
        path, text = entry
        matching = [site for site in sites
                    if (site.path, site.text) == entry]
        assert matching, (
            "JETPACK_ONLY_SITES lists a line that is no site any more: %s "
            "has no line of code %r that names a JetPack 7 id. Remove the "
            "entry, or correct its text." % (path, text))
        assert any(not site.covered for site in matching), (
            "JETPACK_ONLY_SITES lists %s %r, and its block now names the "
            "arm64 NVIDIA counterpart. Remove the entry." % (path, text))

    def test_every_jetpack_only_entry_gives_its_reason(self):
        for entry, reason in JETPACK_ONLY_SITES.items():
            assert isinstance(reason, str) and len(reason.split()) >= 8, entry


# --------------------------------------------------------------------------
# 3. The rule, on sources written here
# --------------------------------------------------------------------------

def _verdicts(path, source):
    """(line, JetPack 7 id, covered) of each site of ``source``."""
    return [(site.line, site.pair.jetpack7, site.covered)
            for site in scan_source("example", path, source)]


class TestTheRule:

    def test_a_set_with_both_ids_is_covered_and_one_without_is_not(self):
        assert _verdicts("example.py", "\n".join([
            "BOTH = ('arm64_jp6', 'arm64_jp7',",
            "        'arm64_nvidia')",
            "",
            "ONE = ('arm64_jp6', 'arm64_jp7')",
        ])) == [(1, "arm64_jp7", True), (4, "arm64_jp7", False)]

    def test_a_blank_line_ends_the_block_and_a_comment_line_does_not(self):
        assert _verdicts("example.py", "\n".join([
            "ARCHES = [",
            "    'arm64_jp7',",
            "    # the arm64 host with an NVIDIA GPU and no Jetson Linux",
            "    'arm64_nvidia',",
            "]",
            "",
            "FLOORS = {",
            "    'arm64_jp7': '1.0.0',",
            "}",
        ])) == [(2, "arm64_jp7", True), (8, "arm64_jp7", False)]

    def test_each_id_of_a_line_needs_its_own_counterpart(self):
        """A map entry copied for the new architecture with the JetPack 7
        value left in it."""
        assert _verdicts("example.py", "\n".join([
            "TARGETS = {",
            "    'arm64_jp7': 'jetson-xavier-jp7',",
            "    'arm64_nvidia': 'jetson-xavier-jp7',",
            "}",
        ])) == [(2, "arm64_jp7", True), (2, "jetson-xavier-jp7", False),
                (3, "jetson-xavier-jp7", False)]

    def test_the_compiled_onnx_target_is_not_covered_by_the_plain_one(self):
        assert _verdicts("example.py", "\n".join([
            "PLATFORM = {",
            "    'jetson-xavier-jp7': 'aarch64',",
            "    'onnx-jetson-xavier-jp7': 'aarch64',",
            "    'arm64-cuda': 'aarch64',",
            "}",
        ])) == [(2, "jetson-xavier-jp7", True),
                (3, "onnx-jetson-xavier-jp7", False)]
        assert _verdicts("example.py", "\n".join([
            "PLATFORM = {",
            "    'jetson-xavier-jp7': 'aarch64',",
            "    'onnx-jetson-xavier-jp7': 'aarch64',",
            "    'onnx-arm64-cuda': 'aarch64',",
            "}",
        ])) == [(2, "jetson-xavier-jp7", False),
                (3, "onnx-jetson-xavier-jp7", True)]

    def test_a_python_comment_and_a_docstring_do_not_cover_a_site(self):
        assert _verdicts("example.py", "\n".join([
            "def supported():",
            '    """arm64_jp6, arm64_jp7 and arm64_nvidia."""',
            "    return ['arm64_jp6', 'arm64_jp7']  # and arm64_nvidia",
        ])) == [(3, "arm64_jp7", False)]

    def test_a_python_comment_and_a_docstring_are_no_sites(self):
        assert _verdicts("example.py", "\n".join([
            '"""The arm64_jp7 image is built for Thor.',
            "",
            "A second paragraph about arm64JP7.",
            '"""',
            "# 'JP7' builds need Ubuntu 24.04",
            "X = 1  # arm64_jp7",
        ])) == []

    def test_a_python_string_is_code_also_with_a_hash_in_it(self):
        assert _verdicts("example.py", "\n".join([
            "MESSAGE = 'targets: jetson-xavier-jp7 # and arm64-cuda'",
            "",
            "OTHER = 'targets: jetson-xavier-jp7'  # and arm64-cuda",
        ])) == [(1, "jetson-xavier-jp7", True),
                (3, "jetson-xavier-jp7", False)]

    def test_a_reader_of_component_names_needs_the_arm64nvidia_token(self):
        without = "\n".join([
            "def arch(path):",
            '    if "JP7" in path:',
            "        return ARCH_ARM64_JP7",
            "    return ARCH_ARM64_CPU",
        ])
        assert _verdicts("example.py", without) == [
            (2, "'JP7'", False), (3, "ARCH_ARM64_JP7", False)]
        with_it = without.replace(
            "    return ARCH_ARM64_CPU",
            '    if "arm64Nvidia" in path:\n'
            "        return ARCH_ARM64_NVIDIA\n"
            "    return ARCH_ARM64_CPU")
        assert _verdicts("example.py", with_it) == [
            (2, "'JP7'", True), (3, "ARCH_ARM64_JP7", True)]

    def test_typescript_comments_are_no_sites_and_cover_nothing(self):
        assert _verdicts("example.ts", "\n".join([
            "/**",
            " * arm64_jp7 and arm64_nvidia run the same image.",
            " */",
            "export const ARCHES = [",
            "  'arm64_jp7', // arm64_nvidia follows",
            "  // 'arm64_nvidia',",
            "] as const;",
        ])) == [(5, "arm64_jp7", False)]

    def test_a_jsx_comment_is_a_comment(self):
        assert _verdicts("example.tsx", "\n".join([
            "<Box>",
            "  {/* the arm64JP7 LocalServer",
            "      and the arm64Nvidia one */}",
            "  {'arm64JP7'}",
            "</Box>",
        ])) == [(4, "arm64JP7", False)]

    def test_typescript_code_after_a_url_or_a_glob_stays_code(self):
        """``//`` after a colon is a URL and ``/*`` inside a line is a
        pattern: neither starts a comment."""
        assert _verdicts("example.ts", "\n".join([
            "const a = ['https://example.invalid/x', 'arm64_jp7'];",
            "",
            "const b = { accept: 'image/*', arch: 'arm64_jp7' };",
            "const c = 'arm64_nvidia';",
        ])) == [(1, "arm64_jp7", False), (3, "arm64_jp7", True)]

    def test_a_typescript_union_and_an_option_list_are_read(self):
        assert _verdicts("example.ts", "\n".join([
            "export type BuildTarget =",
            "  | 'JP6'",
            "  | 'JP7'",
            "  | 'AMD64';",
        ])) == [(3, "'JP7'", False)]
        assert _verdicts("example.ts", "\n".join([
            "export type BuildTarget =",
            "  | 'JP7'",
            "  | 'ARM64_NVIDIA'",
            "  | 'AMD64';",
        ])) == [(2, "'JP7'", True)]

    def test_a_shell_comment_is_no_site(self):
        assert _verdicts("example.sh", "\n".join([
            "# arm64_jp7 is built from the CUDA 13 base",
            "ALL_ARCHES=(arm64_jp6 arm64_jp7)",
            "",
            "ALL_ARCHES=(arm64_jp6 arm64_jp7 arm64_nvidia)",
        ])) == [(2, "arm64_jp7", False), (4, "arm64_jp7", True)]

    def test_the_text_of_a_site_is_its_code_with_whitespace_collapsed(self):
        site, = scan_source("example", "example.py",
                            "M = {\n    'arm64_jp7':   8 * GIB,   # Thor\n}")
        assert site.text == "'arm64_jp7': 8 * GIB,"
        assert site.line == 2


# --------------------------------------------------------------------------
# 4. The publish-target maps and the maps that lead to them
# --------------------------------------------------------------------------

LOCAL_SERVER_PREFIX = "aws.edgeml.dda.LocalServer."
ARM64_NVIDIA_LOCAL_SERVER = LOCAL_SERVER_PREFIX + "arm64Nvidia"
ARM64_NVIDIA_PLATFORM = "aarch64"
PUBLISH_TARGET = "arm64-cuda"
ONNX_PUBLISH_TARGET = "onnx-arm64-cuda"

_FUNCTIONS = "edge-cv-portal/backend/functions/"
_CATALOG_MODELS = ("edge-cv-portal/backend/layers/workflow_core/python/"
                   "workflow_core/catalog/models.py")
_VLLM_ARCH_GATE_TS = ("edge-cv-portal/frontend/src/pages/deployments/"
                      "vllmArchGate.ts")


class _NotALiteral(Exception):
    pass


def _literal(node, names):
    """The value of a literal: constants, names assigned before, and
    dictionaries, tuples and lists of them."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name) and node.id in names:
        return names[node.id]
    if isinstance(node, ast.Dict) and None not in node.keys:
        return {_literal(key, names): _literal(value, names)
                for key, value in zip(node.keys, node.values)}
    if isinstance(node, ast.Tuple):
        return tuple(_literal(element, names) for element in node.elts)
    if isinstance(node, ast.List):
        return [_literal(element, names) for element in node.elts]
    raise _NotALiteral(ast.dump(node)[:80])


def module_literals(relative_path, names=None, root=REPO_ROOT):
    """The module-level names of a Python source that are assigned a
    literal, read without importing the module. ``names`` holds what the
    module imports from elsewhere (the catalog's constants)."""
    names = dict(names or {})
    for statement in ast.parse(_read(relative_path, root)).body:
        if isinstance(statement, ast.Assign) \
                and len(statement.targets) == 1 \
                and isinstance(statement.targets[0], ast.Name):
            name, value = statement.targets[0].id, statement.value
        elif isinstance(statement, ast.AnnAssign) \
                and isinstance(statement.target, ast.Name) \
                and statement.value is not None:
            name, value = statement.target.id, statement.value
        else:
            continue
        try:
            names[name] = _literal(value, names)
        except _NotALiteral:
            names.pop(name, None)
    return names


def typescript_string_map(relative_path, name, root=REPO_ROOT):
    """The entries of ``const NAME ... = { 'key': 'value', ... }`` in a
    TypeScript source."""
    code = "\n".join(typescript_code(_read(relative_path, root)))
    match = re.search(r"\b%s\b[^=]*=\s*\{(.*?)\}" % re.escape(name), code,
                      re.S)
    assert match, "%s is not defined in %s any more" % (name, relative_path)
    return dict(re.findall(
        r"""['"]([^'"]+)['"]\s*:\s*['"]([^'"]+)['"]""", match.group(1)))


@pytest.fixture(scope="module")
def publisher():
    """greengrass_publish.py: the two publish-target maps."""
    return module_literals(_FUNCTIONS + "greengrass_publish.py")


@pytest.fixture(scope="module")
def packager():
    """workflow_packaging.py: architecture to platform, LocalServer and
    Publish_Targets. Its architecture names are the catalog's constants."""
    return module_literals(_FUNCTIONS + "workflow_packaging.py",
                           module_literals(_CATALOG_MODELS))


@pytest.fixture(scope="module")
def model_packaging():
    """packaging.py: architecture to the target a model is packaged for."""
    return module_literals(_FUNCTIONS + "packaging.py")


@pytest.fixture(scope="module")
def deployment_gate():
    """deployments.py: the target suffix of a vLLM component's name."""
    return module_literals(_FUNCTIONS + "deployments.py")


class TestThePublishTargetMaps:

    @pytest.mark.parametrize("target", [PUBLISH_TARGET, ONNX_PUBLISH_TARGET])
    def test_both_targets_resolve_to_arm64nvidia_and_aarch64(self, publisher,
                                                             target):
        # Validates: Requirements 8.2
        assert publisher["TARGET_TO_LOCAL_SERVER"][target] \
            == ARM64_NVIDIA_LOCAL_SERVER
        assert publisher["TARGET_TO_PLATFORM"][target] \
            == ARM64_NVIDIA_PLATFORM

    @pytest.mark.parametrize("name",
                             ["TARGET_TO_LOCAL_SERVER", "TARGET_TO_PLATFORM"])
    def test_each_map_has_the_counterpart_of_each_jetpack_7_target(
            self, publisher, name):
        """Every map that defines the two JetPack 7 targets defines the two
        arm64 NVIDIA ones."""
        # Validates: Requirements 8.2
        targets = publisher[name]
        assert "jetson-xavier-jp7" in targets
        assert "onnx-jetson-xavier-jp7" in targets
        assert PUBLISH_TARGET in targets
        assert ONNX_PUBLISH_TARGET in targets

    def test_the_two_maps_define_the_same_targets(self, publisher):
        """A target in one map only fails closed at publish time."""
        assert sorted(publisher["TARGET_TO_LOCAL_SERVER"]) \
            == sorted(publisher["TARGET_TO_PLATFORM"])

    def test_no_other_target_resolves_to_arm64nvidia(self, publisher):
        assert sorted(
            target for target, component
            in publisher["TARGET_TO_LOCAL_SERVER"].items()
            if component == ARM64_NVIDIA_LOCAL_SERVER) \
            == [PUBLISH_TARGET, ONNX_PUBLISH_TARGET]


class TestTheMapsThatLeadToThem:

    def test_the_packager_leads_arm64_nvidia_to_the_two_targets(self,
                                                                packager):
        # Validates: Requirements 7.1, 8.2
        assert packager["ARCH_TO_PUBLISH_TARGET"]["arm64_nvidia"] \
            == PUBLISH_TARGET
        assert packager["ARCH_TO_EXTRA_PUBLISH_TARGETS"]["arm64_nvidia"] \
            == (ONNX_PUBLISH_TARGET,)
        assert packager["ARCH_TO_LOCAL_SERVER_COMPONENT"]["arm64_nvidia"] \
            == ARM64_NVIDIA_LOCAL_SERVER
        assert packager["ARCH_TO_GG_PLATFORM"]["arm64_nvidia"] \
            == ARM64_NVIDIA_PLATFORM

    def test_packager_and_publisher_agree_for_every_architecture(
            self, packager, publisher):
        """Each Publish_Target the packager accepts for an architecture
        resolves, in the publisher, to the LocalServer and the platform the
        packager has for that architecture. For arm64_nvidia that is
        arm64Nvidia and aarch64, for arm64_jp7 arm64JP7 and aarch64."""
        # Validates: Requirements 7.1, 8.2
        architectures = sorted(packager["ARCH_TO_PUBLISH_TARGET"])
        assert "arm64_nvidia" in architectures
        assert "arm64_jp7" in architectures
        assert architectures == sorted(packager["ARCH_TO_GG_PLATFORM"])
        assert architectures == sorted(
            packager["ARCH_TO_LOCAL_SERVER_COMPONENT"])
        for architecture in architectures:
            targets = (packager["ARCH_TO_PUBLISH_TARGET"][architecture],) \
                + tuple(packager["ARCH_TO_EXTRA_PUBLISH_TARGETS"].get(
                    architecture, ()))
            for target in targets:
                assert publisher["TARGET_TO_LOCAL_SERVER"][target] \
                    == packager["ARCH_TO_LOCAL_SERVER_COMPONENT"][
                        architecture], (architecture, target)
                assert publisher["TARGET_TO_PLATFORM"][target] \
                    == packager["ARCH_TO_GG_PLATFORM"][architecture], (
                        architecture, target)
        assert packager["ARCH_TO_LOCAL_SERVER_COMPONENT"]["arm64_jp7"] \
            == LOCAL_SERVER_PREFIX + "arm64JP7"

    def test_model_packaging_leads_arm64_nvidia_to_the_two_targets(
            self, model_packaging, publisher):
        # Validates: Requirements 8.2
        assert model_packaging["VLLM_ARCH_TO_TARGET"]["arm64_nvidia"] \
            == PUBLISH_TARGET
        assert model_packaging["ONNX_ARCH_TO_TARGET"]["arm64_nvidia"] \
            == ONNX_PUBLISH_TARGET
        for name in ("VLLM_ARCH_TO_TARGET", "ONNX_ARCH_TO_TARGET"):
            for architecture, target in model_packaging[name].items():
                assert target in publisher["TARGET_TO_LOCAL_SERVER"], (
                    name, architecture)
                assert target in publisher["TARGET_TO_PLATFORM"], (
                    name, architecture)

    def test_the_vllm_maps_from_target_to_architecture_are_the_reverse(
            self, model_packaging, publisher, deployment_gate):
        """packaging.py maps an architecture to its vLLM target; the
        publisher, the deployment gate and the frontend's copy of the gate
        map the target back. The four hold the same pairs."""
        # Validates: Requirements 8.2
        reverse = {target: architecture for architecture, target
                   in model_packaging["VLLM_ARCH_TO_TARGET"].items()}
        assert reverse[PUBLISH_TARGET] == "arm64_nvidia"
        assert reverse["jetson-xavier-jp7"] == "arm64_jp7"
        assert publisher["VLLM_TARGET_TO_ARCH"] == reverse
        assert deployment_gate["VLLM_TARGET_SUFFIX_TO_ARCH"] == reverse
        assert typescript_string_map(
            _VLLM_ARCH_GATE_TS, "VLLM_TARGET_SUFFIX_TO_ARCH") == reverse
