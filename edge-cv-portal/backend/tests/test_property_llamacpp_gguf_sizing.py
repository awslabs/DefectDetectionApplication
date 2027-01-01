"""Property test: the sizing the Portal reads from GGUF headers, and the
requirement it computes from it (llamacpp-engine-support).

**Feature: llamacpp-engine-support, Property 10: Sizing**

**Validates: Requirements 11.1, 11.2**

The Portal half of the property:

* _For any_ generated GGUF header, with its tensor infos in any order, the
  tensor sizes computed from the offsets sum to the tensor-data length of
  the file, and the GPU-resident plus the host-resident bytes of the summary
  equal that sum.
* _For any_ summary and configuration, the GPU requirement does not
  decrease when ``ctx_size`` grows.

The half that compares the Portal's module with the device's is the device's
test ``test/backend-test/llamacpp_runtime/
test_property_llamacpp_portal_device_parity.py``.

The headers are built in memory by ``llamacpp_gguf_helpers``: no file is
written and no network is used. The rules are stated here in the test's own
code, so the module is checked against them and not against itself.
"""
from hypothesis import given, settings
from hypothesis import strategies as st

import llamacpp_fit_check as fit
from llamacpp_gguf_helpers import (
    BOOL,
    FLOAT32,
    FLOAT64,
    INT8,
    INT16,
    INT32,
    INT64,
    STRING,
    UINT8,
    UINT16,
    UINT64,
    Array,
    FakeHub,
    Typed,
    gguf_file,
    source_of,
)

MIB = 1024 ** 2
GIB = 1024 ** 3

# The rules, as the design states them.
HOST_RESIDENT_PREFIXES = ('token_embd.', 'per_layer_token_embd.')
SMALL_MAX_BYTES = 4 * GIB
RUNTIME_OVERHEAD_BYTES = 1536 * MIB
BLOCK_BYTES = 4 * MIB
READ_CAP_BYTES = 64 * MIB

URL = ('https://huggingface.co/example/model-GGUF/resolve/' + 'c' * 40
       + '/model.gguf')

alignments = st.one_of(
    st.sampled_from([1, 8, 16, 32, 64, 4096]), st.integers(1, 512))

#: Names of both kinds, and names that only look host-resident.
tensor_names = st.one_of(
    st.sampled_from([
        'token_embd.weight', 'per_layer_token_embd.weight',
        'output.weight', 'output_norm.weight', 'token_embd_norm.weight',
        'token_embd', 'per_layer_token_embd', 'xtoken_embd.weight',
        'blk.0.token_embd.weight']),
    st.builds(
        'blk.{0}.{1}.weight'.format, st.integers(0, 63),
        st.sampled_from(['attn_q', 'attn_k', 'attn_v', 'ffn_up', 'ffn_down'])),
    st.builds(
        '{0}{1}'.format, st.sampled_from(HOST_RESIDENT_PREFIXES),
        st.text(alphabet='abcdefghijklmnopqrstuvwxyz_.', min_size=1,
                max_size=12)),
)

#: Sizes on both sides of the 4 GiB that separate the host-resident tensors
#: held in memory from those read on demand.
byte_counts = st.one_of(
    st.integers(1, 2 ** 20),
    st.integers(2 ** 31, 2 ** 34),
    st.sampled_from([SMALL_MAX_BYTES - 1, SMALL_MAX_BYTES,
                     SMALL_MAX_BYTES + 1]),
)

_floats32 = st.floats(allow_nan=False, allow_infinity=False, width=32)

#: Metadata the reader does not keep, of every kind: it is passed over by
#: its encoded length.
other_values = st.one_of(
    st.integers(0, 2 ** 32 - 1),
    st.integers(2 ** 32, 2 ** 64 - 1),
    st.integers(-2 ** 63, -1),
    st.booleans(),
    _floats32,
    st.text(max_size=40),
    st.builds(Typed, st.just(UINT8), st.integers(0, 2 ** 8 - 1)),
    st.builds(Typed, st.just(INT8), st.integers(-2 ** 7, 2 ** 7 - 1)),
    st.builds(Typed, st.just(UINT16), st.integers(0, 2 ** 16 - 1)),
    st.builds(Typed, st.just(INT16), st.integers(-2 ** 15, 2 ** 15 - 1)),
    st.builds(Typed, st.just(INT32), st.integers(-2 ** 31, 2 ** 31 - 1)),
    st.builds(Typed, st.just(INT64), st.integers(-2 ** 63, 2 ** 63 - 1)),
    st.builds(Typed, st.just(UINT64), st.integers(0, 2 ** 64 - 1)),
    st.builds(Typed, st.just(FLOAT64),
              st.floats(allow_nan=False, allow_infinity=False)),
    st.builds(Array, st.just(STRING), st.lists(st.text(max_size=12),
                                               max_size=8)),
    st.builds(Array, st.just(UINT16), st.lists(st.integers(0, 2 ** 16 - 1),
                                               max_size=8)),
    st.builds(Array, st.just(FLOAT32), st.lists(_floats32, max_size=8)),
    st.builds(Array, st.just(BOOL), st.lists(st.booleans(), max_size=8)),
)


@st.composite
def model_files(draw):
    """One model file: any alignment, either version, any metadata, and
    tensors whose infos are written in any order."""
    alignment = draw(alignments)
    names = draw(st.lists(tensor_names, unique=True, max_size=10))
    # The data of a tensor is padded to the alignment, so every size is a
    # multiple of it but the last, which ends where the file ends.
    sizes = [-(-draw(byte_counts) // alignment) * alignment for _ in names]
    if sizes:
        sizes[-1] = draw(byte_counts)
    tensors = [
        (name, size,
         tuple(draw(st.lists(st.integers(1, 2 ** 20), min_size=1,
                             max_size=4))),
         draw(st.integers(0, 64)))
        for name, size in zip(names, sizes)]
    metadata = [
        ('tokenizer.other.{0}'.format(index), value)
        for index, value in enumerate(draw(st.lists(other_values,
                                                    max_size=6)))]
    if draw(st.booleans()):
        metadata.insert(
            draw(st.integers(0, len(metadata))),
            ('general.architecture',
             draw(st.sampled_from(['qwen4exp', 'llama', 'gemma3']))))
    return gguf_file(
        metadata, tensors, alignment=alignment,
        version=draw(st.sampled_from([2, 3])),
        order=draw(st.permutations(list(range(len(tensors))))),
        write_alignment=draw(st.booleans()) if alignment == 32 else None)


@settings(deadline=None)
@given(shards=st.lists(model_files(), min_size=1, max_size=3))
def test_tensor_sizes_sum_to_the_tensor_data_and_split_into_gpu_and_host(
        shards):
    """**Feature: llamacpp-engine-support, Property 10: Sizing**

    **Validates: Requirements 11.1**

    For any generated GGUF header, with its tensor infos in any order, the
    tensor sizes computed from the offsets sum to the tensor-data length of
    the file, and the GPU-resident plus the host-resident bytes of the
    summary equal that sum, over all the shards of a model.
    """
    headers = []
    for shard in shards:
        header = fit.parse_gguf_header(source_of(shard))
        assert header is not None
        tensor_data_bytes = shard.size - shard.data_start

        # Each tensor has the size it was laid out with, whatever the
        # order of the infos.
        assert sorted((tensor.name, tensor.offset, tensor.size)
                      for tensor in header.tensors) == sorted(shard.tensors)
        assert sum(tensor.size for tensor in header.tensors) == (
            tensor_data_bytes)
        assert header.tensor_data_bytes == tensor_data_bytes
        headers.append(header)

    summary = fit.summarize_model_files(headers)

    assert summary['gpu_weights_bytes'] + summary['host_resident_bytes'] == (
        sum(shard.size - shard.data_start for shard in shards))
    host_resident = [
        size for shard in shards for name, _offset, size in shard.tensors
        if name.startswith(HOST_RESIDENT_PREFIXES)]
    assert summary['host_resident_bytes'] == sum(host_resident)
    assert summary['host_resident_small_bytes'] == sum(
        size for size in host_resident if size <= SMALL_MAX_BYTES)


@settings(deadline=None)
@given(shard=model_files())
def test_a_header_read_in_ranges_is_the_header_read_in_memory(shard):
    """**Feature: llamacpp-engine-support, Property 10: Sizing**

    **Validates: Requirements 11.1**

    For any generated GGUF header, reading it over range requests gives the
    header that reading it in memory gives, and every range is one block of
    4 MiB at most, inside the file and inside its first 64 MiB.
    """
    hub = FakeHub()
    hub.add(URL, shard)

    ranged = fit.parse_gguf_header(
        fit.RangeSource(URL, shard.size, hub.fetch_range))

    assert ranged is not None
    assert ranged == fit.parse_gguf_header(source_of(shard))
    assert hub.calls
    for url, start, end in hub.calls:
        assert url == URL
        assert start % BLOCK_BYTES == 0
        assert start <= end < start + BLOCK_BYTES
        assert end < min(shard.size, READ_CAP_BYTES)


@st.composite
def summaries(draw):
    """The summary of a registered model: complete, with or without a
    projector."""
    architecture = draw(st.sampled_from(['qwen4exp', 'llama', 'gemma3']))
    measured = architecture == 'qwen4exp'
    summary = {
        'architecture': architecture,
        'gpu_weights_bytes': draw(st.integers(0, 2 ** 40)),
        'host_resident_bytes': draw(st.integers(0, 2 ** 40)),
        'host_resident_small_bytes': draw(st.integers(0, 2 ** 32)),
        'kv_bytes_per_token': (
            25600 if measured else draw(st.integers(0, 2 ** 22))),
        'kv_source': 'measured' if measured else 'upper-bound',
    }
    if draw(st.booleans()):
        summary['mmproj_bytes'] = draw(st.integers(1, 2 ** 32))
    if draw(st.booleans()):
        summary['trained_context'] = 1048576
    return summary


#: The settings of a model, but ``ctx_size``, with and without a GPU to
#: size it for.
configurations = st.fixed_dictionaries({
    'image_min_tokens': st.sampled_from([64, 1024]),
    'image_max_tokens': st.sampled_from([None, 4096]),
    'cache_ram_mib': st.integers(0, 65536),
    'target_gpu_memory_mib': st.one_of(
        st.none(), st.integers(1024, 1048576)),
})

ctx_sizes = st.integers(2048, 1048576)


@settings(deadline=None)
@given(summary=summaries(), configuration=configurations,
       contexts=st.tuples(ctx_sizes, ctx_sizes))
def test_the_gpu_requirement_does_not_decrease_when_ctx_size_grows(
        summary, configuration, contexts):
    """**Feature: llamacpp-engine-support, Property 10: Sizing**

    **Validates: Requirements 11.2**

    For any summary and configuration, the GPU requirement is the sum of
    its four terms and does not decrease when ``ctx_size`` grows, so a
    model that fits with the larger context fits with the smaller one.
    """
    smaller, larger = sorted(contexts)
    results = {
        ctx_size: fit.evaluate_llamacpp_fit(
            dict(configuration, ctx_size=ctx_size), dict(summary))
        for ctx_size in (smaller, larger)}

    for ctx_size, result in results.items():
        required = (
            summary['gpu_weights_bytes'] + summary.get('mmproj_bytes', 0)
            + summary['kv_bytes_per_token'] * ctx_size
            + RUNTIME_OVERHEAD_BYTES)
        assert result['estimate']['total_bytes'] == required
        if configuration['target_gpu_memory_mib'] is None:
            assert result['status'] == 'unverified'
            assert result['findings'] == []
        else:
            (finding,) = result['findings']
            assert finding['required_bytes'] == required
            assert finding['fits'] == (required <= finding['budget_bytes'])

    assert (results[smaller]['estimate']['total_bytes']
            <= results[larger]['estimate']['total_bytes'])
    if results[larger]['status'] == 'passed':
        assert results[smaller]['status'] == 'passed'
