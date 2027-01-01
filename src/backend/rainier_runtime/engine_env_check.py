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
"""Check the Python environment of the Rainier-VL engine at the image build,
and write the record of that environment (rainier-vl-engine-support).

The JetPack 6 and the JetPack 7 backend image hold a virtual environment of
the engine's own. The image layer that makes it runs this script as its last
step, under the interpreter of that environment, and the image build stops
when the script fails. The build has no GPU and the image does not hold the
model. So the script checks what the image decides, and each load of the
model checks the rest on the device.

Usage::

    <environment>/bin/python -I engine_env_check.py --target TARGET
        --locks DIR --patches DIR --nvidia-root DIR --ptxas FILE
        [--record FILE]

TARGET
    ``arm64_jp6`` or ``arm64_jp7``: the target of the image.
``--locks`` DIR
    The directory of the target's locks, from which the layer installed:
    ``engine-native.lock`` and ``engine-pypi.lock``, each line
    ``name==version --hash=sha256:<digest>``, and ``nvidia-debs.lock``, each
    line ``<name> <version> <address> <sha256>``.
``--patches`` DIR
    The directory of the copies that the layer put over installed files.
``--nvidia-root`` DIR
    The directory into which the layer unpacked NVIDIA's packages.
``--ptxas`` FILE
    The assembler of the image's CUDA toolkit that the engine's process is
    given for Triton.
``--record`` FILE
    Where the record is written. The image build gives none, and the record
    goes to ``ENGINE_ENV_RECORD``. The tests name a file of their own.

The checks. Each has a name, every one is run, and each that fails is
reported by its name:

``pip-check``
    ``pip check`` finds a broken requirement.
``import-mamba-ssm``, ``import-causal-conv1d``
    ``import mamba_ssm`` or ``import causal_conv1d`` fails.
``prefill-functions``, ``convolution-functions``
    The two prefill functions of ``mamba_ssm`` or the two functions of
    ``causal_conv1d`` that the fast path of the Zamba2 model of
    ``transformers`` takes do not import.
``fast-path-warning``
    The warning by which ``transformers`` says that this fast path is not
    available is not in the source of that model's module. A search of the
    engine's output for the warning, at a load of the model, has to look
    for a text that the installed package prints.
``import-torch``
    ``import torch`` fails with the library path of the environment.
``libcuda-compat``
    The loader's cache resolves ``libcuda.so.1`` to a ``compat`` folder,
    which is where the image's CUDA toolkit holds a copy of it. The engine
    takes the driver's library of the device.

``pip check`` and the five imports each run in an interpreter of their own:
the interpreter that runs this script, started with ``-I -B``, so that it
sees the packages of the environment and no others and writes no bytecode
into the environment, and with an ``LD_LIBRARY_PATH`` that holds the
directories of NVIDIA's libraries and nothing else, which are the
directories that the engine's process is given from the record. An
interpreter that ends before its import has finished fails its check,
whether an exception, a signal or an exit status has ended it.

The record is written only when every check has passed. It is a JSON
object with these keys and no time, so that the same inputs give the same
bytes, and the SHA-256 of its bytes is the id of the environment:

``target``, ``python``
    The target, and the version of the interpreter.
``packages``
    ``name``, ``version`` and ``sha256`` of every line of the two pip locks.
``patched_files``
    For each file that the layer replaced: its ``path`` in the environment,
    ``sha256_before``, which the package's own record of its files states
    for it, ``sha256_after``, which the file in place has and which is the
    SHA-256 of the copy, and ``source_commit``.
``nvidia_debs``
    ``name``, ``version`` and ``sha256`` of every line of
    ``nvidia-debs.lock``.
``library_dirs``
    The directories below ``--nvidia-root`` that hold a shared library.
``libraries_outside_cache``
    Each shared library that a file of the environment needs, that no file
    of the environment is, that the loader's cache does not hold and that a
    directory of ``library_dirs`` holds: what the image lacks and the
    packages bring.
``image_processor``
    ``pil``: without ``torchvision``, ``transformers`` takes the PIL form
    of the SigLIP image processor.
``cuda_h``, ``ptxas``
    The header that the layer linked into Triton's include directory of
    the environment, and the assembler of ``--ptxas``.

Every line printed starts with ``engine_env_check:``, but for the usage
message of a command line that lacks an option.

Exit code: 0 when every check has passed and the record is written, 1 when
a check has failed, 2 when an input cannot be read or the record cannot be
written. No record is written with 1 or 2.

Standard library only outside the functions of the imports: the script runs
from the layer's build directory, where the backend's packages are not, and
a test imports it where the packages of the environment are not. So it
carries a copy of the record's path.
"""
import argparse
import ast
import base64
import binascii
import csv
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
import sysconfig
import traceback
from typing import Callable, Dict, List, Optional, Sequence, Tuple

PREFIX = "engine_env_check:"

#: The record of the engine's environment. This is a copy: the one
#: definition of the path is ``RAINIER_ENGINE_ENV_RECORD`` of
#: ``utils/text_generation_engines.py``, which this script cannot import
#: where it runs. A test holds the two equal.
ENGINE_ENV_RECORD = "/opt/dda/rainier/ENGINE_ENV.json"

TARGETS = ("arm64_jp6", "arm64_jp7")

NATIVE_LOCK = "engine-native.lock"
PYPI_LOCK = "engine-pypi.lock"
NVIDIA_LOCK = "nvidia-debs.lock"

#: The module of the Zamba2 model in the environment. Its path, the warning
#: below and the names that ``_probe_prefill_functions`` and
#: ``_probe_convolution_functions`` import were read in the pinned wheels
#: when this check was written: ``transformers`` 5.5.4, ``mamba_ssm``
#: 2.2.6.post2 and ``causal_conv1d`` 1.5.3. Where a mixer of the model is
#: made, that module takes ``causal_conv1d_fn`` and ``causal_conv1d_update``
#: from ``causal_conv1d``, and ``mamba_chunk_scan_combined`` and
#: ``mamba_split_conv1d_scan_combined`` from
#: ``mamba_ssm.ops.triton.ssd_combined``. A change of one of the three pins
#: is a reason to read them again.
ZAMBA2_MODULE = "transformers/models/zamba2/modeling_zamba2.py"

#: The first sentence of the warning of that module, as the package prints
#: it where its fast path is not available. A search of the engine's
#: output for the warning has to look for a text that the package prints.
FAST_PATH_WARNING = (
    "The fast path is not available because one of "
    "`(selective_state_update, causal_conv1d_fn, causal_conv1d_update)` "
    "is None.")

#: The files of installed packages that the layer replaces: the path in
#: the environment, the copy below ``--patches`` that is put over it, and
#: the commit of upstream that the copy is of.
PATCHED_FILES = (
    ("mamba_ssm/utils/generation.py",
     "mamba_ssm/utils/generation.py.v2.3.0",
     "f1493ff6e9335160eb134eb67e59f8e4d9adefd6"),
)

#: Where the layer links the image's ``cuda.h``, in the environment.
TRITON_CUDA_H = "triton/backends/nvidia/include/cuda.h"

#: A package with which ``transformers`` would not take the PIL form of
#: the SigLIP image processor.
TORCHVISION = "torchvision"

LIBCUDA = "libcuda.so.1"

#: What an interpreter prints in front of what it has imported. An
#: interpreter that ends without such a line has not finished its import,
#: whatever its exit status is.
IMPORTED = "engine_env_check imported: "

#: How long ``pip check`` or an import may take before its check fails.
CHILD_TIMEOUT_S = 900
#: How many lines of a failed interpreter's output are printed.
OUTPUT_LINES = 60

_PROJECT = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_VERSION = r"[A-Za-z0-9][A-Za-z0-9.!+_-]*"
_PIP_LOCK_LINE = re.compile(
    r"(%s)==(%s) --hash=sha256:([0-9a-f]{64})" % (_PROJECT, _VERSION))
_NVIDIA_LOCK_LINE = re.compile(r"(\S+) (\S+) (\S+) ([0-9a-f]{64})")
#: A line of ``ldconfig -p`` that names a library.
_CACHE_LINE = re.compile(r"\s+(\S+) \([^)]*\) => (\S.*)")
_LIBRARY_NAME = re.compile(r".+\.so(?:\.[0-9]+)*")

_ELF_MAGIC = b"\x7fELF"
#: The class and the byte order of the targets' files: 64 bits,
#: little-endian.
_ELF_64_LITTLE = b"\x02\x01"
_PT_LOAD, _PT_DYNAMIC = 1, 2
_DT_NULL, _DT_NEEDED, _DT_STRTAB, _DT_SONAME = 0, 1, 5, 14
_ELF_NAME_BYTES = 4096


class CannotCheck(Exception):
    """An input of the check cannot be read, or the record cannot be
    written."""


# ---------------------------------------------------------------------------
# The imports, each in an interpreter of its own
# ---------------------------------------------------------------------------


def _version(module) -> str:
    return "%s %s" % (module.__name__, getattr(module, "__version__", ""))


def _callables(module: str, **functions) -> str:
    """Refuse a name that is there and is no function: ``transformers``
    takes a name that is ``None`` as missing."""
    missing = sorted(
        name for name, value in functions.items() if not callable(value))
    if missing:
        raise ImportError(
            "%s gives no function for %s" % (module, ", ".join(missing)))
    return "%s: %s" % (module, ", ".join(sorted(functions)))


def _probe_import_torch() -> str:
    import torch
    return _version(torch)


def _probe_import_mamba_ssm() -> str:
    import mamba_ssm
    return _version(mamba_ssm)


def _probe_import_causal_conv1d() -> str:
    import causal_conv1d
    return _version(causal_conv1d)


def _probe_prefill_functions() -> str:
    from mamba_ssm.ops.triton.ssd_combined import (
        mamba_chunk_scan_combined,
        mamba_split_conv1d_scan_combined,
    )
    return _callables(
        "mamba_ssm.ops.triton.ssd_combined",
        mamba_chunk_scan_combined=mamba_chunk_scan_combined,
        mamba_split_conv1d_scan_combined=mamba_split_conv1d_scan_combined)


def _probe_convolution_functions() -> str:
    from causal_conv1d import causal_conv1d_fn, causal_conv1d_update
    return _callables(
        "causal_conv1d",
        causal_conv1d_fn=causal_conv1d_fn,
        causal_conv1d_update=causal_conv1d_update)


#: The imports by the names of their checks.
PROBES: Dict[str, Callable[[], str]] = {
    "import-torch": _probe_import_torch,
    "import-mamba-ssm": _probe_import_mamba_ssm,
    "import-causal-conv1d": _probe_import_causal_conv1d,
    "prefill-functions": _probe_prefill_functions,
    "convolution-functions": _probe_convolution_functions,
}

#: Every check in the order in which it is run and reported, with what
#: fails it.
CHECKS = (
    ("pip-check", "pip check finds a broken requirement"),
    ("import-mamba-ssm", "import mamba_ssm fails"),
    ("import-causal-conv1d", "import causal_conv1d fails"),
    ("prefill-functions",
     "the two prefill functions of mamba_ssm do not import"),
    ("convolution-functions",
     "the functions of causal_conv1d that the fast path takes do not "
     "import"),
    ("fast-path-warning",
     "the warning of transformers that its fast path is not available is "
     "not in the source of the Zamba2 module"),
    ("import-torch",
     "import torch fails with the library path of the environment"),
    ("libcuda-compat",
     "the loader's cache resolves %s to a compat folder" % LIBCUDA),
)


def run_probe(name: str) -> int:
    """In an interpreter of its own: make the import of one check. Prints
    what was imported, behind ``IMPORTED``, and returns 0, or prints the
    exception and returns 1."""
    try:
        found = PROBES[name]()
    except BaseException:  # noqa: BLE001 - an extension can raise anything
        traceback.print_exc(file=sys.stdout)
        return 1
    print(IMPORTED + found, flush=True)
    return 0


def run_interpreter(
    arguments: List[str], library_dirs: Sequence[str],
) -> Tuple[Optional[str], str]:
    """Run the interpreter of the environment with ``arguments``, isolated
    and with the library path of the environment. Returns how it ended,
    which is ``None`` for exit status 0, and what it printed."""
    environment = dict(os.environ)
    environment.pop("LD_LIBRARY_PATH", None)
    if library_dirs:
        environment["LD_LIBRARY_PATH"] = os.pathsep.join(library_dirs)
    command = [sys.executable, "-I", "-B"] + arguments
    try:
        done = subprocess.run(
            command, env=environment, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=CHILD_TIMEOUT_S)
    except subprocess.TimeoutExpired as error:
        output = error.stdout or b""
        return ("the interpreter did not end within %s s" % CHILD_TIMEOUT_S,
                output.decode("utf-8", "replace"))
    except OSError as error:
        return "the interpreter did not start: %s" % error, ""
    output = done.stdout.decode("utf-8", "replace")
    status = done.returncode
    if status == 0:
        return None, output
    if status < 0:
        return "the interpreter was ended by signal %d" % -status, output
    return "the interpreter ended with exit status %d" % status, output


def _last_line(output: str) -> str:
    lines = [line for line in output.splitlines() if line.strip()]
    return lines[-1].strip() if lines else ""


def _result(ended: Optional[str], output: str) -> Tuple[bool, str]:
    """``(passed, detail)`` of a check that an interpreter made."""
    if ended is None:
        return True, _last_line(output)
    lines = [line.rstrip() for line in output.splitlines() if line.strip()]
    return False, "\n".join([ended] + lines[-OUTPUT_LINES:])


def _import(name: str, library_dirs: Sequence[str]) -> Tuple[bool, str]:
    """``(passed, detail)`` of the import of one check, made in an
    interpreter of its own."""
    ended, output = run_interpreter(
        [os.path.abspath(__file__), "--probe", name], library_dirs)
    imported = [line[len(IMPORTED):] for line in output.splitlines()
                if line.startswith(IMPORTED)]
    if ended is None and imported:
        return True, imported[-1]
    return _result(
        ended or "the interpreter ended with exit status 0 before the "
        "import had finished", output)


# ---------------------------------------------------------------------------
# The checks that read files
# ---------------------------------------------------------------------------


def check_fast_path_warning(site_dir: str) -> Tuple[bool, str]:
    """Whether a string of the Zamba2 module's source holds the warning.
    The source is read as Python, so that a string which the source writes
    in several pieces counts as the one string that the package prints, and
    a comment does not count."""
    path = os.path.join(site_dir, *ZAMBA2_MODULE.split("/"))
    try:
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError) as error:
        return False, "%s cannot be read as Python: %s" % (path, error)
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and FAST_PATH_WARNING in node.value):
            return True, "%s, line %d" % (path, node.lineno)
    return False, "no string of %s holds %r" % (path, FAST_PATH_WARNING)


def check_libcuda(cache: Dict[str, List[str]]) -> Tuple[bool, str]:
    """Whether no entry of the loader's cache for ``libcuda.so.1`` lies in
    a ``compat`` folder, by its path or by the file that its path leads
    to."""
    paths = cache.get(LIBCUDA, [])
    for path in paths:
        for place in (path, os.path.realpath(path)):
            if "compat" in place.split(os.sep):
                return False, "the loader's cache holds %s => %s%s" % (
                    LIBCUDA, path,
                    "" if place == path else ", which is %s" % place)
    if not paths:
        return True, "the loader's cache does not hold %s" % LIBCUDA
    return True, "the loader's cache holds %s => %s" % (
        LIBCUDA, ", ".join(paths))


def run_checks(
    site_dir: str, library_dirs: Sequence[str], cache: Dict[str, List[str]],
) -> List[Tuple[str, bool, str]]:
    """Run every check. Returns ``[(name, passed, detail)]`` in the order
    of ``CHECKS``."""
    results = {}
    results["pip-check"] = _result(
        *run_interpreter(["-m", "pip", "check"], library_dirs))
    for name in PROBES:
        results[name] = _import(name, library_dirs)
    results["fast-path-warning"] = check_fast_path_warning(site_dir)
    results["libcuda-compat"] = check_libcuda(cache)
    return [(name,) + results[name] for name, _ in CHECKS]


# ---------------------------------------------------------------------------
# The inputs
# ---------------------------------------------------------------------------


def normalized(name: str) -> str:
    """A project's name as pip compares it."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _lines(path: str) -> List[str]:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise CannotCheck("%s cannot be read: %s" % (path, error)) from error


def read_packages(locks_dir: str) -> List[Dict[str, str]]:
    """``name``, ``version`` and ``sha256`` of every line of the two pip
    locks, sorted by the name as pip compares it."""
    found = {}
    for lock in (NATIVE_LOCK, PYPI_LOCK):
        path = os.path.join(locks_dir, lock)
        for number, line in enumerate(_lines(path), start=1):
            match = _PIP_LOCK_LINE.fullmatch(line)
            if not match:
                raise CannotCheck(
                    "%s, line %d is not `name==version "
                    "--hash=sha256:<64 hexadecimal digits>`: %r"
                    % (path, number, line))
            name = normalized(match.group(1))
            if name in found:
                raise CannotCheck(
                    "%s, line %d names %s, which the locks name already"
                    % (path, number, name))
            found[name] = {
                "name": match.group(1), "version": match.group(2),
                "sha256": match.group(3)}
    return [found[name] for name in sorted(found)]


def read_nvidia_debs(locks_dir: str) -> List[Dict[str, str]]:
    """``name``, ``version`` and ``sha256`` of every line of
    ``nvidia-debs.lock``, sorted by the name."""
    path = os.path.join(locks_dir, NVIDIA_LOCK)
    found = {}
    for number, line in enumerate(_lines(path), start=1):
        match = _NVIDIA_LOCK_LINE.fullmatch(line)
        if not match:
            raise CannotCheck(
                "%s, line %d is not `<name> <version> <address> "
                "<64 hexadecimal digits>`: %r" % (path, number, line))
        if match.group(1) in found:
            raise CannotCheck(
                "%s, line %d names %s a second time"
                % (path, number, match.group(1)))
        found[match.group(1)] = {
            "name": match.group(1), "version": match.group(2),
            "sha256": match.group(4)}
    return [found[name] for name in sorted(found)]


def environment_site_dir() -> str:
    """The directory of the environment's packages: where pip installs for
    the interpreter that runs this script, which has to be the interpreter
    of a virtual environment."""
    if sys.prefix == sys.base_prefix:
        raise CannotCheck(
            "%s is not the interpreter of a virtual environment. The check "
            "is run with the interpreter of the engine's environment"
            % sys.executable)
    return sysconfig.get_path("purelib")


def find_library_dirs(nvidia_root: str) -> List[str]:
    """The directories below ``nvidia_root`` that hold a shared library, a
    file or a link, sorted."""
    root = os.path.abspath(nvidia_root)
    if not os.path.isdir(root):
        raise CannotCheck("%s is not a directory" % nvidia_root)
    return sorted(
        directory for directory, _, names in os.walk(root)
        if any(_LIBRARY_NAME.fullmatch(name) for name in names))


def read_loader_cache() -> Dict[str, List[str]]:
    """The loader's cache as ``ldconfig -p`` prints it:
    ``{library name: [path]}``, each list in the order of the cache."""
    command = [shutil.which("ldconfig") or "/sbin/ldconfig", "-p"]
    try:
        done = subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, timeout=CHILD_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CannotCheck(
            "the loader's cache cannot be read: %s: %s"
            % (" ".join(command), error)) from error
    output = done.stdout.decode("utf-8", "replace")
    cache: Dict[str, List[str]] = {}
    for line in output.splitlines():
        match = _CACHE_LINE.fullmatch(line)
        if match:
            cache.setdefault(match.group(1), []).append(match.group(2))
    if done.returncode != 0 or not cache:
        raise CannotCheck(
            "the loader's cache cannot be read: %s ended with exit "
            "status %d and names %d libraries: %s" % (
                " ".join(command), done.returncode, len(cache),
                _last_line(output)))
    return cache


# ---------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------


def file_sha256(path: str) -> str:
    found = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                found.update(chunk)
    except OSError as error:
        raise CannotCheck("%s cannot be read: %s" % (path, error)) from error
    return found.hexdigest()


def recorded_sha256(site_dir: str, path: str) -> str:
    """The SHA-256 that the package which installed ``path`` states for it
    in its own record of its files (``*.dist-info/RECORD``): the file as
    the wheel held it."""
    pattern = os.path.join(glob.escape(site_dir), "*.dist-info", "RECORD")
    for record in sorted(glob.glob(pattern)):
        try:
            with open(record, encoding="utf-8", newline="") as handle:
                rows = [row for row in csv.reader(handle) if len(row) > 1]
        except (OSError, UnicodeDecodeError, csv.Error) as error:
            raise CannotCheck(
                "%s cannot be read: %s" % (record, error)) from error
        for row in rows:
            if row[0] != path:
                continue
            kind, _, value = row[1].partition("=")
            try:
                digest = base64.urlsafe_b64decode(
                    value + "=" * (-len(value) % 4)).hex()
            except (binascii.Error, ValueError):
                digest = ""
            if kind != "sha256" or len(digest) != 64:
                raise CannotCheck(
                    "%s states no SHA-256 for %s: %r"
                    % (record, path, row[1]))
            return digest
    raise CannotCheck(
        "no package of %s states a SHA-256 for %s in its record of its "
        "files" % (site_dir, path))


def read_patched_files(
    site_dir: str, patches_dir: str,
) -> List[Dict[str, str]]:
    """What the record says of each file that the layer replaced. The file
    in place has to be the copy."""
    found = []
    for path, copy, commit in PATCHED_FILES:
        in_place = os.path.join(site_dir, *path.split("/"))
        the_copy = os.path.join(patches_dir, *copy.split("/"))
        after, wanted = file_sha256(in_place), file_sha256(the_copy)
        if after != wanted:
            raise CannotCheck(
                "%s is not the copy %s: SHA-256 %s in place, %s of the copy"
                % (in_place, the_copy, after, wanted))
        found.append({
            "path": path,
            "sha256_before": recorded_sha256(site_dir, path),
            "sha256_after": after,
            "source_commit": commit})
    return found


def elf_dynamic(path: str) -> Optional[Tuple[List[str], Optional[str]]]:
    """The names of the libraries that an ELF file needs and the name that
    it has as a library, from its dynamic section: ``(needed, soname)``.
    ``None`` for a file that is no ELF file."""
    try:
        with open(path, "rb") as handle:
            header = handle.read(64)
            if header[:4] != _ELF_MAGIC:
                return None
            return _read_dynamic(handle, header)
    except (OSError, struct.error, ValueError) as error:
        raise CannotCheck(
            "the dynamic section of %s cannot be read: %s"
            % (path, error)) from error


def _read_dynamic(handle, header: bytes) -> Tuple[List[str], Optional[str]]:
    if len(header) < 64 or header[4:6] != _ELF_64_LITTLE:
        raise ValueError(
            "an ELF file of another class or byte order than the targets'")
    (headers_at,) = struct.unpack_from("<Q", header, 32)
    header_size, headers = struct.unpack_from("<HH", header, 54)
    loads, dynamic = [], None
    for index in range(headers):
        handle.seek(headers_at + index * header_size)
        kind, _, offset, address, _, size = struct.unpack(
            "<IIQQQQ", handle.read(40))
        if kind == _PT_LOAD:
            loads.append((address, offset, size))
        elif kind == _PT_DYNAMIC:
            dynamic = (offset, size)
    if dynamic is None:
        return [], None
    handle.seek(dynamic[0])
    table = handle.read(dynamic[1])
    if len(table) != dynamic[1]:
        raise ValueError("the file ends before its dynamic section")
    entries = []
    for tag, value in struct.iter_unpack(
            "<qQ", table[:len(table) - len(table) % 16]):
        if tag == _DT_NULL:
            break
        entries.append((tag, value))
    # The table of names is given by its address, which a segment that is
    # loaded from the file maps to a place in the file.
    names_at = None
    for tag, value in entries:
        if tag == _DT_STRTAB:
            for address, offset, size in loads:
                if address <= value < address + size:
                    names_at = offset + value - address

    def name(index: int) -> str:
        if names_at is None:
            raise ValueError("no table of names")
        handle.seek(names_at + index)
        text = handle.read(_ELF_NAME_BYTES)
        return text[:text.index(b"\0")].decode("utf-8")

    needed = [name(value) for tag, value in entries if tag == _DT_NEEDED]
    sonames = [name(value) for tag, value in entries if tag == _DT_SONAME]
    return needed, sonames[0] if sonames else None


def needed_libraries(site_dir: str) -> List[str]:
    """The shared libraries that the ELF files of the environment need and
    that none of them is, by its file name or by the name that it has as a
    library. Sorted."""
    needed, provided = set(), set()
    for directory, _, names in os.walk(site_dir):
        for name in names:
            path = os.path.join(directory, name)
            if not os.path.isfile(path):
                continue
            found = elf_dynamic(path)
            if found is None:
                continue
            needed.update(found[0])
            provided.add(name)
            if found[1]:
                provided.add(found[1])
    return sorted(needed - provided)


def split_needed(
    needed: Sequence[str], library_dirs: Sequence[str],
    cache: Dict[str, List[str]],
) -> Tuple[List[str], List[str]]:
    """``(outside, nowhere)``: of the needed libraries that the loader's
    cache does not hold, those that a directory of ``library_dirs`` holds,
    and those that none holds."""
    outside, nowhere = [], []
    for name in needed:
        if name in cache:
            continue
        held = any(
            os.path.exists(os.path.join(directory, name))
            for directory in library_dirs)
        (outside if held else nowhere).append(name)
    return outside, nowhere


def image_processor(packages: Sequence[Dict[str, str]]) -> str:
    """The form of the SigLIP image processor that the environment gives:
    ``pil``, which ``transformers`` takes where it finds no
    ``torchvision``."""
    if any(normalized(package["name"]) == TORCHVISION
           for package in packages):
        raise CannotCheck(
            "the locks name %s. With it transformers does not take the PIL "
            "form of the SigLIP image processor, and the record has no "
            "other value for `image_processor`" % TORCHVISION)
    return "pil"


def read_cuda_h(site_dir: str) -> str:
    """The header that the link in Triton's include directory leads to."""
    link = os.path.join(site_dir, *TRITON_CUDA_H.split("/"))
    if not os.path.isfile(link):
        raise CannotCheck(
            "%s is not a file. The layer links the image's cuda.h there, "
            "for the kernels that Triton compiles" % link)
    return os.path.realpath(link)


def read_ptxas(ptxas: str) -> str:
    """The assembler as it is given, which has to be a file that can be
    run."""
    if not (os.path.isabs(ptxas) and os.path.isfile(ptxas)
            and os.access(ptxas, os.X_OK)):
        raise CannotCheck(
            "--ptxas %s is not the full path of an executable file" % ptxas)
    return ptxas


def record_bytes(record: dict) -> bytes:
    """The bytes of the record's file. The same record gives the same
    bytes."""
    text = json.dumps(record, indent=2, sort_keys=True)
    return (text + "\n").encode("utf-8")


def write_record(path: str, data: bytes) -> None:
    """Write the record, readable by every user whatever the umask: on
    JetPack 6 the engine's own user reads it."""
    try:
        descriptor = os.open(
            path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        with os.fdopen(descriptor, "wb") as handle:
            os.fchmod(handle.fileno(), 0o644)
            handle.write(data)
    except OSError as error:
        raise CannotCheck(
            "cannot write the record %s: %s" % (path, error)) from error


# ---------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="engine_env_check.py",
        description="Check the Python environment of the Rainier-VL engine "
        "and write its record.")
    parser.add_argument(
        "--target", choices=TARGETS, help="the target of the image")
    parser.add_argument(
        "--locks", metavar="DIR", help="the directory of the target's locks")
    parser.add_argument(
        "--patches", metavar="DIR",
        help="the directory of the copies that were put over installed "
        "files")
    parser.add_argument(
        "--nvidia-root", metavar="DIR",
        help="the directory into which NVIDIA's packages were unpacked")
    parser.add_argument(
        "--ptxas", metavar="FILE",
        help="the assembler that the engine's process is given for Triton")
    parser.add_argument(
        "--record", metavar="FILE", default=ENGINE_ENV_RECORD,
        help="where the record is written (default: %(default)s)")
    # One import, in the interpreter that a check starts for it.
    parser.add_argument(
        "--probe", choices=sorted(PROBES), help=argparse.SUPPRESS)
    return parser


def _report(text: str) -> None:
    for line in text.splitlines():
        print("%s %s" % (PREFIX, line), flush=True)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the command line ``argv``; return the exit code."""
    parser = build_parser()
    arguments = parser.parse_args(argv)
    if arguments.probe is not None:
        return run_probe(arguments.probe)
    for option in ("target", "locks", "patches", "nvidia_root", "ptxas"):
        if getattr(arguments, option) is None:
            parser.error("--%s is required" % option.replace("_", "-"))

    try:
        site_dir = environment_site_dir()
        packages = read_packages(arguments.locks)
        nvidia_debs = read_nvidia_debs(arguments.locks)
        library_dirs = find_library_dirs(arguments.nvidia_root)
        cache = read_loader_cache()
    except CannotCheck as error:
        _report("ERROR: %s" % error)
        return 2

    _report("Python %s, %s" % (platform.python_version(), site_dir))
    _report("library path: %s" % (os.pathsep.join(library_dirs) or "(none)"))
    meaning = dict(CHECKS)
    failed = []
    for name, passed, detail in run_checks(site_dir, library_dirs, cache):
        if passed:
            _report("OK %s: %s" % (name, detail))
            continue
        failed.append(name)
        first, _, rest = detail.partition("\n")
        _report("FAILED %s: %s: %s" % (name, meaning[name], first))
        _report("\n".join("  " + line for line in rest.splitlines()))
    if failed:
        _report(
            "FAILED: %d of %d checks: %s. No record is written"
            % (len(failed), len(CHECKS), ", ".join(failed)))
        return 1

    try:
        outside, nowhere = split_needed(
            needed_libraries(site_dir), library_dirs, cache)
        record = {
            "target": arguments.target,
            "python": platform.python_version(),
            "packages": packages,
            "patched_files": read_patched_files(site_dir, arguments.patches),
            "nvidia_debs": nvidia_debs,
            "library_dirs": library_dirs,
            "libraries_outside_cache": outside,
            "image_processor": image_processor(packages),
            "cuda_h": read_cuda_h(site_dir),
            "ptxas": read_ptxas(arguments.ptxas),
        }
        data = record_bytes(record)
        write_record(arguments.record, data)
    except CannotCheck as error:
        _report("ERROR: %s. No record is written" % error)
        return 2

    _report("libraries outside the loader's cache, in the library path: %s"
            % (", ".join(outside) or "(none)"))
    if nowhere:
        # The driver's libcuda.so.1 is one: the device brings it.
        _report("needed, and neither in the loader's cache nor in the "
                "library path of this build: %s" % ", ".join(nowhere))
    _report("OK: %d checks, %d packages. Wrote %s, SHA-256 %s" % (
        len(CHECKS), len(packages), arguments.record,
        hashlib.sha256(data).hexdigest()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
