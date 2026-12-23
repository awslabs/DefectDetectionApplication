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
"""The memory sizing of a llama.cpp model on a device.

**Feature: llamacpp-engine-support, Property 10: Sizing**

**Validates: Requirements 7.1, 7.2, 7.3, 7.4**

The device half of the property: for any sizing values and settings,
``gpu_required`` does not decrease when ``ctx_size`` grows. The half that
compares the device module with the Portal's is in
``test_property_llamacpp_portal_device_parity.py``.

Beside the property, fixed cases:

* Each constant has the value of the design's table.
* The first model, with the sizing values and the settings of its
  ``model.json``: 22,783 MiB on the GPU and 6.5 GiB on the host.
* Which repositories carry sizing values.
* The rule of a device, to the byte: the safety margin is taken off the
  GPU's free memory, and a host reading that could not be taken refuses
  nothing.
* The reason of a refusal states every term of both requirements and both
  measured values.

Runs under ``--noconftest`` and needs only pytest and Hypothesis.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_memory_budget.py \
        -q -p no:cacheprovider --noconftest
"""
import dataclasses
import re

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from llamacpp_runtime import memory_budget
from llamacpp_runtime.memory_budget import (
    device_fit,
    gpu_required,
    host_required,
    model_requirement,
)
from llamacpp_runtime.repository import (
    EngineConfiguration,
    Sizing,
    parse_document,
)

MIB = 1024 ** 2
GIB = 1024 ** 3

#: The ``model.json`` of the first model: three shards and a projector,
#: with the sizing values the Portal read from their headers. The digests
#: are made up.
FIRST_MODEL = {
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


def first_model(**settings):
    """The requirement of the first model, with ``settings`` over the
    settings of its ``model.json``."""
    document = dict(FIRST_MODEL, engine_configuration=dict(
        FIRST_MODEL["engine_configuration"], **settings))
    spec = parse_document(document, document["model_name"])
    requirement = model_requirement(
        spec.sizing, spec.engine_configuration, spec.mmproj_file is not None)
    assert requirement is not None
    return requirement


def configuration(ctx_size=32768, cache_ram_mib=2048):
    return EngineConfiguration(
        ctx_size=ctx_size, image_min_tokens=1024, image_max_tokens=None,
        cache_ram_mib=cache_ram_mib, target_gpu_memory_mib=None)


# ---------------------------------------------------------------------------
# The constants
# ---------------------------------------------------------------------------


def test_each_constant_has_the_value_of_the_design():
    assert memory_budget.KV_BYTES_PER_TOKEN_BY_ARCH == {"qwen4exp": 25600}
    assert memory_budget.RUNTIME_OVERHEAD_BYTES == 1536 * MIB
    assert memory_budget.GPU_FRACTION_CAP == 0.95
    assert memory_budget.VRAM_SAFETY_MARGIN_BYTES == 512 * MIB
    assert memory_budget.HOST_BASELINE_BYTES == 2 * GIB
    assert memory_budget.HOST_CHECKPOINT_ALLOWANCE_BYTES == 2 * GIB
    # The measured basis of the one table entry: 800 MiB of KV cache for a
    # context of 32,768 tokens.
    assert memory_budget.KV_BYTES_PER_TOKEN_BY_ARCH["qwen4exp"] * 32768 == (
        800 * MIB)
    for name in ("RUNTIME_OVERHEAD_BYTES", "VRAM_SAFETY_MARGIN_BYTES",
                 "HOST_BASELINE_BYTES", "HOST_CHECKPOINT_ALLOWANCE_BYTES"):
        assert type(getattr(memory_budget, name)) is int, name


# ---------------------------------------------------------------------------
# The first model
# ---------------------------------------------------------------------------


def test_the_first_model_needs_22783_mib_on_the_gpu():
    requirement = first_model()

    assert requirement.gpu_required_bytes == 23889918025
    assert round(requirement.gpu_required_bytes / MIB) == 22783
    # The four terms, as the design rounds them: 19,861 + 586 + 800 +
    # 1,536 MiB.
    assert [round(term / MIB) for term in (
        requirement.gpu_weights_bytes, requirement.mmproj_bytes,
        requirement.kv_bytes, requirement.overhead_bytes)] == [
            19861, 586, 800, 1536]
    assert requirement.gpu_required_bytes == sum((
        requirement.gpu_weights_bytes, requirement.mmproj_bytes,
        requirement.kv_bytes, requirement.overhead_bytes))
    assert requirement.gpu_required_bytes == gpu_required(
        20826250281, 614194208, 25600, 32768)


def test_the_first_model_needs_6_5_gib_on_the_host():
    requirement = first_model()

    assert requirement.host_required_bytes == 6982792643
    assert round(requirement.host_required_bytes / GIB, 1) == 6.5
    # 2 GiB of baseline, 2 GiB for the checkpoints, a prompt cache of
    # 2,048 MiB and the tensors that stay in host memory.
    assert requirement.cache_ram_bytes == 2 * GIB
    assert requirement.host_required_bytes == (
        2 * GIB + 2 * GIB + 2 * GIB + 540341699)
    assert requirement.host_required_bytes == host_required(2048, 540341699)
    # The host requirement does not take the tensors that are read from
    # disk on demand.
    assert FIRST_MODEL["sizing"]["host_resident_bytes"] > 2 ** 33


def test_a_requirement_holds_what_the_repository_registered():
    requirement = first_model(ctx_size=8192, cache_ram_mib=0)

    assert dataclasses.asdict(requirement) == {
        "gpu_weights_bytes": 20826250281, "mmproj_bytes": 614194208,
        "kv_bytes_per_token": 25600, "ctx_size": 8192, "cache_ram_mib": 0,
        "host_resident_small_bytes": 540341699}
    assert requirement.kv_bytes == 25600 * 8192
    assert requirement.host_required_bytes == 4 * GIB + 540341699
    with pytest.raises(dataclasses.FrozenInstanceError):
        requirement.ctx_size = 4096


# ---------------------------------------------------------------------------
# Which repositories carry sizing values
# ---------------------------------------------------------------------------

COMPLETE = dict(gpu_weights_bytes=1000, kv_bytes_per_token=10,
                host_resident_small_bytes=100, mmproj_bytes=50)


def test_a_repository_without_sizing_has_no_requirement():
    assert model_requirement(None, configuration(), True) is None
    assert model_requirement(None, configuration(), False) is None
    assert model_requirement(Sizing(), configuration(), False) is None


@pytest.mark.parametrize("missing", [
    "gpu_weights_bytes", "kv_bytes_per_token", "host_resident_small_bytes",
    "mmproj_bytes"])
def test_sizing_values_that_are_there_in_part_give_no_requirement(missing):
    """Each of the four values the formulas take, for a model with a
    projector. No number stands in for the one that is missing."""
    members = {key: value for key, value in COMPLETE.items()
               if key != missing}
    sizing = Sizing(architecture="qwen4exp", trained_context=1048576,
                    host_resident_bytes=5000, kv_source="measured",
                    **members)

    assert model_requirement(sizing, configuration(), True) is None


def test_a_model_without_a_projector_needs_no_projector_bytes():
    members = dict(COMPLETE)
    del members["mmproj_bytes"]

    requirement = model_requirement(
        Sizing(**members), configuration(ctx_size=4096), False)

    assert requirement.mmproj_bytes == 0
    assert requirement.gpu_required_bytes == (
        1000 + 10 * 4096 + 1536 * MIB)
    # Projector bytes that the repository registers all the same count.
    assert model_requirement(
        Sizing(**COMPLETE), configuration(ctx_size=4096),
        False).gpu_required_bytes == 1000 + 50 + 10 * 4096 + 1536 * MIB


def test_sizing_values_of_zero_are_values():
    sizing = Sizing(gpu_weights_bytes=0, kv_bytes_per_token=0,
                    host_resident_small_bytes=0, mmproj_bytes=0)

    requirement = model_requirement(
        sizing, configuration(cache_ram_mib=0), True)

    assert requirement.gpu_required_bytes == 1536 * MIB
    assert requirement.host_required_bytes == 4 * GIB


def test_the_names_and_the_other_members_of_sizing_change_nothing():
    """The architecture, the source of the KV value, the trained context
    and the tensors that are read on demand are not terms of a
    requirement."""
    plain = model_requirement(Sizing(**COMPLETE), configuration(), True)
    full = model_requirement(
        Sizing(architecture="other", trained_context=4096,
               host_resident_bytes=10 ** 12, kv_source="upper-bound",
               **COMPLETE), configuration(), True)

    assert plain == full


# ---------------------------------------------------------------------------
# The device half of Property 10
# ---------------------------------------------------------------------------

byte_counts = st.integers(0, 2 ** 50)
contexts = st.integers(2048, 1048576)


@settings(deadline=None)
@given(gpu_weights=byte_counts, mmproj=st.one_of(st.none(), byte_counts),
       kv=st.one_of(st.sampled_from([0, 1, 25600]), st.integers(0, 2 ** 24)),
       small=byte_counts, cache_ram_mib=st.integers(0, 65536),
       first=contexts, second=contexts)
def test_the_gpu_requirement_does_not_decrease_when_the_context_grows(
        gpu_weights, mmproj, kv, small, cache_ram_mib, first, second):
    """**Feature: llamacpp-engine-support, Property 10: Sizing**

    **Validates: Requirements 7.1**

    For any sizing values and settings, and any two context sizes: the
    larger context needs at least the GPU memory of the smaller one, and
    more by the KV cache of the tokens between them; the requirement is
    the sum of its four terms; and the host requirement is the same for
    both.
    """
    smaller, larger = sorted((first, second))
    sizing = Sizing(gpu_weights_bytes=gpu_weights, mmproj_bytes=mmproj,
                    kv_bytes_per_token=kv, host_resident_small_bytes=small)
    has_projector = mmproj is not None

    low = model_requirement(
        sizing, configuration(smaller, cache_ram_mib), has_projector)
    high = model_requirement(
        sizing, configuration(larger, cache_ram_mib), has_projector)

    assert low.gpu_required_bytes <= high.gpu_required_bytes
    assert high.gpu_required_bytes - low.gpu_required_bytes == (
        kv * (larger - smaller))
    for requirement in (low, high):
        assert requirement.gpu_required_bytes == (
            gpu_weights + (mmproj or 0) + kv * requirement.ctx_size
            + memory_budget.RUNTIME_OVERHEAD_BYTES)
        assert requirement.gpu_required_bytes == gpu_required(
            gpu_weights, mmproj or 0, kv, requirement.ctx_size)
    assert low.host_required_bytes == high.host_required_bytes == (
        memory_budget.HOST_BASELINE_BYTES
        + memory_budget.HOST_CHECKPOINT_ALLOWANCE_BYTES
        + cache_ram_mib * MIB + small)


# ---------------------------------------------------------------------------
# The rule of a device
# ---------------------------------------------------------------------------

MARGIN = 512 * MIB


def test_the_safety_margin_is_taken_off_the_free_memory_of_the_gpu():
    requirement = first_model()
    needed = requirement.gpu_required_bytes + MARGIN

    exact = device_fit(requirement, needed, 64 * GIB)
    short = device_fit(requirement, needed - 1, 64 * GIB)

    assert exact.gpu_fits and exact.fits and exact.reason is None
    assert not short.gpu_fits and not short.fits
    # Without the margin the free memory would hold the model.
    assert needed - 1 > requirement.gpu_required_bytes
    assert short.reason.startswith("the GPU cannot hold the model: ")


def test_the_host_requirement_is_compared_with_the_available_memory():
    requirement = first_model()
    free = 32484 * MIB

    exact = device_fit(requirement, free, requirement.host_required_bytes)
    short = device_fit(
        requirement, free, requirement.host_required_bytes - 1)

    assert exact.host_fits is True and exact.fits and exact.reason is None
    assert short.host_fits is False and short.gpu_fits and not short.fits
    assert short.reason.startswith("the host cannot hold the model: ")


def test_a_host_reading_that_could_not_be_taken_refuses_nothing():
    requirement = first_model()

    fitting = device_fit(requirement, 32484 * MIB, None)
    short = device_fit(requirement, 22783 * MIB, None)

    assert fitting.host_fits is None and fitting.fits
    assert fitting.reason is None
    # The GPU is compared all the same, and the reason says what was not.
    assert short.host_fits is None and not short.fits
    assert short.reason.startswith("the GPU cannot hold the model: ")
    assert "the host's available memory was not read" in short.reason


def test_a_model_that_fits_neither_is_refused_for_both():
    verdict = device_fit(first_model(), 8192 * MIB, 4 * GIB)

    assert not verdict.gpu_fits and verdict.host_fits is False
    assert verdict.reason.startswith(
        "neither the GPU nor the host can hold the model: ")


def test_a_context_of_600000_tokens_does_not_fit_a_32_gib_card():
    """The context that the first model's card cannot hold: 14,648 MiB of
    KV cache where 32,768 tokens take 800."""
    requirement = first_model(ctx_size=600000)

    verdict = device_fit(requirement, 32484 * MIB, 64 * GIB)

    assert requirement.kv_bytes == 15360000000
    assert requirement.gpu_required_bytes == 38411057225
    assert not verdict.fits and verdict.host_fits is True
    assert verdict.reason == (
        "the GPU cannot hold the model: the GPU has 34061942784 bytes "
        "free, of which 33525071872 count after the safety margin of "
        "536870912, and the GPU requirement of 38411057225 bytes is "
        "20826250281 of weights on the GPU + 614194208 of the projector + "
        "15360000000 of context (600000 tokens x 25600 bytes per token) + "
        "1610612736 of runtime overhead; the host has 68719476736 bytes of "
        "memory available, and the host requirement of 6982792643 bytes is "
        "2147483648 of baseline + 2147483648 for context checkpoints + "
        "2147483648 of prompt cache (cache_ram_mib 2048) + 540341699 of "
        "tensors that stay in host memory")
    # The same model at its registered context fits the same card.
    assert device_fit(first_model(), 32484 * MIB, 64 * GIB).fits


def test_a_host_refusal_states_every_term_and_both_measured_values():
    requirement = first_model()

    verdict = device_fit(requirement, 32484 * MIB, 3 * GIB)

    assert verdict.reason == (
        "the host cannot hold the model: the host has 3221225472 bytes of "
        "memory available, and the host requirement of 6982792643 bytes is "
        "2147483648 of baseline + 2147483648 for context checkpoints + "
        "2147483648 of prompt cache (cache_ram_mib 2048) + 540341699 of "
        "tensors that stay in host memory; the GPU has 34061942784 bytes "
        "free, of which 33525071872 count after the safety margin of "
        "536870912, and the GPU requirement of 23889918025 bytes is "
        "20826250281 of weights on the GPU + 614194208 of the projector + "
        "838860800 of context (32768 tokens x 25600 bytes per token) + "
        "1610612736 of runtime overhead")


@pytest.mark.parametrize("gpu_edge", [-1, 0, 1])
@pytest.mark.parametrize("host_edge", [None, -1, 0, 1])
@pytest.mark.parametrize("settings_of_the_model", [
    {}, {"ctx_size": 600000, "cache_ram_mib": 0},
    {"ctx_size": 2048, "cache_ram_mib": 65536}])
def test_the_verdict_is_the_rule_and_its_reason_states_every_number(
        gpu_edge, host_edge, settings_of_the_model):
    """One byte below, at and above what the model needs, on the GPU and
    on the host, and a host reading that was not taken: the model fits
    exactly when the GPU's free memory less the safety margin covers the
    GPU requirement and the host's available memory, when it was read,
    covers the host requirement. A model that fits has no reason, and the
    reason of one that does not names every term of both requirements and
    both measured values."""
    requirement = first_model(**settings_of_the_model)
    gpu_free = requirement.gpu_required_bytes + MARGIN + gpu_edge
    host_available = (None if host_edge is None
                      else requirement.host_required_bytes + host_edge)

    verdict = device_fit(requirement, gpu_free, host_available)

    assert verdict.gpu_fits is (gpu_edge >= 0)
    assert verdict.host_fits is (None if host_edge is None
                                 else host_edge >= 0)
    assert verdict.fits is (gpu_edge >= 0 and host_edge != -1)
    assert (verdict.reason is None) == verdict.fits
    if verdict.fits:
        return
    numbers = [
        requirement.gpu_required_bytes, requirement.gpu_weights_bytes,
        requirement.mmproj_bytes, requirement.kv_bytes,
        requirement.ctx_size, requirement.kv_bytes_per_token, 1536 * MIB,
        gpu_free, gpu_free - MARGIN, MARGIN,
        requirement.host_required_bytes, 2 * GIB,
        requirement.cache_ram_bytes, requirement.cache_ram_mib,
        requirement.host_resident_small_bytes]
    if host_available is not None:
        numbers.append(host_available)
    stated = re.findall(r"[0-9]+", verdict.reason)
    for number in numbers:
        assert str(number) in stated, (number, verdict.reason)
    assert ("was not read" in verdict.reason) == (host_available is None)
