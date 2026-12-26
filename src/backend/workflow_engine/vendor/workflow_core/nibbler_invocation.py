"""Nibbler invocation: the shared request construction and answer reading
of a ``nibbler_inference`` node.

A ``nibbler_inference`` node calls a Nibbler server that already runs
(Qwen4-35B-A3B or Mistral 5 Nano) through the server's OpenAI Chat
Completions API. This module is the single implementation of the node's
defaults and rules, so that every caller builds the same request and
reads the answer the same way:

- the Node_Catalog (``catalog/nodes.py``) takes the defaults and the
  address pattern of the ``nibbler_inference`` descriptor from here,
- the LocalServer workflow executor (``src/backend/workflow_engine/
  nibbler_inference.py``, through the vendored copy of this package)
  builds each request and reads each answer with it.

What it holds: the defaults and limits of the node's settings; the
resolvers of the settings that have a rule (the address, the token
budget, the thinking level, the timeout, the API key file and the key);
the fingerprint of the node's Prompt_Set
(:func:`nibbler_prompt_fingerprint`); the request
(:class:`NibblerInvocation`, :func:`build_nibbler_invocation`); the
answer (:func:`parse_nibbler_response`) and the reason of an HTTP error
(:func:`nibbler_http_error`).

What stays with the caller: rendering the prompt template, reading the
captured frames and the key file, the HTTP transport, the verdict of
anomaly mode (``anomaly_invocation.parse_verdict``) and the node result.

Pure module: standard library only, no I/O and no logging, and no import
from this package other than :mod:`.anomaly_invocation`. A caller that
reports the notices about substituted settings passes a ``notice_sink``;
a caller that wants pictures downscaled passes a ``downscaler``.

In anomaly mode the node is an Inspection_Node and a Tunable_Node:
``anomaly_invocation.is_anomaly_mode`` and ``is_tunable_node`` answer for
this node type what :func:`is_nibbler_anomaly_mode` answers, and
``INSPECTION_NODE_TYPES`` holds it. The type id is defined in
:mod:`.anomaly_invocation`, because the import goes one way only, and
stays importable from this module. The fingerprint of the node's
Prompt_Set is :func:`nibbler_prompt_fingerprint`, not
``anomaly_invocation.prompt_fingerprint``: it has a fourth field, the
thinking level.
"""

import base64
import json
import math
from dataclasses import dataclass, field
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Tuple,
)
from urllib.parse import urlsplit

from .anomaly_invocation import (
    ANOMALY_INSTRUCTION_SEPARATOR,
    BEDROCK_JSON_INSTRUCTION,
    LLM_INPUT_PORT,
    LLM_REFERENCE_PORT,
    NODE_TYPE_NIBBLER_INFERENCE,
    coerce_parameter_value,
    fingerprint_payload,
    normalize_system_prompt,
    resolve_max_image_dimension,
    resolve_output_token_budget,
    sends_images,
)


# ---------------------------------------------------------------------------
# The node type, its defaults and its limits
# ---------------------------------------------------------------------------

# ``NODE_TYPE_NIBBLER_INFERENCE``, the node type id and the name of its
# executor binding, is defined in ``anomaly_invocation`` (the tuning rule
# needs it there) and imported above. It stays importable from this
# module: the packaging Lambda and the device processor take it from here.

#: Address of the server's OpenAI-style API when the node names none:
#: Nibbler's own default for Qwen4-35B-A3B. Mistral 5 Nano is served on
#: port 8086.
NIBBLER_DEFAULT_BASE_URL = "http://127.0.0.1:8085/v1"

#: Model name sent when the node names none.
NIBBLER_DEFAULT_MODEL = "qwen4-35b-a3b-nibbler"

#: The model names of the two Nibbler servers, Qwen4-35B-A3B first.
NIBBLER_MODEL_EXAMPLES = ("qwen4-35b-a3b-nibbler", "mistral-5-nano")

#: Catalog regex of ``base_url``: ``http`` or ``https``, a host, an
#: optional path, no user name, no query, no fragment and no white space.
#: Valid in both Python and JavaScript (no named group, no lookaround, no
#: inline flag), because the Portal frontend checks it verbatim.
NIBBLER_BASE_URL_REGEX = r"^https?://[^\s/?#@]+(/[^\s?#]*)?$"

#: Path of the chat completions endpoint below ``base_url``.
NIBBLER_CHAT_COMPLETIONS_PATH = "/chat/completions"

#: Generation parameters forwarded from the binding to the request body,
#: in the order the body carries them.
NIBBLER_GENERATION_PARAMETERS = ("max_tokens", "temperature", "top_p")

#: The thinking levels of the ``reasoning_effort`` setting.
NIBBLER_REASONING_EFFORTS = ("off", "low", "high", "xhigh")

#: Thinking is high unless the node says otherwise, which is also the
#: servers' own default; ``off`` is the fast setting.
NIBBLER_DEFAULT_REASONING_EFFORT = "high"

#: ``max_tokens`` when the node names none. Thinking counts toward the
#: budget: answers measured with ``high`` used up to 535 tokens, so the
#: 256 of ``anomaly_invocation.DEFAULT_MAX_TOKENS`` would cut them off.
NIBBLER_DEFAULT_MAX_TOKENS = 1024

#: The word the request carries as ``reasoning_effort`` for each level.
#: Both servers read these words; the Mistral server maps ``none`` to
#: ``low``.
NIBBLER_REASONING_EFFORT_WIRE = {
    "off": "none",
    "low": "low",
    "high": "high",
    "xhigh": "xhigh",
}

#: Labels of the two pictures of a request that carries a reference.
NIBBLER_INPUT_IMAGE_LABEL = "Input image:"
NIBBLER_REFERENCE_IMAGE_LABEL = "Reference image:"

#: Seconds to wait for the server's answer (``timeout_s``): the default
#: and the bounds of the setting.
NIBBLER_DEFAULT_TIMEOUT_SEC = 60
NIBBLER_MIN_TIMEOUT_SEC = 1
NIBBLER_MAX_TIMEOUT_SEC = 600

#: Seconds to wait for the server to accept the connection, whatever
#: ``timeout_s`` is: a stopped server's port may not refuse a connection
#: but let it time out.
NIBBLER_CONNECT_TIMEOUT_SEC = 5

#: Longest API key, in characters (Nibbler's own limit for a key).
NIBBLER_MAX_API_KEY_CHARS = 4096

#: Longest text taken from a server's answer into a reason.
NIBBLER_MAX_ERROR_MESSAGE_CHARS = 300

#: The first bytes of a PNG file.
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

#: The ``finish_reason`` of a generation that used up ``max_tokens``.
_FINISH_LENGTH = "length"

_NOT_A_CHAT_COMPLETION = "the Nibbler server's answer is not a chat completion"


class NibblerRequestError(ValueError):
    """The node's settings cannot make a request. The message is the
    reason the node records; no request is sent."""


class NibblerResponseError(ValueError):
    """The server's answer cannot be used. The message is the reason the
    node records."""


# ---------------------------------------------------------------------------
# Settings with a rule
# ---------------------------------------------------------------------------

def is_nibbler_anomaly_mode(anomaly_mode: Any) -> bool:
    """True when the node runs in anomaly mode.

    ``anomaly_mode`` is the node's raw parameter value
    (``parameters.get("anomaly_mode")``). The rule of the local VLM/LLM
    node: anomaly mode only when the coerced value is truthy, so absent,
    ``None`` and false keep the freeform path.
    """
    return bool(coerce_parameter_value(anomaly_mode))


def _shown_address(text: str) -> str:
    """``text`` as a reason may show it: what stands before an ``@`` in
    the authority, and what follows a ``?`` or ``#``, is replaced by
    ``***``, so that a credential typed into the address never reaches a
    log or the run metadata."""
    cut = len(text)
    for mark in ("?", "#"):
        index = text.find(mark)
        if 0 <= index < cut:
            cut = index
    tail = text[cut] + "***" if cut < len(text) else ""
    shown = text[:cut]
    scheme_end = shown.find("://")
    start = scheme_end + 3 if scheme_end >= 0 else 0
    slash = shown.find("/", start)
    at = shown.rfind("@", 0, slash if slash >= 0 else len(shown))
    if at >= 0:
        shown = shown[:start if at >= start else 0] + "***" + shown[at:]
    return shown + tail


def _invalid_base_url(text: str) -> NibblerRequestError:
    return NibblerRequestError(
        "invalid base_url {0!r}: expected http(s)://host[:port]/v1 with no "
        "user name, query or fragment".format(_shown_address(text)))


def resolve_nibbler_base_url(raw: Any) -> str:
    """Resolve a configured ``base_url`` into the address requests go to.

    Absent (``None``) or blank ⇒ :data:`NIBBLER_DEFAULT_BASE_URL`.
    Anything else ⇒ its text with surrounding white space and trailing
    ``/`` removed, so that :meth:`NibblerInvocation.url` can append the
    endpoint path.

    Raises :class:`NibblerRequestError` unless the text starts with
    ``http://`` or ``https://``, a host is present, a port (when given)
    is a number, and the text carries no user name or password, no
    query, no fragment and no white space or control character. The
    resolver is never more permissive than the catalog pattern: every
    address it accepts matches :data:`NIBBLER_BASE_URL_REGEX`. The
    reason shows the address without what stands before an ``@`` and
    after a ``?`` or ``#``.
    """
    if raw is None:
        return NIBBLER_DEFAULT_BASE_URL
    text = str(raw).strip()
    if not text:
        return NIBBLER_DEFAULT_BASE_URL
    if (not text.startswith(("http://", "https://"))
            or "?" in text or "#" in text
            or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F
                   for ch in text)):
        raise _invalid_base_url(text)
    try:
        parts = urlsplit(text)
        # ``port`` raises ValueError for a port that is not a number
        # from 0 to 65535.
        host, _port = parts.hostname, parts.port
    except ValueError:
        # ``from None``: the parser's own message can repeat the address.
        raise _invalid_base_url(text) from None
    if not host or "@" in parts.netloc:
        raise _invalid_base_url(text)
    return text.rstrip("/")


def resolve_nibbler_max_tokens(raw: Any) -> Tuple[int, Optional[str]]:
    """Resolve a configured ``max_tokens`` into the node's token budget:
    ``(budget, substitution_notice)``.

    The rule of ``resolve_output_token_budget`` with the node's own
    default: absent (``None``) ⇒ ``(NIBBLER_DEFAULT_MAX_TOKENS, None)``;
    a value that rule accepts (an integral number >= 1, bool excluded) ⇒
    ``(value, None)``; anything else ⇒ the node's default with a notice
    naming the rejected value.
    """
    if raw is None:
        return NIBBLER_DEFAULT_MAX_TOKENS, None
    budget, invalid = resolve_output_token_budget(raw)
    if invalid is None:
        return budget, None
    notice = (
        "invalid max_tokens value {0!r} (expected an integral number "
        ">= 1); substituting the default of {1} tokens".format(
            raw, NIBBLER_DEFAULT_MAX_TOKENS)
    )
    return NIBBLER_DEFAULT_MAX_TOKENS, notice


def resolve_nibbler_reasoning_effort(raw: Any) -> Tuple[str, Optional[str]]:
    """Resolve a configured ``reasoning_effort`` into the thinking level:
    ``(level, substitution_notice)``.

    The rule of ``resolve_output_token_budget``: absent (``None``) ⇒
    ``(NIBBLER_DEFAULT_REASONING_EFFORT, None)``; one of
    :data:`NIBBLER_REASONING_EFFORTS` ⇒ ``(level, None)``; anything else
    ⇒ the default with a notice naming the rejected value, so a value the
    Portal would have refused generates with the documented default
    instead of failing the node.
    """
    if raw is None:
        return NIBBLER_DEFAULT_REASONING_EFFORT, None
    if isinstance(raw, str) and raw in NIBBLER_REASONING_EFFORTS:
        return raw, None
    notice = (
        "invalid reasoning_effort value {0!r} (expected one of {1}); "
        "substituting the default {2!r}".format(
            raw, ", ".join(NIBBLER_REASONING_EFFORTS),
            NIBBLER_DEFAULT_REASONING_EFFORT)
    )
    return NIBBLER_DEFAULT_REASONING_EFFORT, notice


def nibbler_prompt_fingerprint(prompt_set: Mapping[str, Any]) -> str:
    """The fingerprint of a Nibbler node's Prompt_Set: the prompt
    (``prompt`` or ``prompt_template``, ``prompt`` first), ``system_prompt``,
    ``max_tokens`` and ``reasoning_effort``, each as a request carries it.

    An absent or unusable ``max_tokens`` is the node's default budget, an
    absent or unusable ``reasoning_effort`` is the default thinking level,
    and a blank ``system_prompt`` is none. So a caller that holds the raw
    definition, one that holds a compiled binding's parameters (the
    catalog defaults laid under the node's values) and one that holds a
    registration's raw parameters get one fingerprint for one request,
    whatever a definition leaves out. Nothing else about the node
    (address, model, key file, pictures) takes part.
    """
    prompt = prompt_set.get("prompt")
    if prompt is None:
        prompt = prompt_set.get("prompt_template")
    return fingerprint_payload({
        "prompt": str(prompt or ""),
        "system_prompt": normalize_system_prompt(
            prompt_set.get("system_prompt")),
        "max_tokens": resolve_nibbler_max_tokens(
            prompt_set.get("max_tokens"))[0],
        "reasoning_effort": resolve_nibbler_reasoning_effort(
            prompt_set.get("reasoning_effort"))[0],
    })


def resolve_nibbler_timeout(
    raw: Any,
    notice_sink: Optional[Callable[[str], None]] = None,
) -> int:
    """Resolve a configured ``timeout_s`` into the seconds to wait for
    the server's answer.

    ``policy_int``'s rule, capped: absent, blank or invalid (a bool and
    an infinite number included) ⇒ :data:`NIBBLER_DEFAULT_TIMEOUT_SEC`;
    otherwise the integer value, never below
    :data:`NIBBLER_MIN_TIMEOUT_SEC` and never above
    :data:`NIBBLER_MAX_TIMEOUT_SEC`.

    ``notice_sink``, when supplied, is called once with a notice naming
    the rejected value when ``raw`` is replaced by the default because it
    cannot be used: a bool, a value ``int()`` refuses or an infinite
    number. An absent or blank value, a usable number, a clamped number
    and a cut fraction are not reported. The module itself never logs.
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return NIBBLER_DEFAULT_TIMEOUT_SEC
    try:
        if isinstance(raw, bool):
            raise ValueError(raw)
        seconds = int(raw)
    except (TypeError, ValueError, OverflowError):
        if notice_sink is not None:
            notice_sink(
                "invalid timeout_s value {0!r} (expected a whole number of "
                "seconds from {1} to {2}); substituting the default of "
                "{3} s".format(
                    raw, NIBBLER_MIN_TIMEOUT_SEC, NIBBLER_MAX_TIMEOUT_SEC,
                    NIBBLER_DEFAULT_TIMEOUT_SEC))
        return NIBBLER_DEFAULT_TIMEOUT_SEC
    return min(max(NIBBLER_MIN_TIMEOUT_SEC, seconds), NIBBLER_MAX_TIMEOUT_SEC)


def normalize_api_key_file(raw: Any) -> Optional[str]:
    """Normalize a configured ``api_key_file``: absent (``None``) or blank
    ⇒ ``None`` (no key is read and none is sent); anything else ⇒ its
    text without surrounding white space, the path of the key file on the
    device."""
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def validate_api_key(text: Any) -> str:
    """The API key held by the content ``text`` of a key file: the text
    without surrounding white space.

    Raises :class:`NibblerRequestError` when ``text`` is not a string, or
    when the key is empty, longer than :data:`NIBBLER_MAX_API_KEY_CHARS`
    characters or holds a character that is not printable ASCII (space
    to ``~``). The message says which rule failed and never repeats any
    part of the content; the caller puts the path of the file in front
    of it.
    """
    if not isinstance(text, str):
        raise NibblerRequestError("the key is not text")
    key = text.strip()
    if not key:
        raise NibblerRequestError("the key is empty")
    if len(key) > NIBBLER_MAX_API_KEY_CHARS:
        raise NibblerRequestError(
            "the key is longer than {0} characters".format(
                NIBBLER_MAX_API_KEY_CHARS))
    if any(not 0x20 <= ord(ch) <= 0x7E for ch in key):
        raise NibblerRequestError(
            "the key holds a character that is not printable ASCII, for "
            "example a control character, a line break or a byte order "
            "mark")
    return key


# ---------------------------------------------------------------------------
# The request
# ---------------------------------------------------------------------------

def _image_media_type(data: bytes) -> str:
    """The media type of encoded image bytes, from their first bytes: PNG,
    or JPEG, which is also the answer for anything else."""
    if bytes(data[:len(_PNG_MAGIC)]) == _PNG_MAGIC:
        return "image/png"
    return "image/jpeg"


def _text_part(text: str) -> Dict[str, Any]:
    return {"type": "text", "text": text}


def _image_part(media_type: Optional[str], data_b64: str) -> Dict[str, Any]:
    """The content part that carries a picture as a data URI."""
    return {"type": "image_url", "image_url": {
        "url": "data:{0};base64,{1}".format(
            media_type or "image/jpeg", data_b64)}}


@dataclass(frozen=True)
class NibblerInvocation:
    """One chat completions request to a Nibbler server,
    transport-independent.

    ``base_url`` is the resolved address (no trailing ``/``) and
    ``model`` the model name sent. ``prompt`` is the RENDERED prompt,
    already carrying the appended Verdict_Instruction in anomaly mode.
    ``generation`` holds only the generation parameters the body
    forwards, with ``max_tokens`` already resolved to the node's
    token budget. ``image_b64`` / ``reference_b64`` are the
    base64-encoded pictures actually sent (after any downscaling), each
    with its media type; a reference is only ever carried beside an input
    picture. ``reasoning_effort`` is the thinking level, one of
    :data:`NIBBLER_REASONING_EFFORTS`.
    """

    base_url: str
    model: str
    prompt: str
    generation: Dict[str, Any] = field(default_factory=dict)
    image_b64: Optional[str] = None
    image_media_type: Optional[str] = None
    reference_b64: Optional[str] = None
    reference_media_type: Optional[str] = None
    system_prompt: Optional[str] = None
    reasoning_effort: str = NIBBLER_DEFAULT_REASONING_EFFORT
    anomaly_mode: bool = False

    def url(self) -> str:
        """The address the request is posted to."""
        return self.base_url + NIBBLER_CHAT_COMPLETIONS_PATH

    def request_body(self) -> Dict[str, Any]:
        """The exact JSON body of the request, keys in this order:
        ``model``, ``messages``, each present generation parameter in
        :data:`NIBBLER_GENERATION_PARAMETERS` order, ``stream`` (always
        false) and ``reasoning_effort`` (the wire word of the level).

        The user content is the prompt alone; with a picture, the
        picture and then the prompt; with a reference as well, the
        labelled input picture, the labelled reference and then the
        prompt. A system message comes first, and only for a
        ``system_prompt`` that is not blank. ``response_format`` is never
        sent: the Qwen4 server refuses it.
        """
        content: Any
        if self.image_b64 is None:
            content = self.prompt
        elif self.reference_b64 is None:
            content = [
                _image_part(self.image_media_type, self.image_b64),
                _text_part(self.prompt),
            ]
        else:
            content = [
                _text_part(NIBBLER_INPUT_IMAGE_LABEL),
                _image_part(self.image_media_type, self.image_b64),
                _text_part(NIBBLER_REFERENCE_IMAGE_LABEL),
                _image_part(self.reference_media_type, self.reference_b64),
                _text_part(self.prompt),
            ]
        messages: List[Dict[str, Any]] = []
        if self.system_prompt:
            messages.append({"role": "system", "content": self.system_prompt})
        messages.append({"role": "user", "content": content})
        body: Dict[str, Any] = {"model": self.model, "messages": messages}
        for key in NIBBLER_GENERATION_PARAMETERS:
            value = self.generation.get(key)
            if value is not None:
                body[key] = value
        body["stream"] = False
        body["reasoning_effort"] = (
            NIBBLER_REASONING_EFFORT_WIRE[self.reasoning_effort])
        return body


def _resolve_model(raw: Any) -> str:
    """The model name sent: absent or blank ⇒
    :data:`NIBBLER_DEFAULT_MODEL`, anything else ⇒ its text without
    surrounding white space (the server's reported name carries none, and
    the two are compared)."""
    if raw is None:
        return NIBBLER_DEFAULT_MODEL
    return str(raw).strip() or NIBBLER_DEFAULT_MODEL


def build_nibbler_invocation(
    parameters: Mapping[str, Any],
    rendered_prompt: str,
    input_image: Optional[bytes] = None,
    reference_image: Optional[bytes] = None,
    downscaler: Optional[Callable[[bytes, int, str], bytes]] = None,
    notice_sink: Optional[Callable[[str], None]] = None,
) -> NibblerInvocation:
    """Build a :class:`NibblerInvocation` from a node's parameters.

    The arguments mean what they mean for
    ``anomaly_invocation.build_llm_invocation``: ``rendered_prompt`` is
    the node's ``prompt_template`` already rendered by the caller;
    ``input_image`` / ``reference_image`` are the raw frame bytes, or
    ``None`` when the port is unfed.

    The rules:

    - ``base_url`` is resolved first (:func:`resolve_nibbler_base_url`);
      an address that cannot be used raises
      :class:`NibblerRequestError` before anything else happens.
    - Anomaly mode (``anomaly_mode`` truthy, never the default) appends
      the Verdict_Instruction to the rendered prompt; the system prompt
      is never touched.
    - With ``send_images`` unchecked the invocation carries no picture,
      whatever frames are passed. Otherwise the pictures are encoded as
      for the local node: ``max_image_dimension`` is resolved once and,
      when it is configured and a ``downscaler`` is supplied, each
      picture is downscaled BEFORE base64 encoding with
      ``downscaler(data, max_dim, port)`` (``LLM_INPUT_PORT`` /
      ``LLM_REFERENCE_PORT``); a reference is only carried when an input
      picture is present. The media type of a picture is read from the
      bytes that are sent.
    - ``max_tokens`` is resolved to the node's token budget
      (:func:`resolve_nibbler_max_tokens`) and ``reasoning_effort`` to a
      thinking level; ``temperature`` and ``top_p`` are forwarded when
      the node has them.

    The notices about substituted settings are reported to
    ``notice_sink``, when supplied, in the order picture dimension, token
    budget, thinking level; the module itself never logs.
    """
    base_url = resolve_nibbler_base_url(parameters.get("base_url"))

    anomaly_mode = is_nibbler_anomaly_mode(parameters.get("anomaly_mode"))
    prompt = str(rendered_prompt or "")
    if anomaly_mode:
        prompt = (prompt + ANOMALY_INSTRUCTION_SEPARATOR
                  + BEDROCK_JSON_INSTRUCTION)

    max_image_dimension, dimension_notice = resolve_max_image_dimension(
        parameters.get("max_image_dimension"))
    if dimension_notice is not None and notice_sink is not None:
        notice_sink(dimension_notice)

    def _encode(data: Optional[bytes],
                port: str) -> Tuple[Optional[str], Optional[str]]:
        if data is None:
            return None, None
        if max_image_dimension is not None and downscaler is not None:
            data = downscaler(data, max_image_dimension, port)
        return (base64.b64encode(data).decode("ascii"),
                _image_media_type(data))

    image_b64: Optional[str] = None
    image_media_type: Optional[str] = None
    reference_b64: Optional[str] = None
    reference_media_type: Optional[str] = None
    if sends_images(parameters):
        image_b64, image_media_type = _encode(input_image, LLM_INPUT_PORT)
        # A reference is sent only beside an input picture.
        if image_b64 is not None:
            reference_b64, reference_media_type = _encode(
                reference_image, LLM_REFERENCE_PORT)

    budget, budget_notice = resolve_nibbler_max_tokens(
        parameters.get("max_tokens"))
    if budget_notice is not None and notice_sink is not None:
        notice_sink(budget_notice)

    reasoning_effort, effort_notice = resolve_nibbler_reasoning_effort(
        parameters.get("reasoning_effort"))
    if effort_notice is not None and notice_sink is not None:
        notice_sink(effort_notice)

    generation: Dict[str, Any] = {}
    for key in NIBBLER_GENERATION_PARAMETERS:
        value = budget if key == "max_tokens" else parameters.get(key)
        if value is not None:
            generation[key] = value

    return NibblerInvocation(
        base_url=base_url,
        model=_resolve_model(parameters.get("model")),
        prompt=prompt,
        generation=generation,
        image_b64=image_b64,
        image_media_type=image_media_type,
        reference_b64=reference_b64,
        reference_media_type=reference_media_type,
        system_prompt=normalize_system_prompt(parameters.get("system_prompt")),
        reasoning_effort=reasoning_effort,
        anomaly_mode=anomaly_mode,
    )


# ---------------------------------------------------------------------------
# The answer
# ---------------------------------------------------------------------------

class NibblerAnswer(NamedTuple):
    """The answer of a chat completion (:func:`parse_nibbler_response`).

    ``text`` is ``choices[0].message.content``, never the reasoning.
    ``model`` is the model name the server reports, ``finish_reason`` the
    reason the generation ended and ``generation_metrics`` the token
    counts and timings the server names; each is ``None`` when the answer
    does not carry it.
    """

    text: str
    model: Optional[str]
    finish_reason: Optional[str]
    generation_metrics: Optional[Dict[str, Any]]


def _clip(text: str) -> str:
    """``text`` cut to :data:`NIBBLER_MAX_ERROR_MESSAGE_CHARS`
    characters."""
    if len(text) <= NIBBLER_MAX_ERROR_MESSAGE_CHARS:
        return text
    return text[:NIBBLER_MAX_ERROR_MESSAGE_CHARS - 3] + "..."


def _token_count(value: Any) -> Optional[int]:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _milliseconds(value: Any) -> Optional[Any]:
    if (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0):
        return value
    return None


def _generation_metrics(payload: Mapping[str, Any],
                        finish_reason: Optional[str]
                        ) -> Optional[Dict[str, Any]]:
    """The token counts and timings an answer names, under the local
    node's ``generation_metrics`` names. Best effort: a field that is
    missing or not a usable number is left out, and ``None`` is returned
    when the answer names none."""
    usage = payload.get("usage")
    timings = payload.get("timings")
    found = (
        ("prompt_tokens", _token_count(usage.get("prompt_tokens"))
         if isinstance(usage, dict) else None),
        ("output_tokens", _token_count(usage.get("completion_tokens"))
         if isinstance(usage, dict) else None),
        ("prefill_ms", _milliseconds(timings.get("prompt_ms"))
         if isinstance(timings, dict) else None),
        ("decode_ms", _milliseconds(timings.get("predicted_ms"))
         if isinstance(timings, dict) else None),
    )
    metrics: Dict[str, Any] = {
        name: value for name, value in found if value is not None}
    if finish_reason is not None:
        metrics["truncated"] = finish_reason == _FINISH_LENGTH
    return metrics or None


def parse_nibbler_response(payload: Any,
                           invocation: NibblerInvocation) -> NibblerAnswer:
    """Read the parsed JSON body ``payload`` of an HTTP 200 answer to
    ``invocation``.

    The answer text is ``choices[0].message.content``; ``null`` is an
    empty answer (the Nibbler servers write ``null`` for it), and
    ``reasoning_content`` is never read.

    Raises :class:`NibblerResponseError`, in this order:

    - for a body that is not a JSON object;
    - when the server reports a model name other than
      ``invocation.model``: a Nibbler server answers whatever name it is
      sent, so this is how an address that points at the other model's
      server shows;
    - for a body without ``choices[0].message``, or whose ``content`` is
      neither a string nor ``null``;
    - for an empty answer whose ``finish_reason`` is ``length``: the
      tokens were used up before the answer began, and an empty answer
      would hide that.

    An empty answer with any other ``finish_reason`` is an empty answer.
    """
    if not isinstance(payload, dict):
        raise NibblerResponseError(_NOT_A_CHAT_COMPLETION)
    served = payload.get("model")
    if not isinstance(served, str) or not served.strip():
        served = None
    if served is not None and served != invocation.model:
        raise NibblerResponseError(
            "the server at {0} answered for model {1!r}, not the configured "
            "{2!r}".format(invocation.base_url, _clip(served),
                           invocation.model))
    choices = payload.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices else None
    message = choice.get("message") if isinstance(choice, dict) else None
    if not isinstance(message, dict):
        raise NibblerResponseError(_NOT_A_CHAT_COMPLETION)
    content = message.get("content")
    if content is None:
        content = ""
    if not isinstance(content, str):
        raise NibblerResponseError(_NOT_A_CHAT_COMPLETION)
    finish_reason = choice.get("finish_reason")
    if not isinstance(finish_reason, str):
        finish_reason = None
    if not content and finish_reason == _FINISH_LENGTH:
        raise NibblerResponseError(
            "max_tokens {0} was used up before the answer began "
            "(reasoning_effort {1}); raise max_tokens or lower "
            "reasoning_effort".format(
                invocation.generation.get("max_tokens"),
                invocation.reasoning_effort))
    return NibblerAnswer(
        text=content,
        model=served,
        finish_reason=finish_reason,
        generation_metrics=_generation_metrics(payload, finish_reason),
    )


def nibbler_http_error(status: Any, body: Any,
                       invocation: NibblerInvocation) -> str:
    """The reason of an answer to ``invocation`` whose HTTP status is not
    200.

    ``body`` is the answer's body as bytes or text. The reason ends with
    the server's own message, ``error.message`` of a JSON body (or
    ``error`` when that is a string), else with the body itself; white
    space is collapsed and the text is cut to
    :data:`NIBBLER_MAX_ERROR_MESSAGE_CHARS` characters. Never raises.
    """
    if isinstance(body, (bytes, bytearray)):
        text = bytes(body).decode("utf-8", "replace")
    elif body is None:
        text = ""
    else:
        text = str(body)
    detail = text
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        parsed = None
    if isinstance(parsed, dict):
        error = parsed.get("error")
        message = error.get("message") if isinstance(error, dict) else error
        if isinstance(message, str) and message.strip():
            detail = message
    detail = " ".join(detail.split())
    return (
        "Nibbler server at {0} returned HTTP {1} for model '{2}': {3}".format(
            invocation.base_url, status, invocation.model,
            _clip(detail) if detail else "(empty body)"))
