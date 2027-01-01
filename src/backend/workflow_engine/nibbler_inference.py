#
#  Copyright 2025 Amazon Web Services, Inc.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
#   Unless required by applicable law or agreed to in writing, software
#   distributed under the License is distributed on an "AS IS" BASIS,
#   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#

"""Nibbler inference: the device side of the ``nibbler_inference``
executor binding.

A ``nibbler_inference`` node is a client of a Nibbler server that already
runs (Qwen4-35B-A3B or Mistral 5 Nano) and is reached through the
server's OpenAI Chat Completions API. DDA does not install, start or load
the server. The node's defaults, its request and the reading of its
answer are the shared rules of ``workflow_core.nibbler_invocation``; this
module adds what only the device does:

- :func:`read_api_key` reads the optional API key from the file the node
  names (``api_key_file``), at each run.
- :func:`_default_nibbler_invoker` is the HTTP transport: one ``POST``
  with the standard library's ``http.client``. It reads no proxy from the
  environment, follows no redirect and makes one attempt.
- :func:`invoke_nibbler` is the node's request path, from the key file
  to the parsed answer: it reads the key, resolves the timeout, sends
  the request through the transport and reads the status and the body.
  It returns the answer, or raises :class:`NibblerInvocationFailed`
  with the reason the node records. A run and a replay of the node (a
  tuning score job) both send through it, so the two cannot differ in
  address, key handling, timeout or the text of a failure.
- :class:`NibblerInferenceProcessor` runs a compiled document's
  ``nibbler_inference`` bindings for the WorkflowExecutor and records
  each node's result under ``metadata["nibbler"][<nodeId>]``.

A failure of a node is recorded as ``{"error": reason}`` and never
raised, so the other bindings and the run continue.

The API key is sent as the request's Bearer token and goes nowhere else:
no log line and no reason of a failure holds it. A reason is never built
from the text of an exception raised while the key is part of the
request (``http.client`` quotes a header value it refuses), and where a
reason quotes the server's own words the key is replaced by ``***``.
:func:`invoke_nibbler` does not return the key: it returns a function
that replaces the key in a text. The text of an answer is the model's
and is recorded as it came.

An answered invocation of anomaly mode is handed to the tuning sample
export (:func:`_export_sample`), when the executor passes the run's
export context. The export gets a check for the key and never the key,
and a sample whose answer or recorded metadata holds the key is not
exported. Nothing of the export can change a node's result: it is
contained, and without a context it is not even imported.

The module imports the standard library and the vendored ``workflow_core``
(``anomaly_invocation``, ``nibbler_invocation``) only, and never
``workflow_engine.output_bindings`` or the package
``workflow_engine.tuning`` at module level: ``output_bindings`` imports
this module's binding name, and this module has to import where
``output_bindings``, the tuning package and what they need are not
installed. Both are imported inside the function that uses them.
"""

import http.client
import json
import logging
import socket
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

from workflow_engine.vendor.workflow_core.anomaly_invocation import (
    LLM_INPUT_PORT,
    LLM_REFERENCE_PORT,
    UnresolvedPlaceholderError,
    parse_verdict,
    render_prompt,
    sends_images,
)
from workflow_engine.vendor.workflow_core.nibbler_invocation import (
    NIBBLER_CONNECT_TIMEOUT_SEC,
    NIBBLER_DEFAULT_TIMEOUT_SEC,
    NODE_TYPE_NIBBLER_INFERENCE,
    NibblerAnswer,
    NibblerInvocation,
    NibblerRequestError,
    NibblerResponseError,
    build_nibbler_invocation,
    nibbler_http_error,
    normalize_api_key_file,
    parse_nibbler_response,
    resolve_nibbler_timeout,
    validate_api_key,
)

logger = logging.getLogger(__name__)

#: The executor binding this module runs. Its name is the node type id.
BINDING_NIBBLER_INFERENCE = NODE_TYPE_NIBBLER_INFERENCE

#: The section of the run metadata that holds the nodes' results:
#: ``metadata["nibbler"][<nodeId>]``.
METADATA_SECTION = "nibbler"

#: Longest answer body taken from a server. A chat completion is a few
#: kilobytes; a longer body is not read as one.
NIBBLER_MAX_RESPONSE_BYTES = 8 * 1024 * 1024

#: Longest API key file, in bytes. A key has at most
#: ``NIBBLER_MAX_API_KEY_CHARS`` (4096) characters; the rest is room for
#: white space around it.
_API_KEY_FILE_MAX_BYTES = 16 * 1024

#: What stands in a reason where the server's words repeated the API key.
_KEY_MASK = "***"


class NibblerTransportError(Exception):
    """The request brought back no answer. The message is the reason the
    node records; it never holds the API key."""


class NibblerConnectError(NibblerTransportError):
    """The server did not accept the connection: it refused it, its name
    was not found, the TLS handshake failed, it did not accept within
    ``NIBBLER_CONNECT_TIMEOUT_SEC``, or its address cannot be used. Only
    the connection step of the transport raises it. A server that
    accepted the connection and then did not answer, or lost the
    connection, is a :class:`NibblerTransportError` that is not this
    one."""


class NibblerInvocationFailed(Exception):
    """An invocation brought back no answer the node can use
    (:func:`invoke_nibbler`).

    The message is the reason the node records, with the API key already
    replaced by ``***``. ``connect_failed`` is true only when the
    transport could not connect to the server
    (:class:`NibblerConnectError`)."""

    def __init__(self, reason: str, connect_failed: bool = False) -> None:
        super().__init__(reason)
        self.connect_failed = connect_failed


# ---------------------------------------------------------------------------
# The API key file
# ---------------------------------------------------------------------------

def read_api_key(path: str) -> str:
    """The API key held by the file at ``path``.

    The file is read at each call, so a changed key needs no restart. Its
    content is decoded as UTF-8 and checked by ``validate_api_key``: at
    most 4096 characters of printable ASCII once surrounding white space
    is removed.

    Raises :class:`NibblerRequestError` for every failure. The message
    names the path and never the content: ``could not read the API key
    file {path}: {os error}`` for a file that is missing or unreadable,
    ``API key file {path}: {rule}`` for a content that is not a key.
    """
    try:
        with open(path, "rb") as key_file:
            data = key_file.read(_API_KEY_FILE_MAX_BYTES + 1)
    except (OSError, ValueError) as error:
        # ValueError: a path the operating system cannot take, for
        # example one with a null character.
        raise NibblerRequestError(
            "could not read the API key file {0}: {1}".format(
                path, error)) from None
    if len(data) > _API_KEY_FILE_MAX_BYTES:
        raise NibblerRequestError(
            "API key file {0}: the file is larger than {1} bytes".format(
                path, _API_KEY_FILE_MAX_BYTES))
    try:
        text: Any = data.decode("utf-8")
    except UnicodeDecodeError:
        # Not text: ``validate_api_key`` says so. The decoder's own
        # message would quote a byte of the content.
        text = None
    try:
        return validate_api_key(text)
    except NibblerRequestError as error:
        # One of ``validate_api_key``'s fixed texts, which name the rule
        # and never repeat the content.
        raise NibblerRequestError(
            "API key file {0}: {1}".format(path, error)) from None


# ---------------------------------------------------------------------------
# The transport
# ---------------------------------------------------------------------------

def _could_not_connect(base_url: str, reason: str) -> str:
    return (
        "could not connect to the Nibbler server at {0}: {1}. Check that "
        "the server is running and that this model is the one loaded in "
        "Nibbler.".format(base_url, reason))


def _request_failed(base_url: str, error: BaseException) -> str:
    """The reason of a request that ended without a complete answer.

    Only the class of ``error`` is named. Its text can quote the request,
    and the request carries the API key."""
    return (
        "the connection to the Nibbler server at {0} failed before the "
        "answer was complete ({1})".format(base_url, type(error).__name__))


def _os_error_words(error: OSError) -> str:
    """The operating system's words for ``error`` (``Connection
    refused``), or its class name when it carries none."""
    words = error.strerror
    if isinstance(words, str) and words.strip():
        return words.strip()
    return type(error).__name__


def _default_nibbler_invoker(
    invocation: NibblerInvocation,
    api_key: Optional[str] = None,
    timeout_s: float = NIBBLER_DEFAULT_TIMEOUT_SEC,
) -> Tuple[int, bytes]:
    """POST ``invocation`` to its Nibbler server and return the answer as
    ``(status, body)``, whatever the status is.

    The request goes to ``invocation.url()`` with ``invocation.
    request_body()`` as its JSON body, ``Content-Type`` and ``Accept``
    ``application/json`` and, when ``api_key`` is given, ``Authorization:
    Bearer <key>``. ``http.client`` adds ``Host``, ``Content-Length`` and
    ``Accept-Encoding: identity``; nothing else is sent. The server gets
    ``NIBBLER_CONNECT_TIMEOUT_SEC`` to accept the connection and then
    ``timeout_s`` seconds for each step of the answer. At most
    ``NIBBLER_MAX_RESPONSE_BYTES + 1`` bytes of the body are returned, so
    a caller can tell a body that is too long.

    Raises :class:`NibblerTransportError` with one of three reasons and
    nothing else: the server could not be reached, it did not answer in
    time, or the connection ended before the answer was complete. The
    first is raised as its subclass :class:`NibblerConnectError`, so a
    caller can tell a server that cannot be reached from one that
    accepted the connection. The connection and the request are two
    steps because the key is only part of the second: the first may show
    the operating system's words, the second names the class of an
    exception and never its text.
    """
    base_url = invocation.base_url
    connection = None
    try:
        try:
            address = urlsplit(base_url)
            connection_class = (
                http.client.HTTPSConnection if address.scheme == "https"
                else http.client.HTTPConnection)
            connection = connection_class(
                address.hostname, address.port,
                timeout=NIBBLER_CONNECT_TIMEOUT_SEC)
            connection.connect()
        except socket.timeout:
            raise NibblerConnectError(_could_not_connect(
                base_url,
                "the server did not accept the connection within {0} "
                "s".format(NIBBLER_CONNECT_TIMEOUT_SEC))) from None
        except OSError as error:
            # Refused, a name that is not found, a TLS failure.
            raise NibblerConnectError(_could_not_connect(
                base_url, _os_error_words(error))) from None
        except Exception as error:  # noqa: BLE001 - not an OSError
            # An address that cannot be used, for example a host name
            # the resolver cannot be given.
            raise NibblerConnectError(_could_not_connect(
                base_url, type(error).__name__)) from None

        try:
            connection.sock.settimeout(timeout_s)
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            if api_key:
                headers["Authorization"] = "Bearer " + api_key
            connection.request(
                "POST",
                urlsplit(invocation.url()).path,
                body=json.dumps(invocation.request_body()).encode("utf-8"),
                headers=headers,
            )
            response = connection.getresponse()
            status = response.status
            body = response.read(NIBBLER_MAX_RESPONSE_BYTES + 1)
            # ``read`` with a size returns what arrived when the
            # connection ends before the announced Content-Length;
            # ``length`` is what is still missing then.
            if response.length and len(body) <= NIBBLER_MAX_RESPONSE_BYTES:
                raise http.client.IncompleteRead(body, response.length)
        except socket.timeout:
            raise NibblerTransportError(
                "the Nibbler server at {0} did not answer within {1} "
                "s".format(base_url, timeout_s)) from None
        except Exception as error:  # noqa: BLE001 - reported by its class only
            raise NibblerTransportError(
                _request_failed(base_url, error)) from None
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:  # noqa: BLE001 - nothing left to report
                pass
    return status, body


# ---------------------------------------------------------------------------
# The processor
# ---------------------------------------------------------------------------

def _emit_duration(
    duration_sink: Optional[Callable[[Optional[str], float], None]],
    node_id: Optional[str],
    elapsed_ms: float,
) -> None:
    """Report a binding invocation's elapsed milliseconds to
    ``duration_sink`` (node_id, elapsed_ms), contained.

    A copy of ``output_bindings._emit_duration``, which this module
    cannot import: a None sink is a no-op; a raising sink is caught and
    logged at debug, never affecting the binding outcome
    (node-execution-timing Requirements 1.3, 1.7)."""
    if duration_sink is None:
        return
    try:
        duration_sink(node_id, elapsed_ms)
    except Exception:  # noqa: BLE001 - timing is best-effort
        logger.debug(
            "Binding duration_sink raised for node %s; ignored",
            node_id, exc_info=True,
        )


def _downscale_frame_or_original(
    data: bytes, max_dim: int, node_id: Any, port: str
) -> bytes:
    """``data`` downscaled to ``max_dim`` by the local node's
    ``output_bindings.downscale_image_bytes``; when that fails, one
    WARNING and the ORIGINAL bytes, so the request still goes out.

    ``output_bindings`` is imported here and not at module level (see the
    module docstring). Where it, or Pillow, is not installed the picture
    is sent as it was captured."""
    try:
        from workflow_engine.output_bindings import downscale_image_bytes

        return downscale_image_bytes(data, max_dim)
    except Exception as error:  # noqa: BLE001 - downscaling is best-effort
        logger.warning(
            "Nibbler inference node '%s': downscaling the captured '%s' "
            "frame to max_image_dimension %s failed (%s); sending the "
            "original image", node_id, port, max_dim, error,
        )
        return data


def _failure(
    node_id: Any,
    reason: str,
    generated_text: Optional[str] = None,
) -> Dict[str, Any]:
    """The result of a node that failed, logged with one ERROR line.

    ``reason`` arrives without the API key: a reason that can quote the
    server's words comes from :func:`invoke_nibbler`, or went through
    its mask, which replace the key by ``***``. ``generated_text`` is
    kept when an answer arrived."""
    logger.error(
        "Nibbler inference node %s failed: %s; other bindings are "
        "unaffected", node_id, reason,
    )
    outcome: Dict[str, Any] = {"error": reason}
    if generated_text is not None:
        outcome["generated_text"] = generated_text
    return outcome


def _body_without_key(body: Any, api_key: Optional[str]) -> Any:
    """The body of an answer as a reason may quote it: unchanged without
    a key; with one, its text with the key replaced by ``***``.

    Used before ``nibbler_http_error`` cuts the server's words to their
    length: a key that was cut would not be found afterwards."""
    if not api_key:
        return body
    if isinstance(body, (bytes, bytearray)):
        body = bytes(body).decode("utf-8", "replace")
    if isinstance(body, str):
        return body.replace(api_key, _KEY_MASK)
    return body


def _json_body(body: Any) -> Any:
    """The parsed JSON body of an answer, or ``None`` when the body is
    longer than :data:`NIBBLER_MAX_RESPONSE_BYTES` or is not JSON;
    ``parse_nibbler_response`` gives the reason of a ``None``."""
    if (not isinstance(body, (bytes, bytearray, str))
            or len(body) > NIBBLER_MAX_RESPONSE_BYTES):
        return None
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        return None


def no_verdict_reason(text: Optional[str]) -> str:
    """The reason the node records for an answer of anomaly mode that
    holds no verdict.

    The node's own text, not the shared parser's message, which names
    Bedrock. It carries an excerpt of the answer, its first 200
    characters. A caller that holds the mask of :func:`invoke_nibbler`
    passes the reason through it, because the answer can repeat the
    key."""
    return (
        "the model's answer did not contain the expected JSON "
        "object {{\"is_anomalous\": ..., \"confidence\": ...}}: "
        "{0!r}".format((text or "")[:200]))


def invoke_nibbler(
    invocation: NibblerInvocation,
    parameters: Mapping[str, Any],
    invoker: Optional[Callable[..., Tuple[int, bytes]]] = None,
    notice_sink: Optional[Callable[[str], None]] = None,
) -> Tuple[NibblerAnswer, Callable[[str], str]]:
    """Send ``invocation`` to its Nibbler server and return ``(answer,
    mask)``: the node's request path, from the key file to the parsed
    answer.

    ``parameters`` are the node's settings; ``api_key_file`` and
    ``timeout_s`` are read from them. In this order: the API key is read
    from the key file, when the node names one; ``timeout_s`` is
    resolved, and a value that cannot be used is reported to
    ``notice_sink``; the request is sent once by ``invoker``, called as
    ``invoker(invocation, api_key=..., timeout_s=...)``, or by
    :func:`_default_nibbler_invoker` when none is given; a status other
    than 200 is a failure; the body is read as a chat completion.

    ``answer`` is the :class:`NibblerAnswer`. ``mask(text)`` is ``text``
    with the API key replaced by ``***``, and ``text`` unchanged when
    the node has no key file. The key itself is not returned.

    Raises :class:`NibblerInvocationFailed` for every failure, with the
    reason the node records, the key already replaced: a key file that
    cannot be read or holds no key; a server that cannot be reached
    (``connect_failed`` is true for this one only); no answer in time or
    a lost connection; any other exception of an injected invoker, named
    by its class only; a status other than 200; an answer that is not a
    usable chat completion."""
    api_key: Optional[str] = None

    def mask(text: str) -> str:
        if api_key:
            return text.replace(api_key, _KEY_MASK)
        return text

    key_file = normalize_api_key_file(parameters.get("api_key_file"))
    if key_file is not None:
        try:
            api_key = read_api_key(key_file)
        except NibblerRequestError as error:
            raise NibblerInvocationFailed(mask(str(error))) from None
    timeout_s = resolve_nibbler_timeout(
        parameters.get("timeout_s"), notice_sink=notice_sink)
    try:
        status, body = (invoker or _default_nibbler_invoker)(
            invocation, api_key=api_key, timeout_s=timeout_s)
    except NibblerConnectError as error:
        raise NibblerInvocationFailed(
            mask(str(error)), connect_failed=True) from None
    except NibblerTransportError as error:
        raise NibblerInvocationFailed(mask(str(error))) from None
    except Exception as error:  # noqa: BLE001 - an injected invoker
        raise NibblerInvocationFailed(
            mask(_request_failed(invocation.base_url, error))) from None
    if status != 200:
        raise NibblerInvocationFailed(mask(nibbler_http_error(
            status, _body_without_key(body, api_key), invocation)))
    try:
        answer = parse_nibbler_response(_json_body(body), invocation)
    except NibblerResponseError as error:
        raise NibblerInvocationFailed(mask(str(error))) from None
    return answer, mask


def _export_sample(
    export_context: Any,
    node_id: Any,
    invocation: NibblerInvocation,
    parameters: Mapping[str, Any],
    text: str,
    metadata: Any,
    mask: Callable[[str], str],
    verdict: Optional[Mapping[str, Any]] = None,
    parse_error: Optional[str] = None,
) -> None:
    """Hand an answered invocation of anomaly mode to the tuning sample
    export, contained.

    ``export_context`` is the run identity the executor passes; without
    one nothing is exported and nothing is imported. ``text`` is the
    answer, ``metadata`` the run metadata the prompt was rendered from,
    and ``verdict`` or ``parse_error`` what the node made of the answer.
    ``mask`` is the mask of :func:`invoke_nibbler`: the export gets a
    check made from it, which says whether a text holds the API key, and
    never the key.

    The tuning package is imported here and not at module level (see the
    module docstring). Where it is not installed, or when the export
    fails, the failure is logged at DEBUG and dropped: the node's result
    is what it is without an export."""
    if export_context is None:
        return
    try:
        from workflow_engine.tuning.sample_export import (
            export_nibbler_sample,
        )

        export_nibbler_sample(
            export_context, node_id, invocation, parameters, text, metadata,
            verdict=verdict, parse_error=parse_error,
            holds_key=lambda value: mask(value) != value,
        )
    except Exception:  # noqa: BLE001 - the export never touches the run
        logger.debug(
            "Nibbler inference node %s: the tuning sample export failed; "
            "the node's result is unaffected", node_id, exc_info=True)


def _metrics_words(metrics: Optional[Dict[str, Any]]) -> str:
    """The generation metrics of an answer as the run log shows them.
    Only what the server reported is named."""
    if not metrics:
        return "the server reported no generation metrics"
    words = []
    for key, label, unit in (
        ("prompt_tokens", "prompt tokens", ""),
        ("output_tokens", "output tokens", ""),
        ("prefill_ms", "prefill", " ms"),
        ("decode_ms", "decode", " ms"),
    ):
        if key in metrics:
            words.append("{0} {1}{2}".format(label, metrics[key], unit))
    truncated = metrics.get("truncated")
    if truncated is True:
        words.append("output truncated at max_tokens")
    elif truncated is False:
        words.append("output not truncated")
    return ", ".join(words)


class NibblerInferenceProcessor:
    """Runs a compiled document's ``nibbler_inference`` bindings.

    Called by the WorkflowExecutor after a successful pipeline run: after
    the Bedrock processor and the local LLM processor, and before the
    output bindings evaluate. The invoker is injectable so tests can run
    without HTTP; it is called as ``invoker(invocation, api_key=...,
    timeout_s=...)`` and returns ``(status, body)``.
    """

    def __init__(
        self,
        invoker: Optional[Callable[..., Tuple[int, bytes]]] = None,
    ) -> None:
        self._invoker = invoker or _default_nibbler_invoker

    def bindings(self, document: dict) -> List[dict]:
        return [
            binding
            for binding in ((document or {}).get("executorBindings") or [])
            if isinstance(binding, dict)
            and binding.get("binding") == BINDING_NIBBLER_INFERENCE
        ]

    def process(
        self,
        document: dict,
        tag_values: dict,
        work_dir: Optional[str] = None,
        duration_sink: Optional[Callable[[Optional[str], float], None]] = None,
        export_context: Any = None,
    ) -> Dict[str, Any]:
        """Run every nibbler_inference binding and return the run's
        metadata with each node's result under
        ``metadata['nibbler'][nodeId]``.

        ``tag_values`` is copied, and returned as it is for a document
        without a nibbler_inference binding. ``work_dir`` is the per-run
        work directory substituted for the ``{work_dir}`` placeholder in
        a binding's ``capturePaths``.

        Never raises: a binding failure is recorded as that node's
        ``{'error': reason}`` and processing continues with the remaining
        bindings. The bindings run in ``executorBindings`` order and the
        results merge progressively, so a later binding's prompt may
        reference an earlier node's output (for example
        ``{nibbler.node1.generated_text}``).

        A result that carries a verdict (anomaly mode) has its
        ``is_anomalous``/``confidence`` ALSO merged FLAT into the
        metadata, as the Bedrock and local LLM processors do, so
        downstream filters, conditionals and outputs gate on them. Flat
        keys follow the documented last-writer-wins convention.

        ``duration_sink`` (optional) receives ``(node_id, elapsed_ms)``
        for every binding, measured with the monotonic clock and
        reported in a ``try/finally``.

        ``export_context`` (optional; default None, no tuning sample
        export) is the run identity (``tuning.sample_export.
        ExportContext``) that an exported tuning sample is attributed
        to. With one, each answered binding of anomaly mode whose
        request carried a picture is offered to the sample export; the
        results, the requests and the log lines of the node are the same
        with and without it."""
        metadata = dict(tag_values or {})
        bindings = self.bindings(document)
        if not bindings:
            return metadata
        recorded = metadata.get(METADATA_SECTION)
        metadata[METADATA_SECTION] = (
            dict(recorded) if isinstance(recorded, dict) else {})
        for binding in bindings:
            node_id = binding.get("nodeId")
            started = time.monotonic()
            try:
                outcome = self._run_one(
                    binding, metadata, work_dir,
                    export_context=export_context)
            except Exception as error:  # noqa: BLE001 - recorded, never raised
                # Named by its class only: the key may have been in
                # scope where it was raised.
                outcome = _failure(
                    node_id,
                    "unexpected failure ({0})".format(type(error).__name__))
            finally:
                _emit_duration(
                    duration_sink, node_id,
                    (time.monotonic() - started) * 1000.0,
                )
            metadata[METADATA_SECTION][node_id] = outcome
            for key in ("is_anomalous", "confidence"):
                if key in outcome:
                    metadata[key] = outcome[key]
        return metadata

    def _run_one(
        self,
        binding: dict,
        metadata: Dict[str, Any],
        work_dir: Optional[str] = None,
        export_context: Any = None,
    ) -> Dict[str, Any]:
        node_id = binding.get("nodeId")
        parameters = dict(binding.get("parameters") or {})
        try:
            rendered_prompt = render_prompt(
                str(parameters.get("prompt_template") or ""), metadata
            )
        except UnresolvedPlaceholderError as error:
            # No request for a prompt that cannot be rendered.
            return _failure(
                node_id, "unresolved placeholder {0}".format(error.name))
        # The captured frames, on the local node's terms: a port without
        # a capture path is unfed and sends nothing; a fed port whose
        # frame cannot be read FAILS CLOSED, because an answer about a
        # picture the model never saw would look like any other answer.
        # With ``send_images`` unchecked the frames are not read at all.
        frames: Dict[str, bytes] = {}
        if sends_images(parameters):
            capture_paths = binding.get("capturePaths") or {}
            for port in (LLM_INPUT_PORT, LLM_REFERENCE_PORT):
                path = capture_paths.get(port)
                if not path:
                    continue
                if work_dir:
                    path = path.replace("{work_dir}", work_dir)
                try:
                    with open(path, "rb") as frame_file:
                        frames[port] = frame_file.read()
                except OSError as error:
                    return _failure(
                        node_id,
                        "Nibbler inference node '{0}' could not read the "
                        "captured '{1}' frame from {2}: {3}".format(
                            node_id, port, path, error))
        # The request, by the shared builder: the address, the appended
        # verdict instruction of anomaly mode, the pictures (downscaled
        # before they are encoded) and the generation settings. A setting
        # the Portal would have refused falls back to its default with a
        # notice, logged here as a WARNING.
        try:
            invocation = build_nibbler_invocation(
                parameters,
                rendered_prompt,
                frames.get(LLM_INPUT_PORT),
                frames.get(LLM_REFERENCE_PORT),
                downscaler=(
                    lambda data, max_dim, frame_port: (
                        _downscale_frame_or_original(
                            data, max_dim, node_id, frame_port))
                ),
                notice_sink=(
                    lambda notice: logger.warning(
                        "Nibbler inference node %s: %s", node_id, notice)
                ),
            )
        except NibblerRequestError as error:
            # An address that cannot be used.
            return _failure(node_id, str(error))
        # The request path, shared with a replay of the node: the key
        # file, the timeout, the transport, the status and the answer.
        # Every reason it raises has the key replaced already.
        try:
            answer, mask = invoke_nibbler(
                invocation,
                parameters,
                self._invoker,
                notice_sink=(
                    lambda notice: logger.warning(
                        "Nibbler inference node %s: %s", node_id, notice)
                ),
            )
        except NibblerInvocationFailed as error:
            return _failure(node_id, str(error))
        logger.info(
            "Nibbler inference node %s answered (model %s): %s",
            node_id, answer.model or invocation.model,
            _metrics_words(answer.generation_metrics),
        )
        outcome: Dict[str, Any] = {"generated_text": answer.text}
        if invocation.anomaly_mode:
            # An answer arrived, so what the node sent and what the model
            # said is offered to the tuning sample export: with the
            # verdict, or with the node's reason when the answer holds
            # none. Contained, and inert without an export context.
            try:
                verdict = parse_verdict(answer.text)
            except ValueError:
                # Recorded, never raised. The reason is the node's own
                # text, not the shared parser's message, which names
                # Bedrock. It carries an excerpt of the answer, with the
                # key replaced where the answer repeats it; the answer
                # itself is kept, so the run metadata shows what the
                # model said.
                reason = mask(no_verdict_reason(answer.text))
                outcome = _failure(
                    node_id, reason, generated_text=answer.text)
                _export_sample(
                    export_context, node_id, invocation, parameters,
                    answer.text, metadata, mask, parse_error=reason)
            else:
                outcome.update(verdict)
                _export_sample(
                    export_context, node_id, invocation, parameters,
                    answer.text, metadata, mask, verdict=verdict)
        if answer.model is not None:
            outcome["model"] = answer.model
        if answer.generation_metrics is not None:
            outcome["generation_metrics"] = answer.generation_metrics
        return outcome
