# Copyright 2027 Amazon Web Services, Inc.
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
"""The check of the Rainier-VL engine's Python environment at the image
build, and the record that it writes (rainier-vl-engine-support).

``rainier_runtime/engine_env_check.py`` runs under the interpreter of the
engine's virtual environment, as the last step of the image layer that
makes that environment. The tests of the first parts of this file run it in
the same way, in an image of their own: a virtual environment that the test
makes, with stand-ins for the engine's packages, and beside it the layer's
inputs, NVIDIA's libraries, a CUDA toolkit and a stand-in for ``ldconfig``.
No package of the engine is installed, no GPU is needed, and nothing is
read from this host's own libraries.

What is held:

* an image that is whole passes every check and gets its record, with the
  fields of the design's data contract and no time, and the same inputs
  give the same bytes;
* each condition on which the image build has to stop fails the check by
  its name, with exit code 1 and without a record: a broken requirement of
  ``pip check``; an ``import mamba_ssm`` or an ``import causal_conv1d`` that
  fails; a prefill function of ``mamba_ssm`` or a function of
  ``causal_conv1d`` for the fast path that does not import; a module of the
  Zamba2 model whose source does not hold the warning; an ``import torch``
  that fails with the library path of the environment; and a loader's cache
  that resolves ``libcuda.so.1`` to a ``compat`` folder;
* the imports see the packages of the environment and no others, get the
  directories of NVIDIA's libraries as their library path and nothing
  else, and write no bytecode into the environment;
* an input that cannot be read, and a record that cannot be written, end
  the check with exit code 2 and without a record;
* the script's copy of the record's path equals the one definition of it,
  and outside its functions the script imports the standard library
  alone, so that it is imported here without the engine's packages.

The last parts call the script's functions for the cases of one input each:
the source of the Zamba2 module, the loader's cache, the locks, the file
that was replaced, the header, the assembler and the shared objects.

The stand-ins hold what was read in the pinned wheels when the check was
written: the four functions by their names and modules, and the warning as
the module of the Zamba2 model writes it, in pieces. Their versions and
digests are made up.

Runs under ``--noconftest`` and needs only pytest.

**Validates: Requirements 2.2, 5.6, 6.5, 6.7, 7.2, 7.6, 7.8**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/rainier_runtime/test_engine_env_check.py \
        -q -p no:cacheprovider --noconftest
"""
import ast
import base64
import glob
import hashlib
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import venv

import pytest

from rainier_runtime import engine_env_check
from rainier_runtime.engine_env_check import CannotCheck
from utils import text_generation_engines

SCRIPT = os.path.abspath(engine_env_check.__file__)
PREFIX = "engine_env_check:"

#: Every check, by its name.
NAMES = [
    "pip-check", "import-mamba-ssm", "import-causal-conv1d",
    "prefill-functions", "convolution-functions", "fast-path-warning",
    "import-torch", "libcuda-compat",
]

#: The keys of the record: the fields of the design's data contract.
RECORD_KEYS = {
    "target", "python", "packages", "patched_files", "nvidia_debs",
    "library_dirs", "libraries_outside_cache", "image_processor", "cuda_h",
    "ptxas",
}

#: The commit of upstream that the copy of ``generation.py`` is of.
SOURCE_COMMIT = "f1493ff6e9335160eb134eb67e59f8e4d9adefd6"

GENERATION = "mamba_ssm/utils/generation.py"

# ---------------------------------------------------------------------------
# The stand-ins
# ---------------------------------------------------------------------------

#: ``torch``: it loads where the loader would find what its libraries need,
#: in a directory of ``LD_LIBRARY_PATH``. Where the image says what the
#: variable has to hold, it holds exactly that.
TORCH = '''\
import os

__version__ = "0.0.1"
_here = os.path.dirname(os.path.abspath(__file__))
_path = os.environ.get("LD_LIBRARY_PATH", "")
_wanted = os.path.join(_here, "_library_path.txt")
if os.path.exists(_wanted):
    with open(_wanted) as _handle:
        if _path != _handle.read():
            raise ImportError("another library path: %r" % _path)
with open(os.path.join(_here, "_needs.txt")) as _handle:
    for _name in _handle.read().split():
        if not any(os.path.exists(os.path.join(_directory, _name))
                   for _directory in _path.split(":") if _directory):
            raise ImportError(
                "%s: cannot open shared object file: No such file or "
                "directory" % _name)
'''

#: ``mamba_ssm``: its import reaches ``mamba_ssm/utils/generation.py``.
MAMBA_SSM = '''\
__version__ = "0.0.2"

import torch
from mamba_ssm.utils.generation import GenerationMixin
'''

#: The file as the wheel of ``mamba_ssm`` holds it: it imports two names
#: that the stand-in for ``transformers`` does not have.
WHEEL_GENERATION = '''\
from transformers.generation import GreedySearchDecoderOnlyOutput
from transformers.generation import SampleDecoderOnlyOutput, TextStreamer


class GenerationMixin:
    pass
'''

#: The copy that the layer puts over it.
COPY_GENERATION = '''\
from transformers.generation import TextStreamer


class GenerationMixin:
    pass
'''

SSD_COMBINED = '''\
def mamba_chunk_scan_combined(*arguments, **options):
    raise NotImplementedError


def mamba_split_conv1d_scan_combined(*arguments, **options):
    raise NotImplementedError
'''

CAUSAL_CONV1D = '''\
__version__ = "0.0.3"

import torch


def causal_conv1d_fn(*arguments, **options):
    raise NotImplementedError


def causal_conv1d_update(*arguments, **options):
    raise NotImplementedError
'''

#: The module of the Zamba2 model: the warning in the pieces in which the
#: pinned ``transformers`` writes it.
ZAMBA2 = '''\
import logging

logger = logging.getLogger(__name__)
is_fast_path_available = False


def warn():
    if not is_fast_path_available:
        logger.warning(
            "The fast path is not available because one of `(selective_state_update, causal_conv1d_fn, causal_conv1d_update)`"
            " is None. Falling back to the naive implementation."
        )
'''

#: ``pip``: its ``check`` finds what ``broken.txt`` beside it says.
PIP_MAIN = '''\
import os
import sys

if sys.argv[1:] != ["check"]:
    sys.exit("the stand-in for pip was given %r" % (sys.argv[1:],))
broken = os.path.join(os.path.dirname(os.path.abspath(__file__)), "broken.txt")
if os.path.exists(broken):
    with open(broken) as handle:
        sys.stdout.write(handle.read())
    sys.exit(1)
print("No broken requirements found.")
'''

#: ``ldconfig``: it prints the cache that the file beside it holds.
LDCONFIG = '''\
#!/bin/sh
[ "$1" = "-p" ] || { echo "the stand-in for ldconfig was given: $*"; exit 64; }
cat "$0.out"
exit "$(cat "$0.status")"
'''

CACHE_HEAD = "%d libs found in cache `/etc/ld.so.cache'\n"
CACHE_TAIL = "Cache generated by: ldconfig (GNU libc) stable release\n"

#: The libraries of the image's loader cache.
CACHED = {
    "libcublas.so.12":
        "/usr/local/cuda-12.6/targets/aarch64-linux/lib/libcublas.so.12",
    "libgomp.so.1": "/lib/aarch64-linux-gnu/libgomp.so.1",
    "libm.so.6": "/lib/aarch64-linux-gnu/libm.so.6",
    "libnuma.so.1": "/lib/aarch64-linux-gnu/libnuma.so.1",
    "libnvrtc.so.12":
        "/usr/local/cuda-12.6/targets/aarch64-linux/lib/libnvrtc.so.12",
    "libopenblas.so.0": "/lib/aarch64-linux-gnu/libopenblas.so.0",
}


def sha256(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def elf(needed=(), soname=None, dynamic=True, elf_class=2):
    """A small ELF file of 64 bits, little-endian: a header, two program
    headers, the names and a dynamic section that says which libraries the
    file needs and which name it has as a library. The addresses differ
    from the offsets in the file, as in a library."""
    base = 0x400000
    names, offsets = b"\0", []
    for name in list(needed) + ([soname] if soname else []):
        offsets.append(len(names))
        names += name.encode("ascii") + b"\0"
    entries = [(1, offset) for offset in offsets[:len(needed)]]
    if soname:
        entries.append((14, offsets[-1]))
    names_at = 64 + 2 * 56
    dynamic_at = names_at + len(names) + (-len(names) % 8)
    entries += [(5, base + names_at), (10, len(names)), (0, 0)]
    table = b"".join(struct.pack("<qQ", *entry) for entry in entries)
    size = dynamic_at + len(table)
    header = b"\x7fELF" + bytes([elf_class, 1, 1, 0]) + bytes(8) + struct.pack(
        "<HHIQQQIHHHHHH", 3, 183, 1, 0, 64, 0, 0, 64, 56, 2, 0, 0, 0)
    load = struct.pack("<IIQQQQQQ", 1, 5, 0, base, base, size, size, 0x1000)
    section = struct.pack(
        "<IIQQQQQQ", 2 if dynamic else 4, 6, dynamic_at, base + dynamic_at,
        base + dynamic_at, len(table), len(table), 8)
    body = header + load + section + names
    return body + bytes(dynamic_at - len(body)) + table


def lock_line(name, version):
    return "%s==%s --hash=sha256:%s\n" % (
        name, version, sha256("wheel of " + name))


def cache_text(libraries):
    """What ``ldconfig -p`` prints for a cache of ``{name: path}``."""
    return CACHE_HEAD % len(libraries) + "".join(
        "\t%s (libc6,AArch64) => %s\n" % (name, libraries[name])
        for name in sorted(libraries)) + CACHE_TAIL


class Image:
    """An image of the test's own, whole: an environment with the
    stand-ins, the layer's inputs, NVIDIA's libraries, a toolkit and a
    loader's cache. A test changes one thing of it and runs the check, or
    gives a part of it to a function of the script."""

    NATIVE = [("causal_conv1d", "0.0.3"), ("mamba_ssm", "0.0.2"),
              ("torch", "0.0.1"), ("triton", "0.0.4")]
    PYPI = [("Jinja2", "0.0.5"), ("pip", "0.0.6"), ("PyYAML", "0.0.7"),
            ("transformers", "0.0.8"), ("typing_extensions", "0.0.9")]

    def __init__(self, root, target="arm64_jp6"):
        self.root = str(root)
        self.target = target
        jp7 = target == "arm64_jp7"
        self.environment = self.path("opt", "venv")
        venv.EnvBuilder(symlinks=True, with_pip=False).create(
            self.environment)
        self.python = os.path.join(self.environment, "bin", "python")
        (self.site,) = glob.glob(os.path.join(
            self.environment, "lib", "python*", "site-packages"))
        self.locks = self.path("build", "jp7" if jp7 else "jp6")
        self.patches = self.path("build", "patches")
        self.nvidia = self.path("opt", "nvidia")
        self.toolkit = self.path("usr", "local", "cuda")
        self.ptxas = os.path.join(self.toolkit, "bin", "ptxas")
        self.record = self.path("opt", "ENGINE_ENV.json")
        self.tools = self.path("tools")

        # The environment
        self.in_site("torch/__init__.py", TORCH)
        self.in_site("mamba_ssm/__init__.py", MAMBA_SSM)
        self.in_site("mamba_ssm/utils/__init__.py", "")
        self.in_site(GENERATION, COPY_GENERATION)
        self.in_site("mamba_ssm/ops/__init__.py", "")
        self.in_site("mamba_ssm/ops/triton/__init__.py", "")
        self.in_site("mamba_ssm/ops/triton/ssd_combined.py", SSD_COMBINED)
        self.in_site("mamba_ssm-0.0.2.dist-info/METADATA",
                     "Metadata-Version: 2.1\nName: mamba_ssm\n"
                     "Version: 0.0.2\n")
        self.in_site("mamba_ssm-0.0.2.dist-info/RECORD", "".join([
            "mamba_ssm/__init__.py,sha256=%s,%d\n" % (
                self.urlsafe(MAMBA_SSM), len(MAMBA_SSM)),
            "%s,sha256=%s,%d\n" % (
                GENERATION, self.urlsafe(WHEEL_GENERATION),
                len(WHEEL_GENERATION)),
            "mamba_ssm/utils/__pycache__/generation.cpython-310.pyc,,\n",
            "mamba_ssm-0.0.2.dist-info/RECORD,,\n"]))
        self.in_site("causal_conv1d/__init__.py", CAUSAL_CONV1D)
        self.in_site("transformers/__init__.py", '__version__ = "0.0.8"\n')
        self.in_site("transformers/generation/__init__.py",
                     "class TextStreamer:\n    pass\n")
        self.in_site("transformers/models/__init__.py", "")
        self.in_site("transformers/models/zamba2/__init__.py", "")
        self.zamba2 = self.in_site(
            "transformers/models/zamba2/modeling_zamba2.py", ZAMBA2)
        self.in_site("pip/__init__.py", "")
        self.in_site("pip/__main__.py", PIP_MAIN)

        # The shared objects of the environment
        blas = (["libnvpl_blas_lp64_gomp.so.0",
                 "libnvpl_lapack_lp64_gomp.so.0"] if jp7
                else ["libopenblas.so.0"])
        self.in_site("torch/lib/libc10.so", elf(
            ["libnuma.so.1", "libm.so.6"], "libc10.so"))
        self.in_site("torch/lib/libtorch_cpu.so", elf(
            ["libc10.so", "libgomp.so.1"] + blas, "libtorch_cpu.so"))
        self.in_site("torch/lib/libtorch_cuda.so", elf(
            ["libtorch_cpu.so", "libcudss.so.0", "libcublas.so.12"],
            "libtorch_cuda.so"))
        self.in_site("torch/lib/libcaffe2_nvrtc.so", elf(
            ["libcuda.so.1", "libnvrtc.so.12"], "libcaffe2_nvrtc.so"))
        self.in_site("torch/_C.cpython-310-aarch64-linux-gnu.so", elf(
            ["libtorch_cuda.so"]))
        # A library that is needed by the name that it has as a library,
        # which is not its file name
        self.in_site("example.libs/libgfortran-0a1b2c3d.so.5.0.0", elf(
            ["libm.so.6"], "libgfortran-0a1b2c3d.so.5"))
        self.in_site("example/_fortran.so", elf(
            ["libgfortran-0a1b2c3d.so.5"]))
        self.in_site("example/notes.so.txt", "no ELF file\n")

        # The layer's inputs
        self.write(self.locks, "engine-native.lock", "".join(
            lock_line(*package) for package in self.NATIVE))
        self.write(self.locks, "engine-pypi.lock", "".join(
            lock_line(*package) for package in self.PYPI))
        self.copy = self.write(
            self.patches, GENERATION + ".v2.3.0", COPY_GENERATION)

        # NVIDIA's packages, unpacked
        arch = "usr/lib/aarch64-linux-gnu"
        if jp7:
            self.debs = [("libcudss0-cuda-13", "0.1-1"),
                         ("libnvpl-blas0", "0.2-1"),
                         ("libnvpl-lapack0", "0.3-1")]
            self.library("%s/libcudss/13" % arch, "libcudss.so.0", ".8.0")
            self.library(arch, "libnvpl_blas_lp64_gomp.so.0", ".6.1")
            self.library(arch, "libnvpl_lapack_lp64_gomp.so.0", ".4.1")
            self.library_dirs = [
                os.path.join(self.nvidia, *arch.split("/")),
                os.path.join(self.nvidia, *arch.split("/"), "libcudss", "13")]
            self.outside = ["libcudss.so.0", "libnvpl_blas_lp64_gomp.so.0",
                            "libnvpl_lapack_lp64_gomp.so.0"]
        else:
            self.debs = [("libcudss0-cuda-12", "0.1-1")]
            self.library("%s/libcudss/12" % arch, "libcudss.so.0", ".8.0")
            self.library_dirs = [
                os.path.join(self.nvidia, *arch.split("/"), "libcudss", "12")]
            self.outside = ["libcudss.so.0"]
        for name, _ in self.debs:
            self.write(self.nvidia, "usr/share/doc/%s/copyright" % name, "")
        self.write(self.locks, "nvidia-debs.lock", "".join(
            "%s %s https://packages.example.com/%s_%s_arm64.deb %s\n" % (
                name, version, name, version, sha256("package " + name))
            for name, version in self.debs))
        self.in_site("torch/_needs.txt", "\n".join(self.outside) + "\n")
        self.in_site("torch/_library_path.txt",
                     os.pathsep.join(self.library_dirs))

        # The toolkit, and the link that the layer makes for Triton
        header = "targets/aarch64-linux/include/cuda.h"
        self.write(self.toolkit, header, "/* cuda.h */\n")
        os.symlink("targets/aarch64-linux/include",
                   os.path.join(self.toolkit, "include"))
        self.cuda_h = os.path.realpath(
            os.path.join(self.toolkit, *header.split("/")))
        self.write(self.toolkit, "bin/ptxas", "#!/bin/sh\n")
        os.chmod(self.ptxas, 0o755)
        self.link = self.in_site(
            "triton/backends/nvidia/include/cuda.h", None)
        os.symlink(os.path.join(self.toolkit, "include", "cuda.h"), self.link)

        # The loader's cache
        self.write(self.tools, "ldconfig", LDCONFIG)
        os.chmod(os.path.join(self.tools, "ldconfig"), 0o755)
        self.cache(CACHED)

    # -- making the image

    def path(self, *parts):
        return os.path.join(self.root, *parts)

    def write(self, directory, relative, content):
        """Write a file below ``directory``, or only make its directory
        where ``content`` is ``None``. Gives the file's path."""
        path = os.path.join(directory, *relative.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if content is not None:
            mode = "wb" if isinstance(content, bytes) else "w"
            with open(path, mode) as handle:
                handle.write(content)
        return path

    def in_site(self, relative, content):
        return self.write(self.site, relative, content)

    def library(self, directory, name, rest):
        """A library of an NVIDIA package: a file with its full version
        and the link by which it is loaded."""
        self.write(self.nvidia, "%s/%s%s" % (directory, name, rest), elf())
        os.symlink(name + rest, os.path.join(
            self.nvidia, *directory.split("/"), name))

    def cache(self, libraries, status=0, text=None):
        """What ``ldconfig -p`` prints in the image, and how it ends."""
        self.write(self.tools, "ldconfig.out",
                   cache_text(libraries) if text is None else text)
        self.write(self.tools, "ldconfig.status", "%d\n" % status)

    @staticmethod
    def urlsafe(content):
        digest = hashlib.sha256(content.encode("utf-8")).digest()
        return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

    # -- what the check has to find

    def expected_record(self, pypi=None):
        packages = sorted(
            self.NATIVE + (self.PYPI if pypi is None else pypi),
            key=lambda package: re.sub(r"[-_.]+", "-", package[0]).lower())
        return {
            "target": self.target,
            "python": platform.python_version(),
            "packages": [
                {"name": name, "version": version,
                 "sha256": sha256("wheel of " + name)}
                for name, version in packages],
            "patched_files": [{
                "path": GENERATION,
                "sha256_before": sha256(WHEEL_GENERATION),
                "sha256_after": sha256(COPY_GENERATION),
                "source_commit": SOURCE_COMMIT}],
            "nvidia_debs": [
                {"name": name, "version": version,
                 "sha256": sha256("package " + name)}
                for name, version in self.debs],
            "library_dirs": self.library_dirs,
            "libraries_outside_cache": self.outside,
            "image_processor": "pil",
            "cuda_h": self.cuda_h,
            "ptxas": self.ptxas,
        }

    def expected_bytes(self, **changes):
        return (json.dumps(self.expected_record(**changes), indent=2,
                           sort_keys=True) + "\n").encode("ascii")

    # -- running the check

    def arguments(self):
        return [
            "--target", self.target, "--locks", self.locks,
            "--patches", self.patches, "--nvidia-root", self.nvidia,
            "--ptxas", self.ptxas, "--record", self.record]

    def run(self, arguments=None, python=None, script=SCRIPT, variables=None,
            umask=-1):
        """Run the check as the layer does: under the interpreter of the
        environment. Gives the run."""
        environment = dict(os.environ)
        environment["PATH"] = self.tools + os.pathsep + environment["PATH"]
        environment.pop("LD_LIBRARY_PATH", None)
        environment.update(variables or {})
        command = [python or self.python, "-I", script]
        command += self.arguments() if arguments is None else arguments
        done = subprocess.run(
            command, env=environment, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300,
            umask=umask)
        return Run(done.returncode, done.stdout.decode("utf-8"), self.record)


class Run:
    """One run of the check: its exit code, what it printed, and the bytes
    of the record, or ``None`` where there is none."""

    def __init__(self, returncode, output, record):
        self.returncode = returncode
        self.output = output
        self.record = None
        if os.path.exists(record):
            with open(record, "rb") as handle:
                self.record = handle.read()

    def _named(self, word):
        return re.findall(
            r"^%s %s ([a-z0-9-]+): " % (re.escape(PREFIX), word),
            self.output, re.MULTILINE)

    @property
    def passed(self):
        return self._named("OK")

    @property
    def failed(self):
        return self._named("FAILED")

    def report(self, name):
        """The line that reports a check, with the lines of an
        interpreter's output that belong to it."""
        lines = self.output.splitlines()
        start = next(
            index for index, line in enumerate(lines)
            if re.match(r"%s (OK|FAILED) %s: " % (re.escape(PREFIX), name),
                        line))
        found = [lines[start]]
        for line in lines[start + 1:]:
            if not line.startswith(PREFIX + "   "):
                break
            found.append(line)
        return "\n".join(found)

    def __repr__(self):
        return "exit code %s\n%s" % (self.returncode, self.output)


@pytest.fixture
def image(tmp_path):
    return Image(tmp_path)


@pytest.fixture(scope="module")
def whole(tmp_path_factory):
    """An image that is whole, and one run of the check in it, for the
    tests that change nothing."""
    image = Image(tmp_path_factory.mktemp("whole"))
    return image, image.run()


def assert_stopped(run, failed):
    """The run ended as a check that found ``failed``, and only those: exit
    code 1, each by its name, every other check passed, and no record."""
    assert run.returncode == 1, run
    assert run.failed == [name for name in NAMES if name in failed], run
    assert run.passed == [name for name in NAMES if name not in failed], run
    assert run.record is None, run
    last = run.output.splitlines()[-1]
    assert last == "%s FAILED: %d of %d checks: %s. No record is written" % (
        PREFIX, len(run.failed), len(NAMES), ", ".join(run.failed)), run


def assert_cannot_check(run, *texts):
    """The run ended as one that could not check: exit code 2, one error
    that holds each of ``texts``, and no record."""
    assert run.returncode == 2, run
    assert run.record is None, run
    errors = [line for line in run.output.splitlines()
              if line.startswith(PREFIX + " ERROR: ")]
    assert len(errors) == 1, run
    for text in texts:
        assert text in errors[0], run


# ---------------------------------------------------------------------------
# An image that is whole
# ---------------------------------------------------------------------------


def test_an_image_that_is_whole_passes_every_check_and_gets_its_record(whole):
    """Every check passes by its name, and the record says what the image
    holds: the packages of the two locks, the file that was replaced with
    both digests and the commit, NVIDIA's package, the directory of its
    libraries, the library that this directory alone holds, the form of
    the image processor, the header and the assembler. The stand-in for
    ``torch`` imports only with exactly that directory as its library
    path."""
    image, run = whole

    assert run.returncode == 0, run
    assert run.passed == NAMES, run
    assert run.failed == [], run
    assert json.loads(run.record) == image.expected_record(), run
    assert all(line.startswith(PREFIX) for line in run.output.splitlines())


def test_the_jetpack_7_image_passes_with_two_directories_of_libraries(
        tmp_path):
    """The three packages of JetPack 7 lie in two directories. Both are
    the library path of the imports, and the record names them and the
    three libraries that they alone hold."""
    image = Image(tmp_path, "arm64_jp7")

    run = image.run()

    assert run.returncode == 0, run
    assert run.passed == NAMES, run
    record = json.loads(run.record)
    assert record == image.expected_record(), run
    assert record["target"] == "arm64_jp7"
    assert len(record["library_dirs"]) == 2
    assert len(record["nvidia_debs"]) == 3
    assert len(record["libraries_outside_cache"]) == 3


def test_the_record_has_the_fields_of_the_data_contract_and_no_time(whole):
    image, run = whole

    record = json.loads(run.record)
    assert set(record) == RECORD_KEYS
    assert [set(package) for package in record["packages"]] == [
        {"name", "version", "sha256"}] * 9
    assert [set(package) for package in record["nvidia_debs"]] == [
        {"name", "version", "sha256"}]
    assert [set(entry) for entry in record["patched_files"]] == [
        {"path", "sha256_before", "sha256_after", "source_commit"}]
    assert record["image_processor"] == "pil"
    # The bytes are that record as sorted JSON and nothing else, so
    # nothing that a run adds by itself, such as a time, is in them.
    assert run.record == image.expected_bytes()


def test_the_same_inputs_give_the_same_bytes_and_the_same_id(whole):
    image, first = whole

    second = image.run()

    assert second.returncode == 0, second
    assert first.record is not None
    assert second.record == first.record
    # The id of the environment is the SHA-256 of those bytes, and the
    # check prints it.
    last = second.output.splitlines()[-1]
    assert last == "%s OK: 8 checks, 9 packages. Wrote %s, SHA-256 %s" % (
        PREFIX, image.record, sha256(first.record)), second


def test_the_order_of_a_lock_s_lines_does_not_change_the_record(image):
    for lock in ("engine-native.lock", "engine-pypi.lock"):
        path = os.path.join(image.locks, lock)
        with open(path) as handle:
            lines = handle.readlines()
        with open(path, "w") as handle:
            handle.writelines(reversed(lines))

    assert image.run().record == image.expected_bytes()


def test_another_input_gives_another_record(image):
    pypi = image.PYPI[:-1] + [("typing_extensions", "0.0.10")]
    image.write(image.locks, "engine-pypi.lock", "".join(
        lock_line(*package) for package in pypi))

    run = image.run()

    assert run.returncode == 0, run
    assert run.record == image.expected_bytes(pypi=pypi)
    assert run.record != image.expected_bytes()


def test_every_user_can_read_the_record_whatever_the_umask(image):
    """On JetPack 6 the engine runs as a user of its own, which reads the
    record."""
    run = image.run(umask=0o077)

    assert run.returncode == 0, run
    assert os.stat(image.record).st_mode & 0o777 == 0o644


def test_a_run_writes_no_bytecode_into_the_environment(whole):
    image, run = whole

    assert run.returncode == 0, run
    assert glob.glob(os.path.join(
        glob.escape(image.site), "**", "__pycache__"), recursive=True) == []
    assert glob.glob(os.path.join(
        glob.escape(image.site), "**", "*.pyc"), recursive=True) == []


def test_a_library_that_no_directory_holds_is_named_and_not_recorded(whole):
    """``libcuda.so.1`` is the driver's library, which the device brings:
    at the build neither the loader's cache nor a directory of NVIDIA's
    packages holds it."""
    image, run = whole

    assert run.returncode == 0, run
    assert "libcuda.so.1" not in run.record.decode()
    assert ("%s needed, and neither in the loader's cache nor in the library "
            "path of this build: libcuda.so.1\n" % PREFIX) in run.output


# ---------------------------------------------------------------------------
# Each condition on which the image build has to stop
# ---------------------------------------------------------------------------


def test_a_broken_requirement_of_pip_check_fails_pip_check(image):
    image.in_site("pip/broken.txt", (
        "torch 0.0.1 has requirement sympy>=1.13.3, but you have sympy "
        "1.12.\nmamba-ssm 0.0.2 requires ninja, which is not installed.\n"))

    run = image.run()

    assert_stopped(run, ["pip-check"])
    report = run.report("pip-check")
    assert "pip check finds a broken requirement" in report
    assert "the interpreter ended with exit status 1" in report
    assert "torch 0.0.1 has requirement sympy" in report
    assert "requires ninja, which is not installed" in report


def test_the_wheel_s_own_generation_file_fails_the_import_of_mamba_ssm(
        image):
    """The file that the layer has to replace: with it, ``import
    mamba_ssm`` fails on a name that ``transformers`` does not have, and
    nothing of the package imports."""
    image.in_site(GENERATION, WHEEL_GENERATION)

    run = image.run()

    assert_stopped(run, ["import-mamba-ssm", "prefill-functions"])
    report = run.report("import-mamba-ssm")
    assert "import mamba_ssm fails" in report
    assert "the interpreter ended with exit status 1" in report
    assert "ImportError: cannot import name 'GreedySearchDecoderOnly" in report


def test_a_causal_conv1d_that_does_not_import_fails_its_import(image):
    image.in_site("causal_conv1d/__init__.py", (
        "raise ImportError('libcudart.so.12: cannot open shared object "
        "file')\n"))

    run = image.run()

    assert_stopped(run, ["import-causal-conv1d", "convolution-functions"])
    report = run.report("import-causal-conv1d")
    assert "import causal_conv1d fails" in report
    assert "ImportError: libcudart.so.12" in report


@pytest.mark.parametrize("source, message", [
    pytest.param(
        SSD_COMBINED.replace("def mamba_chunk_scan_combined(", "def scan("),
        "cannot import name 'mamba_chunk_scan_combined'",
        id="mamba_chunk_scan_combined-is-not-there"),
    pytest.param(
        SSD_COMBINED.replace(
            "def mamba_split_conv1d_scan_combined(", "def scan("),
        "cannot import name 'mamba_split_conv1d_scan_combined'",
        id="mamba_split_conv1d_scan_combined-is-not-there"),
    pytest.param(
        SSD_COMBINED + "\n\nmamba_split_conv1d_scan_combined = None\n",
        "gives no function for mamba_split_conv1d_scan_combined",
        id="mamba_split_conv1d_scan_combined-is-None"),
    pytest.param(
        "import triton.language\n\n\n" + SSD_COMBINED,
        "ModuleNotFoundError: No module named 'triton.language'",
        id="the-module-does-not-import"),
    pytest.param(
        None, "No module named 'mamba_ssm.ops.triton.ssd_combined'",
        id="the-module-is-not-there"),
])
def test_a_prefill_function_that_does_not_import_fails_its_check(
        image, source, message):
    os.unlink(os.path.join(
        image.site, "mamba_ssm", "ops", "triton", "ssd_combined.py"))
    if source is not None:
        image.in_site("mamba_ssm/ops/triton/ssd_combined.py", source)

    run = image.run()

    assert_stopped(run, ["prefill-functions"])
    report = run.report("prefill-functions")
    assert "the two prefill functions of mamba_ssm do not import" in report
    assert message in report


@pytest.mark.parametrize("source, message", [
    pytest.param(
        CAUSAL_CONV1D.replace("def causal_conv1d_fn(", "def convolution("),
        "cannot import name 'causal_conv1d_fn'",
        id="causal_conv1d_fn-is-not-there"),
    pytest.param(
        CAUSAL_CONV1D.replace("def causal_conv1d_update(", "def update("),
        "cannot import name 'causal_conv1d_update'",
        id="causal_conv1d_update-is-not-there"),
    pytest.param(
        CAUSAL_CONV1D
        + "\n\ncausal_conv1d_fn, causal_conv1d_update = None, None\n",
        "gives no function for causal_conv1d_fn, causal_conv1d_update",
        id="both-are-None"),
])
def test_a_convolution_function_that_does_not_import_fails_its_check(
        image, source, message):
    image.in_site("causal_conv1d/__init__.py", source)

    run = image.run()

    assert_stopped(run, ["convolution-functions"])
    report = run.report("convolution-functions")
    assert ("the functions of causal_conv1d that the fast path takes do not "
            "import") in report
    assert message in report


def test_a_zamba2_module_without_the_warning_fails_its_check(image):
    image.in_site("transformers/models/zamba2/modeling_zamba2.py",
                  ZAMBA2.replace("is not available", "is unavailable"))

    run = image.run()

    assert_stopped(run, ["fast-path-warning"])
    report = run.report("fast-path-warning")
    assert ("the warning of transformers that its fast path is not available "
            "is not in the source of the Zamba2 module") in report
    assert "no string of %s holds" % image.zamba2 in report


#: Every check whose import reaches ``torch``.
WITH_TORCH = ["import-mamba-ssm", "import-causal-conv1d", "prefill-functions",
              "convolution-functions", "import-torch"]


def test_a_library_that_the_library_path_lacks_fails_the_import_of_torch(
        image):
    """The package of NVIDIA brought no ``libcudss.so.0``."""
    directory = image.library_dirs[0]
    os.unlink(os.path.join(directory, "libcudss.so.0"))
    os.unlink(os.path.join(directory, "libcudss.so.0.8.0"))
    os.unlink(os.path.join(image.site, "torch", "_library_path.txt"))

    run = image.run()

    assert_stopped(run, WITH_TORCH)
    report = run.report("import-torch")
    assert ("import torch fails with the library path of the environment"
            in report)
    assert "ImportError: libcudss.so.0: cannot open shared object" in report
    assert "%s library path: (none)\n" % PREFIX in run.output


@pytest.mark.parametrize("other_library", [True, False], ids=[
    "beside-another-directory-of-libraries", "with-no-directory-of-libraries"])
def test_the_library_path_of_the_step_does_not_reach_the_imports(
        image, tmp_path, other_library):
    """A library that the step's own ``LD_LIBRARY_PATH`` would find, and
    the environment's directories do not hold, is not found: the engine's
    process gets the directories of the record and nothing else."""
    directory = image.library_dirs[0]
    elsewhere = str(tmp_path / "elsewhere")
    os.makedirs(elsewhere)
    os.rename(os.path.join(directory, "libcudss.so.0.8.0"),
              os.path.join(elsewhere, "libcudss.so.0"))
    os.unlink(os.path.join(directory, "libcudss.so.0"))
    if other_library:
        image.write(directory, "libother.so.1", elf())
    os.unlink(os.path.join(image.site, "torch", "_library_path.txt"))

    run = image.run(variables={"LD_LIBRARY_PATH": elsewhere})

    assert_stopped(run, WITH_TORCH)
    assert "ImportError: libcudss.so.0" in run.report("import-torch")
    assert "%s library path: %s\n" % (
        PREFIX, directory if other_library else "(none)") in run.output


@pytest.mark.parametrize("source, how", [
    pytest.param("import os\nos.abort()\n",
                 "the interpreter was ended by signal 6", id="a-signal"),
    pytest.param("import os\nos._exit(0)\n",
                 "the interpreter ended with exit status 0 before the import "
                 "had finished", id="exit-status-0"),
    pytest.param("import sys\nsys.exit(0)\n",
                 "the interpreter ended with exit status 1",
                 id="SystemExit-0"),
])
def test_a_torch_that_ends_its_interpreter_fails_the_import_of_torch(
        image, source, how):
    """An extension module can end the interpreter, with a signal or with
    an exit status, 0 among them. Then no exception is there to print, and
    the import has not finished."""
    image.in_site("torch/__init__.py", source)

    run = image.run()

    assert_stopped(run, WITH_TORCH)
    assert ("import torch fails with the library path of the environment: "
            + how) in run.report("import-torch")


def test_a_libcuda_of_a_compat_folder_in_the_loader_s_cache_fails_its_check(
        image):
    path = "/usr/local/cuda-12.6/compat/libcuda.so.1"
    image.cache(dict(CACHED, **{"libcuda.so.1": path}))

    run = image.run()

    assert_stopped(run, ["libcuda-compat"])
    report = run.report("libcuda-compat")
    assert ("the loader's cache resolves libcuda.so.1 to a compat folder"
            in report)
    assert "libcuda.so.1 => %s" % path in report


def test_every_check_runs_and_each_that_fails_is_named(image):
    """No check is skipped after one has failed."""
    image.in_site("pip/broken.txt", "torch 0.0.1 requires sympy.\n")
    image.in_site("causal_conv1d/__init__.py", CAUSAL_CONV1D.replace(
        "def causal_conv1d_fn(", "def convolution("))
    image.in_site("transformers/models/zamba2/modeling_zamba2.py", "")
    image.cache(dict(CACHED, **{
        "libcuda.so.1": "/usr/local/cuda-12.6/compat/libcuda.so.1"}))

    assert_stopped(image.run(), [
        "pip-check", "convolution-functions", "fast-path-warning",
        "libcuda-compat"])


def test_each_check_of_the_script_is_one_that_these_tests_fail():
    assert [name for name, _ in engine_env_check.CHECKS] == NAMES
    assert set(engine_env_check.PROBES) < set(NAMES)


# ---------------------------------------------------------------------------
# The imports see the environment and nothing else
# ---------------------------------------------------------------------------


def test_a_package_outside_the_environment_does_not_pass_an_import(
        image, tmp_path):
    """A ``torch`` beside the script, as a file of the layer's build
    directory would be, and one on ``PYTHONPATH``, are not the
    environment's."""
    build = str(tmp_path / "layer")
    os.makedirs(build)
    script = shutil.copy(SCRIPT, build)
    elsewhere = str(tmp_path / "elsewhere")
    for directory in (build, elsewhere):
        shutil.copytree(os.path.join(image.site, "torch"),
                        os.path.join(directory, "torch"))
    shutil.rmtree(os.path.join(image.site, "torch"))

    run = image.run(script=script, variables={"PYTHONPATH": elsewhere})

    assert_stopped(run, WITH_TORCH)
    assert "No module named 'torch'" in run.report("import-torch")


def test_pip_outside_the_environment_does_not_pass_pip_check(
        image, tmp_path):
    elsewhere = str(tmp_path / "elsewhere")
    shutil.copytree(os.path.join(image.site, "pip"),
                    os.path.join(elsewhere, "pip"))
    shutil.rmtree(os.path.join(image.site, "pip"))

    run = image.run(variables={"PYTHONPATH": elsewhere})

    assert_stopped(run, ["pip-check"])
    assert "No module named pip" in run.report("pip-check")


def test_an_interpreter_is_isolated_and_gets_the_directories_alone(
        monkeypatch):
    """What every interpreter of a check is started with."""
    monkeypatch.setenv("LD_LIBRARY_PATH", "/of/the/step")
    program = ("import os, sys\n"
               "print(sys.flags.isolated, sys.flags.dont_write_bytecode, "
               "os.environ.get('LD_LIBRARY_PATH'))\n")

    assert engine_env_check.run_interpreter(
        ["-c", program], ["/first", "/second"]) == (
            None, "1 1 /first:/second\n")
    assert engine_env_check.run_interpreter(["-c", program], []) == (
        None, "1 1 None\n")


def test_an_interpreter_that_does_not_end_has_not_ended_well(monkeypatch):
    monkeypatch.setattr(engine_env_check, "CHILD_TIMEOUT_S", 0.5)

    ended, output = engine_env_check.run_interpreter(
        ["-c", "import time\nprint('started', flush=True)\ntime.sleep(60)\n"],
        [])

    assert ended == "the interpreter did not end within 0.5 s"
    assert output == "started\n"


def test_an_interpreter_that_does_not_start_has_not_ended_well(
        monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))

    ended, output = engine_env_check.run_interpreter(["-c", "pass"], [])

    assert ended.startswith("the interpreter did not start: ")
    assert output == ""


# ---------------------------------------------------------------------------
# What cannot be checked, and a record that cannot be written
# ---------------------------------------------------------------------------


def test_a_lock_that_cannot_be_read_ends_the_check_before_it_starts(image):
    path = os.path.join(image.locks, "engine-native.lock")
    with open(path, "a") as handle:
        handle.write("torch==0.0.1\n")

    run = image.run()

    assert_cannot_check(run, "%s, line 5 is not" % path)
    assert run.passed == run.failed == [], run


def test_a_loader_s_cache_that_cannot_be_read_ends_the_check(image):
    """No cache is not a cache without ``libcuda.so.1``."""
    image.cache(CACHED, status=1)

    run = image.run()

    assert_cannot_check(run, "the loader's cache cannot be read")
    assert run.passed == run.failed == [], run


def test_an_interpreter_that_is_not_of_an_environment_ends_the_check(image):
    """The check is of the engine's environment, and not of the packages
    of the interpreter from which the environment was made."""
    candidates = [
        getattr(sys, "_base_executable", None),
        os.path.join(sys.base_prefix, "bin",
                     "python%d.%d" % sys.version_info[:2]),
        sys.executable]
    outside = "import sys; sys.exit(sys.prefix != sys.base_prefix)"
    bases = [
        candidate for candidate in candidates
        if candidate and os.path.exists(candidate)
        and subprocess.run([candidate, "-I", "-c", outside]).returncode == 0]
    if not bases:
        pytest.skip("no interpreter outside a virtual environment was found")

    assert_cannot_check(image.run(python=bases[0]),
                        "is not the interpreter of a virtual environment")


def test_a_file_in_place_that_is_not_the_copy_ends_the_check(image):
    """A third file, with which the package imports: every check passes,
    and the record would say what the image does not hold."""
    other = COPY_GENERATION + "\n\nOTHER = True\n"
    path = image.in_site(GENERATION, other)

    run = image.run()

    assert_cannot_check(
        run, "%s is not the copy %s" % (path, image.copy),
        "SHA-256 %s in place, %s of the copy" % (
            sha256(other), sha256(COPY_GENERATION)),
        "No record is written")
    assert run.passed == NAMES, run


def test_a_record_that_cannot_be_written_ends_the_check(image):
    image.record = image.path("opt", "rainier", "ENGINE_ENV.json")

    run = image.run()

    assert_cannot_check(run, "cannot write the record %s" % image.record)
    assert run.passed == NAMES, run


def test_a_shared_object_that_cannot_be_read_ends_the_check(image):
    path = image.in_site("example/_other.so", elf(["libm.so.6"])[:100])

    run = image.run()

    assert_cannot_check(run, "the dynamic section of %s cannot be read" % path)
    assert run.passed == NAMES, run


@pytest.mark.parametrize("option", [
    "--target", "--locks", "--patches", "--nvidia-root", "--ptxas"])
def test_an_option_that_is_left_out_ends_the_check(image, option):
    arguments = image.arguments()
    index = arguments.index(option)
    del arguments[index:index + 2]

    run = image.run(arguments=arguments)

    assert run.returncode == 2, run
    assert "%s is required" % option in run.output
    assert run.record is None


def test_a_target_that_is_none_of_the_two_ends_the_check(image):
    image.target = "arm64_nvidia"

    run = image.run()

    assert run.returncode == 2, run
    assert run.record is None


# ---------------------------------------------------------------------------
# The source of the Zamba2 module
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("source", [
    pytest.param(ZAMBA2, id="in-the-pieces-of-the-pinned-module"),
    pytest.param(
        "TEXT = (\n    'The fast path is not available because one of '\n"
        "    '`(selective_state_update, causal_conv1d_fn, '\n"
        "    'causal_conv1d_update)` is None. Falling back.')\n",
        id="in-other-pieces"),
    pytest.param(
        "TEXT = 'The fast path is not available because one of "
        "`(selective_state_update, causal_conv1d_fn, causal_conv1d_update)` "
        "is None.'\n", id="in-one-piece"),
])
def test_the_warning_counts_however_the_source_cuts_it(image, source):
    """What counts is the string that the package prints."""
    image.in_site("transformers/models/zamba2/modeling_zamba2.py", source)

    passed, detail = engine_env_check.check_fast_path_warning(image.site)

    assert passed is True
    assert detail.startswith(image.zamba2 + ", line ")


@pytest.mark.parametrize("source", [
    pytest.param(ZAMBA2.replace("fast path is not available",
                                "fast path is unavailable"),
                 id="other-words"),
    pytest.param(ZAMBA2.replace(
        "(selective_state_update, causal_conv1d_fn, causal_conv1d_update)",
        "(selective_state_update, causal_conv1d_fn)"),
        id="other-names"),
    pytest.param(ZAMBA2.replace('" is None. Falling', '" is missing. Falling'),
                 id="another-second-piece"),
    pytest.param(
        "# The fast path is not available because one of "
        "`(selective_state_update, causal_conv1d_fn, causal_conv1d_update)` "
        "is None.\nis_fast_path_available = True\n",
        id="in-a-comment-alone"),
    pytest.param("is_fast_path_available = True\n", id="no-warning"),
    pytest.param("", id="an-empty-module"),
    pytest.param(ZAMBA2 + "def broken(:\n", id="a-module-that-does-not-parse"),
    pytest.param(b"\xff\xfe" + ZAMBA2.encode(), id="a-module-that-is-no-text"),
    pytest.param(None, id="no-module"),
])
def test_a_source_without_the_warning_does_not_pass(image, source):
    os.unlink(image.zamba2)
    if source is not None:
        image.in_site("transformers/models/zamba2/modeling_zamba2.py", source)

    passed, detail = engine_env_check.check_fast_path_warning(image.site)

    assert passed is False
    assert image.zamba2 in detail


# ---------------------------------------------------------------------------
# The loader's cache
# ---------------------------------------------------------------------------


def test_the_loader_s_cache_is_read_as_ldconfig_prints_it(
        image, monkeypatch):
    image.cache(None, text=CACHE_HEAD % 3 + (
        "\tlibm.so.6 (libc6,AArch64, OS ABI: Linux 3.7.0) => "
        "/lib/aarch64-linux-gnu/libm.so.6\n"
        "\tlibcuda.so.1 (libc6,AArch64) => /usr/lib/a b/libcuda.so.1\n"
        "\tlibcuda.so.1 (libc6,AArch64) => /usr/lib/other/libcuda.so.1\n")
        + CACHE_TAIL)
    monkeypatch.setenv("PATH", image.tools + os.pathsep + os.environ["PATH"])

    assert engine_env_check.read_loader_cache() == {
        "libm.so.6": ["/lib/aarch64-linux-gnu/libm.so.6"],
        "libcuda.so.1": ["/usr/lib/a b/libcuda.so.1",
                         "/usr/lib/other/libcuda.so.1"]}


@pytest.mark.parametrize("status, text", [
    pytest.param(1, None, id="ldconfig-fails"),
    pytest.param(0, "", id="ldconfig-prints-nothing"),
    pytest.param(0, CACHE_HEAD % 0 + CACHE_TAIL, id="an-empty-cache"),
    pytest.param(0, "libcuda.so.1 => /usr/lib/libcuda.so.1\n",
                 id="ldconfig-prints-another-form"),
])
def test_a_loader_s_cache_that_cannot_be_read_is_refused(
        image, monkeypatch, status, text):
    image.cache(CACHED, status=status, text=text)
    monkeypatch.setenv("PATH", image.tools + os.pathsep + os.environ["PATH"])

    with pytest.raises(CannotCheck,
                       match="the loader's cache cannot be read"):
        engine_env_check.read_loader_cache()


@pytest.mark.parametrize("paths", [
    ["/usr/local/cuda-12.6/compat/libcuda.so.1"],
    ["/usr/local/cuda/compat/libcuda.so.1"],
    ["/compat/libcuda.so.1"],
    ["/usr/lib/aarch64-linux-gnu/tegra/libcuda.so.1",
     "/usr/local/cuda-12.6/compat/libcuda.so.1"],
])
def test_a_libcuda_of_a_compat_folder_does_not_pass(paths):
    passed, detail = engine_env_check.check_libcuda(
        {"libcuda.so.1": paths, "libm.so.6": ["/lib/libm.so.6"]})

    assert passed is False
    assert "libcuda.so.1 => %s" % paths[-1] in detail


def test_a_libcuda_that_a_link_leads_into_a_compat_folder_does_not_pass(
        image):
    """The cache names a directory that is a link to the toolkit's
    folder."""
    copy = image.write(image.toolkit, "compat/libcuda.so.1", elf())
    os.symlink(os.path.join(image.toolkit, "compat"), image.path("drivers"))
    listed = image.path("drivers", "libcuda.so.1")

    passed, detail = engine_env_check.check_libcuda({"libcuda.so.1": [listed]})

    assert passed is False
    assert "libcuda.so.1 => %s, which is %s" % (
        listed, os.path.realpath(copy)) in detail


@pytest.mark.parametrize("cache", [
    pytest.param({}, id="no-libcuda"),
    pytest.param({"libcuda.so.1": [
        "/usr/lib/aarch64-linux-gnu/tegra/libcuda.so.1"]},
        id="the-driver-s-library"),
    pytest.param({"libcuda.so.1": ["/usr/local/compatible/libcuda.so.1"]},
                 id="a-folder-whose-name-begins-like-it"),
    pytest.param({"libcuda.so.1": ["/usr/local/cuda-compat/libcuda.so.1"]},
                 id="a-folder-whose-name-ends-like-it"),
    pytest.param({
        "libcudadebugger.so.1": ["/usr/local/cuda-12.6/compat/libcuda.so.1"],
        "libnvrtc.so.12": ["/usr/local/cuda-12.6/compat/libnvrtc.so.12"]},
        id="another-library-of-a-compat-folder"),
])
def test_a_libcuda_of_another_folder_passes(cache):
    passed, _ = engine_env_check.check_libcuda(cache)

    assert passed is True


# ---------------------------------------------------------------------------
# The locks
# ---------------------------------------------------------------------------


def test_the_packages_are_the_lines_of_the_two_locks(image):
    expected = image.expected_record()

    assert engine_env_check.read_packages(image.locks) == expected["packages"]
    assert engine_env_check.read_nvidia_debs(image.locks) == (
        expected["nvidia_debs"])
    # A name is recorded as its lock writes it, and sorted as pip
    # compares it.
    assert [package["name"] for package in expected["packages"]] == [
        "causal_conv1d", "Jinja2", "mamba_ssm", "pip", "PyYAML", "torch",
        "transformers", "triton", "typing_extensions"]


@pytest.mark.parametrize("lock, line, text", [
    pytest.param("engine-native.lock", "torch==0.0.1\n",
                 "line 5 is not `name==version --hash=sha256:",
                 id="no-hash"),
    pytest.param("engine-pypi.lock", "# the wheels from PyPI\n",
                 "line 6 is not `name==version --hash=sha256:",
                 id="a-comment"),
    pytest.param("engine-pypi.lock", "\n",
                 "line 6 is not `name==version --hash=sha256:",
                 id="a-blank-line"),
    pytest.param("engine-pypi.lock",
                 "idna>=0.1 --hash=sha256:%s\n" % sha256("idna"),
                 "line 6 is not `name==version --hash=sha256:",
                 id="a-range"),
    pytest.param("engine-pypi.lock",
                 "idna==0.1 --hash=sha256:%s --hash=sha256:%s\n" % (
                     sha256("idna"), sha256("other")),
                 "line 6 is not `name==version --hash=sha256:",
                 id="two-hashes"),
    pytest.param("engine-pypi.lock", lock_line("Torch", "0.0.1"),
                 "line 6 names torch, which the locks name already",
                 id="a-package-of-the-other-lock"),
    pytest.param("engine-pypi.lock", lock_line("typing.extensions", "0.1"),
                 "line 6 names typing-extensions, which the locks name "
                 "already", id="a-package-a-second-time"),
])
def test_a_pip_lock_of_another_form_is_refused(image, lock, line, text):
    path = os.path.join(image.locks, lock)
    with open(path, "a") as handle:
        handle.write(line)

    with pytest.raises(CannotCheck) as refused:
        engine_env_check.read_packages(image.locks)

    assert "%s, %s" % (path, text) in str(refused.value)


@pytest.mark.parametrize("name", ["torchvision", "TorchVision"])
def test_the_image_processor_is_pil_where_no_lock_names_torchvision(
        image, name):
    """With ``torchvision``, ``transformers`` takes another form of the
    image processor than the one that the record names."""
    assert engine_env_check.image_processor(
        engine_env_check.read_packages(image.locks)) == "pil"

    with open(os.path.join(image.locks, "engine-pypi.lock"), "a") as handle:
        handle.write(lock_line(name, "0.1"))

    with pytest.raises(CannotCheck, match="the locks name torchvision"):
        engine_env_check.image_processor(
            engine_env_check.read_packages(image.locks))


@pytest.mark.parametrize("line, text", [
    pytest.param("https://packages.example.com/a_1_arm64.deb %s\n"
                 % sha256("a"),
                 "line 2 is not `<name> <version> <address> ",
                 id="no-name-and-no-version"),
    pytest.param("a 1 https://packages.example.com/a_1_arm64.deb %s\n"
                 % sha256("a").upper(),
                 "line 2 is not `<name> <version> <address> ",
                 id="a-digest-in-capitals"),
    pytest.param("# NVIDIA's packages\n",
                 "line 2 is not `<name> <version> <address> ",
                 id="a-comment"),
    pytest.param("libcudss0-cuda-12 0.2-1 https://packages.example.com/"
                 "libcudss0-cuda-12_0.2-1_arm64.deb %s\n" % sha256("b"),
                 "line 2 names libcudss0-cuda-12 a second time",
                 id="a-package-a-second-time"),
])
def test_a_lock_of_nvidia_s_packages_of_another_form_is_refused(
        image, line, text):
    path = os.path.join(image.locks, "nvidia-debs.lock")
    with open(path, "a") as handle:
        handle.write(line)

    with pytest.raises(CannotCheck) as refused:
        engine_env_check.read_nvidia_debs(image.locks)

    assert "%s, %s" % (path, text) in str(refused.value)


@pytest.mark.parametrize("lock", [
    "engine-native.lock", "engine-pypi.lock", "nvidia-debs.lock"])
def test_a_lock_that_is_not_there_is_refused(image, lock):
    path = os.path.join(image.locks, lock)
    os.unlink(path)

    with pytest.raises(CannotCheck) as refused:
        engine_env_check.read_packages(image.locks)
        engine_env_check.read_nvidia_debs(image.locks)

    assert "%s cannot be read" % path in str(refused.value)


# ---------------------------------------------------------------------------
# The file that was replaced, the header and the assembler
# ---------------------------------------------------------------------------


def test_the_digest_before_is_the_one_of_the_package_s_own_record(image):
    """The file in place is the copy by then, so the wheel's file is read
    from what the package states of it."""
    assert engine_env_check.recorded_sha256(image.site, GENERATION) == sha256(
        WHEEL_GENERATION)
    assert engine_env_check.read_patched_files(image.site, image.patches) == [{
        "path": GENERATION,
        "sha256_before": sha256(WHEEL_GENERATION),
        "sha256_after": sha256(COPY_GENERATION),
        "source_commit": SOURCE_COMMIT}]


@pytest.mark.parametrize("record, text", [
    pytest.param("mamba_ssm/__init__.py,sha256=abc,3\n",
                 "states a SHA-256 for %s" % GENERATION,
                 id="no-line-of-the-file"),
    pytest.param("%s,,\n" % GENERATION,
                 "states no SHA-256 for %s" % GENERATION,
                 id="a-line-without-a-digest"),
    pytest.param("%s,sha256=abc,3\n" % GENERATION,
                 "states no SHA-256 for %s" % GENERATION,
                 id="a-digest-of-another-length"),
    pytest.param("%s,sha256=%s,3\n" % (GENERATION, "?" * 43),
                 "states no SHA-256 for %s" % GENERATION,
                 id="a-digest-of-other-characters"),
    pytest.param("%s,md5=%s,3\n" % (GENERATION, "a" * 43),
                 "states no SHA-256 for %s" % GENERATION,
                 id="another-algorithm"),
])
def test_a_package_that_states_no_digest_of_the_file_is_refused(
        image, record, text):
    image.in_site("mamba_ssm-0.0.2.dist-info/RECORD", record)

    with pytest.raises(CannotCheck) as refused:
        engine_env_check.read_patched_files(image.site, image.patches)

    assert text in str(refused.value)


def test_a_copy_that_is_not_there_is_refused(image):
    os.unlink(image.copy)

    with pytest.raises(CannotCheck, match="%s cannot be read" % re.escape(
            image.copy)):
        engine_env_check.read_patched_files(image.site, image.patches)


def test_the_header_is_the_file_that_the_link_leads_to(image):
    assert engine_env_check.read_cuda_h(image.site) == image.cuda_h
    assert image.cuda_h != os.path.join(image.toolkit, "include", "cuda.h")


@pytest.mark.parametrize("change", ["no-link", "a-link-to-nothing"])
def test_no_header_for_triton_is_refused(image, change):
    os.unlink(image.link)
    if change == "a-link-to-nothing":
        os.symlink(image.path("nothing", "cuda.h"), image.link)

    with pytest.raises(CannotCheck, match="%s is not a file" % re.escape(
            image.link)):
        engine_env_check.read_cuda_h(image.site)


def test_the_assembler_is_recorded_as_it_is_given(image):
    assert engine_env_check.read_ptxas(image.ptxas) == image.ptxas


@pytest.mark.parametrize("change", [
    "not-there", "not-executable", "a-directory", "not-a-full-path"])
def test_an_assembler_that_cannot_be_run_is_refused(image, change):
    if change == "not-there":
        os.unlink(image.ptxas)
    elif change == "not-executable":
        os.chmod(image.ptxas, 0o644)
    elif change == "a-directory":
        os.unlink(image.ptxas)
        os.mkdir(image.ptxas)
    else:
        image.ptxas = os.path.relpath(image.ptxas)

    with pytest.raises(CannotCheck, match="is not the full path of an "
                                          "executable file"):
        engine_env_check.read_ptxas(image.ptxas)


# ---------------------------------------------------------------------------
# NVIDIA's libraries, and the shared objects of the environment
# ---------------------------------------------------------------------------


def test_the_directories_of_libraries_are_those_that_hold_one(tmp_path):
    image = Image(tmp_path, "arm64_jp7")
    image.write(image.nvidia, "usr/lib/cmake/cudss/cudss-config.cmake", "")
    image.write(image.nvidia, "usr/include/cudss.h", "")
    image.write(image.nvidia, "usr/lib/other/libdeeper.so", elf())
    image.write(image.nvidia, "usr/lib/other/notes/library.so.txt", "")

    assert engine_env_check.find_library_dirs(image.nvidia) == sorted(
        image.library_dirs
        + [os.path.join(image.nvidia, "usr", "lib", "other")])


def test_no_directory_of_nvidia_s_packages_is_refused(image):
    shutil.rmtree(image.nvidia)

    with pytest.raises(CannotCheck, match="%s is not a directory" % re.escape(
            image.nvidia)):
        engine_env_check.find_library_dirs(image.nvidia)


def test_the_names_of_a_dynamic_section_are_read(tmp_path):
    path = str(tmp_path / "libexample.so.1.2.3")
    with open(path, "wb") as handle:
        handle.write(elf(
            ["libfirst.so.1", "libsecond.so", "libm.so.6"], "libexample.so.1"))

    assert engine_env_check.elf_dynamic(path) == (
        ["libfirst.so.1", "libsecond.so", "libm.so.6"], "libexample.so.1")


@pytest.mark.parametrize("content, expected", [
    pytest.param(elf(), ([], None), id="a-library-that-needs-nothing"),
    pytest.param(elf(["libm.so.6"]), (["libm.so.6"], None),
                 id="a-file-without-a-name-as-a-library"),
    pytest.param(elf(["libm.so.6"], "liba.so", dynamic=False), ([], None),
                 id="a-file-without-a-dynamic-section"),
    pytest.param(b"", None, id="an-empty-file"),
    pytest.param(b"\x7fEL", None, id="three-bytes"),
    pytest.param(b"#!/bin/sh\nexit 0\n", None, id="a-script"),
    pytest.param(b"!<arch>\n", None, id="an-archive"),
])
def test_what_a_file_gives(tmp_path, content, expected):
    path = str(tmp_path / "example")
    with open(path, "wb") as handle:
        handle.write(content)

    assert engine_env_check.elf_dynamic(path) == expected


@pytest.mark.parametrize("content, text", [
    pytest.param(elf(["libm.so.6"], elf_class=1),
                 "an ELF file of another class or byte order",
                 id="another-class"),
    pytest.param(elf(["libm.so.6"])[:100], "", id="cut-in-its-headers"),
    pytest.param(elf(["libm.so.6"])[:180], "", id="cut-in-its-names"),
    pytest.param(b"\x7fELF", "", id="the-first-bytes-alone"),
])
def test_an_elf_file_that_cannot_be_read_is_refused(tmp_path, content, text):
    path = str(tmp_path / "example.so")
    with open(path, "wb") as handle:
        handle.write(content)

    with pytest.raises(CannotCheck) as refused:
        engine_env_check.elf_dynamic(path)

    assert ("the dynamic section of %s cannot be read" % path
            in str(refused.value))
    assert text in str(refused.value)


def test_the_needed_libraries_are_those_that_no_file_of_the_environment_is(
        image):
    """A library of the environment is not needed from outside it, by its
    file name or by the name that it has as a library."""
    assert engine_env_check.needed_libraries(image.site) == [
        "libcublas.so.12", "libcuda.so.1", "libcudss.so.0", "libgomp.so.1",
        "libm.so.6", "libnuma.so.1", "libnvrtc.so.12", "libopenblas.so.0"]


def test_a_library_is_outside_the_cache_where_a_directory_alone_holds_it(
        image):
    needed = ["libcublas.so.12", "libcuda.so.1", "libcudss.so.0", "libm.so.6"]
    cache = {"libcublas.so.12": ["/lib/libcublas.so.12"],
             "libm.so.6": ["/lib/libm.so.6"]}

    assert engine_env_check.split_needed(
        needed, image.library_dirs, cache) == (
            ["libcudss.so.0"], ["libcuda.so.1"])
    # A library that the loader's cache holds as well is not outside it.
    cache["libcudss.so.0"] = ["/lib/libcudss.so.0"]
    assert engine_env_check.split_needed(
        needed, image.library_dirs, cache) == ([], ["libcuda.so.1"])
    # A link that leads to no file holds nothing.
    del cache["libcudss.so.0"]
    os.unlink(os.path.join(image.library_dirs[0], "libcudss.so.0.8.0"))
    assert engine_env_check.split_needed(
        needed, image.library_dirs, cache) == (
            [], ["libcuda.so.1", "libcudss.so.0"])


# ---------------------------------------------------------------------------
# The script where the engine's packages are not
# ---------------------------------------------------------------------------


def test_the_script_s_copy_of_the_record_s_path_is_the_one_definition():
    assert (engine_env_check.ENGINE_ENV_RECORD
            == text_generation_engines.RAINIER_ENGINE_ENV_RECORD)
    assert engine_env_check.build_parser().get_default("record") == (
        text_generation_engines.RAINIER_ENGINE_ENV_RECORD)


def _imports(tree):
    """``[(top-level module, in a function)]`` for every import of a
    module's syntax tree."""
    found = []

    def walk(node, in_function):
        if isinstance(node, ast.Import):
            found.extend(
                (alias.name.split(".")[0], in_function)
                for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            found.append((
                "." if node.level else node.module.split(".")[0],
                in_function))
        inside = in_function or isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
        for child in ast.iter_child_nodes(node):
            walk(child, inside)

    walk(tree, False)
    return found


def test_outside_its_functions_the_script_imports_the_standard_library_alone():
    """The script runs where the backend's packages are not, and a test
    imports it where the engine's packages are not. The engine's packages
    are imported inside the functions of the imports alone, by import
    statements."""
    with open(SCRIPT, encoding="utf-8") as handle:
        source = handle.read()
    imports = _imports(ast.parse(source))

    outside = {module for module, in_function in imports if not in_function}
    inside = {module for module, in_function in imports if in_function}
    assert outside <= set(sys.stdlib_module_names), outside
    assert inside == {"torch", "mamba_ssm", "causal_conv1d"}
    assert "importlib" not in outside and "__import__" not in source


def test_the_script_parses_as_python_3_10():
    """The JetPack 6 environment runs it under Python 3.10."""
    with open(SCRIPT, encoding="utf-8") as handle:
        ast.parse(handle.read(), feature_version=(3, 10))
