"""Fixed cases of the llama.cpp fit check: the GGUF header reader, the
summary of a model's files, and the fit of a model on the GPU it is sized
for (llamacpp-engine-support).

**Validates: Requirements 11.1, 11.2, 11.3, 11.4, 11.6**

Beside the property test ``test_property_llamacpp_gguf_sizing.py``:

* Each constant has the value of the design's table.
* The first target, with the summary and the settings of its record:
  19,861 + 586 + 800 + 1,536 = 22,783 MiB on the GPU, inside 21.7 to
  23.3 GiB. A target GPU memory of 32768 MiB gives ``passed``, and one of
  16384 MiB gives ``warnings`` with a finding that does not fit.
* No target memory, an unreadable header, inconsistent offsets and a
  missing KV input each give ``unverified``.
* A thin margin gives ``passed`` with the warning ``thin_margin``.
* Every field of a result is present with its meaning, and ``fits`` equals
  ``required_bytes <= budget_bytes``.
* What the reader accepts and what gives nothing, how a file is read in
  ranges, and what a range request sends and takes.
* A header of more tensors than ``MAX_TENSOR_COUNT`` gives nothing and is
  read no further than its counts, quickly and in little memory; a header
  of exactly that many is read.

Everything runs on headers built in memory by ``llamacpp_gguf_helpers`` and
makes no network call, but one test: it reads the first target's real
headers from Hugging Face and runs only under ``DDA_LIVE_HF=1``.
"""
import ast
import os
import struct
import sys
import time
import tracemalloc
import urllib.error
import urllib.request
from decimal import Decimal

import pytest

import llamacpp_fit_check as fit
from llamacpp_gguf_helpers import (
    ARRAY,
    FLOAT32,
    INT32,
    STRING,
    UINT8,
    UINT32,
    UINT64,
    Array,
    FakeHub,
    MemorySource,
    Typed,
    gguf_file,
    gguf_header,
    gguf_string,
    source_of,
)

MIB = 1024 ** 2
GIB = 1024 ** 3

# --- the constants -----------------------------------------------------------

DESIGN_CONSTANTS = {
    'KV_BYTES_PER_TOKEN_BY_ARCH': {'qwen4exp': 25600},
    'RUNTIME_OVERHEAD_BYTES': 1536 * MIB,
    'GPU_FRACTION_CAP': 0.95,
    'VRAM_SAFETY_MARGIN_BYTES': 512 * MIB,
    'HOST_BASELINE_BYTES': 2 * GIB,
    'HOST_CHECKPOINT_ALLOWANCE_BYTES': 2 * GIB,
}


@pytest.mark.parametrize('name', sorted(DESIGN_CONSTANTS))
def test_each_constant_has_the_value_of_the_design(name):
    assert getattr(fit, name) == DESIGN_CONSTANTS[name]


def test_the_limits_of_a_read_and_of_the_sizing():
    assert fit.RANGE_BLOCK_BYTES == 4 * MIB
    assert fit.MAX_HEADER_BYTES == 64 * MIB
    assert fit.MAX_TENSOR_COUNT == 65536
    assert fit.GGUF_DEFAULT_ALIGNMENT == 32
    assert fit.HOST_RESIDENT_SMALL_MAX_BYTES == 4 * GIB
    assert fit.THIN_MARGIN_BYTES == 1 * GIB
    # The reader asks a source for windows that end where a block ends.
    assert fit.RANGE_BLOCK_BYTES % fit._Cursor._WINDOW_BYTES == 0


def test_the_module_imports_the_standard_library_alone():
    """The device's parity test imports the module where none of the
    Portal's packages is installed."""
    with open(fit.__file__, encoding='utf-8') as source:
        tree = ast.parse(source.read())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split('.')[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imported.add(node.module.split('.')[0])

    assert imported
    assert imported <= set(sys.stdlib_module_names)


# --- the first target --------------------------------------------------------

FIRST_TARGET_SUMMARY = {
    'architecture': 'qwen4exp', 'trained_context': 1048576,
    'gpu_weights_bytes': 20826250281, 'host_resident_bytes': 12060595323,
    'host_resident_small_bytes': 540341699, 'mmproj_bytes': 614194208,
    'kv_bytes_per_token': 25600, 'kv_source': 'measured',
}
FIRST_TARGET_CONFIGURATION = {
    'ctx_size': 32768, 'image_min_tokens': 1024, 'image_max_tokens': None,
    'cache_ram_mib': 2048, 'target_gpu_memory_mib': 32768,
}
FIRST_TARGET_REQUIRED_BYTES = 23889918025

FINDING_FIELDS = {
    'arch', 'fits', 'budget_bytes', 'required_bytes', 'gpu_weights_bytes',
    'mmproj_bytes', 'kv_bytes', 'overhead_bytes', 'host_required_bytes',
    'kv_source', 'warnings', 'message'}


def configuration(**changes):
    return dict(FIRST_TARGET_CONFIGURATION, **changes)


def first_target(**changes):
    """The fit check of the first target, with ``changes`` of its
    settings."""
    return fit.evaluate_llamacpp_fit(
        configuration(**changes), dict(FIRST_TARGET_SUMMARY))


def gib(num_bytes):
    return '{0:.2f} GiB'.format(num_bytes / GIB)


def test_the_first_target_needs_22783_mib_on_the_gpu():
    result = first_target()

    (finding,) = result['findings']
    assert [round(finding[term] / MIB) for term in (
        'gpu_weights_bytes', 'mmproj_bytes', 'kv_bytes',
        'overhead_bytes')] == [19861, 586, 800, 1536]
    assert finding['required_bytes'] == FIRST_TARGET_REQUIRED_BYTES
    assert round(finding['required_bytes'] / MIB) == (
        19861 + 586 + 800 + 1536) == 22783
    assert 21.7 * GIB <= finding['required_bytes'] <= 23.3 * GIB
    assert result['estimate']['total_bytes'] == FIRST_TARGET_REQUIRED_BYTES


def test_the_first_target_needs_six_and_a_half_gib_on_the_host():
    (finding,) = first_target()['findings']

    assert finding['host_required_bytes'] == (
        2 * GIB + 2 * GIB + 2048 * MIB + 540341699)
    assert round(finding['host_required_bytes'] / GIB, 1) == 6.5


def test_a_target_of_32768_mib_gives_passed():
    result = first_target(target_gpu_memory_mib=32768)

    assert result['status'] == 'passed'
    (finding,) = result['findings']
    assert finding['arch'] == 'x86_64_nvidia'
    assert finding['fits'] is True
    assert finding['budget_bytes'] == int(32768 * MIB * 0.95)
    assert finding['required_bytes'] <= finding['budget_bytes']
    assert finding['warnings'] == []


def test_a_target_of_16384_mib_gives_warnings_with_a_finding_that_does_not_fit():
    result = first_target(target_gpu_memory_mib=16384)

    assert result['status'] == 'warnings'
    (finding,) = result['findings']
    assert finding['arch'] == 'x86_64_nvidia'
    assert finding['fits'] is False
    assert finding['budget_bytes'] == int(16384 * MIB * 0.95)
    assert finding['required_bytes'] > finding['budget_bytes']
    assert finding['warnings'] == []


# --- every field, with its meaning -------------------------------------------


@pytest.mark.parametrize(
    'target', [1024, 16384, 22000, 24000, 32768, 1048576])
def test_every_field_of_a_result_is_present_with_its_meaning(target):
    result = first_target(target_gpu_memory_mib=target)

    assert set(result) == {'status', 'estimate', 'findings', 'message'}
    assert set(result['estimate']) == {'total_bytes', 'method', 'detail'}
    assert result['estimate']['method'] == 'gguf-headers'
    assert isinstance(result['estimate']['detail'], str)
    (finding,) = result['findings']
    assert set(finding) == FINDING_FIELDS
    assert finding['arch'] == 'x86_64_nvidia'
    assert finding['budget_bytes'] == int(target * MIB * 0.95)
    assert finding['gpu_weights_bytes'] == 20826250281
    assert finding['mmproj_bytes'] == 614194208
    assert finding['kv_bytes'] == 25600 * 32768
    assert finding['overhead_bytes'] == 1536 * MIB
    assert finding['required_bytes'] == (
        finding['gpu_weights_bytes'] + finding['mmproj_bytes']
        + finding['kv_bytes'] + finding['overhead_bytes'])
    assert result['estimate']['total_bytes'] == finding['required_bytes']
    assert finding['host_required_bytes'] == (
        2 * GIB + 2 * GIB + 2048 * MIB + 540341699)
    assert finding['kv_source'] == 'measured'
    assert finding['fits'] == (
        finding['required_bytes'] <= finding['budget_bytes'])
    spare = finding['budget_bytes'] - finding['required_bytes']
    assert finding['warnings'] == (
        ['thin_margin'] if finding['fits'] and spare < GIB else [])
    assert result['status'] == ('passed' if finding['fits'] else 'warnings')
    assert result['message'] == finding['message']


def test_the_message_of_a_finding_that_fits_names_every_term_with_its_number():
    (finding,) = first_target(target_gpu_memory_mib=32768)['findings']
    message = finding['message']

    assert 'x86_64_nvidia: the model fits a GPU of 32768 MiB' in message
    for term in ('required_bytes', 'gpu_weights_bytes', 'mmproj_bytes',
                 'kv_bytes', 'overhead_bytes', 'budget_bytes',
                 'host_required_bytes'):
        assert gib(finding[term]) in message, term
    # The spare memory, budget_bytes - required_bytes.
    assert 'leaves {0} spare'.format(gib(
        finding['budget_bytes'] - finding['required_bytes'])) in message
    # The context, the KV cache of one token and where that number is from.
    assert '32768 tokens of context at 25600 bytes per token' in message
    assert 'measured' in message
    assert '95%' in message
    assert 'The margin is thin' not in message


def test_the_message_of_a_finding_that_does_not_fit_says_by_how_much():
    (finding,) = first_target(target_gpu_memory_mib=16384)['findings']
    message = finding['message']

    assert 'x86_64_nvidia: the model does not fit a GPU of 16384 MiB' in (
        message)
    for term in ('required_bytes', 'gpu_weights_bytes', 'mmproj_bytes',
                 'kv_bytes', 'overhead_bytes', 'budget_bytes',
                 'host_required_bytes'):
        assert gib(finding[term]) in message, term
    assert 'is {0} less than the model needs'.format(gib(
        finding['required_bytes'] - finding['budget_bytes'])) in message


def test_the_estimate_names_the_files_whose_headers_were_read():
    paths = ['model-00001-of-00002.gguf', 'model-00002-of-00002.gguf']

    result = fit.evaluate_llamacpp_fit(
        FIRST_TARGET_CONFIGURATION, FIRST_TARGET_SUMMARY, files=paths)

    assert result['status'] == 'passed'
    for path in paths:
        assert path in result['estimate']['detail']


def test_the_estimate_says_why_no_header_was_read():
    result = fit.evaluate_llamacpp_fit(
        FIRST_TARGET_CONFIGURATION, None, files=[],
        reason='model.gguf: two tensors share the offset 64')

    assert result['status'] == 'unverified'
    assert result['estimate']['total_bytes'] is None
    assert 'two tensors share the offset 64' in result['estimate']['detail']
    assert 'two tensors share the offset 64' in result['message']


# --- a thin margin -----------------------------------------------------------


def summary_with_spare(spare):
    """A summary whose requirement, with the first target's settings,
    leaves ``spare`` bytes of the budget of a 32768 MiB GPU."""
    budget = int(32768 * MIB * 0.95)
    return {
        'architecture': 'qwen4exp',
        'gpu_weights_bytes': budget - 25600 * 32768 - 1536 * MIB - spare,
        'host_resident_bytes': 0, 'host_resident_small_bytes': 0,
        'kv_bytes_per_token': 25600, 'kv_source': 'measured',
    }


@pytest.mark.parametrize('spare, status, warnings', [
    (GIB, 'passed', []),
    (GIB - 1, 'passed', ['thin_margin']),
    (0, 'passed', ['thin_margin']),
    (-1, 'warnings', []),
])
def test_a_thin_margin_gives_passed_with_the_warning(spare, status, warnings):
    result = fit.evaluate_llamacpp_fit(
        FIRST_TARGET_CONFIGURATION, summary_with_spare(spare))

    assert result['status'] == status
    (finding,) = result['findings']
    assert finding['budget_bytes'] - finding['required_bytes'] == spare
    assert finding['fits'] == (spare >= 0)
    assert finding['warnings'] == warnings
    # The message says so, and only then.
    assert ('The margin is thin' in finding['message']) == bool(warnings)


# --- unverified --------------------------------------------------------------


def assert_unverified(result, total_bytes):
    assert result['status'] == 'unverified'
    assert result['findings'] == []
    assert result['estimate']['total_bytes'] == total_bytes
    assert result['estimate']['method'] == 'gguf-headers'
    assert result['message'].startswith(
        'The fit of the model could not be verified: ')


@pytest.mark.parametrize('settings', [
    configuration(target_gpu_memory_mib=None),
    {key: value for key, value in FIRST_TARGET_CONFIGURATION.items()
     if key != 'target_gpu_memory_mib'},
], ids=['null', 'absent'])
def test_no_target_memory_gives_unverified_with_the_requirement(settings):
    result = fit.evaluate_llamacpp_fit(settings, FIRST_TARGET_SUMMARY)

    assert_unverified(result, FIRST_TARGET_REQUIRED_BYTES)
    assert 'target_gpu_memory_mib is not set' in result['message']
    # The requirement is known, and stated with its terms.
    assert 'The model needs {0} of GPU memory'.format(
        gib(FIRST_TARGET_REQUIRED_BYTES)) in result['message']
    assert gib(20826250281) in result['message']


def test_an_unreadable_header_gives_unverified():
    header = fit.parse_gguf_header(
        MemorySource(b'not a GGUF file, whatever its name says'))
    assert header is None
    summary = fit.summarize_model_files([header])
    assert summary is None

    result = fit.evaluate_llamacpp_fit(FIRST_TARGET_CONFIGURATION, summary)

    assert_unverified(result, None)
    assert 'have not been read' in result['message']
    # The one place where the headers are read again.
    assert 'saving the engine configuration reads them again' in (
        result['message'])
    assert result['estimate']['detail'].startswith('No GGUF header was read')


QWEN = [('general.architecture', 'qwen4exp'),
        ('qwen4exp.context_length', 1048576)]


def source_with_tensor_infos(infos, data_bytes=4096, alignment=32):
    """A file of ``data_bytes`` of tensor data whose header holds exactly
    these tensor infos: ``(name, offset)`` each."""
    header = gguf_header(
        QWEN, [(name, (1,), 0, offset) for name, offset in infos])
    data_start = -(-len(header) // alignment) * alignment
    return MemorySource(header, data_start + data_bytes)


def test_consistent_offsets_give_each_tensor_the_distance_to_the_next():
    header = fit.parse_gguf_header(source_with_tensor_infos(
        [('b', 64), ('c', 1024), ('a', 0)]))

    assert [(tensor.name, tensor.size) for tensor in header.tensors] == [
        ('b', 960), ('c', 4096 - 1024), ('a', 64)]


@pytest.mark.parametrize('infos', [
    [('a', 0), ('b', 64), ('c', 64)],
    [('a', 0), ('b', 48)],
    [('a', 0), ('b', 4096)],
    [('a', 0), ('b', 2 ** 40)],
], ids=['two tensors share an offset',
        'an offset is not a multiple of the alignment',
        'an offset is the end of the file',
        'an offset lies beyond the file'])
def test_inconsistent_offsets_give_unverified(infos):
    header = fit.parse_gguf_header(source_with_tensor_infos(infos))
    assert header is None
    summary = fit.summarize_model_files([header])
    assert summary is None

    assert_unverified(
        fit.evaluate_llamacpp_fit(FIRST_TARGET_CONFIGURATION, summary), None)


LLAMA = [
    ('general.architecture', 'llama'),
    ('llama.context_length', 131072),
    ('llama.block_count', 32),
    ('llama.embedding_length', 4096),
    ('llama.attention.head_count', 32),
    ('llama.attention.head_count_kv', 8),
]
TENSORS = [('token_embd.weight', 512), ('blk.0.attn_q.weight', 1024),
           ('output.weight', 77)]


def summary_of(metadata, tensors=TENSORS, **layout):
    return fit.summarize_model_files(
        [fit.parse_gguf_header(source_of(gguf_file(
            metadata, tensors, **layout)))])


@pytest.mark.parametrize('missing', [
    'llama.block_count', 'llama.attention.head_count_kv',
    'llama.embedding_length', 'llama.attention.head_count'])
def test_a_missing_kv_input_gives_unverified(missing):
    summary = summary_of([entry for entry in LLAMA if entry[0] != missing])

    assert summary['architecture'] == 'llama'
    assert 'kv_bytes_per_token' not in summary
    assert 'kv_source' not in summary
    result = fit.evaluate_llamacpp_fit(FIRST_TARGET_CONFIGURATION, summary)
    assert_unverified(result, None)
    assert 'kv_bytes_per_token' in result['message']


@pytest.mark.parametrize('settings, summary', [
    (None, None),
    ('text', 7),
    ([], ()),
    ({}, {}),
    (FIRST_TARGET_CONFIGURATION, {'gpu_weights_bytes': 'heavy'}),
    ({'ctx_size': True, 'cache_ram_mib': -1, 'target_gpu_memory_mib': 1.5},
     {'gpu_weights_bytes': -5, 'kv_bytes_per_token': None,
      'host_resident_small_bytes': [1]}),
])
def test_a_value_of_the_wrong_kind_counts_as_absent_and_nothing_raises(
        settings, summary):
    assert_unverified(fit.evaluate_llamacpp_fit(settings, summary), None)


@pytest.mark.parametrize('absent', ['ctx_size', 'cache_ram_mib'])
def test_a_setting_that_the_requirements_need_and_is_absent_gives_unverified(
        absent):
    settings = {key: value for key, value in
                FIRST_TARGET_CONFIGURATION.items() if key != absent}

    result = fit.evaluate_llamacpp_fit(settings, FIRST_TARGET_SUMMARY)

    # Without the context there is no GPU requirement. Without the prompt
    # cache there is one, and no host requirement.
    assert_unverified(result, None if absent == 'ctx_size'
                      else FIRST_TARGET_REQUIRED_BYTES)
    assert absent in result['message']


def test_a_value_of_zero_is_a_value():
    summary = {
        'architecture': 'llama', 'gpu_weights_bytes': 0,
        'host_resident_bytes': 0, 'host_resident_small_bytes': 0,
        'kv_bytes_per_token': 0, 'kv_source': 'upper-bound'}

    result = fit.evaluate_llamacpp_fit(configuration(cache_ram_mib=0), summary)

    assert result['status'] == 'passed'
    (finding,) = result['findings']
    assert finding['required_bytes'] == 1536 * MIB
    # A model without a projector has no such term.
    assert finding['mmproj_bytes'] == 0
    assert finding['kv_bytes'] == 0
    assert finding['host_required_bytes'] == 2 * GIB + 2 * GIB
    assert finding['kv_source'] == 'upper-bound'
    assert 'upper bound' in finding['message']


def test_the_numbers_of_a_stored_record_may_be_decimals():
    def as_stored(mapping):
        return {
            key: Decimal(value) if type(value) is int else value
            for key, value in mapping.items()}

    assert fit.evaluate_llamacpp_fit(
        as_stored(FIRST_TARGET_CONFIGURATION),
        as_stored(FIRST_TARGET_SUMMARY)) == first_target()


def test_a_summary_that_does_not_name_its_kv_source_is_read_against_the_table():
    summary = {key: value for key, value in FIRST_TARGET_SUMMARY.items()
               if key != 'kv_source'}

    (measured,) = fit.evaluate_llamacpp_fit(
        FIRST_TARGET_CONFIGURATION, summary)['findings']
    (bound,) = fit.evaluate_llamacpp_fit(
        FIRST_TARGET_CONFIGURATION,
        dict(summary, kv_bytes_per_token=4096))['findings']

    assert measured['kv_source'] == 'measured'
    assert bound['kv_source'] == 'upper-bound'


# --- the header reader -------------------------------------------------------


def test_a_header_gives_its_version_its_alignment_and_its_tensors():
    model_file = gguf_file(
        QWEN,
        [('token_embd.weight', 64, (2, 16), 1),
         ('blk.0.attn_q.weight', 128, (8, 8), 12),
         ('output.weight', 100, (100,), 30)],
        order=[2, 0, 1])

    header = fit.parse_gguf_header(source_of(model_file))

    assert header.version == 3
    assert header.alignment == 32
    assert header.data_start == model_file.data_start
    assert header.data_start % 32 == 0
    assert header.file_size == model_file.size
    assert header.metadata == {
        'general.architecture': 'qwen4exp',
        'qwen4exp.context_length': 1048576}
    # In the order of the file, each with the size its offset gives it. No
    # table of tensor types is needed: type 30 is sized like any other.
    assert header.tensors == (
        fit.GgufTensor('output.weight', (100,), 30, 192, 100),
        fit.GgufTensor('token_embd.weight', (2, 16), 1, 0, 64),
        fit.GgufTensor('blk.0.attn_q.weight', (8, 8), 12, 64, 128))
    assert header.tensor_data_bytes == 64 + 128 + 100


@pytest.mark.parametrize('version', [2, 3])
def test_versions_2_and_3_are_read(version):
    header = fit.parse_gguf_header(source_of(gguf_file(
        QWEN, TENSORS, version=version)))

    assert header.version == version
    assert len(header.tensors) == 3


@pytest.mark.parametrize('version', [0, 1, 4, 0x03000000])
def test_another_version_gives_nothing(version):
    assert fit.parse_gguf_header(source_of(gguf_file(
        QWEN, TENSORS, version=version))) is None


def test_a_big_endian_file_gives_nothing():
    header = b'GGUF' + struct.pack('>IQQ', 3, 0, 0)

    assert fit.parse_gguf_header(MemorySource(header)) is None
    # The same bytes in little-endian order are a header.
    assert fit.parse_gguf_header(MemorySource(
        b'GGUF' + struct.pack('<IQQ', 3, 0, 0))) is not None


@pytest.mark.parametrize('data', [
    b'', b'GGU', gguf_header(QWEN, [], magic=b'GGML'),
    gguf_header(QWEN, [], magic=b'gguf')])
def test_another_magic_gives_nothing(data):
    assert fit.parse_gguf_header(MemorySource(data)) is None


def test_a_header_that_is_cut_short_gives_nothing():
    model_file = gguf_file(LLAMA, TENSORS)
    header = model_file.header

    for cut in range(len(header)):
        # The file ends early, and the answer to a read ends early.
        assert fit.parse_gguf_header(MemorySource(header[:cut])) is None, cut
        assert fit.parse_gguf_header(
            MemorySource(header[:cut], model_file.size)) is None, cut
    assert fit.parse_gguf_header(
        MemorySource(header, model_file.size)) is not None


def test_metadata_of_every_kind_is_passed_over():
    metadata = [
        ('other.uint8', Typed(0, 7)), ('other.int8', Typed(1, -7)),
        ('other.uint16', Typed(2, 700)), ('other.int16', Typed(3, -700)),
        ('other.uint32', Typed(4, 70000)), ('other.int32', Typed(5, -70000)),
        ('other.float32', Typed(6, 0.5)), ('other.bool', Typed(7, True)),
        ('other.uint64', Typed(10, 2 ** 40)),
        ('other.int64', Typed(11, -2 ** 40)),
        ('other.float64', Typed(12, 0.25)),
        ('other.string', 'text'), ('other.empty', ''),
        ('tokenizer.ggml.tokens', Array(STRING, ['<s>', '', 'hello'])),
        ('tokenizer.ggml.scores', Array(FLOAT32, [0.0, 1.5])),
        ('tokenizer.ggml.token_type', Array(INT32, [1, 2, 3])),
        ('other.empty_array', Array(UINT32, [])),
        ('k' * 300, 'a key longer than any that is kept'),
        ('general.architecture', 'llama'),
        ('llama.block_count', 4),
    ]

    header = fit.parse_gguf_header(source_of(gguf_file(metadata, TENSORS)))

    assert header.metadata == {
        'general.architecture': 'llama', 'llama.block_count': 4}
    # What follows the metadata is read at the right place.
    assert [tensor.name for tensor in header.tensors] == [
        name for name, _size in TENSORS]


def test_a_kept_key_whose_value_is_of_another_kind_is_not_kept():
    metadata = [
        ('general.architecture', 'llama'),
        ('llama.block_count', 'four'),
        ('llama.attention.head_count_kv', Array(UINT32, [8, 8])),
        ('llama.embedding_length', 4096.0),
        ('llama.context_length', Typed(UINT64, 2 ** 40)),
        ('llama.attention.head_count', Typed(INT32, -1)),
        ('llama.attention.key_length', True),
    ]

    header = fit.parse_gguf_header(source_of(gguf_file(metadata, TENSORS)))

    assert header.metadata == {'general.architecture': 'llama'}


@pytest.mark.parametrize('alignment', [1, 8, 32, 64, 4096])
def test_the_tensor_data_starts_at_the_next_multiple_of_the_alignment(
        alignment):
    model_file = gguf_file(
        QWEN, [('a', 3 * alignment), ('b', 5)], alignment=alignment,
        write_alignment=True)

    header = fit.parse_gguf_header(source_of(model_file))

    assert header.alignment == alignment
    assert header.data_start == (
        -(-len(model_file.header) // alignment) * alignment)
    assert header.tensor_data_bytes == 3 * alignment + 5


def test_the_alignment_is_32_when_the_header_does_not_name_one():
    model_file = gguf_file(QWEN, TENSORS)
    assert b'general.alignment' not in model_file.header

    assert fit.parse_gguf_header(source_of(model_file)).alignment == 32


@pytest.mark.parametrize('alignment', [Typed(UINT32, 0), 'thirty-two', 32.0])
def test_an_alignment_that_is_not_a_positive_integer_gives_nothing(alignment):
    header = gguf_header(
        QWEN + [('general.alignment', alignment)], [('a', (1,), 0, 0)])

    assert fit.parse_gguf_header(MemorySource(header, 4096)) is None


def test_a_file_with_no_tensor_is_consistent_and_adds_nothing():
    metadata_shard = fit.parse_gguf_header(source_of(gguf_file(QWEN, [])))
    data_shard = fit.parse_gguf_header(source_of(gguf_file(
        [], [('blk.0.attn_q.weight', 320)])))

    assert metadata_shard is not None
    assert metadata_shard.tensors == ()
    assert metadata_shard.tensor_data_bytes == 0
    assert fit.summarize_model_files([metadata_shard, data_shard]) == {
        'architecture': 'qwen4exp', 'trained_context': 1048576,
        'gpu_weights_bytes': 320, 'host_resident_bytes': 0,
        'host_resident_small_bytes': 0,
        'kv_bytes_per_token': 25600, 'kv_source': 'measured'}


def entry(key, value_type, encoded_value):
    """One metadata entry with the bytes of its value written by hand."""
    return gguf_string(key) + struct.pack('<I', value_type) + encoded_value


def header_of(entries, tensor_count=0):
    return (b'GGUF' + struct.pack('<IQQ', 3, tensor_count, len(entries))
            + b''.join(entries))


@pytest.mark.parametrize('data', [
    gguf_header(QWEN, [], metadata_count=2 ** 64 - 1),
    gguf_header(QWEN, [], metadata_count=3),
    gguf_header(QWEN, [], tensor_count=2 ** 64 - 1),
    gguf_header(QWEN, [], tensor_count=1),
    b'GGUF' + struct.pack('<IQQ', 3, 0, 1) + struct.pack('<Q', 2 ** 63)
    + b'\0' * 16,
    header_of([entry('k', STRING, struct.pack('<Q', 10 ** 9))]),
    header_of([entry('k', ARRAY, struct.pack('<IQ', UINT64, 2 ** 61))]),
    header_of([entry('k', ARRAY, struct.pack('<IQ', STRING, 2 ** 61))]),
    header_of([entry('k', ARRAY, struct.pack('<IQ', STRING, 2)
                     + gguf_string('one'))]),
    gguf_header(QWEN, [('a', (2 ** 31,) * 4, 0, 0)])[:-40],
], ids=['metadata count of 2**64 - 1', 'more metadata claimed than held',
        'tensor count of 2**64 - 1', 'more tensors claimed than held',
        'key length past the file', 'string length past the file',
        'array past the file', 'array of strings past the file',
        'array of strings cut short', 'tensor info cut short'])
def test_a_count_or_a_length_that_passes_the_file_gives_nothing(data):
    assert fit.parse_gguf_header(MemorySource(data)) is None
    # Nor does a larger file help: the bytes are not there.
    assert fit.parse_gguf_header(MemorySource(data, 2 ** 40)) is None


@pytest.mark.parametrize('data', [
    header_of([entry('k', 13, b'\0' * 8)]),
    header_of([entry('k', ARRAY, struct.pack('<IQ', 13, 1) + b'\0' * 8)]),
    header_of([entry('k', ARRAY, struct.pack('<IQ', ARRAY, 1)
                     + struct.pack('<IQ', UINT8, 1) + b'\0')]),
], ids=['a value type', 'an element type', 'an array of arrays'])
def test_a_value_type_that_is_not_known_gives_nothing(data):
    assert fit.parse_gguf_header(MemorySource(data)) is None


def header_with_filler(filler_bytes):
    """A header whose one metadata value is a string of ``filler_bytes``,
    followed by one tensor info."""
    head = (b'GGUF' + struct.pack('<IQQ', 3, 1, 1) + gguf_string('filler')
            + struct.pack('<IQ', STRING, filler_bytes))
    tensor_info = (gguf_string('blk.0.attn_q.weight')
                   + struct.pack('<IQIQ', 1, 1, 0, 0))
    return b''.join([head, bytes(filler_bytes), tensor_info])


def test_a_header_that_does_not_end_in_the_first_64_mib_gives_nothing():
    fixed = len(header_with_filler(0))

    inside = header_with_filler(64 * MIB - fixed)
    assert len(inside) == 64 * MIB
    header = fit.parse_gguf_header(MemorySource(inside, 65 * MIB))
    assert header is not None
    assert header.data_start == 64 * MIB
    assert header.tensors[0].size == 1 * MIB
    del inside

    outside = header_with_filler(64 * MIB - fixed + 1)
    assert fit.parse_gguf_header(MemorySource(outside, 65 * MIB)) is None


# --- the summary -------------------------------------------------------------


def test_the_input_tables_stay_on_the_host_and_small_ones_are_at_most_4_gib():
    summary = summary_of(QWEN, [
        ('token_embd.weight', 4 * GIB),
        ('per_layer_token_embd.weight', 4 * GIB + 32),
        ('token_embd_norm.weight', 64),
        ('blk.0.attn_q.weight', 1024),
        ('output.weight', 77)])

    assert summary == {
        'architecture': 'qwen4exp', 'trained_context': 1048576,
        'gpu_weights_bytes': 64 + 1024 + 77,
        'host_resident_bytes': 4 * GIB + 4 * GIB + 32,
        'host_resident_small_bytes': 4 * GIB,
        'kv_bytes_per_token': 25600, 'kv_source': 'measured'}


def test_a_summary_holds_the_keys_of_the_sizing_object_in_its_order():
    header = fit.parse_gguf_header(source_of(gguf_file(QWEN, TENSORS)))

    summary = fit.summarize_model_files([header], mmproj_bytes=614194208)

    assert list(summary) == [
        'architecture', 'trained_context', 'gpu_weights_bytes',
        'host_resident_bytes', 'host_resident_small_bytes', 'mmproj_bytes',
        'kv_bytes_per_token', 'kv_source']
    # The projector's term is the size of its file.
    assert summary['mmproj_bytes'] == 614194208
    assert 'mmproj_bytes' not in fit.summarize_model_files([header])


def test_an_architecture_without_a_measured_value_gets_the_bound_of_its_metadata():
    # The two lengths default to embedding_length / head_count, 128 here.
    assert summary_of(LLAMA) == {
        'architecture': 'llama', 'trained_context': 131072,
        'gpu_weights_bytes': 1024 + 77, 'host_resident_bytes': 512,
        'host_resident_small_bytes': 512,
        'kv_bytes_per_token': 32 * 8 * (128 + 128) * 2,
        'kv_source': 'upper-bound'}

    with_lengths = summary_of(LLAMA + [
        ('llama.attention.key_length', 64),
        ('llama.attention.value_length', 96)])
    assert with_lengths['kv_bytes_per_token'] == 32 * 8 * (64 + 96) * 2
    assert with_lengths['kv_source'] == 'upper-bound'

    # With both lengths the two inputs of their default are not needed.
    without_default = summary_of([
        ('general.architecture', 'llama'), ('llama.block_count', 32),
        ('llama.attention.head_count_kv', 8),
        ('llama.attention.key_length', 64),
        ('llama.attention.value_length', 96)])
    assert without_default['kv_bytes_per_token'] == 32 * 8 * (64 + 96) * 2


def test_the_measured_value_of_an_architecture_needs_no_metadata():
    summary = summary_of([('general.architecture', 'qwen4exp')])

    assert summary['kv_bytes_per_token'] == 25600
    assert summary['kv_source'] == 'measured'
    assert 'trained_context' not in summary


def test_a_kv_input_that_is_not_an_integer_leaves_the_kv_term_unknown():
    metadata = [entry for entry in LLAMA
                if entry[0] != 'llama.attention.head_count_kv']
    metadata.append(('llama.attention.head_count_kv', Array(UINT32, [8] * 32)))

    summary = summary_of(metadata)

    assert 'kv_bytes_per_token' not in summary
    assert 'kv_source' not in summary


def test_a_model_that_names_no_architecture_has_no_kv_term():
    summary = summary_of([('llama.block_count', 32)])

    assert summary == {
        'gpu_weights_bytes': 1024 + 77, 'host_resident_bytes': 512,
        'host_resident_small_bytes': 512}


def test_the_tensors_of_all_shards_are_added():
    shards = [
        gguf_file([], [('blk.0.attn_q.weight', 320)]),
        gguf_file(LLAMA, []),
        gguf_file(QWEN, [('token_embd.weight', 64),
                         ('blk.1.attn_q.weight', 100)]),
    ]

    summary = fit.summarize_model_files(
        [fit.parse_gguf_header(source_of(shard)) for shard in shards])

    assert summary['gpu_weights_bytes'] == 320 + 100
    assert summary['host_resident_bytes'] == 64
    assert summary['host_resident_small_bytes'] == 64
    # The architecture is the one of the first shard that names one.
    assert summary['architecture'] == 'llama'
    assert summary['trained_context'] == 131072


def test_there_is_no_summary_without_the_header_of_every_shard():
    header = fit.parse_gguf_header(source_of(gguf_file(QWEN, TENSORS)))

    assert fit.summarize_model_files([header]) is not None
    assert fit.summarize_model_files([]) is None
    assert fit.summarize_model_files([header, None]) is None
    assert fit.summarize_model_files(['not a header']) is None
    assert fit.summarize_model_files(None) is None
    assert fit.summarize_model_files([header], mmproj_bytes='large') is None


# --- reading a file in ranges ------------------------------------------------

REPO = 'example/model-GGUF'
COMMIT = 'c' * 40
URL = 'https://huggingface.co/example/model-GGUF/resolve/' + COMMIT + (
    '/model.gguf')


def test_a_file_is_read_in_blocks_of_4_mib_that_are_kept():
    hub = FakeHub()
    hub.add(URL, b'0123456789', 9 * MIB + 5)
    source = fit.RangeSource(URL, 9 * MIB + 5, hub.fetch_range)

    assert source.read(0, 10) == b'0123456789'
    assert source.read(2, 3) == b'234'
    assert hub.calls == [(URL, 0, 4 * MIB - 1)]

    # Across two blocks: the first is kept, the second is fetched.
    assert len(source.read(4 * MIB - 2, 4)) == 4
    assert hub.calls[1:] == [(URL, 4 * MIB, 8 * MIB - 1)]

    # The last block ends where the file ends, and so does a read.
    assert len(source.read(9 * MIB, 100)) == 5
    assert hub.calls[2:] == [(URL, 8 * MIB, 9 * MIB + 4)]
    assert source.read(9 * MIB + 5, 100) == b''
    assert len(hub.calls) == 3


def test_no_block_is_fetched_after_the_one_in_which_the_header_ends():
    fixed = len(header_with_filler(0))
    hub = FakeHub()
    # The header ends eight bytes before the second block starts.
    hub.add(URL, header_with_filler(4 * MIB - 8 - fixed), 100 * MIB)

    header = fit.parse_gguf_header(
        fit.RangeSource(URL, 100 * MIB, hub.fetch_range))

    assert header is not None
    assert header.data_start == 4 * MIB
    assert hub.calls == [(URL, 0, 4 * MIB - 1)]

    # A header that ends eight bytes into the second block needs it.
    hub = FakeHub()
    hub.add(URL, header_with_filler(4 * MIB + 8 - fixed), 100 * MIB)

    assert fit.parse_gguf_header(
        fit.RangeSource(URL, 100 * MIB, hub.fetch_range)) is not None
    assert hub.calls == [(URL, 0, 4 * MIB - 1), (URL, 4 * MIB, 8 * MIB - 1)]


def test_nothing_is_read_past_the_first_64_mib_of_a_file():
    hub = FakeHub()
    hub.add(URL, b'', 100 * MIB)
    source = fit.RangeSource(URL, 100 * MIB, hub.fetch_range)

    assert len(source.read(64 * MIB - 10, 100)) == 10
    assert hub.calls == [(URL, 60 * MIB, 64 * MIB - 1)]
    assert source.read(64 * MIB, 10) == b''
    assert len(hub.calls) == 1


def tensor_infos(count):
    """``count`` tensor infos of 24 bytes, the fewest one takes: no name,
    no dimension, type 0, and the offsets 0, 32, 64, ..."""
    return b''.join(struct.pack('<QIIQ', 0, 0, 0, 32 * index)
                    for index in range(count))


def counted_header(count, infos):
    return b'GGUF' + struct.pack('<IQQ', 3, count, 0) + infos


def test_a_header_of_more_tensors_than_the_limit_is_read_no_further():
    count = fit.MAX_TENSOR_COUNT + 1
    data = counted_header(count, tensor_infos(count))
    source = MemorySource(data, len(data) + 32 * count)
    with pytest.raises(fit.GgufHeaderError, match=(
            'the header names 65537 tensors; a header of more than 65536 '
            'tensors is not read')):
        fit._read_header(source)
    # One read: the first window, which holds the two counts.
    assert len(source.reads) == 1
    assert fit.parse_gguf_header(
        MemorySource(data, len(data) + 32 * count)) is None


def test_a_header_of_as_many_tensors_as_the_limit_is_read():
    count = fit.MAX_TENSOR_COUNT
    data = counted_header(count, tensor_infos(count))
    data_start = -(-len(data) // 32) * 32
    header = fit.parse_gguf_header(
        MemorySource(data, data_start + 32 * count))
    assert header is not None
    assert len(header.tensors) == count
    assert {tensor.size for tensor in header.tensors} == {32}


def test_a_64_mib_header_of_tensor_infos_is_refused_quickly_and_small():
    # 2,796,199 tensor infos of 24 bytes fill the 64 MiB cap. Read in
    # full, such a header takes about 15 s and hundreds of MiB more memory.
    count = 2796199
    data = counted_header(count, bytes(24 * count))
    assert len(data) <= 64 * MIB
    source = MemorySource(data, len(data) + 32 * count)
    tracemalloc.start()
    try:
        started = time.perf_counter()
        header = fit.parse_gguf_header(source)
        seconds = time.perf_counter() - started
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert header is None
    assert len(source.reads) == 1
    assert seconds < 1.0
    assert peak < 4 * MIB


def test_a_header_of_too_many_tensors_is_reported_as_the_other_refusals():
    count = fit.MAX_TENSOR_COUNT + 1
    data = counted_header(count, tensor_infos(count))
    size = len(data) + 32 * count          # 3,670,096 bytes, under one block
    hub = FakeHub()
    hub.add(URL, data, size)
    model_source = {'huggingface_repo': REPO, 'revision': COMMIT, 'files': [
        {'role': 'model', 'path': 'model.gguf', 'size': size}]}
    summary, files, reason = fit.read_gguf_summary(
        model_source, hub.fetch_range)
    assert summary is None and files == []
    assert reason == ('model.gguf: the header names 65537 tensors; a header '
                      'of more than 65536 tensors is not read')
    # One fetch: the first block, which here ends at the file's end.
    assert hub.calls == [(URL, 0, min(size, 4 * MIB) - 1)]
    result = fit.evaluate_llamacpp_fit(
        FIRST_TARGET_CONFIGURATION, summary, files=files, reason=reason)
    assert_unverified(result, None)
    assert result['estimate']['detail'] == 'No GGUF header was read: ' + reason


def test_a_range_that_is_answered_with_other_bytes_gives_nothing():
    model_file = gguf_file(QWEN, TENSORS)

    def short(url, start, end):
        return model_file.header[:10]

    def not_bytes(url, start, end):
        return model_file.header.decode('latin-1')

    for fetch_range in (short, not_bytes):
        assert fit.parse_gguf_header(
            fit.RangeSource(URL, model_file.size, fetch_range)) is None


def test_a_fetch_that_fails_gives_nothing_and_does_not_raise():
    def fetch_range(url, start, end):
        raise OSError('no route')

    assert fit.parse_gguf_header(
        fit.RangeSource(URL, 4096, fetch_range)) is None


def test_nothing_is_fetched_once_the_deadline_has_passed():
    model_file = gguf_file(QWEN, TENSORS)
    hub = FakeHub()
    hub.add(URL, model_file)

    late = fit.RangeSource(URL, model_file.size, hub.fetch_range,
                           deadline=time.monotonic() - 1)
    assert fit.parse_gguf_header(late) is None
    assert hub.calls == []

    in_time = fit.RangeSource(URL, model_file.size, hub.fetch_range,
                              deadline=time.monotonic() + 60)
    assert fit.parse_gguf_header(in_time) is not None
    assert len(hub.calls) == 1


# --- the summary of a registered model ---------------------------------------

SHARDS = {
    'model-00001-of-00003.gguf': gguf_file(QWEN, []),
    'model-00002-of-00003.gguf': gguf_file(
        [], [('token_embd.weight', 512), ('blk.0.attn_q.weight', 1024)]),
    'model-00003-of-00003.gguf': gguf_file(
        [], [('per_layer_token_embd.weight', 5 * GIB), ('output.weight', 77)]),
}
PROJECTOR = {'role': 'mmproj', 'path': 'mmproj-model.gguf', 'size': 4321,
             'sha256': 'b' * 64}
SHARDS_SUMMARY = {
    'architecture': 'qwen4exp', 'trained_context': 1048576,
    'gpu_weights_bytes': 1024 + 77, 'host_resident_bytes': 512 + 5 * GIB,
    'host_resident_small_bytes': 512, 'mmproj_bytes': 4321,
    'kv_bytes_per_token': 25600, 'kv_source': 'measured'}


def hub_with(files):
    hub = FakeHub()
    for path, model_file in files.items():
        hub.add(fit.resolve_url(REPO, COMMIT, path), model_file)
    return hub


def model_source(files=SHARDS, projector=PROJECTOR):
    """The stored source of a record: the model files in shard order, then
    the projector."""
    entries = [
        {'role': 'model', 'path': path, 'size': model_file.size,
         'sha256': 'a' * 64}
        for path, model_file in files.items()]
    if projector is not None:
        entries.append(projector)
    return {'huggingface_repo': REPO, 'requested_revision': 'main',
            'revision': COMMIT, 'files': entries}


def test_a_file_is_read_at_the_commit_of_its_repository():
    assert fit.resolve_url(REPO, COMMIT, 'model.gguf') == URL
    assert fit.resolve_url(REPO, COMMIT, 'sub dir/a#b?.gguf') == (
        'https://huggingface.co/example/model-GGUF/resolve/' + COMMIT
        + '/sub%20dir/a%23b%3F.gguf')


def test_the_summary_of_a_registered_model_is_read_from_its_model_files():
    # The projector is not held: a fetch of it would fail.
    hub = hub_with(SHARDS)

    summary, files, reason = fit.read_gguf_summary(
        model_source(), fetch_range=hub.fetch_range)

    assert summary == SHARDS_SUMMARY
    assert files == list(SHARDS)
    assert reason is None
    # One block of each model file, each from its own URL at the commit.
    assert [url for url, _start, _end in hub.calls] == [
        'https://huggingface.co/example/model-GGUF/resolve/' + COMMIT + '/'
        + path for path in SHARDS]

    result = fit.evaluate_llamacpp_fit(
        FIRST_TARGET_CONFIGURATION, summary, files=files)
    assert result['status'] == 'passed'
    for path in SHARDS:
        assert path in result['estimate']['detail']


def test_one_shard_that_cannot_be_fetched_gives_no_summary_and_the_reason():
    held = {path: model_file for path, model_file in SHARDS.items()
            if path != 'model-00002-of-00003.gguf'}
    hub = hub_with(held)

    summary, files, reason = fit.read_gguf_summary(
        model_source(), fetch_range=hub.fetch_range)

    assert summary is None
    assert files == ['model-00001-of-00003.gguf']
    assert 'model-00002-of-00003.gguf could not be fetched' in reason
    # The shard after it is not asked for.
    assert len(hub.calls) == 2

    result = fit.evaluate_llamacpp_fit(
        FIRST_TARGET_CONFIGURATION, summary, files=files, reason=reason)
    assert_unverified(result, None)
    assert 'model-00002-of-00003.gguf could not be fetched' in (
        result['estimate']['detail'])
    assert 'model-00001-of-00003.gguf' in result['estimate']['detail']


def test_one_shard_that_is_not_consistent_gives_no_summary_and_the_reason():
    broken = gguf_header([], [('a', (1,), 0, 0), ('b', (1,), 0, 0)])
    hub = hub_with(SHARDS)
    hub.add(fit.resolve_url(REPO, COMMIT, 'model-00003-of-00003.gguf'),
            broken, 4096)
    source = model_source()
    source['files'][2]['size'] = 4096

    summary, files, reason = fit.read_gguf_summary(
        source, fetch_range=hub.fetch_range)

    assert summary is None
    assert files == list(SHARDS)[:2]
    assert reason == (
        'model-00003-of-00003.gguf: two tensors share the offset 0')


def test_no_header_is_read_once_the_deadline_has_passed():
    hub = hub_with(SHARDS)

    summary, files, reason = fit.read_gguf_summary(
        model_source(), fetch_range=hub.fetch_range,
        deadline=time.monotonic() - 1)

    assert summary is None
    assert files == []
    assert 'the time for reading the GGUF headers ran out' in reason
    assert hub.calls == []


@pytest.mark.parametrize('source', [
    None, 'text', {}, {'huggingface_repo': REPO},
    {'huggingface_repo': REPO, 'revision': COMMIT, 'files': []},
    {'huggingface_repo': REPO, 'revision': COMMIT, 'files': [PROJECTOR]},
    {'huggingface_repo': REPO, 'revision': COMMIT,
     'files': [{'role': 'model', 'path': 'model.gguf'}]},
    {'huggingface_repo': REPO, 'revision': COMMIT,
     'files': [{'role': 'model', 'path': 'model.gguf', 'size': 4096},
               {'role': 'mmproj', 'path': 'mmproj.gguf', 'size': 'large'}]},
])
def test_a_source_that_is_not_complete_gives_no_summary_and_does_not_raise(
        source):
    hub = FakeHub()

    summary, files, reason = fit.read_gguf_summary(
        source, fetch_range=hub.fetch_range)

    assert summary is None
    assert files == []
    assert isinstance(reason, str) and reason
    # Nothing is fetched for such a source.
    assert hub.calls == []


def test_the_sizes_of_a_stored_source_may_be_decimals(monkeypatch):
    hub = hub_with(SHARDS)
    source = model_source()
    for stored in source['files']:
        stored['size'] = Decimal(stored['size'])
    # With no fetch_range given, the module's own is used.
    monkeypatch.setattr(fit, 'default_fetch_range', hub.fetch_range)

    summary, files, reason = fit.read_gguf_summary(source)

    assert summary == SHARDS_SUMMARY
    assert files == list(SHARDS)
    assert reason is None


# --- a range request ---------------------------------------------------------


class Response:
    def __init__(self, status, body):
        self.status = status
        self.body = body
        self.read_amounts = []

    def read(self, amount=None):
        self.read_amounts.append(amount)
        return self.body if amount is None else self.body[:amount]

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        return False


class Opener:
    def __init__(self, response):
        self.response = response
        self.opened = []

    def open(self, request, timeout=None):
        self.opened.append((request, timeout))
        return self.response


def patch_opener(monkeypatch, response):
    """Replace the opener that a range request is sent with."""
    opener = Opener(response)
    handlers = []

    def build_opener(*given):
        handlers.extend(given)
        return opener

    monkeypatch.setattr(urllib.request, 'build_opener', build_opener)
    return opener, handlers


def test_a_range_request_asks_for_its_bytes_and_reads_no_more(monkeypatch):
    response = Response(206, b'0123456789' * 3)
    opener, handlers = patch_opener(monkeypatch, response)

    data = fit.default_fetch_range(URL, 5, 14)

    assert data == b'0123456789'
    assert response.read_amounts == [10]
    ((request, timeout),) = opener.opened
    assert request.full_url == URL
    assert request.get_header('Range') == 'bytes=5-14'
    assert timeout == 5
    # A redirect is followed by the handler that takes https alone.
    assert handlers == [fit._HttpsRedirectHandler]


@pytest.mark.parametrize('status', [200, 204, 416])
def test_an_answer_that_is_not_a_206_is_not_read(monkeypatch, status):
    response = Response(status, b'the whole file')
    patch_opener(monkeypatch, response)

    with pytest.raises(ValueError):
        fit.default_fetch_range(URL, 0, 9)

    assert response.read_amounts == []


@pytest.mark.parametrize('url', [
    'http://huggingface.co/example/model-GGUF/resolve/main/model.gguf',
    'file:///etc/hostname', 'ftp://example.com/model.gguf', 'model.gguf'])
def test_a_url_that_is_not_https_is_not_fetched(monkeypatch, url):
    opener, _handlers = patch_opener(monkeypatch, Response(206, b''))

    with pytest.raises(ValueError):
        fit.default_fetch_range(url, 0, 9)

    assert opener.opened == []


def test_a_redirect_is_followed_only_to_an_https_url():
    handler = fit._HttpsRedirectHandler()
    request = urllib.request.Request(URL, headers={'Range': 'bytes=0-9'})

    followed = handler.redirect_request(
        request, None, 302, 'Found', {}, 'https://cdn.example.com/blob')
    assert followed.full_url == 'https://cdn.example.com/blob'
    # The range goes with it.
    assert followed.get_header('Range') == 'bytes=0-9'

    for target in ('http://cdn.example.com/blob',
                   'ftp://cdn.example.com/blob', 'file:///etc/hostname'):
        with pytest.raises(urllib.error.HTTPError):
            handler.redirect_request(request, None, 302, 'Found', {}, target)


# --- the first target's real headers -----------------------------------------

FIRST_TARGET_SOURCE = {
    'huggingface_repo': 'ggml-org/Qwen4-35B-A3B-GGUF',
    'requested_revision': 'main',
    'revision': 'a13293c9b6e09d4a3d767b3f5cad8e0b8491eb11',
    'files': [
        {'role': 'model', 'size': 10948032,
         'path': 'Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf'},
        {'role': 'model', 'size': 27989660224,
         'path': 'Qwen4-35B-A3B-Q4_K_M-00002-of-00003.gguf'},
        {'role': 'model', 'size': 4897230240,
         'path': 'Qwen4-35B-A3B-Q4_K_M-00003-of-00003.gguf'},
        {'role': 'mmproj', 'size': 614194208,
         'path': 'mmproj-Qwen4-35B-A3B-Q8_0.gguf'},
    ],
}


@pytest.mark.skipif(
    os.environ.get('DDA_LIVE_HF') != '1',
    reason="reads the first target's real GGUF headers from Hugging Face: "
           'set DDA_LIVE_HF=1 to run it')
def test_the_real_headers_of_the_first_target_give_its_requirement():
    """Requirement 11.6: for the first target's files at ``ctx_size``
    32,768, the GPU requirement lies between 21.7 GiB and 23.3 GiB."""
    summary, files, reason = fit.read_gguf_summary(FIRST_TARGET_SOURCE)

    assert reason is None
    assert files == [stored['path'] for stored in FIRST_TARGET_SOURCE['files']
                     if stored['role'] == 'model']
    assert summary['architecture'] == 'qwen4exp'
    assert summary['kv_source'] == 'measured'
    assert summary['mmproj_bytes'] == 614194208

    result = fit.evaluate_llamacpp_fit(
        FIRST_TARGET_CONFIGURATION, summary, files=files)

    assert result['status'] == 'passed'
    (finding,) = result['findings']
    assert 21.7 * GIB <= finding['required_bytes'] <= 23.3 * GIB
