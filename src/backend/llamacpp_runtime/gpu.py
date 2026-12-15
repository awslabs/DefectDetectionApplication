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
"""GPU listing and selection for the llama.cpp runtime
(llamacpp-engine-support).

:func:`list_gpus` asks ``nvidia-smi`` for the GPUs the backend can see. The
backend itself never initializes CUDA or NVML: the listing is a subprocess
with an argument list and a time limit, and its output is validated as
data.

A GPU's free memory is the ``memory.free`` value ``nvidia-smi`` reports.
``memory.total - memory.used`` is not used, because the total includes
memory the driver reserves: a process on an idle card sees less free memory
than that difference, by more than the safety margin of a load.

:func:`select_gpu` is pure. It applies the allow-list of the LocalServer
configuration key ``TextGenerationGpus``, which
:func:`parse_text_generation_gpus` reads, and chooses the GPU with the most
free memory among those that can hold the model.
"""
import re
import subprocess
from dataclasses import dataclass
from typing import Any, Callable, List, Optional, Sequence, Tuple

#: The listing command. Memory values are in MiB.
NVIDIA_SMI_COMMAND = (
    "nvidia-smi",
    "--query-gpu=index,uuid,name,memory.total,memory.used,memory.free",
    "--format=csv,noheader,nounits",
)
NVIDIA_SMI_TIMEOUT_S = 10.0
NVIDIA_SMI_FIELDS = 6

#: A GPU UUID as ``nvidia-smi -L`` prints it.
GPU_UUID_PATTERN = r"^GPU-[0-9a-fA-F-]{8,40}$"

#: The LocalServer configuration key that lists the GPUs a llama.cpp model
#: may use.
TEXT_GENERATION_GPUS_KEY = "TextGenerationGpus"

MIB = 1024 * 1024

#: A non-negative integer of the listing. Twelve digits are far more than
#: any index or MiB value, and keep the conversion to ``int`` from failing.
_COUNT_PATTERN = r"[0-9]{1,12}"


class GpuListingError(Exception):
    """The GPUs could not be listed. ``reason`` holds the cause or the
    offending line of the listing."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class TextGenerationGpusInvalid(ValueError):
    """``TextGenerationGpus`` holds something that is not a GPU UUID.
    ``entry`` is the malformed entry."""

    def __init__(self, entry: Any):
        self.entry = entry
        super().__init__(
            "{0} holds the malformed entry {1}; an entry is a GPU UUID as "
            "`nvidia-smi -L` prints it".format(
                TEXT_GENERATION_GPUS_KEY, _shown(entry)))


@dataclass(frozen=True)
class Gpu:
    """One line of the listing. Memory values are in MiB."""

    index: int
    uuid: str
    name: str
    memory_total_mib: int
    memory_used_mib: int
    memory_free_mib: int

    @property
    def free_bytes(self) -> int:
        """The free memory ``nvidia-smi`` reports, in bytes."""
        return self.memory_free_mib * MIB


@dataclass(frozen=True)
class GpuSelection:
    """The outcome of :func:`select_gpu`: the chosen ``gpu`` with no
    ``refusal``, or no ``gpu`` with the ``refusal``.

    ``candidates`` are the GPUs the allow-list left, in listing order.
    ``missing`` are the UUIDs of the allow-list that are not present, which
    the caller logs.
    """

    gpu: Optional[Gpu]
    refusal: Optional[str]
    candidates: Tuple[Gpu, ...]
    missing: Tuple[str, ...]


def _run_nvidia_smi(argv: List[str], timeout: float) -> Any:
    """Run the listing command, without a shell, and return the completed
    process with its output as text."""
    return subprocess.run(
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        encoding="utf-8", errors="replace", timeout=timeout)


def list_gpus(
        runner: Optional[Callable[[List[str], float], Any]] = None,
) -> List[Gpu]:
    """The GPUs ``nvidia-smi`` lists, in its order.

    ``runner(argv, timeout)`` runs the command and returns an object with
    ``returncode``, ``stdout`` and ``stderr``, the last two as text. It
    raises ``subprocess.TimeoutExpired`` when the command takes longer than
    ``timeout`` seconds. It is injectable for tests.

    Raises :class:`GpuListingError` when the command cannot be run, exceeds
    its time limit or exits with a non-zero status, and for the first line
    of its output that is not a valid listing line.
    """
    run = runner if runner is not None else _run_nvidia_smi
    try:
        completed = run(list(NVIDIA_SMI_COMMAND), NVIDIA_SMI_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise GpuListingError(
            "nvidia-smi did not answer within {0:g} s".format(
                NVIDIA_SMI_TIMEOUT_S)) from None
    except OSError as error:
        raise GpuListingError(
            "nvidia-smi could not be run: {0}".format(error)) from None
    if completed.returncode != 0:
        output = ((completed.stderr or "").strip()
                  or (completed.stdout or "").strip())
        raise GpuListingError(
            "nvidia-smi exited with status {0}{1}".format(
                completed.returncode,
                ": " + _clipped(output) if output else ""))
    return parse_gpu_listing(completed.stdout or "")


def parse_gpu_listing(output: str) -> List[Gpu]:
    """The GPUs of a listing: six comma-separated fields per line, with the
    index and the total, used and free memory as non-negative integers and
    a UUID of the UUID pattern. Blank lines are skipped. Raises
    :class:`GpuListingError` with the first line that is anything else."""
    gpus = []
    for line in output.splitlines():
        if not line.strip():
            continue
        fields = [field.strip() for field in line.split(",")]
        problem = _line_problem(fields)
        if problem is not None:
            raise GpuListingError(
                "nvidia-smi printed a line that is not a GPU listing line "
                "({0}): {1}".format(problem, _shown(line)))
        index, uuid, name, total, used, free = fields
        gpus.append(Gpu(
            index=int(index), uuid=uuid, name=name,
            memory_total_mib=int(total), memory_used_mib=int(used),
            memory_free_mib=int(free)))
    return gpus


def _line_problem(fields: List[str]) -> Optional[str]:
    """Why the fields of one line are not a listing line, or ``None``."""
    if len(fields) != NVIDIA_SMI_FIELDS:
        return "it has {0} fields, not {1}".format(
            len(fields), NVIDIA_SMI_FIELDS)
    index, uuid, _name, total, used, free = fields
    for label, value in (("the index", index), ("memory.total", total),
                         ("memory.used", used), ("memory.free", free)):
        if re.fullmatch(_COUNT_PATTERN, value) is None:
            return "{0} is not a non-negative integer".format(label)
    if re.fullmatch(GPU_UUID_PATTERN, uuid) is None:
        return "the UUID is not a GPU UUID"
    return None


def select_gpu(gpus: Sequence[Gpu], allow_list: Sequence[str],
               required_bytes: int, margin: int) -> GpuSelection:
    """Choose the GPU for a model that needs ``required_bytes``.

    The candidates are the GPUs of a non-empty ``allow_list``, and every
    GPU when the allow-list is empty. A candidate qualifies when its free
    memory less ``margin`` bytes covers the requirement. The choice is the
    qualifying candidate with the most free memory, then the lowest index.

    A refusal is returned, never raised. When the allow-list is not empty
    and names no GPU that is present, the refusal names the listed UUIDs,
    and the other GPUs are not considered. When no candidate qualifies, it
    lists every candidate with its free memory, and the requirement.
    """
    listed = tuple(allow_list)
    if listed:
        candidates = tuple(gpu for gpu in gpus if gpu.uuid in listed)
        present = {gpu.uuid for gpu in candidates}
        missing = tuple(uuid for uuid in listed if uuid not in present)
    else:
        candidates = tuple(gpus)
        missing = ()

    if listed and not candidates:
        refusal = (
            "none of the GPUs listed in {0} is present: {1}; present: "
            "{2}".format(
                TEXT_GENERATION_GPUS_KEY, ", ".join(listed),
                ", ".join(gpu.uuid for gpu in gpus) or "no GPU"))
        return GpuSelection(None, refusal, candidates, missing)

    qualifying = [gpu for gpu in candidates
                  if gpu.free_bytes - margin >= required_bytes]
    if not qualifying:
        refusal = (
            "no GPU can hold the model, which needs {0} MiB free and a "
            "margin of {1} MiB: {2}".format(
                _mib(required_bytes), _mib(margin),
                "; ".join(
                    "GPU {0} ({1}, {2}) has {3} MiB free".format(
                        gpu.index, gpu.uuid, gpu.name, gpu.memory_free_mib)
                    for gpu in candidates) or "no GPU is present"))
        return GpuSelection(None, refusal, candidates, missing)

    chosen = min(qualifying,
                 key=lambda gpu: (-gpu.memory_free_mib, gpu.index))
    return GpuSelection(chosen, None, candidates, missing)


def parse_text_generation_gpus(value: Any) -> Tuple[str, ...]:
    """The allow-list of a ``TextGenerationGpus`` value from a
    configuration that was read: comma-separated GPU UUIDs, each once, in
    their order.

    An absent (``None``) or empty value gives the empty allow-list, which
    means every GPU. Raises :class:`TextGenerationGpusInvalid` with the
    first entry that is not a GPU UUID, and with a value that is not text.
    """
    if value is None:
        return ()
    if not isinstance(value, str):
        raise TextGenerationGpusInvalid(value)
    if not value.strip():
        return ()
    uuids = []
    for entry in value.split(","):
        entry = entry.strip()
        if re.fullmatch(GPU_UUID_PATTERN, entry) is None:
            raise TextGenerationGpusInvalid(entry)
        if entry not in uuids:
            uuids.append(entry)
    return tuple(uuids)


def _mib(size: int) -> int:
    """``size`` bytes in MiB, rounded up."""
    return -(-size // MIB)


def _clipped(text: str, limit: int = 300) -> str:
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _shown(value: Any) -> str:
    """``value`` for a reason: its ``repr``, cut to 200 characters."""
    try:
        text = repr(value)
    except Exception:  # noqa: BLE001 - e.g. an integer too long to print
        text = "<{0}>".format(type(value).__name__)
    return _clipped(text, 200)
