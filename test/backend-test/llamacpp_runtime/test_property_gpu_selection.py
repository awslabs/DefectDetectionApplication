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
"""Property test for the choice of a model's GPU.

**Feature: llamacpp-engine-support, Property 5: GPU selection**

**Validates: Requirements 5.2, 5.3, 5.4, 5.5, 5.8**

The selection half of the property: for any GPU list, allow-list,
requirement and margin, ``select_gpu`` returns a GPU that is in the list,
is in the allow-list when that is not empty, and whose free memory less the
margin covers the requirement, with the most free memory and then the
lowest index among such GPUs. When none qualifies it returns a refusal that
lists every candidate. When the allow-list is not empty and names no GPU of
the list, it returns a refusal that names the listed UUIDs. It never
returns a GPU outside a non-empty allow-list.

The configuration half is in ``test_property_localserver_config.py``.

The generated lists have GPUs with equal free memory, allow-lists that name
absent GPUs, and requirements one byte below, at and above what a GPU can
hold.

Runs under ``--noconftest`` and needs only pytest and Hypothesis.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_property_gpu_selection.py \
        -q -p no:cacheprovider --noconftest
"""
from hypothesis import given, settings
from hypothesis import strategies as st

from llamacpp_runtime.gpu import MIB, Gpu, select_gpu

#: Free memory values in MiB. The few fixed values make ties frequent.
free_memory = st.one_of(
    st.sampled_from([0, 511, 512, 513, 8192, 32484]),
    st.integers(0, 65536))


def uuid_of(number: int) -> str:
    """A made-up GPU UUID of the valid shape."""
    return "GPU-00000000-0000-0000-0000-{0:012x}".format(number)


@st.composite
def gpu_lists(draw):
    """Zero to six GPUs with distinct indexes and distinct UUIDs, in any
    order of index."""
    count = draw(st.integers(0, 6))
    indexes = draw(st.permutations(range(8)))[:count]
    numbers = draw(st.permutations(range(1, 9)))[:count]
    gpus = []
    for index, number in zip(indexes, numbers):
        free = draw(free_memory)
        used = draw(st.integers(0, 4096))
        gpus.append(Gpu(
            index=index, uuid=uuid_of(number),
            name=draw(st.sampled_from(["Tesla PG500-216", "Quadro P4000"])),
            memory_total_mib=free + used + draw(st.integers(0, 600)),
            memory_used_mib=used, memory_free_mib=free))
    return gpus


@st.composite
def selections(draw):
    """A GPU list, an allow-list, a requirement and a margin, the last two
    in bytes."""
    gpus = draw(gpu_lists())
    present = [gpu.uuid for gpu in gpus]
    absent = [uuid_of(number) for number in range(100, 104)]
    allow_list = draw(st.one_of(
        st.just([]),
        st.lists(st.sampled_from(present + absent), unique=True, max_size=6)))
    margin = draw(st.one_of(
        st.sampled_from([0, 512 * MIB]), st.integers(0, 2048 * MIB)))
    required = draw(st.integers(0, 70000 * MIB))
    if gpus and draw(st.booleans()):
        # One byte below, at, or one byte above what one of the GPUs holds.
        edge = draw(st.sampled_from(gpus)).memory_free_mib * MIB - margin
        required = max(0, edge + draw(st.sampled_from([-1, 0, 1])))
    return gpus, allow_list, required, margin


def holds(gpu: Gpu, required: int, margin: int) -> bool:
    """Whether the GPU's reported free memory less the margin covers the
    requirement."""
    return gpu.memory_free_mib * MIB - margin >= required


@settings(deadline=None)
@given(case=selections())
def test_the_chosen_gpu_is_the_best_candidate_that_holds_the_model(case):
    """**Feature: llamacpp-engine-support, Property 5: GPU selection**

    **Validates: Requirements 5.2, 5.3, 5.4**

    For any GPU list, allow-list, requirement and margin: a returned GPU is
    in the list, is in the allow-list when that is not empty, and holds the
    model; no other candidate that holds the model has more free memory,
    or the same free memory and a lower index; and a GPU is returned
    whenever a candidate holds the model.
    """
    gpus, allow_list, required, margin = case
    candidates = [gpu for gpu in gpus
                  if not allow_list or gpu.uuid in allow_list]
    qualifying = [gpu for gpu in candidates if holds(gpu, required, margin)]

    selection = select_gpu(gpus, allow_list, required, margin)

    assert (selection.gpu is None) == (not qualifying)
    assert (selection.refusal is None) == (selection.gpu is not None)
    if selection.gpu is not None:
        chosen = selection.gpu
        assert any(chosen is gpu for gpu in gpus)
        assert not allow_list or chosen.uuid in allow_list
        assert holds(chosen, required, margin)
        for other in qualifying:
            assert other.memory_free_mib <= chosen.memory_free_mib
            if other.memory_free_mib == chosen.memory_free_mib:
                assert other.index >= chosen.index


@settings(deadline=None)
@given(case=selections())
def test_a_refusal_lists_the_candidates_or_the_listed_uuids(case):
    """**Feature: llamacpp-engine-support, Property 5: GPU selection**

    **Validates: Requirements 5.5, 5.8**

    For any GPU list, allow-list, requirement and margin: when the
    allow-list is not empty and names no GPU of the list, the refusal names
    every listed UUID, whatever the other GPUs could hold. When no
    candidate holds the model, the refusal lists every candidate with its
    free memory, and the requirement.
    """
    gpus, allow_list, required, margin = case
    candidates = [gpu for gpu in gpus
                  if not allow_list or gpu.uuid in allow_list]

    selection = select_gpu(gpus, allow_list, required, margin)

    if allow_list and not candidates:
        assert selection.gpu is None
        for uuid in allow_list:
            assert uuid in selection.refusal
        assert "TextGenerationGpus" in selection.refusal
    elif not any(holds(gpu, required, margin) for gpu in candidates):
        assert selection.gpu is None
        for gpu in candidates:
            assert "GPU {0} ({1}, {2}) has {3} MiB free".format(
                gpu.index, gpu.uuid, gpu.name,
                gpu.memory_free_mib) in selection.refusal
        assert "needs {0} MiB free".format(
            -(-required // MIB)) in selection.refusal
        if not candidates:
            assert "no GPU is present" in selection.refusal
    else:
        assert selection.refusal is None


@settings(deadline=None)
@given(case=selections())
def test_the_selection_reports_its_candidates_and_changes_nothing(case):
    """**Feature: llamacpp-engine-support, Property 5: GPU selection**

    **Validates: Requirements 5.2, 5.3, 5.8**

    For any GPU list, allow-list, requirement and margin: the candidates
    are the listed GPUs that are present, or every GPU for an empty
    allow-list, in listing order; the listed UUIDs that are not present are
    reported, in the order of the allow-list, so that the caller can log
    them; the arguments are left as they were; and the same arguments give
    the same result.
    """
    gpus, allow_list, required, margin = case
    gpus_before, allow_list_before = list(gpus), list(allow_list)
    present = {gpu.uuid for gpu in gpus}

    selection = select_gpu(gpus, allow_list, required, margin)

    assert selection.candidates == tuple(
        gpu for gpu in gpus if not allow_list or gpu.uuid in allow_list)
    assert selection.missing == tuple(
        uuid for uuid in allow_list if uuid not in present)
    assert gpus == gpus_before and allow_list == allow_list_before
    assert select_gpu(gpus, tuple(allow_list), required, margin) == selection
