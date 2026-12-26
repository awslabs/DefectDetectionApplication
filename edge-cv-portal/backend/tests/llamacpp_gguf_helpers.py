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
* ``FakeHuggingFace`` is one repository as a registration asks it: the
  two calls of the Hugging Face API, with a file listing that comes in
  pages, and the files themselves through ``fetch_range``.
* ``example_repository`` is such a repository with a split model, its
  projector and a model of one file, and the ``EXAMPLE_`` names say what
  a registration of each stores.
"""
import copy
import struct
import urllib.error
from typing import Any, NamedTuple, Sequence, Tuple
from urllib.parse import parse_qs, quote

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


class FakeHuggingFace:
    """One repository of a made-up Hugging Face, as a registration asks it.

    ``hf_fetch(url, timeout)`` answers the two calls of the Hugging Face API
    with ``(decoded JSON, response headers)``: the revision of the
    repository, and the file listing at its commit in pages of
    ``page_size`` entries, each but the last with a ``Link`` header that
    names the next one. A URL that is not held raises the error of a 404.
    ``fetch_range`` serves the files that were added as a ``GgufFile``.

    A test changes what is answered through the attributes: ``info`` (the
    answer to the revision call), ``entries`` (the listing), ``errors``
    (an exception to raise for ``'revision'`` or ``'tree'``),
    ``tree_answer`` (an answer in place of every page), ``endless`` (every
    page names a next one) and ``next_page_base`` (where the next page is
    said to be). ``api_calls`` lists every ``(url, timeout)`` that was
    asked, and ``range_calls`` every ``(url, start, end)`` that was read.
    """

    API = 'https://huggingface.co/api/models/'

    def __init__(self, repo='example/model-GGUF', commit='c' * 40,
                 revisions=('main',), page_size=1000) -> None:
        self.repo = repo
        self.commit = commit
        self.revisions = set(revisions)
        self.page_size = page_size
        self.info = {'id': repo, 'sha': commit, 'private': False,
                     'gated': False}
        self.entries = []
        self.errors = {}
        self.tree_answer = None
        self.endless = False
        self.next_page_base = '{0}{1}/tree/{2}?recursive=true'.format(
            self.API, repo, commit)
        self.api_calls = []
        self._hub = FakeHub()
        self.range_calls = self._hub.calls

    def resolve_url(self, path: str) -> str:
        """Where a file of the repository is read at its commit."""
        return 'https://huggingface.co/{0}/resolve/{1}/{2}'.format(
            quote(self.repo, safe='/'), self.commit, quote(path, safe='/'))

    def add(self, path: str, content=None, size=None, sha256='a' * 64,
            lfs=True) -> dict:
        """List one file and return its entry of the listing.

        ``content`` is a ``GgufFile``, whose header is then served through
        ``fetch_range`` and whose size is listed. Without it the file is
        listed with ``size`` and cannot be read. ``lfs=False`` lists the
        file without a SHA-256.
        """
        if isinstance(content, GgufFile):
            size = content.size
            self._hub.add(self.resolve_url(path), content)
        entry = {'type': 'file', 'oid': 'f' * 40, 'size': size, 'path': path}
        if lfs:
            entry['lfs'] = {'oid': sha256, 'size': size, 'pointerSize': 135}
        self.entries.append(entry)
        return entry

    def tree_calls(self) -> list:
        """The URLs of the listing pages that were asked for, in order."""
        return [url for url, _timeout in self.api_calls if '/tree/' in url]

    def hf_fetch(self, url: str, timeout: float):
        self.api_calls.append((url, timeout))
        base = self.API + self.repo
        if url.startswith(base + '/revision/'):
            kind, rest = 'revision', url[len(base) + len('/revision/'):]
        elif url.startswith(base + '/tree/'):
            kind, rest = 'tree', url[len(base) + len('/tree/'):]
        else:
            raise urllib.error.HTTPError(url, 404, 'Not Found', None, None)
        if kind in self.errors:
            raise self.errors[kind]
        if kind == 'revision':
            if rest not in self.revisions and rest != self.commit:
                raise urllib.error.HTTPError(
                    url, 404, 'Not Found', None, None)
            return copy.deepcopy(self.info), {}
        commit, _, query = rest.partition('?')
        if commit != self.commit:
            raise urllib.error.HTTPError(url, 404, 'Not Found', None, None)
        if self.tree_answer is not None:
            return copy.deepcopy(self.tree_answer), {}
        cursor = int(parse_qs(query).get('cursor', ['0'])[0])
        following = cursor + self.page_size
        headers = {}
        if self.endless or following < len(self.entries):
            headers['Link'] = '<{0}&cursor={1}>; rel="next"'.format(
                self.next_page_base, following)
        return copy.deepcopy(self.entries[cursor:following]), headers

    def fetch_range(self, url: str, start: int, end: int) -> bytes:
        return self._hub.fetch_range(url, start, end)


# ---------------------------------------------------------------------------
# An example repository: a split model of three shards whose first shard
# holds the metadata, its projector, and a model of one file of an
# architecture without a measured KV value
# ---------------------------------------------------------------------------

EXAMPLE_REPO = 'example/model-GGUF'
EXAMPLE_COMMIT = 'c' * 40

EXAMPLE_SHARDS = {
    'model-Q4_K_M-00001-of-00003.gguf': gguf_file(
        [('general.architecture', 'qwen4exp'),
         ('qwen4exp.context_length', 1048576)], []),
    'model-Q4_K_M-00002-of-00003.gguf': gguf_file(
        [], [('token_embd.weight', 512), ('blk.0.attn_q.weight', 1024)]),
    'model-Q4_K_M-00003-of-00003.gguf': gguf_file(
        [], [('output.weight', 77)]),
}
EXAMPLE_SHARD_DIGESTS = ('a' * 64, 'b' * 64, 'c' * 64)
EXAMPLE_PROJECTOR = 'mmproj-model-Q8_0.gguf'
EXAMPLE_PROJECTOR_SIZE = 4321
EXAMPLE_ONE_FILE = 'one/model-Q8_0.gguf'
EXAMPLE_ONE_FILE_MODEL = gguf_file(
    [('general.architecture', 'llama'),
     ('llama.context_length', 131072),
     ('llama.block_count', 32),
     ('llama.embedding_length', 4096),
     ('llama.attention.head_count', 32),
     ('llama.attention.head_count_kv', 8)],
    [('token_embd.weight', 256), ('output.weight', 2048)])


def example_repository(**options) -> FakeHuggingFace:
    """The example repository on a made-up Hugging Face. ``options`` are
    those of ``FakeHuggingFace``."""
    hub = FakeHuggingFace(EXAMPLE_REPO, EXAMPLE_COMMIT, **options)
    hub.add('README.md', size=1234, lfs=False)
    for (path, model_file), digest in zip(
            EXAMPLE_SHARDS.items(), EXAMPLE_SHARD_DIGESTS):
        hub.add(path, model_file, sha256=digest)
    hub.add(EXAMPLE_PROJECTOR, size=EXAMPLE_PROJECTOR_SIZE, sha256='d' * 64)
    hub.add(EXAMPLE_ONE_FILE, EXAMPLE_ONE_FILE_MODEL, sha256='e' * 64)
    return hub


# What a record of the split model with its projector stores: the source,
# every shard in order and then the projector, and the summary of the
# headers of the three shards.
EXAMPLE_SOURCE = {
    'huggingface_repo': EXAMPLE_REPO,
    'requested_revision': 'main',
    'revision': EXAMPLE_COMMIT,
    'files': [
        {'role': 'model', 'path': path, 'size': model_file.size,
         'sha256': digest}
        for (path, model_file), digest in zip(
            EXAMPLE_SHARDS.items(), EXAMPLE_SHARD_DIGESTS)
    ] + [{'role': 'mmproj', 'path': EXAMPLE_PROJECTOR,
          'size': EXAMPLE_PROJECTOR_SIZE, 'sha256': 'd' * 64}],
}
EXAMPLE_SUMMARY = {
    'architecture': 'qwen4exp', 'trained_context': 1048576,
    'gpu_weights_bytes': 1024 + 77, 'host_resident_bytes': 512,
    'host_resident_small_bytes': 512, 'mmproj_bytes': EXAMPLE_PROJECTOR_SIZE,
    'kv_bytes_per_token': 25600, 'kv_source': 'measured'}

# And a record of the model of one file, without a projector. Its KV value
# is the bound of its metadata: 32 blocks * 8 heads * (128 + 128) * 2 bytes
# for each token.
EXAMPLE_ONE_FILE_SOURCE = {
    'huggingface_repo': EXAMPLE_REPO,
    'requested_revision': 'main',
    'revision': EXAMPLE_COMMIT,
    'files': [{'role': 'model', 'path': EXAMPLE_ONE_FILE,
               'size': EXAMPLE_ONE_FILE_MODEL.size, 'sha256': 'e' * 64}],
}
EXAMPLE_ONE_FILE_SUMMARY = {
    'architecture': 'llama', 'trained_context': 131072,
    'gpu_weights_bytes': 2048, 'host_resident_bytes': 256,
    'host_resident_small_bytes': 256, 'kv_bytes_per_token': 131072,
    'kv_source': 'upper-bound'}
