"""
GGUF headers for the tests of the llama.cpp fit check
(llamacpp-engine-support).

A GGUF file starts with a header: the magic, a version, a tensor count and
a metadata count, the metadata entries, and one tensor info for each tensor.
The tensor data follows at the next multiple of the alignment. The fit check
reads the header alone, so a test needs the bytes of a header and the size
the whole file would have, and never the tensor data. This module builds
both in memory:

* ``gguf_header`` writes the bytes of a header from metadata and tensor
  infos exactly as they are given, so a test can also write a header that
  is wrong.
* ``gguf_file`` lays out tensors of given sizes and returns the header with
  the size of the file.
* ``MemorySource`` is a source of ``parse_gguf_header`` over such bytes.
* ``FakeHub`` holds files by URL and serves them through ``fetch_range``,
  in place of the network.
"""
import struct
import urllib.error
from typing import Any, NamedTuple, Sequence, Tuple

# The metadata value types of GGUF, by their numbers.
(UINT8, INT8, UINT16, INT16, UINT32, INT32, FLOAT32, BOOL, STRING, ARRAY,
 UINT64, INT64, FLOAT64) = range(13)

_SCALAR_FORMATS = {
    UINT8: '<B', INT8: '<b', UINT16: '<H', INT16: '<h', UINT32: '<I',
    INT32: '<i', FLOAT32: '<f', BOOL: '<?', UINT64: '<Q', INT64: '<q',
    FLOAT64: '<d'}

DEFAULT_ALIGNMENT = 32


class Typed(NamedTuple):
    """A metadata value with the GGUF type it is written as."""
    value_type: int
    value: Any


class Array(NamedTuple):
    """An array value with the GGUF type of its elements."""
    element_type: int
    elements: Sequence[Any]


class GgufFile(NamedTuple):
    """A model file as the fit check sees it: the bytes of its header, the
    size of the whole file, where its tensor data starts, and its tensors
    as ``(name, offset, size)`` in the order of their data."""
    header: bytes
    size: int
    data_start: int
    tensors: Tuple[Tuple[str, int, int], ...]


def gguf_string(text) -> bytes:
    """A GGUF string: a ``uint64`` length and that many bytes."""
    raw = text if isinstance(text, bytes) else text.encode('utf-8')
    return struct.pack('<Q', len(raw)) + raw


def _scalar(value_type: int, value: Any) -> bytes:
    if value_type == STRING:
        return gguf_string(value)
    return struct.pack(_SCALAR_FORMATS[value_type], value)


def _type_of(value: Any) -> int:
    """The GGUF type a plain Python value is written as."""
    if isinstance(value, bool):
        return BOOL
    if isinstance(value, int):
        if value < 0:
            return INT64
        return UINT32 if value < 2 ** 32 else UINT64
    if isinstance(value, float):
        return FLOAT32
    if isinstance(value, (str, bytes)):
        return STRING
    raise TypeError('no GGUF type for {0!r}'.format(value))


def gguf_value(value: Any) -> bytes:
    """A metadata value with its type in front.

    A plain value is written by its Python type: an ``int`` as ``uint32``
    (``uint64`` when it needs it, ``int64`` when negative), a ``float`` as
    ``float32``, a ``bool``, a ``str`` as a string, and a list as an array
    of its first element's type. ``Typed`` and ``Array`` name the type.
    """
    if isinstance(value, Typed):
        return (struct.pack('<I', value.value_type)
                + _scalar(value.value_type, value.value))
    if not isinstance(value, Array) and isinstance(value, (list, tuple)):
        value = Array(_type_of(value[0]) if value else UINT32, value)
    if isinstance(value, Array):
        return (struct.pack('<IIQ', ARRAY, value.element_type,
                            len(value.elements))
                + b''.join(_scalar(value.element_type, element)
                           for element in value.elements))
    return gguf_value(Typed(_type_of(value), value))


def _entries(metadata) -> list:
    return list(metadata.items() if isinstance(metadata, dict) else metadata)


def gguf_header(metadata=(), tensors=(), version=3, magic=b'GGUF',
                tensor_count=None, metadata_count=None) -> bytes:
    """The bytes of a header, up to the end of its tensor infos.

    ``metadata`` is a mapping, or pairs, of key and value (``gguf_value``).
    ``tensors`` are ``(name, dimensions, type, offset)`` each, written in
    the order given. ``tensor_count`` and ``metadata_count`` replace the
    counts that are written, for a header that claims another number than
    it holds.
    """
    entries = _entries(metadata)
    tensors = list(tensors)
    parts = [
        magic,
        struct.pack('<I', version),
        struct.pack(
            '<QQ',
            len(tensors) if tensor_count is None else tensor_count,
            len(entries) if metadata_count is None else metadata_count),
    ]
    for key, value in entries:
        parts.append(gguf_string(key) + gguf_value(value))
    for name, dimensions, tensor_type, offset in tensors:
        parts.append(
            gguf_string(name)
            + struct.pack('<I', len(dimensions))
            + b''.join(struct.pack('<Q', extent) for extent in dimensions)
            + struct.pack('<IQ', tensor_type, offset))
    return b''.join(parts)


def gguf_file(metadata=(), tensors=(), alignment=DEFAULT_ALIGNMENT,
              version=3, order=None, write_alignment=None) -> GgufFile:
    """Lay out a model file and return its header and its size.

    ``tensors`` are ``(name, size)`` or ``(name, size, dimensions, type)``,
    in the order of their data. As in a real file, where the data of a
    tensor is padded to the alignment, every size but the last must be a
    multiple of ``alignment``. ``order`` is the order in which the tensor
    infos are written, as indices into ``tensors``: by default the order of
    the data. ``general.alignment`` is written when the alignment is not
    the default of 32, or when ``write_alignment`` says so.
    """
    entries = _entries(metadata)
    if write_alignment is None:
        write_alignment = alignment != DEFAULT_ALIGNMENT
    if write_alignment:
        entries.append(('general.alignment', alignment))
    infos = []
    laid_out = []
    position = 0
    for tensor in tensors:
        name, size = tensor[0], tensor[1]
        dimensions, tensor_type = (1,), 0
        if len(tensor) > 2:
            dimensions, tensor_type = tensor[2], tensor[3]
        infos.append((name, dimensions, tensor_type, position))
        laid_out.append((name, position, size))
        position += size
    if order is not None:
        infos = [infos[index] for index in order]
    header = gguf_header(entries, infos, version=version)
    data_start = -(-len(header) // alignment) * alignment
    return GgufFile(header, data_start + position, data_start,
                    tuple(laid_out))


class MemorySource:
    """A source of ``parse_gguf_header`` over bytes held in memory.

    ``size`` is the size of the whole file, which may be more than the
    bytes held: the header is all that is read. ``reads`` lists every
    ``(offset, length)`` that was asked for.
    """

    def __init__(self, data: bytes, size=None) -> None:
        self.data = bytes(data)
        self.size = len(self.data) if size is None else size
        self.reads = []

    def read(self, offset: int, length: int) -> bytes:
        self.reads.append((offset, length))
        return self.data[offset:offset + length]


def source_of(model_file: GgufFile) -> MemorySource:
    """A source over the header of ``model_file``."""
    return MemorySource(model_file.header, model_file.size)


class FakeHub:
    """Files by URL, served through ``fetch_range`` as a range request is
    answered: the bytes ``start`` to ``end``, or fewer at the file's end.

    What follows the bytes held of a file reads as zeros, up to its size.
    A URL that is not held raises the error of a 404. ``calls`` lists every
    ``(url, start, end)`` that was fetched.
    """

    def __init__(self) -> None:
        self.files = {}
        self.calls = []

    def add(self, url: str, data, size=None) -> None:
        """Hold ``data`` under ``url``: a ``GgufFile``, or bytes with the
        size of the whole file (by default the length of the bytes)."""
        if isinstance(data, GgufFile):
            data, size = data.header, data.size
        self.files[url] = (bytes(data), len(data) if size is None else size)

    def fetch_range(self, url: str, start: int, end: int) -> bytes:
        self.calls.append((url, start, end))
        if url not in self.files:
            raise urllib.error.HTTPError(url, 404, 'Not Found', None, None)
        data, size = self.files[url]
        stop = min(end + 1, size)
        held = data[start:stop]
        return held + bytes(max(0, stop - start - len(held)))
