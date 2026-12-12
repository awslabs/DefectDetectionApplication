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
"""The GPU listing of the llama.cpp runtime and the ``TextGenerationGpus``
allow-list (llamacpp-engine-support).

* ``list_gpus`` runs ``nvidia-smi`` with an argument list and a limit of
  10 s, and validates its output as data: six comma-separated fields per
  line, the index and the three memory values non-negative integers, and
  a GPU UUID. A line that is anything else, a non-zero exit, the time limit
  and a command that cannot be run fail the listing with the line or the
  cause in the reason.
* A GPU's free memory is the ``memory.free`` value, never total less used.
* The listing of a three-GPU workstation, with the requirement of the
  first model the runtime was sized for.
* ``parse_text_generation_gpus``: an absent or empty value means every
  GPU, and a malformed entry is an error that names the entry.

Most cases inject the runner. Three run the real subprocess call against a
stub ``nvidia-smi`` that is first on ``PATH``, and one reads the arguments
of that call.

Runs under ``--noconftest`` and needs only pytest and a POSIX shell.

**Validates: Requirements 5.2, 5.3, 5.4, 5.5, 5.6, 5.8**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_gpu_listing.py \
        -q -p no:cacheprovider --noconftest
"""
import os
import stat
import subprocess
import time
import types

import pytest

from llamacpp_runtime import gpu as gpu_module
from llamacpp_runtime.gpu import (
    MIB,
    Gpu,
    GpuListingError,
    TextGenerationGpusInvalid,
    list_gpus,
    parse_gpu_listing,
    parse_text_generation_gpus,
    select_gpu,
)

NVIDIA_SMI_ARGV = [
    "nvidia-smi",
    "--query-gpu=index,uuid,name,memory.total,memory.used,memory.free",
    "--format=csv,noheader,nounits",
]

UUID_1 = "GPU-00000000-0000-0000-0000-000000000001"
UUID_2 = "GPU-00000000-0000-0000-0000-000000000002"
UUID_3 = "GPU-00000000-0000-0000-0000-000000000003"

# The listing of a three-GPU workstation: two 32 GiB cards, the first one
# busy, and an 8 GiB card. The UUIDs are made up. Index, name, memory.total
# and memory.used are as recorded on such a machine.
#
# NOT MEASURED: the memory.free column, the last one, is written by hand as
# total less used less 274 MiB, the amount by which a CUDA process's total
# on a 32 GiB card (32,494 MiB) is below the card's nvidia-smi total. A
# measured listing replaces it.
THREE_GPU_LISTING = (
    "0, " + UUID_1 + ", Tesla PG500-216, 32768, 17188, 15306\n"
    "1, " + UUID_2 + ", Tesla PG500-216, 32768, 10, 32484\n"
    "2, " + UUID_3 + ", Quadro P4000, 8192, 365, 7553\n"
)

#: What the first model needs on its GPU at a context of 32,768 tokens, and
#: the margin a load keeps free.
FIRST_MODEL_REQUIREMENT = 22783 * MIB
SAFETY_MARGIN = 512 * MIB


class FakeRunner:
    """A runner that records its calls and answers with a scripted
    result."""

    def __init__(self, stdout="", stderr="", returncode=0, raises=None):
        self.stdout, self.stderr = stdout, stderr
        self.returncode = returncode
        self.raises = raises
        self.calls = []

    def __call__(self, argv, timeout):
        self.calls.append((argv, timeout))
        if self.raises is not None:
            raise self.raises
        return types.SimpleNamespace(
            returncode=self.returncode, stdout=self.stdout,
            stderr=self.stderr)


# ---------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------


def test_the_listing_runs_nvidia_smi_with_an_argument_list_and_10_s():
    runner = FakeRunner(stdout=THREE_GPU_LISTING)

    list_gpus(runner)

    assert len(runner.calls) == 1
    argv, timeout = runner.calls[0]
    assert isinstance(argv, list)
    assert argv == NVIDIA_SMI_ARGV
    assert timeout == 10


# ---------------------------------------------------------------------------
# Six-column output
# ---------------------------------------------------------------------------


def test_the_three_gpu_listing_is_parsed():
    gpus = list_gpus(FakeRunner(stdout=THREE_GPU_LISTING))

    assert gpus == [
        Gpu(index=0, uuid=UUID_1, name="Tesla PG500-216",
            memory_total_mib=32768, memory_used_mib=17188,
            memory_free_mib=15306),
        Gpu(index=1, uuid=UUID_2, name="Tesla PG500-216",
            memory_total_mib=32768, memory_used_mib=10,
            memory_free_mib=32484),
        Gpu(index=2, uuid=UUID_3, name="Quadro P4000",
            memory_total_mib=8192, memory_used_mib=365,
            memory_free_mib=7553),
    ]


def test_free_memory_is_the_reported_value_and_not_total_less_used():
    gpus = list_gpus(FakeRunner(stdout=THREE_GPU_LISTING))

    for gpu in gpus:
        assert gpu.free_bytes == gpu.memory_free_mib * MIB
        assert gpu.memory_free_mib != (
            gpu.memory_total_mib - gpu.memory_used_mib)

    # A card whose reported free memory holds the model only if total less
    # used were taken for it: it does not qualify.
    line = "0, " + UUID_1 + ", Tesla PG500-216, 32768, 9000, 23000\n"
    selection = select_gpu(
        parse_gpu_listing(line), (), FIRST_MODEL_REQUIREMENT, SAFETY_MARGIN)
    assert 32768 - 9000 - 512 >= 22783 > 23000 - 512
    assert selection.gpu is None


@pytest.mark.parametrize("listing, expected", [
    ("", []),
    ("\n \n", []),
    # no space after the commas, and Windows line ends
    ("0," + UUID_1 + ",Quadro P4000,8192,365,7553\r\n",
     [Gpu(0, UUID_1, "Quadro P4000", 8192, 365, 7553)]),
    # surrounding spaces, a blank line between two GPUs, no final newline
    ("  3 ,  " + UUID_2 + " ,  Tesla PG500-216 , 32768 , 0 , 32494  \n\n"
     "10, " + UUID_3 + ", Quadro P4000, 8192, 8192, 0",
     [Gpu(3, UUID_2, "Tesla PG500-216", 32768, 0, 32494),
      Gpu(10, UUID_3, "Quadro P4000", 8192, 8192, 0)]),
    # the shortest and the longest UUID, with upper-case digits
    ("0, GPU-ABCDEF01, a card, 1, 1, 1\n"
     "1, GPU-" + "aB3-" * 10 + ", a card, 1, 1, 1\n",
     [Gpu(0, "GPU-ABCDEF01", "a card", 1, 1, 1),
      Gpu(1, "GPU-" + "aB3-" * 10, "a card", 1, 1, 1)]),
])
def test_a_listing_of_valid_lines_is_accepted(listing, expected):
    assert list_gpus(FakeRunner(stdout=listing)) == expected
    assert parse_gpu_listing(listing) == expected


GOOD_LINE = "1, " + UUID_2 + ", Tesla PG500-216, 32768, 10, 32484"


@pytest.mark.parametrize("line, problem", [
    # memory.free is missing
    ("0, " + UUID_1 + ", Quadro P4000, 8192, 365", "5 fields"),
    ("0, " + UUID_1 + ", Quadro P4000, 8192, 365, ", "memory.free"),
    # memory.free is not a number
    ("0, " + UUID_1 + ", Quadro P4000, 8192, 365, [N/A]", "memory.free"),
    ("0, " + UUID_1 + ", Quadro P4000, 8192, 365, [Not Supported]",
     "memory.free"),
    ("0, " + UUID_1 + ", Quadro P4000, 8192, 365, 7553 MiB", "memory.free"),
    ("0, " + UUID_1 + ", Quadro P4000, 8192, 365, 7553.0", "memory.free"),
    ("0, " + UUID_1 + ", Quadro P4000, 8192, 365, -1", "memory.free"),
    ("0, " + UUID_1 + ", Quadro P4000, 8192, 365, 0x1d81", "memory.free"),
    ("0, " + UUID_1 + ", Quadro P4000, 8192, 365, " + "9" * 5000,
     "memory.free"),
    # the other numbers
    ("x, " + UUID_1 + ", Quadro P4000, 8192, 365, 7553", "the index"),
    ("-1, " + UUID_1 + ", Quadro P4000, 8192, 365, 7553", "the index"),
    ("0, " + UUID_1 + ", Quadro P4000, [N/A], 365, 7553", "memory.total"),
    ("0, " + UUID_1 + ", Quadro P4000, 8192, 1e3, 7553", "memory.used"),
    # the UUID
    ("0, 00000000-0000-0000-0000-000000000001, Quadro P4000, 8192, 365, 7553",
     "UUID"),
    ("0, gpu-00000000-0000, Quadro P4000, 8192, 365, 7553", "UUID"),
    ("0, GPU-1234567, Quadro P4000, 8192, 365, 7553", "UUID"),
    ("0, GPU-" + "0" * 41 + ", Quadro P4000, 8192, 365, 7553", "UUID"),
    ("0, GPU-0000000g, Quadro P4000, 8192, 365, 7553", "UUID"),
    ("0, GPU-0000 0000, Quadro P4000, 8192, 365, 7553", "UUID"),
    ("0, MIG-00000000-0000-0000-0000-000000000001, Quadro P4000, 8192, 365, "
     "7553", "UUID"),
    # the number of fields
    ("0, " + UUID_1 + ", Quadro P4000, 8192, 365, 7553, 12", "7 fields"),
    ("0, " + UUID_1 + ", Quadro, P4000, 8192, 365, 7553", "7 fields"),
    # lines that are not a listing at all
    ("index, uuid, name, memory.total [MiB], memory.used [MiB], "
     "memory.free [MiB]", "the index"),
    ("No devices were found", "1 fields"),
    ("NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA "
     "driver.", "1 fields"),
])
@pytest.mark.parametrize("before, after", [
    ("", ""), (GOOD_LINE + "\n", ""), ("", "\n" + GOOD_LINE),
])
def test_a_line_that_is_not_a_listing_line_fails_the_listing(
        line, problem, before, after):
    with pytest.raises(GpuListingError) as raised:
        list_gpus(FakeRunner(stdout=before + line + after + "\n"))

    reason = raised.value.reason
    assert problem in reason
    # The offending line is in the reason, cut when it is very long.
    assert repr(line)[:150] in reason
    assert len(reason) < 400
    assert str(raised.value) == reason


# ---------------------------------------------------------------------------
# A command that fails
# ---------------------------------------------------------------------------


def test_a_failing_nvidia_smi_fails_the_listing_with_its_output():
    runner = FakeRunner(
        stdout=THREE_GPU_LISTING, returncode=9,
        stderr="NVIDIA-SMI has failed because it couldn't communicate with "
               "the NVIDIA driver.\n")

    with pytest.raises(GpuListingError) as raised:
        list_gpus(runner)

    assert "status 9" in raised.value.reason
    assert "couldn't communicate with the NVIDIA driver" in raised.value.reason


@pytest.mark.parametrize("stdout, stderr, expected", [
    ("No devices were found\n", "", "status 6: No devices were found"),
    ("", "", "status 6"),
    (None, None, "status 6"),
    ("", "x" * 5000, "status 6: " + "x" * 297 + "..."),
])
def test_a_non_zero_exit_reports_the_status_and_a_bounded_output(
        stdout, stderr, expected):
    with pytest.raises(GpuListingError) as raised:
        list_gpus(FakeRunner(stdout=stdout, stderr=stderr, returncode=6))

    assert raised.value.reason == "nvidia-smi exited with " + expected


def test_a_timed_out_nvidia_smi_fails_the_listing():
    runner = FakeRunner(
        raises=subprocess.TimeoutExpired(cmd=NVIDIA_SMI_ARGV, timeout=10))

    with pytest.raises(GpuListingError) as raised:
        list_gpus(runner)

    assert "did not answer within 10 s" in raised.value.reason


@pytest.mark.parametrize("error", [
    FileNotFoundError(2, "No such file or directory", "nvidia-smi"),
    PermissionError(13, "Permission denied", "nvidia-smi"),
])
def test_an_nvidia_smi_that_cannot_be_run_fails_the_listing(error):
    with pytest.raises(GpuListingError) as raised:
        list_gpus(FakeRunner(raises=error))

    assert "could not be run" in raised.value.reason
    assert error.strerror in raised.value.reason


# ---------------------------------------------------------------------------
# The real subprocess call, against a stub nvidia-smi
# ---------------------------------------------------------------------------


def _stub_nvidia_smi(tmp_path, monkeypatch, script):
    """Put a stub ``nvidia-smi`` that runs ``script`` first on ``PATH`` and
    return the file its arguments are written to."""
    arguments = tmp_path / "arguments"
    stub = tmp_path / "bin" / "nvidia-smi"
    stub.parent.mkdir()
    stub.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' \"$@\" > '{0}'\n{1}\n".format(arguments, script),
        encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv(
        "PATH", str(stub.parent) + os.pathsep + os.environ.get("PATH", ""))
    return arguments


def test_the_default_runner_runs_the_command_and_reads_its_output(
        tmp_path, monkeypatch):
    listing = tmp_path / "listing"
    listing.write_text(THREE_GPU_LISTING, encoding="utf-8")
    arguments = _stub_nvidia_smi(
        tmp_path, monkeypatch, "cat '{0}'".format(listing))

    gpus = list_gpus()

    assert [gpu.index for gpu in gpus] == [0, 1, 2]
    assert [gpu.memory_free_mib for gpu in gpus] == [15306, 32484, 7553]
    assert arguments.read_text(
        encoding="utf-8").splitlines() == NVIDIA_SMI_ARGV[1:]


def test_the_default_runner_passes_an_argument_list_and_no_shell(monkeypatch):
    calls = []

    def run(*args, **kwargs):
        calls.append((args, kwargs))
        return types.SimpleNamespace(
            returncode=0, stdout=THREE_GPU_LISTING, stderr="")

    monkeypatch.setattr(gpu_module.subprocess, "run", run)

    assert len(list_gpus()) == 3

    (args, kwargs), = calls
    assert args == (NVIDIA_SMI_ARGV,)
    assert isinstance(args[0], list)
    assert not kwargs.get("shell")
    assert kwargs["timeout"] == 10


def test_the_default_runner_reports_a_failing_command(tmp_path, monkeypatch):
    _stub_nvidia_smi(
        tmp_path, monkeypatch,
        "echo 'Unable to determine the device handle' >&2\nexit 15")

    with pytest.raises(GpuListingError) as raised:
        list_gpus()

    assert raised.value.reason == (
        "nvidia-smi exited with status 15: Unable to determine the device "
        "handle")


def test_the_default_runner_ends_a_command_at_its_time_limit(
        tmp_path, monkeypatch):
    _stub_nvidia_smi(tmp_path, monkeypatch, "exec sleep 30")
    monkeypatch.setattr(gpu_module, "NVIDIA_SMI_TIMEOUT_S", 0.2)

    started = time.monotonic()
    with pytest.raises(GpuListingError) as raised:
        list_gpus()

    assert time.monotonic() - started < 5
    assert "did not answer within 0.2 s" in raised.value.reason


# ---------------------------------------------------------------------------
# The three-GPU workstation and the first model
# ---------------------------------------------------------------------------


def test_the_first_model_goes_to_the_idle_card_of_the_three():
    gpus = list_gpus(FakeRunner(stdout=THREE_GPU_LISTING))

    selection = select_gpu(gpus, (), FIRST_MODEL_REQUIREMENT, SAFETY_MARGIN)

    assert selection.gpu is gpus[1]
    assert selection.gpu.index == 1 and selection.gpu.uuid == UUID_2
    assert selection.refusal is None
    assert selection.candidates == tuple(gpus)
    assert selection.missing == ()


def test_neither_the_busy_card_nor_the_small_card_holds_the_first_model():
    gpus = list_gpus(FakeRunner(stdout=THREE_GPU_LISTING))

    # Each alone, and both together, when the allow-list leaves out the
    # idle card.
    for allow_list in ([UUID_1], [UUID_3], [UUID_1, UUID_3]):
        selection = select_gpu(
            gpus, allow_list, FIRST_MODEL_REQUIREMENT, SAFETY_MARGIN)
        assert selection.gpu is None

    assert selection.refusal == (
        "no GPU can hold the model, which needs 22783 MiB free and a margin "
        "of 512 MiB: GPU 0 (" + UUID_1 + ", Tesla PG500-216) has 15306 MiB "
        "free; GPU 2 (" + UUID_3 + ", Quadro P4000) has 7553 MiB free")


def test_an_allow_list_of_absent_gpus_refuses_and_names_them():
    gpus = list_gpus(FakeRunner(stdout=THREE_GPU_LISTING))
    absent = ["GPU-00000000-0000-0000-0000-00000000000a",
              "GPU-00000000-0000-0000-0000-00000000000b"]

    selection = select_gpu(gpus, absent, 0, 0)

    assert selection.gpu is None
    assert selection.refusal == (
        "none of the GPUs listed in TextGenerationGpus is present: "
        + ", ".join(absent) + "; present: "
        + ", ".join([UUID_1, UUID_2, UUID_3]))
    assert selection.candidates == ()
    assert selection.missing == tuple(absent)


def test_an_absent_gpu_of_the_allow_list_is_skipped_and_reported():
    gpus = list_gpus(FakeRunner(stdout=THREE_GPU_LISTING))
    absent = "GPU-00000000-0000-0000-0000-00000000000a"

    selection = select_gpu(gpus, [absent, UUID_1, UUID_3], 0, 0)

    # With no requirement, the candidate with the most free memory.
    assert selection.gpu is gpus[0]
    assert selection.candidates == (gpus[0], gpus[2])
    assert selection.missing == (absent,)


def test_without_gpus_and_without_an_allow_list_the_refusal_says_so():
    selection = select_gpu(list_gpus(FakeRunner(stdout="")), (), 0, 0)

    assert selection.gpu is None
    assert selection.refusal == (
        "no GPU can hold the model, which needs 0 MiB free and a margin of "
        "0 MiB: no GPU is present")


# ---------------------------------------------------------------------------
# TextGenerationGpus
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", " ", "\t\n"])
def test_an_absent_or_empty_value_means_every_gpu(value):
    assert parse_text_generation_gpus(value) == ()


@pytest.mark.parametrize("value, expected", [
    (UUID_2, (UUID_2,)),
    (UUID_2 + "," + UUID_1, (UUID_2, UUID_1)),
    ("  " + UUID_3 + " ,\t" + UUID_1 + "\n", (UUID_3, UUID_1)),
    # an entry that is listed twice counts once
    (UUID_1 + "," + UUID_2 + "," + UUID_1, (UUID_1, UUID_2)),
    ("GPU-ABCDEF01,GPU-" + "f" * 40, ("GPU-ABCDEF01", "GPU-" + "f" * 40)),
])
def test_a_list_of_gpu_uuids_is_read_in_its_order(value, expected):
    assert parse_text_generation_gpus(value) == expected


@pytest.mark.parametrize("value, entry", [
    ("1", "1"),
    ("all", "all"),
    ("gpu-00000000-0000-0000-0000-000000000001",
     "gpu-00000000-0000-0000-0000-000000000001"),
    ("00000000-0000-0000-0000-000000000001",
     "00000000-0000-0000-0000-000000000001"),
    ("GPU-1234567", "GPU-1234567"),
    ("GPU-" + "0" * 41, "GPU-" + "0" * 41),
    ("GPU-0000000g", "GPU-0000000g"),
    # the first malformed entry is the one that is named
    (UUID_1 + ", GPU-xyz ," + UUID_2 + ",nope", "GPU-xyz"),
    # two UUIDs with something other than a comma between them
    (UUID_1 + " " + UUID_2, UUID_1 + " " + UUID_2),
    (UUID_1 + ";" + UUID_2, UUID_1 + ";" + UUID_2),
    # an empty entry
    (UUID_1 + ",", ""),
    ("," + UUID_1, ""),
    (UUID_1 + ",," + UUID_2, ""),
    # a value that is not text
    ([UUID_1], [UUID_1]),
    (0, 0),
    (True, True),
    ({UUID_1: True}, {UUID_1: True}),
])
def test_a_malformed_entry_is_an_error_that_names_the_entry(value, entry):
    with pytest.raises(TextGenerationGpusInvalid) as raised:
        parse_text_generation_gpus(value)

    assert raised.value.entry == entry
    assert repr(entry) in str(raised.value)
    assert "TextGenerationGpus" in str(raised.value)
    assert isinstance(raised.value, ValueError)
