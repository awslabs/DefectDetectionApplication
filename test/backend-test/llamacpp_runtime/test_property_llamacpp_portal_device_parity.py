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
"""Property test: the Portal's fit check and the device's sizing of a
llama.cpp model agree.

**Feature: llamacpp-engine-support, Property 10: Sizing**

**Validates: Requirements 7.5**

The parity half of the property: for any summary and configuration, the
Portal and device modules return the same requirement. The half that holds
for the device module alone is in ``test_memory_budget.py``.

The Portal's module, ``edge-cv-portal/backend/functions/
llamacpp_fit_check.py``, is the source of truth for the sizing of a model.
``llamacpp_runtime.memory_budget`` repeats its constants and its two
formulas, because a device cannot import a Portal module. This file
imports both and fails when they differ, so that a model the Portal
accepts is not refused by a device for a number the two compute
differently.

**While the Portal's module does not exist, this file skips**, and says
why: the module arrives with the Portal's registration of llama.cpp
models, after the device runtime. That is the only skip. Once the file
exists, a module that cannot be imported, a constant that is missing or
differs, and a requirement that differs each fail, so the comparison
cannot switch itself off.

What the comparison takes from the Portal's module:

* the six constants ``KV_BYTES_PER_TOKEN_BY_ARCH``,
  ``RUNTIME_OVERHEAD_BYTES``, ``GPU_FRACTION_CAP``,
  ``VRAM_SAFETY_MARGIN_BYTES``, ``HOST_BASELINE_BYTES`` and
  ``HOST_CHECKPOINT_ALLOWANCE_BYTES``;
* ``evaluate_llamacpp_fit(engine_configuration, summary)``, the fit check
  of a registered model. ``summary`` is the ``sizing`` object of the
  model's ``model.json``. With a complete summary and a
  ``target_gpu_memory_mib`` the result has one finding, which carries
  ``required_bytes``, ``gpu_weights_bytes``, ``mmproj_bytes``,
  ``kv_bytes``, ``overhead_bytes`` and ``host_required_bytes``. The result
  and the finding are read as mappings or as objects.

The file puts ``edge-cv-portal/backend`` on ``sys.path`` itself, found
from its own location, so it runs with the command of its directory.

Runs under ``--noconftest`` and needs only pytest and Hypothesis.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/\
test_property_llamacpp_portal_device_parity.py \
        -q -p no:cacheprovider --noconftest
"""
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import llamacpp_runtime.memory_budget as budget
from llamacpp_runtime.repository import EngineConfiguration, Sizing

REPO_ROOT = Path(__file__).resolve().parents[3]
PORTAL_BACKEND = REPO_ROOT / "edge-cv-portal" / "backend"
PORTAL_MODULE = PORTAL_BACKEND / "functions" / "llamacpp_fit_check.py"

if not PORTAL_MODULE.exists():
    pytest.skip(
        "the Portal's fit check for llama.cpp models, "
        "edge-cv-portal/backend/functions/llamacpp_fit_check.py, does not "
        "exist yet: it arrives with the Portal's registration of llama.cpp "
        "models, and from then on this comparison runs",
        allow_module_level=True)

# From here on nothing skips. An import that fails is a failure.
sys.path.append(str(PORTAL_BACKEND))

import functions.llamacpp_fit_check as fit  # noqa: E402

MIB = 1024 ** 2
GIB = 1024 ** 3

#: The six constants the two modules share, each with the value of the
#: design's table.
CONSTANTS = {
    "KV_BYTES_PER_TOKEN_BY_ARCH": {"qwen4exp": 25600},
    "RUNTIME_OVERHEAD_BYTES": 1536 * MIB,
    "GPU_FRACTION_CAP": 0.95,
    "VRAM_SAFETY_MARGIN_BYTES": 512 * MIB,
    "HOST_BASELINE_BYTES": 2 * GIB,
    "HOST_CHECKPOINT_ALLOWANCE_BYTES": 2 * GIB,
}

#: The members of a summary that are byte and token counts.
SIZING_COUNTS = (
    "trained_context", "gpu_weights_bytes", "host_resident_bytes",
    "host_resident_small_bytes", "mmproj_bytes", "kv_bytes_per_token")


def member(value, name):
    """The member ``name`` of a result or of a finding, which the Portal's
    module returns as a mapping or as an object."""
    if isinstance(value, Mapping):
        return value[name]
    return getattr(value, name)


def test_the_portal_module_is_the_one_of_this_repository():
    assert Path(fit.__file__).resolve() == PORTAL_MODULE.resolve()


@pytest.mark.parametrize("name", sorted(CONSTANTS))
def test_each_constant_is_equal_in_both_modules(name):
    """A constant that one of the modules does not have fails here as
    well: the lookup raises."""
    portal, device = getattr(fit, name), getattr(budget, name)

    assert portal == device
    # And both have the value of the design, so that a change of both
    # copies is seen too.
    assert device == CONSTANTS[name]


@st.composite
def summaries(draw):
    """The sizing values of a registered model: complete, with or without
    a projector. An architecture of the KV table has the table's value,
    marked as measured, and any other has an upper bound."""
    architecture = draw(st.sampled_from(
        sorted(budget.KV_BYTES_PER_TOKEN_BY_ARCH) + ["llama", "gemma3"]))
    measured = budget.KV_BYTES_PER_TOKEN_BY_ARCH.get(architecture)
    summary = {
        "architecture": architecture,
        "gpu_weights_bytes": draw(st.integers(0, 2 ** 40)),
        "host_resident_bytes": draw(st.integers(0, 2 ** 40)),
        "host_resident_small_bytes": draw(st.integers(0, 2 ** 32)),
        "kv_bytes_per_token": (
            measured if measured is not None
            else draw(st.integers(1, 2 ** 22))),
        "kv_source": "measured" if measured is not None else "upper-bound",
    }
    if draw(st.booleans()):
        summary["mmproj_bytes"] = draw(st.integers(1, 2 ** 32))
    if draw(st.booleans()):
        summary["trained_context"] = 1048576
    return summary


#: The settings of a model that is sized for a GPU.
configurations = st.fixed_dictionaries({
    "ctx_size": st.one_of(
        st.sampled_from([2048, 32768, 1048576]),
        st.integers(2048, 1048576)),
    "image_min_tokens": st.sampled_from([64, 1024]),
    "image_max_tokens": st.sampled_from([None, 4096]),
    "cache_ram_mib": st.one_of(
        st.sampled_from([0, 2048, 65536]), st.integers(0, 65536)),
    "target_gpu_memory_mib": st.one_of(
        st.sampled_from([1024, 16384, 32768, 1048576]),
        st.integers(1024, 1048576)),
})


@settings(deadline=None)
@given(summary=summaries(), configuration=configurations)
def test_both_modules_return_the_same_requirement(summary, configuration):
    """**Feature: llamacpp-engine-support, Property 10: Sizing**

    **Validates: Requirements 7.5**

    For any complete summary and any configuration with a target GPU
    memory: the Portal's fit check has one finding, and its GPU
    requirement, the four terms of that requirement and its host
    requirement equal those the device computes from the same values.
    """
    result = fit.evaluate_llamacpp_fit(dict(configuration), dict(summary))
    findings = member(result, "findings")
    assert len(findings) == 1, result
    finding = findings[0]

    requirement = budget.model_requirement(
        Sizing(**{key: value for key, value in summary.items()
                  if key in SIZING_COUNTS}),
        EngineConfiguration(**configuration), "mmproj_bytes" in summary)

    assert requirement is not None
    assert member(finding, "required_bytes") == (
        requirement.gpu_required_bytes)
    assert member(finding, "gpu_weights_bytes") == (
        requirement.gpu_weights_bytes)
    assert member(finding, "mmproj_bytes") == requirement.mmproj_bytes
    assert member(finding, "kv_bytes") == requirement.kv_bytes
    assert member(finding, "overhead_bytes") == requirement.overhead_bytes
    assert member(finding, "host_required_bytes") == (
        requirement.host_required_bytes)
