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
"""The memory a llama.cpp model needs on a device, and whether a device has
it (llamacpp-engine-support).

The requirement comes from the sizing values of the model's staged
repository and from two of its engine settings::

    gpu_required  = gpu_weights_bytes + mmproj_bytes
                    + kv_bytes_per_token * ctx_size + RUNTIME_OVERHEAD_BYTES
    host_required = HOST_BASELINE_BYTES + HOST_CHECKPOINT_ALLOWANCE_BYTES
                    + cache_ram_mib * MiB + host_resident_small_bytes

The rule of a device::

    fits when gpu_required <= free(gpu) - VRAM_SAFETY_MARGIN_BYTES
          and host_required <= MemAvailable

``free(gpu)`` is the ``memory.free`` value that ``nvidia-smi`` reports for
the card (``gpu.Gpu.free_bytes``), and ``MemAvailable`` the value of
``/proc/meminfo``.

The Portal computes the same two requirements when a model is registered,
and compares the first with the memory of the GPU the model is sized for.
Its module is the source of truth. A device cannot import it, so the
constants and the two formulas are repeated here, and
``test_property_llamacpp_portal_device_parity.py`` imports both modules and
fails when they differ.

Everything here is pure: no file is read and no process is started. The
load worker measures the free memory and hands it to
:func:`device_fit`.
"""
from dataclasses import dataclass
from typing import Optional

from llamacpp_runtime.repository import EngineConfiguration, Sizing

MIB = 1024 ** 2
GIB = 1024 ** 3

# --- the constants of the Portal's fit check, repeated -----------------------

#: Bytes of KV cache for one token of context, by model architecture, where
#: it was measured. The Portal reads it when it writes the sizing values of
#: a repository, with an upper bound from the model's metadata for every
#: other architecture. A device takes ``kv_bytes_per_token`` from those
#: sizing values and does not read this table.
KV_BYTES_PER_TOKEN_BY_ARCH = {"qwen4exp": 25600}

#: What an engine holds on the GPU besides the weights, the projector and
#: the KV cache: its compute buffers, the CUDA context and pools, and the
#: recurrent state.
RUNTIME_OVERHEAD_BYTES = 1536 * MIB

#: The share of a GPU's nominal memory that the Portal counts on, because a
#: card reports slightly less than its nominal size. The rule of a device
#: does not use it: a device measures the free memory.
GPU_FRACTION_CAP = 0.95

#: What a device leaves free on a GPU: it is taken off the GPU's free
#: memory before that is compared with the requirement.
VRAM_SAFETY_MARGIN_BYTES = 512 * MIB

#: What an engine holds in host memory when it is idle.
HOST_BASELINE_BYTES = 2 * GIB

#: Host memory for the context checkpoints an engine keeps.
HOST_CHECKPOINT_ALLOWANCE_BYTES = 2 * GIB


# --- the two formulas --------------------------------------------------------


def gpu_required(gpu_weights_bytes: int, mmproj_bytes: int,
                 kv_bytes_per_token: int, ctx_size: int) -> int:
    """The GPU memory a model needs, in bytes: its weights on the GPU, its
    projector, the KV cache of its whole context, and the runtime's
    overhead."""
    return (gpu_weights_bytes + mmproj_bytes + kv_bytes_per_token * ctx_size
            + RUNTIME_OVERHEAD_BYTES)


def host_required(cache_ram_mib: int, host_resident_small_bytes: int) -> int:
    """The host memory a model needs, in bytes: the engine's baseline, its
    context checkpoints, its prompt cache, and the tensors that stay in
    host memory."""
    return (HOST_BASELINE_BYTES + HOST_CHECKPOINT_ALLOWANCE_BYTES
            + cache_ram_mib * MIB + host_resident_small_bytes)


# --- the requirement of a model ----------------------------------------------


@dataclass(frozen=True)
class Requirement:
    """What one model needs: the values the two formulas take, and what
    they give. Every value is in bytes, except ``ctx_size`` (tokens) and
    ``cache_ram_mib``."""

    gpu_weights_bytes: int
    mmproj_bytes: int
    kv_bytes_per_token: int
    ctx_size: int
    cache_ram_mib: int
    host_resident_small_bytes: int

    @property
    def kv_bytes(self) -> int:
        """The KV cache of the whole context."""
        return self.kv_bytes_per_token * self.ctx_size

    @property
    def overhead_bytes(self) -> int:
        return RUNTIME_OVERHEAD_BYTES

    @property
    def gpu_required_bytes(self) -> int:
        return gpu_required(self.gpu_weights_bytes, self.mmproj_bytes,
                            self.kv_bytes_per_token, self.ctx_size)

    @property
    def cache_ram_bytes(self) -> int:
        return self.cache_ram_mib * MIB

    @property
    def host_required_bytes(self) -> int:
        return host_required(
            self.cache_ram_mib, self.host_resident_small_bytes)

    def gpu_terms(self) -> str:
        """The GPU requirement with every term, for a reason."""
        return (
            "the GPU requirement of {0} bytes is {1} of weights on the GPU "
            "+ {2} of the projector + {3} of context ({4} tokens x {5} "
            "bytes per token) + {6} of runtime overhead".format(
                self.gpu_required_bytes, self.gpu_weights_bytes,
                self.mmproj_bytes, self.kv_bytes, self.ctx_size,
                self.kv_bytes_per_token, self.overhead_bytes))

    def host_terms(self) -> str:
        """The host requirement with every term, for a reason."""
        return (
            "the host requirement of {0} bytes is {1} of baseline + {2} "
            "for context checkpoints + {3} of prompt cache (cache_ram_mib "
            "{4}) + {5} of tensors that stay in host memory".format(
                self.host_required_bytes, HOST_BASELINE_BYTES,
                HOST_CHECKPOINT_ALLOWANCE_BYTES, self.cache_ram_bytes,
                self.cache_ram_mib, self.host_resident_small_bytes))


def model_requirement(sizing: Optional[Sizing],
                      configuration: EngineConfiguration,
                      has_projector: bool) -> Optional[Requirement]:
    """What a model needs, or ``None`` when its repository carries no
    sizing values.

    A repository carries sizing values when ``sizing`` holds
    ``gpu_weights_bytes``, ``kv_bytes_per_token`` and
    ``host_resident_small_bytes``, and ``mmproj_bytes`` as well when the
    model has a projector. With anything less a term of a requirement is
    unknown, and no number stands in for it. A model without a projector
    whose sizing holds no ``mmproj_bytes`` has none.
    """
    if sizing is None:
        return None
    needed = [sizing.gpu_weights_bytes, sizing.kv_bytes_per_token,
              sizing.host_resident_small_bytes]
    if has_projector:
        needed.append(sizing.mmproj_bytes)
    if any(value is None for value in needed):
        return None
    return Requirement(
        gpu_weights_bytes=sizing.gpu_weights_bytes,
        mmproj_bytes=sizing.mmproj_bytes or 0,
        kv_bytes_per_token=sizing.kv_bytes_per_token,
        ctx_size=configuration.ctx_size,
        cache_ram_mib=configuration.cache_ram_mib,
        host_resident_small_bytes=sizing.host_resident_small_bytes)


# --- the rule of a device ----------------------------------------------------


@dataclass(frozen=True)
class Verdict:
    """The rule of a device for one model on one GPU: the requirement and
    the two measured values.

    ``gpu_free_bytes`` is the GPU's ``memory.free``. ``host_available_bytes``
    is the host's ``MemAvailable``, or ``None`` when it could not be read:
    the host requirement is then not compared, and does not refuse.
    """

    requirement: Requirement
    gpu_free_bytes: int
    host_available_bytes: Optional[int]

    @property
    def gpu_fits(self) -> bool:
        return (self.requirement.gpu_required_bytes
                <= self.gpu_free_bytes - VRAM_SAFETY_MARGIN_BYTES)

    @property
    def host_fits(self) -> Optional[bool]:
        """``None`` when the host's available memory was not read."""
        if self.host_available_bytes is None:
            return None
        return (self.requirement.host_required_bytes
                <= self.host_available_bytes)

    @property
    def fits(self) -> bool:
        return self.gpu_fits and self.host_fits is not False

    @property
    def reason(self) -> Optional[str]:
        """Why the model does not fit, with every term of both
        requirements and both measured values. ``None`` when it fits."""
        if self.fits:
            return None
        gpu = (
            "the GPU has {0} bytes free, of which {1} count after the "
            "safety margin of {2}, and {3}".format(
                self.gpu_free_bytes,
                self.gpu_free_bytes - VRAM_SAFETY_MARGIN_BYTES,
                VRAM_SAFETY_MARGIN_BYTES, self.requirement.gpu_terms()))
        if self.host_available_bytes is None:
            host = ("the host's available memory was not read, and "
                    + self.requirement.host_terms())
        else:
            host = (
                "the host has {0} bytes of memory available, and "
                "{1}".format(self.host_available_bytes,
                             self.requirement.host_terms()))
        if self.gpu_fits:
            return "the host cannot hold the model: {0}; {1}".format(host, gpu)
        if self.host_fits is False:
            return ("neither the GPU nor the host can hold the model: "
                    "{0}; {1}".format(gpu, host))
        return "the GPU cannot hold the model: {0}; {1}".format(gpu, host)


def device_fit(requirement: Requirement, gpu_free_bytes: int,
               host_available_bytes: Optional[int]) -> Verdict:
    """The verdict of a device on a model: whether a GPU with
    ``gpu_free_bytes`` of free memory and a host with
    ``host_available_bytes`` of available memory hold it."""
    return Verdict(requirement, gpu_free_bytes, host_available_bytes)
