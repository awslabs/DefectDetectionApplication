"""
llama.cpp preflight fit check: the GGUF header reader and the sizing of a
model (llamacpp-engine-support). Standard library only, no AWS call.

A llama.cpp model is a set of GGUF files in a Hugging Face repository. The
Portal reads the headers of the model's files, never their tensor data, and
takes from them how many bytes of the model go to the GPU and how many stay
in host memory: the summary of the model's files. From a summary and the
model's engine settings it computes two requirements::

    gpu_required  = gpu_weights_bytes + mmproj_bytes
                    + kv_bytes_per_token * ctx_size + RUNTIME_OVERHEAD_BYTES
    host_required = HOST_BASELINE_BYTES + HOST_CHECKPOINT_ALLOWANCE_BYTES
                    + cache_ram_mib * MiB + host_resident_small_bytes

and compares the first with the memory of the GPU the model is sized for::

    fits when gpu_required <= target_gpu_memory_mib * MiB * GPU_FRACTION_CAP

THIS MODULE IS THE SOURCE OF TRUTH FOR THE SIZING. A device cannot import a
Portal module, so ``src/backend/llamacpp_runtime/memory_budget.py`` repeats
the six sizing constants below and the two formulas, and the device's test
``test/backend-test/llamacpp_runtime/
test_property_llamacpp_portal_device_parity.py`` imports both modules and
fails when they differ. That test takes these names from here, so they are
not renamed: ``KV_BYTES_PER_TOKEN_BY_ARCH``, ``RUNTIME_OVERHEAD_BYTES``,
``GPU_FRACTION_CAP``, ``VRAM_SAFETY_MARGIN_BYTES``, ``HOST_BASELINE_BYTES``,
``HOST_CHECKPOINT_ALLOWANCE_BYTES`` and ``evaluate_llamacpp_fit``, whose
finding carries ``required_bytes``, ``gpu_weights_bytes``, ``mmproj_bytes``,
``kv_bytes``, ``overhead_bytes`` and ``host_required_bytes``. Change a
constant or a formula here and in the device's module in one change.

The device's test imports this module in an environment that holds none of
the Portal's packages, so the module imports the standard library alone.

``parse_gguf_header``, ``summarize_model_files``, ``read_gguf_summary`` and
``evaluate_llamacpp_fit`` do not raise. A header that cannot be read, or
that is not consistent, gives no summary, and a fit check without a summary
or without a target GPU memory is ``unverified``: it never blocks a
registration.

What is fetched of a file is bounded: blocks of ``RANGE_BLOCK_BYTES`` from
its start, as far as the block in which the tensor infos end, and nothing
past its first ``MAX_HEADER_BYTES``. A header that names more than
``MAX_TENSOR_COUNT`` tensors is read no further than its counts.
"""
import logging
import struct
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import (
    Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Tuple)
from urllib.parse import quote

logger = logging.getLogger(__name__)

MIB = 1024 ** 2
GIB = 1024 ** 3

# ---------------------------------------------------------------------------
# Sizing constants (SOURCE OF TRUTH: the device's
# src/backend/llamacpp_runtime/memory_budget.py repeats these six, and the
# device's parity test compares the two modules)
# ---------------------------------------------------------------------------

# Bytes of KV cache for one token of context, by model architecture
# (``general.architecture``), where it was measured: 800 MiB for 32,768
# tokens. Every other architecture gets an upper bound from its metadata,
# see ``_kv_bytes_per_token``.
KV_BYTES_PER_TOKEN_BY_ARCH = {'qwen4exp': 25600}

# What an engine holds on the GPU besides the weights, the projector and the
# KV cache: its compute buffers, the CUDA context and pools, and the
# recurrent state.
RUNTIME_OVERHEAD_BYTES = 1536 * MIB

# The share of a GPU's nominal memory that counts as the budget, because a
# card reports slightly less than its nominal size.
GPU_FRACTION_CAP = 0.95

# What a device leaves free on a GPU. The rule above does not use it: a
# device takes it off the free memory it measures. It is here because the
# device's module repeats the constants of this one.
VRAM_SAFETY_MARGIN_BYTES = 512 * MIB

# What an engine holds in host memory when it is idle.
HOST_BASELINE_BYTES = 2 * GIB

# Host memory for the context checkpoints an engine keeps.
HOST_CHECKPOINT_ALLOWANCE_BYTES = 2 * GIB

# ---------------------------------------------------------------------------
# What the Portal alone uses
# ---------------------------------------------------------------------------

# Tensors that llama.cpp keeps in host memory: the input-layer tables. Every
# other tensor goes to the GPU.
HOST_RESIDENT_TENSOR_PREFIXES = ('token_embd.', 'per_layer_token_embd.')

# A host-resident tensor of at most this size is held in host memory, and
# counts in ``host_required``. A larger one is read from disk on demand.
HOST_RESIDENT_SMALL_MAX_BYTES = 4 * GIB

# A requirement that fits with less than this to spare is a thin margin: the
# finding still passes, and carries the warning.
THIN_MARGIN_BYTES = 1 * GIB
WARNING_THIN_MARGIN = 'thin_margin'

# The one architecture a llama.cpp model is sized for.
TARGET_ARCHITECTURE = 'x86_64_nvidia'

ESTIMATE_METHOD = 'gguf-headers'
KV_SOURCE_MEASURED = 'measured'
KV_SOURCE_UPPER_BOUND = 'upper-bound'

STATUS_PASSED = 'passed'
STATUS_WARNINGS = 'warnings'
STATUS_UNVERIFIED = 'unverified'

# ---------------------------------------------------------------------------
# Reading a GGUF header
# ---------------------------------------------------------------------------

GGUF_MAGIC = b'GGUF'
# Little-endian versions. Version 1 has other field widths, and a
# big-endian file shows another version number when read this way.
GGUF_VERSIONS = (2, 3)
GGUF_DEFAULT_ALIGNMENT = 32

# A file is read over HTTP in blocks of this size, and never past its first
# MAX_HEADER_BYTES: a header that does not end there gives no summary.
RANGE_BLOCK_BYTES = 4 * MIB
MAX_HEADER_BYTES = 64 * MIB

# A header that names more tensors than this is not read past its counts.
# A real model's header names a few thousand; one written to fill the
# 64 MiB cap with tensor infos names millions, and reading them all holds
# the request for seconds and hundreds of MiB.
MAX_TENSOR_COUNT = 65536

HF_RESOLVE_URL = 'https://huggingface.co/{repo}/resolve/{commit}/{path}'

# Keeps one read of a block bounded.
FETCH_TIMEOUT_SECONDS = 5

# Metadata value types: 8 is a string, 9 an array, and every other one has
# a fixed size in bytes.
_TYPE_STRING = 8
_TYPE_ARRAY = 9
_FIXED_SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1,
                10: 8, 11: 8, 12: 8}
# The integer types among them (float32, bool and float64 are not).
_INTEGER_FORMATS = {0: '<B', 1: '<b', 2: '<H', 3: '<h', 4: '<I', 5: '<i',
                    10: '<Q', 11: '<q'}
_U32 = struct.Struct('<I')
_U64 = struct.Struct('<Q')

# The metadata that is kept. Every other value is skipped by its length.
_KEY_ARCHITECTURE = 'general.architecture'
_KEY_ALIGNMENT = 'general.alignment'
_KEPT_INTEGER_SUFFIXES = (
    '.context_length', '.block_count', '.embedding_length',
    '.attention.head_count', '.attention.head_count_kv',
    '.attention.key_length', '.attention.value_length')
# A kept key, and the text of an architecture, are short. A longer one is
# skipped unread.
_MAX_KEPT_BYTES = 256
# The kept integers are 32-bit counts in a GGUF file. A larger value is not
# one of them and counts as not known, which also keeps every number derived
# from them small enough to store.
_MAX_METADATA_INTEGER = 2 ** 32 - 1
# The fewest bytes one metadata entry and one tensor info can take: a count
# that needs more than is left of the file cannot be true.
_MIN_METADATA_ENTRY_BYTES = 13
_MIN_TENSOR_INFO_BYTES = 24


class GgufHeaderError(Exception):
    """Why the header of a file gives no summary."""


class GgufTensor(NamedTuple):
    """One tensor info of a header. ``offset`` counts from the start of the
    tensor data, and ``size`` is what the offsets give the tensor: the
    distance to the next one, or to the end of the file."""
    name: str
    dimensions: Tuple[int, ...]
    type: int
    offset: int
    size: int


@dataclass(frozen=True)
class GgufHeader:
    """What was read of one GGUF file: the kept metadata and the tensor
    infos, in the order of the file. A header object is consistent: its
    tensor offsets are distinct, multiples of the alignment and inside the
    file."""
    version: int
    alignment: int
    metadata: Dict[str, Any]
    tensors: Tuple[GgufTensor, ...]
    data_start: int
    file_size: int

    @property
    def tensor_data_bytes(self) -> int:
        """The bytes of the file after its header."""
        return max(0, self.file_size - self.data_start)


def _integer(value: Any) -> Optional[int]:
    """``value`` as a non-negative integer, or ``None`` for anything else.
    A whole ``Decimal`` counts, because a number read back from DynamoDB is
    one. ``True`` and ``False`` do not."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, Decimal):
        try:
            if (value.is_finite() and value >= 0
                    and value == value.to_integral_value()):
                return int(value)
        except ArithmeticError:
            return None
    return None


class _Cursor:
    """Reads a source from its start, a window at a time, and never past
    the file's end or its first ``MAX_HEADER_BYTES``."""

    # A read of the source ends at the next multiple of this, unless more is
    # needed. RANGE_BLOCK_BYTES is a multiple of it, so a read never reaches
    # into a block of a RangeSource that the header does not reach.
    _WINDOW_BYTES = 256 * 1024

    def __init__(self, source: Any, file_size: int) -> None:
        self._source = source
        self._limit = min(file_size, MAX_HEADER_BYTES)
        self._window = b''
        self._window_start = 0
        self.position = 0

    def need(self, length: int) -> int:
        """Where ``length`` more bytes end. Raises when they are not all
        inside what may be read."""
        end = self.position + length
        if end > self._limit:
            raise GgufHeaderError(
                'the header does not end within the file or within its '
                'first {0} MiB'.format(MAX_HEADER_BYTES // MIB))
        return end

    def take(self, length: int) -> bytes:
        end = self.need(length)
        start = self.position - self._window_start
        if start + length > len(self._window):
            to_window_end = (
                self._WINDOW_BYTES - self.position % self._WINDOW_BYTES)
            wanted = min(max(length, to_window_end),
                         self._limit - self.position)
            window = self._source.read(self.position, wanted)
            if (not isinstance(window, (bytes, bytearray))
                    or len(window) < length):
                raise GgufHeaderError(
                    'the file could not be read as far as its header goes')
            self._window = bytes(window)
            self._window_start = self.position
            start = 0
        self.position = end
        return self._window[start:start + length]

    def skip(self, length: int) -> None:
        self.position = self.need(length)

    def u32(self) -> int:
        return _U32.unpack(self.take(4))[0]

    def u64(self) -> int:
        return _U64.unpack(self.take(8))[0]


def _skip_value(cursor: _Cursor, value_type: int) -> None:
    """Pass over one metadata value by its encoded length."""
    size = _FIXED_SIZES.get(value_type)
    if size is not None:
        cursor.skip(size)
    elif value_type == _TYPE_STRING:
        cursor.skip(cursor.u64())
    elif value_type == _TYPE_ARRAY:
        element_type = cursor.u32()
        count = cursor.u64()
        element_size = _FIXED_SIZES.get(element_type)
        if element_size is not None:
            cursor.skip(count * element_size)
        elif element_type == _TYPE_STRING:
            # Each string has its own length, so the array is walked.
            cursor.need(count * 8)
            for _ in range(count):
                cursor.skip(cursor.u64())
        else:
            raise GgufHeaderError(
                'an array of the value type {0} is not known'.format(
                    element_type))
    else:
        raise GgufHeaderError(
            'the metadata value type {0} is not known'.format(value_type))


def _read_kept_value(cursor: _Cursor, value_type: int) -> Any:
    """The value of a kept key: an integer, a short string, or ``None`` for
    a value of another kind, which is passed over."""
    integer_format = _INTEGER_FORMATS.get(value_type)
    if integer_format is not None:
        value = struct.unpack(
            integer_format, cursor.take(_FIXED_SIZES[value_type]))[0]
        return value if 0 <= value <= _MAX_METADATA_INTEGER else None
    if value_type == _TYPE_STRING:
        length = cursor.u64()
        if length > _MAX_KEPT_BYTES:
            cursor.skip(length)
            return None
        return cursor.take(length).decode('utf-8', 'replace')
    _skip_value(cursor, value_type)
    return None


def _read_metadata(cursor: _Cursor, count: int) -> Dict[str, Any]:
    """Walk ``count`` metadata entries and return the kept ones."""
    kept: Dict[str, Any] = {}
    for _ in range(count):
        key_length = cursor.u64()
        if key_length > _MAX_KEPT_BYTES:
            cursor.skip(key_length)
            key = None
        else:
            key = cursor.take(key_length).decode('utf-8', 'replace')
        value_type = cursor.u32()
        if key is None or not (
                key in (_KEY_ARCHITECTURE, _KEY_ALIGNMENT)
                or key.endswith(_KEPT_INTEGER_SUFFIXES)):
            _skip_value(cursor, value_type)
            continue
        value = _read_kept_value(cursor, value_type)
        if key == _KEY_ARCHITECTURE:
            usable = isinstance(value, str) and value != ''
        else:
            usable = isinstance(value, int)
        if key == _KEY_ALIGNMENT and (not usable or value < 1):
            # Without it, where the tensor data starts is not known.
            raise GgufHeaderError(
                'general.alignment is not a positive integer')
        if usable and key not in kept:
            kept[key] = value
    return kept


def _read_tensor_infos(cursor: _Cursor, count: int) -> List[Tuple]:
    """``count`` tensor infos: (name, dimensions, type, offset) each."""
    infos = []
    for _ in range(count):
        name = cursor.take(cursor.u64()).decode('utf-8', 'replace')
        dimension_count = cursor.u32()
        dimensions = struct.unpack(
            '<{0}Q'.format(dimension_count),
            cursor.take(8 * dimension_count))
        tensor_type = cursor.u32()
        offset = cursor.u64()
        infos.append((name, dimensions, tensor_type, offset))
    return infos


def _sized_tensors(infos: List[Tuple], alignment: int, data_start: int,
                   file_size: int) -> Tuple[GgufTensor, ...]:
    """The tensors with their sizes, in the order of the file.

    No table of tensor types is needed: the infos are sorted by offset, and
    a tensor's size is the distance to the next offset, or to the end of
    the file for the last one. Raises when the offsets are not consistent.
    """
    order = sorted(range(len(infos)), key=lambda index: infos[index][3])
    sizes = [0] * len(infos)
    for place, index in enumerate(order):
        offset = infos[index][3]
        if offset % alignment:
            raise GgufHeaderError(
                'the tensor offset {0} is not a multiple of the alignment '
                '{1}'.format(offset, alignment))
        if data_start + offset >= file_size:
            raise GgufHeaderError(
                'the tensor offset {0} lies beyond the file'.format(offset))
        if place + 1 < len(order):
            following = infos[order[place + 1]][3]
            if following == offset:
                raise GgufHeaderError(
                    'two tensors share the offset {0}'.format(offset))
            sizes[index] = following - offset
        else:
            sizes[index] = file_size - data_start - offset
    return tuple(
        GgufTensor(name, dimensions, tensor_type, offset, sizes[index])
        for index, (name, dimensions, tensor_type, offset)
        in enumerate(infos))


def _read_header(source: Any) -> GgufHeader:
    """The header of ``source``. Raises ``GgufHeaderError`` for a header
    that gives no summary, and whatever ``source.read`` raises."""
    file_size = _integer(getattr(source, 'size', None))
    if file_size is None:
        raise GgufHeaderError('the size of the file is not known')
    cursor = _Cursor(source, file_size)
    if cursor.take(len(GGUF_MAGIC)) != GGUF_MAGIC:
        raise GgufHeaderError('the file does not start with the GGUF magic')
    version = cursor.u32()
    if version not in GGUF_VERSIONS:
        raise GgufHeaderError(
            'the GGUF version {0} is not read, only the little-endian '
            'versions 2 and 3'.format(version))
    tensor_count = cursor.u64()
    if tensor_count > MAX_TENSOR_COUNT:
        raise GgufHeaderError(
            'the header names {0} tensors; a header of more than {1} '
            'tensors is not read'.format(tensor_count, MAX_TENSOR_COUNT))
    metadata_count = cursor.u64()
    cursor.need(metadata_count * _MIN_METADATA_ENTRY_BYTES)
    metadata = _read_metadata(cursor, metadata_count)
    cursor.need(tensor_count * _MIN_TENSOR_INFO_BYTES)
    infos = _read_tensor_infos(cursor, tensor_count)
    alignment = metadata.get(_KEY_ALIGNMENT, GGUF_DEFAULT_ALIGNMENT)
    # The tensor data starts at the next multiple of the alignment.
    data_start = -(-cursor.position // alignment) * alignment
    return GgufHeader(
        version=version, alignment=alignment, metadata=metadata,
        tensors=_sized_tensors(infos, alignment, data_start, file_size),
        data_start=data_start, file_size=file_size)


def parse_gguf_header(source: Any) -> Optional[GgufHeader]:
    """Read the header of one GGUF file.

    ``source`` has ``size``, the file's size in bytes, and
    ``read(offset, length)``, which returns up to ``length`` bytes. Read:
    the magic, the version, the tensor count and the metadata count; the
    metadata, of which only the architecture, the alignment and the inputs
    of the KV bound are kept; and the tensor infos (name, dimensions, type,
    offset). The tensor data starts at the next multiple of
    ``general.alignment`` (default 32) after the last tensor info.

    Returns ``None``, and never raises, for anything that gives no summary:
    another magic; a version other than little-endian 2 or 3; a tensor
    count above ``MAX_TENSOR_COUNT``; a count, a length or a read that
    passes the file's end or its first ``MAX_HEADER_BYTES``; two tensors
    with one offset; an offset that is not a multiple of the alignment; an
    offset beyond the file. A file with no tensor is consistent.
    """
    try:
        return _read_header(source)
    except Exception as error:  # noqa: BLE001 - no header, never a failure
        logger.info('GGUF header gives no summary: %s', error)
        return None


# ---------------------------------------------------------------------------
# Reading a file over HTTP
# ---------------------------------------------------------------------------


class _HttpsRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to an ``https://`` URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not str(newurl).lower().startswith('https://'):
            raise urllib.error.HTTPError(
                req.full_url, code,
                'a redirect to a URL that is not https is not followed',
                headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def default_fetch_range(url: str, start: int, end: int,
                        timeout: float = FETCH_TIMEOUT_SECONDS) -> bytes:
    """The bytes ``start`` to ``end`` of ``url``, both inclusive.

    Sends ``Range: bytes=<start>-<end>``, follows a redirect only to an
    ``https://`` URL, takes only a 206 answer, so that a server which
    ignores the range does not send the whole file, and reads at most the
    bytes it asked for. Raises for everything else.
    """
    if not str(url).lower().startswith('https://'):
        raise ValueError('only an https URL is fetched')
    request = urllib.request.Request(
        url, headers={'Range': 'bytes={0}-{1}'.format(start, end)})
    opener = urllib.request.build_opener(_HttpsRedirectHandler)
    with opener.open(request, timeout=timeout) as response:
        if response.status != 206:
            raise ValueError(
                'the answer to a range request had the status {0}, not '
                '206'.format(response.status))
        return response.read(end - start + 1)


class RangeSource:
    """A file read through ``fetch_range(url, start, end)``, as a source of
    ``parse_gguf_header``.

    It fetches blocks of ``RANGE_BLOCK_BYTES`` and keeps them, and it reads
    nothing past the first ``MAX_HEADER_BYTES`` of the file: ``read``
    returns fewer bytes there, as at the file's end. ``deadline`` is a
    ``time.monotonic()`` value. Once it has passed, ``read`` raises.
    """

    def __init__(self, url: str, size: int,
                 fetch_range: Callable[[str, int, int], bytes],
                 deadline: Optional[float] = None) -> None:
        self.url = url
        self.size = size
        self._fetch_range = fetch_range
        self._deadline = deadline
        self._blocks: Dict[int, bytes] = {}

    def read(self, offset: int, length: int) -> bytes:
        limit = min(self.size, MAX_HEADER_BYTES)
        end = min(offset + length, limit)
        if offset < 0 or end <= offset:
            return b''
        if self._deadline is not None and time.monotonic() >= self._deadline:
            raise GgufHeaderError(
                'the time for reading the GGUF headers ran out')
        pieces = []
        first = offset // RANGE_BLOCK_BYTES
        last = (end - 1) // RANGE_BLOCK_BYTES
        for index in range(first, last + 1):
            block_start = index * RANGE_BLOCK_BYTES
            block = self._block(index, block_start, limit)
            pieces.append(block[max(offset, block_start) - block_start:
                                end - block_start])
        return b''.join(pieces)

    def _block(self, index: int, block_start: int, limit: int) -> bytes:
        block = self._blocks.get(index)
        if block is None:
            block_end = min(block_start + RANGE_BLOCK_BYTES, limit) - 1
            block = self._fetch_range(self.url, block_start, block_end)
            if (not isinstance(block, (bytes, bytearray))
                    or len(block) != block_end - block_start + 1):
                raise GgufHeaderError(
                    'a range of the file was not answered with the bytes '
                    'asked for')
            block = bytes(block)
            self._blocks[index] = block
        return block


# ---------------------------------------------------------------------------
# The summary of a model's files
# ---------------------------------------------------------------------------


def _kv_bytes_per_token(architecture: str,
                        metadata: Mapping) -> Optional[Tuple[int, str]]:
    """Bytes of KV cache for one token of context, and where the number
    comes from, or ``None`` when it is not known.

    The measured value of the architecture, when there is one. Otherwise an
    upper bound from the metadata::

        block_count * head_count_kv * (key_length + value_length) * 2

    where a length that the metadata does not hold is
    ``embedding_length / head_count``. An input that is missing, or not an
    integer, leaves the number unknown.
    """
    measured = KV_BYTES_PER_TOKEN_BY_ARCH.get(architecture)
    if measured is not None:
        return measured, KV_SOURCE_MEASURED
    prefix = architecture + '.'
    block_count = metadata.get(prefix + 'block_count')
    head_count_kv = metadata.get(prefix + 'attention.head_count_kv')
    key_length = metadata.get(prefix + 'attention.key_length')
    value_length = metadata.get(prefix + 'attention.value_length')
    if key_length is None or value_length is None:
        embedding_length = metadata.get(prefix + 'embedding_length')
        head_count = metadata.get(prefix + 'attention.head_count')
        if embedding_length is None or not head_count:
            return None
        if key_length is None:
            key_length = embedding_length // head_count
        if value_length is None:
            value_length = embedding_length // head_count
    if block_count is None or head_count_kv is None:
        return None
    return (block_count * head_count_kv * (key_length + value_length) * 2,
            KV_SOURCE_UPPER_BOUND)


def _summarize(headers: Iterable[Any], mmproj_bytes: Any) -> Optional[Dict]:
    headers = list(headers)
    if not headers or not all(
            isinstance(header, GgufHeader) for header in headers):
        return None
    projector = None
    if mmproj_bytes is not None:
        projector = _integer(mmproj_bytes)
        if projector is None:
            return None

    gpu_weights = host_resident = host_resident_small = 0
    for header in headers:
        for tensor in header.tensors:
            if tensor.name.startswith(HOST_RESIDENT_TENSOR_PREFIXES):
                host_resident += tensor.size
                if tensor.size <= HOST_RESIDENT_SMALL_MAX_BYTES:
                    host_resident_small += tensor.size
            else:
                gpu_weights += tensor.size

    # The architecture and what depends on it come from the first shard
    # that names one: a split model keeps its metadata in one shard.
    metadata: Mapping = {}
    for header in headers:
        if _KEY_ARCHITECTURE in header.metadata:
            metadata = header.metadata
            break
    architecture = metadata.get(_KEY_ARCHITECTURE)

    summary: Dict[str, Any] = {}
    if architecture is not None:
        summary['architecture'] = architecture
        trained_context = metadata.get(architecture + '.context_length')
        if trained_context:
            summary['trained_context'] = trained_context
    summary['gpu_weights_bytes'] = gpu_weights
    summary['host_resident_bytes'] = host_resident
    summary['host_resident_small_bytes'] = host_resident_small
    if projector is not None:
        summary['mmproj_bytes'] = projector
    if architecture is not None:
        kv = _kv_bytes_per_token(architecture, metadata)
        if kv is not None:
            summary['kv_bytes_per_token'], summary['kv_source'] = kv
    return summary


def summarize_model_files(headers: Iterable[Any],
                          mmproj_bytes: Optional[int] = None
                          ) -> Optional[Dict[str, Any]]:
    """The summary of a model from the headers of all its model files.

    ``headers`` are the header objects of the model's shards, and
    ``mmproj_bytes`` the size of its projector file, when it has one. The
    tensors of all shards are added. A tensor whose name starts with
    ``token_embd.`` or ``per_layer_token_embd.`` stays in host memory, and
    every other one goes to the GPU.

    Returns the summary, with these keys and no other, a value that is not
    known being left out: ``architecture``, ``trained_context``,
    ``gpu_weights_bytes``, ``host_resident_bytes``,
    ``host_resident_small_bytes`` (the host-resident tensors of at most
    4 GiB each), ``mmproj_bytes``, ``kv_bytes_per_token`` and ``kv_source``.

    Returns ``None``, and never raises, when there is no header, when one of
    them is not a header object (a shard that could not be read), or when
    ``mmproj_bytes`` is not a size.
    """
    try:
        return _summarize(headers, mmproj_bytes)
    except Exception as error:  # noqa: BLE001 - no summary, never a failure
        logger.warning('GGUF summary could not be built: %s', error)
        return None


def resolve_url(huggingface_repo: str, commit: str, path: str) -> str:
    """Where a file of a repository is read at one commit."""
    return HF_RESOLVE_URL.format(
        repo=quote(huggingface_repo, safe='/'),
        commit=quote(commit, safe=''),
        path=quote(path, safe='/'))


def _shown(error: BaseException) -> str:
    """An error for a reason: its kind and its text, cut short."""
    text = '{0}: {1}'.format(type(error).__name__, error)
    return text if len(text) <= 200 else text[:197] + '...'


def _read_summary(model_source: Any, fetch_range: Callable,
                  deadline: Optional[float], files_read: List[str]
                  ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    if not isinstance(model_source, Mapping):
        return None, 'the record holds no model source'
    repo = model_source.get('huggingface_repo')
    commit = model_source.get('revision')
    files = model_source.get('files')
    if (not isinstance(repo, str) or not repo
            or not isinstance(commit, str) or not commit
            or not isinstance(files, (list, tuple))):
        return None, ('the model source does not name a repository, a '
                      'commit and files')
    entries = [entry for entry in files if isinstance(entry, Mapping)]
    model_files = [entry for entry in entries if entry.get('role') == 'model']
    if not model_files:
        return None, 'the model source names no model file'
    mmproj_bytes = None
    for entry in entries:
        if entry.get('role') == 'mmproj':
            mmproj_bytes = _integer(entry.get('size'))
            if mmproj_bytes is None:
                return None, 'the size of the projector file is not known'
            break

    headers = []
    for entry in model_files:
        path = entry.get('path')
        size = _integer(entry.get('size'))
        if not isinstance(path, str) or not path or size is None:
            return None, ('the model source names a model file without a '
                          'path or a size')
        if deadline is not None and time.monotonic() >= deadline:
            return None, ('the time for reading the GGUF headers ran out '
                          'before {0} was read'.format(path))
        source = RangeSource(
            resolve_url(repo, commit, path), size, fetch_range, deadline)
        try:
            headers.append(_read_header(source))
        except GgufHeaderError as error:
            return None, '{0}: {1}'.format(path, error)
        except Exception as error:  # noqa: BLE001 - a fetch that failed
            return None, '{0} could not be fetched ({1})'.format(
                path, _shown(error))
        files_read.append(path)

    summary = summarize_model_files(headers, mmproj_bytes)
    if summary is None:
        return None, 'the headers of the model files give no summary'
    return summary, None


def read_gguf_summary(model_source: Any,
                      fetch_range: Optional[Callable] = None,
                      deadline: Optional[float] = None
                      ) -> Tuple[Optional[Dict[str, Any]], List[str],
                                 Optional[str]]:
    """Read the headers of a registered model's files and summarize them.

    ``model_source`` is the stored source of a record: ``huggingface_repo``,
    ``revision`` (the resolved commit) and ``files``, each with ``role``,
    ``path`` and ``size``. The header of every ``model`` file is read from
    ``https://huggingface.co/{repo}/resolve/{commit}/{path}`` through
    ``fetch_range(url, start, end)`` (``default_fetch_range`` when none is
    given). The projector's header is not read: its size is its term.

    ``deadline`` is a ``time.monotonic()`` value. Once it has passed nothing
    more is read, and there is no summary.

    Returns ``(summary, files, reason)`` and never raises. ``summary`` is
    ``None`` unless every model file's header was read and is consistent.
    ``files`` are the paths whose headers were read, in order. ``reason``
    says why there is no summary, and is ``None`` when there is one.
    """
    files_read: List[str] = []
    try:
        summary, reason = _read_summary(
            model_source, fetch_range or default_fetch_range, deadline,
            files_read)
    except Exception as error:  # noqa: BLE001 - no summary, never a failure
        logger.warning('GGUF summary could not be read: %s', error)
        return None, files_read, (
            'the GGUF headers could not be read ({0})'.format(_shown(error)))
    return summary, files_read, reason


# ---------------------------------------------------------------------------
# The fit check
# ---------------------------------------------------------------------------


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


@dataclass
class LlamaCppFitFinding:
    """The fit of a model on the GPU it is sized for.

    The first five fields are those of a vLLM finding, with the same names
    and meanings. The others are the terms behind ``fits``.
    """
    arch: str
    fits: bool                   # required_bytes <= budget_bytes
    budget_bytes: int            # target memory * MiB * GPU_FRACTION_CAP
    required_bytes: int          # gpu_required
    message: str                 # every term with its number
    # --- the four terms of required_bytes ---
    gpu_weights_bytes: int = 0
    mmproj_bytes: int = 0
    kv_bytes: int = 0            # kv_bytes_per_token * ctx_size
    overhead_bytes: int = RUNTIME_OVERHEAD_BYTES
    host_required_bytes: int = 0     # host_required, stated and not compared
    kv_source: str = KV_SOURCE_UPPER_BOUND   # measured | upper-bound
    warnings: List[str] = field(default_factory=list)    # thin_margin


def _format_gib(num_bytes: int) -> str:
    """A byte count as GiB with two decimals (e.g. '22.25 GiB')."""
    return '{0:.2f} GiB'.format(num_bytes / GIB)


def _gpu_terms(required: int, gpu_weights: int, mmproj: int,
               kv_per_token: int, ctx_size: int, kv_source: str) -> str:
    """The GPU requirement with every term and its number."""
    source = ('measured for this architecture'
              if kv_source == KV_SOURCE_MEASURED
              else "an upper bound from the model's metadata")
    return (
        '{0} of GPU memory: {1} of weights on the GPU + {2} for the vision '
        'projector + {3} of KV cache ({4} tokens of context at {5} bytes '
        'per token, {6}) + {7} of runtime overhead'.format(
            _format_gib(required), _format_gib(gpu_weights),
            _format_gib(mmproj), _format_gib(kv_per_token * ctx_size),
            ctx_size, kv_per_token, source,
            _format_gib(RUNTIME_OVERHEAD_BYTES)))


def _host_terms(host: int, cache_ram_mib: int, host_small: int) -> str:
    """The host requirement with every term and its number."""
    return (
        '{0} of host memory: {1} of baseline + {2} for context checkpoints '
        '+ {3} of prompt cache (cache_ram_mib {4}) + {5} of tensors that '
        'stay in host memory'.format(
            _format_gib(host), _format_gib(HOST_BASELINE_BYTES),
            _format_gib(HOST_CHECKPOINT_ALLOWANCE_BYTES),
            _format_gib(cache_ram_mib * MIB), cache_ram_mib,
            _format_gib(host_small)))


def _kv_source(sizing: Mapping, kv_per_token: int) -> str:
    """Where the summary's KV number comes from. A summary that does not
    say is read against the table of measured values."""
    source = sizing.get('kv_source')
    if source in (KV_SOURCE_MEASURED, KV_SOURCE_UPPER_BOUND):
        return source
    architecture = sizing.get('architecture')
    if (isinstance(architecture, str)
            and KV_BYTES_PER_TOKEN_BY_ARCH.get(architecture) == kv_per_token):
        return KV_SOURCE_MEASURED
    return KV_SOURCE_UPPER_BOUND


def _estimate_detail(has_summary: bool, files: Any, reason: Any) -> str:
    """The files whose headers were read, by path, or why none was."""
    paths = []
    if files is not None and not isinstance(files, (str, bytes, Mapping)):
        try:
            paths = [path for path in files if isinstance(path, str) and path]
        except TypeError:   # not a list of paths: counts as absent
            paths = []
    if has_summary:
        if paths:
            return 'GGUF headers read: {0}'.format(', '.join(paths))
        return "The stored summary of the GGUF headers of the model's files"
    why = (reason if isinstance(reason, str) and reason
           else "the record holds no summary of the model's files")
    if paths:
        return 'No summary: {0}. GGUF headers read before that: {1}'.format(
            why, ', '.join(paths))
    return 'No GGUF header was read: {0}'.format(why)


def _result(status: str, total_bytes: Optional[int], detail: str,
            findings: List[Dict[str, Any]], message: str) -> Dict[str, Any]:
    return {
        'status': status,
        'estimate': {
            'total_bytes': total_bytes,
            'method': ESTIMATE_METHOD,
            'detail': detail,
        },
        'findings': findings,
        'message': message,
    }


def _evaluate_fit(engine_configuration: Any, summary: Any, files: Any,
                  reason: Any) -> Dict[str, Any]:
    configuration = (engine_configuration
                     if isinstance(engine_configuration, Mapping) else {})
    sizing = summary if isinstance(summary, Mapping) and summary else None

    # A value of the wrong kind counts as absent. A value of 0 is a value.
    ctx_size = _integer(configuration.get('ctx_size'))
    cache_ram_mib = _integer(configuration.get('cache_ram_mib'))
    target_mib = _integer(configuration.get('target_gpu_memory_mib'))
    gpu_weights = kv_per_token = host_small = None
    mmproj = 0
    if sizing is not None:
        gpu_weights = _integer(sizing.get('gpu_weights_bytes'))
        kv_per_token = _integer(sizing.get('kv_bytes_per_token'))
        host_small = _integer(sizing.get('host_resident_small_bytes'))
        # A model without a projector has no such term.
        mmproj = _integer(sizing.get('mmproj_bytes')) or 0

    required = host = kv_source = None
    if None not in (gpu_weights, kv_per_token, ctx_size):
        required = gpu_required(gpu_weights, mmproj, kv_per_token, ctx_size)
        kv_source = _kv_source(sizing, kv_per_token)
    if None not in (cache_ram_mib, host_small):
        host = host_required(cache_ram_mib, host_small)

    detail = _estimate_detail(sizing is not None, files, reason)

    why = []
    if sizing is None:
        unread = "the GGUF headers of the model's files have not been read"
        if isinstance(reason, str) and reason:
            unread += ' ({0})'.format(reason)
        why.append(unread + ', and saving the engine configuration reads '
                   'them again')
    else:
        if gpu_weights is None:
            why.append('the summary of the GGUF headers does not hold '
                       'gpu_weights_bytes')
        if kv_per_token is None:
            why.append('the summary of the GGUF headers does not hold '
                       'kv_bytes_per_token, because the KV cache of one '
                       "token is not known for this model's architecture")
        if host_small is None:
            why.append('the summary of the GGUF headers does not hold '
                       'host_resident_small_bytes')
    if ctx_size is None:
        why.append('the engine configuration does not hold ctx_size')
    if cache_ram_mib is None:
        why.append('the engine configuration does not hold cache_ram_mib')
    if target_mib is None:
        why.append('target_gpu_memory_mib is not set, so there is no GPU '
                   'memory to compare the requirement with')

    if why:
        message = 'The fit of the model could not be verified: {0}.'.format(
            '; '.join(why))
        if required is not None:
            message += ' The model needs {0}.'.format(_gpu_terms(
                required, gpu_weights, mmproj, kv_per_token, ctx_size,
                kv_source))
        if host is not None:
            message += ' On the host it needs {0}.'.format(
                _host_terms(host, cache_ram_mib, host_small))
        return _result(STATUS_UNVERIFIED, required, detail, [], message)

    budget = int(target_mib * MIB * GPU_FRACTION_CAP)
    fits = required <= budget
    spare = budget - required
    warnings = []
    if fits and spare < THIN_MARGIN_BYTES:
        warnings.append(WARNING_THIN_MARGIN)

    message = '{0}: the model {1} a GPU of {2} MiB. It needs {3}.'.format(
        TARGET_ARCHITECTURE, 'fits' if fits else 'does not fit', target_mib,
        _gpu_terms(required, gpu_weights, mmproj, kv_per_token, ctx_size,
                   kv_source))
    message += (' The budget is {0}, {1:.0%} of the {2} MiB of '
                'target_gpu_memory_mib, which '.format(
                    _format_gib(budget), GPU_FRACTION_CAP, target_mib))
    if fits:
        message += 'leaves {0} spare.'.format(_format_gib(spare))
    else:
        message += 'is {0} less than the model needs.'.format(
            _format_gib(-spare))
    if warnings:
        message += (' The margin is thin: less than {0} is spare.'.format(
            _format_gib(THIN_MARGIN_BYTES)))
    message += (' On the host the model needs {0}; a device compares that '
                'with its own memory.'.format(
                    _host_terms(host, cache_ram_mib, host_small)))

    finding = LlamaCppFitFinding(
        arch=TARGET_ARCHITECTURE,
        fits=fits,
        budget_bytes=budget,
        required_bytes=required,
        message=message,
        gpu_weights_bytes=gpu_weights,
        mmproj_bytes=mmproj,
        kv_bytes=kv_per_token * ctx_size,
        overhead_bytes=RUNTIME_OVERHEAD_BYTES,
        host_required_bytes=host,
        kv_source=kv_source,
        warnings=warnings)
    return _result(STATUS_PASSED if fits else STATUS_WARNINGS, required,
                   detail, [asdict(finding)], message)


def evaluate_llamacpp_fit(engine_configuration: Any, summary: Any,
                          files: Optional[Iterable[str]] = None,
                          reason: Optional[str] = None) -> Dict[str, Any]:
    """The fit check of a llama.cpp model: no network call, never raises.

    ``engine_configuration`` is the record's settings and ``summary`` its
    stored or freshly read summary (``None`` when there is none). ``files``
    are the paths of the files whose headers the summary was read from, and
    ``reason`` says why there is no summary, as ``read_gguf_summary``
    returns them. Both are optional and only shape ``estimate.detail``.

    Returns ``{status, estimate, findings, message}``, the top-level shape
    of the vLLM fit check:

    - ``passed``: one finding for ``x86_64_nvidia`` with ``fits`` true. It
      carries the warning ``thin_margin`` when less than 1 GiB is spare.
    - ``warnings``: that finding with ``fits`` false.
    - ``unverified``: no finding, because ``target_gpu_memory_mib`` is not
      set, there is no summary, or a term of a requirement is not known.
      ``message`` says why.

    ``estimate`` is ``{total_bytes, method, detail}``: the GPU requirement,
    or ``None`` when it could not be computed, ``gguf-headers``, and the
    files read or why none was. ``message`` is the finding's message when
    there is a finding.

    A value of the wrong kind in either argument counts as absent, and a
    value of 0 is a value.
    """
    try:
        return _evaluate_fit(engine_configuration, summary, files, reason)
    except Exception as error:  # noqa: BLE001 - the fit check never raises
        logger.warning(
            'llama.cpp fit check failed, reporting unverified: %s', error)
        return _result(
            STATUS_UNVERIFIED, None,
            'No GGUF header was read: the fit check could not be evaluated',
            [],
            'The fit of the model could not be verified: the fit check '
            'could not be evaluated.')
