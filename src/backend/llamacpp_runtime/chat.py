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
"""The chat request to a llama.cpp engine and what its answer means
(llamacpp-engine-support).

Pure functions: none of them sends a request, and each reads what the
engine sent as data.

* :func:`build_chat_request`: the body of ``POST /v1/chat/completions`` for
  a prompt, with an image or with an image and a reference image, in the
  content order the vLLM runtime uses, or with a video after the prompt,
  and with the chat-template arguments of a reasoning effort
  (:func:`reasoning_arguments`).
* :func:`parse_chat_response`: the answer of a non-streaming response. The
  answer is ``choices[0].message.content`` and never the reasoning; the
  reasoning text comes back beside it.
* :func:`parse_stream_line`: what one line of a streamed response is. Only
  a chunk with answer text yields a token.
* :func:`breakdown_from_response`: the timing and token counts of a
  response as the ``GenerationPhaseBreakdown`` of the vLLM runtime.

The errors are the vLLM runtime's ``GenerationError``, which the device API
already maps. None of those raised here is retryable.
"""
import base64
import json
import math
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Sequence

from llamacpp_runtime.constants import (
    DEFAULT_REASONING_EFFORT,
    REASONING_EFFORT_LEVELS,
)
from vllm_runtime.generation_metrics import GenerationPhaseBreakdown
from vllm_runtime.manager import GenerationError

#: The level that turns the model's reasoning off.
REASONING_OFF = "off"

#: The sampling parameters a request passes on to the engine, in the order
#: of the body.
SAMPLING_KEYS = ("max_tokens", "temperature", "top_p")

#: The labels of a request with an image and a reference image, as the
#: vLLM runtime writes them.
INPUT_IMAGE_LABEL = "Input image:"
REFERENCE_IMAGE_LABEL = "Reference image:"

#: The first bytes of a PNG file.
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

#: The ``finish_reason`` of a generation that used up ``max_tokens``.
FINISH_LENGTH = "length"

NO_OUTPUT_REASON = "engine produced no output"

#: The prefix of a line of a stream that carries data, and the data that
#: ends the stream.
_DATA_PREFIX = "data: "
_STREAM_END = "[DONE]"

#: What a line of a stream is (:func:`parse_stream_line`).
STREAM_SKIP = "skip"
STREAM_DONE = "done"
STREAM_ERROR = "error"
STREAM_TRANSPORT_FAILURE = "transport-failure"
STREAM_CHUNK = "chunk"


class ReasoningEffortUnsupported(ValueError):
    """The model's chat template lists the reasoning effort levels it
    takes, and ``level`` is not among ``supported``."""

    def __init__(self, level: str, supported: Sequence[str]):
        self.level = level
        self.supported = tuple(supported)
        super().__init__(
            "reasoning effort {0} is not among the levels of the chat "
            "template ({1})".format(level, ", ".join(self.supported)))

    def reason(self, model_name: str) -> str:
        """The reason of the generation error for a request to
        ``model_name``."""
        return ("reasoning effort {0} is not supported by the chat template "
                "of {1} (supported: {2})".format(
                    self.level, model_name, ", ".join(self.supported)))


class ChatAnswer(NamedTuple):
    """The answer of a non-streaming response. ``reasoning_text`` is
    ``None`` unless the engine returned reasoning."""

    text: str
    reasoning_text: Optional[str]
    finish_reason: Optional[str]


class StreamEvent(NamedTuple):
    """One line of a stream, classified.

    ``kind`` is ``STREAM_SKIP`` (not a data line: nothing to do),
    ``STREAM_DONE`` (the end marker), ``STREAM_ERROR`` (the engine's error;
    ``message`` holds its text), ``STREAM_TRANSPORT_FAILURE`` (a data line
    that is not a JSON object; ``message`` says so) or ``STREAM_CHUNK``. A
    chunk has the answer text it carries as ``token``, or ``None`` when it
    carries none, and its ``finish_reason`` when it has one.
    """

    kind: str
    token: Optional[str] = None
    finish_reason: Optional[str] = None
    message: Optional[str] = None


# ---------------------------------------------------------------------------
# The request
# ---------------------------------------------------------------------------


def reasoning_arguments(level: str, caps: Any) -> Dict[str, Any]:
    """The chat-template arguments that send a request at the reasoning
    effort ``level``.

    ``caps`` is what the engine reported about the model's chat template
    when it started, an object with ``supports_reasoning_effort`` and
    ``reasoning_effort_levels``, or ``None`` when that is unknown.

    ``off`` turns thinking off and never carries an effort: the engine
    turns thinking on unless the request turns it off, and a template
    raises on an effort of ``off``. Every other level turns thinking on,
    with the level as the effort when the template lists it or when its
    capabilities are unknown, and alone when the template takes no effort.

    Raises :class:`ReasoningEffortUnsupported` when the template lists its
    levels and ``level`` is not one of them, and ``ValueError`` for a level
    that is not a reasoning effort.
    """
    if not isinstance(level, str) or level not in REASONING_EFFORT_LEVELS:
        raise ValueError(
            "{0!r} is not a reasoning effort ({1})".format(
                level, ", ".join(REASONING_EFFORT_LEVELS)))
    if level == REASONING_OFF:
        return {"enable_thinking": False}
    if caps is None:
        return {"enable_thinking": True, "reasoning_effort": level}
    if not caps.supports_reasoning_effort:
        return {"enable_thinking": True}
    if level in caps.reasoning_effort_levels:
        return {"enable_thinking": True, "reasoning_effort": level}
    raise ReasoningEffortUnsupported(level, caps.reasoning_effort_levels)


def image_media_type(data: bytes) -> str:
    """The media type of encoded image bytes, from their first bytes: PNG,
    or JPEG, which is also the answer for anything else."""
    if data.startswith(_PNG_MAGIC):
        return "image/png"
    return "image/jpeg"


def image_part(data: bytes) -> Dict[str, Any]:
    """The content part that carries an image as a data URI."""
    return {"type": "image_url", "image_url": {
        "url": "data:{0};base64,{1}".format(
            image_media_type(data), base64.b64encode(data).decode("ascii"))}}


def video_part(data: bytes) -> Dict[str, Any]:
    """The content part that carries a video: the bytes of the file in
    base64. The engine reads what the file is from its content."""
    return {"type": "input_video", "input_video": {
        "data": base64.b64encode(data).decode("ascii")}}


def text_part(text: str) -> Dict[str, Any]:
    return {"type": "text", "text": text}


def build_chat_request(
    model_name: str,
    prompt: str,
    sampling_params: Optional[Mapping[str, Any]] = None,
    image: Optional[bytes] = None,
    reference_image: Optional[bytes] = None,
    system_prompt: Optional[str] = None,
    level: str = DEFAULT_REASONING_EFFORT,
    caps: Any = None,
    stream: bool = False,
    video: Optional[bytes] = None,
) -> Dict[str, Any]:
    """The body of the chat request for one generation.

    The user content is the prompt alone; with an image, the image and
    then the prompt; with a reference image as well, the labelled input
    image, the labelled reference image and then the prompt. A reference
    image without an image is not sent. With a ``video`` the content is
    the prompt as a text part and then the video. The device API sends no
    video together with an image; for a caller that does, the video
    follows the content of the images. A system message comes first, and
    only for a non-empty ``system_prompt``. Of ``sampling_params``, the
    ``max_tokens``, ``temperature`` and ``top_p`` that are given are passed
    on.

    Raises ``GenerationError`` when the model's chat template does not
    take ``level`` (:func:`reasoning_arguments`); nothing is to be sent
    then.
    """
    try:
        template_arguments = reasoning_arguments(level, caps)
    except ReasoningEffortUnsupported as error:
        raise GenerationError(model_name, error.reason(model_name)) from None

    if image is None:
        content: Any = prompt
    elif reference_image is None:
        content = [image_part(image), text_part(prompt)]
    else:
        content = [
            text_part(INPUT_IMAGE_LABEL), image_part(image),
            text_part(REFERENCE_IMAGE_LABEL), image_part(reference_image),
            text_part(prompt)]
    if video is not None:
        if image is None:
            content = [text_part(prompt)]
        content.append(video_part(video))
    messages: List[Dict[str, Any]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": content})

    body: Dict[str, Any] = {"model": model_name, "messages": messages}
    for key in SAMPLING_KEYS:
        if sampling_params is not None and key in sampling_params:
            body[key] = sampling_params[key]
    body["stream"] = bool(stream)
    body["chat_template_kwargs"] = template_arguments
    return body


# ---------------------------------------------------------------------------
# The answer
# ---------------------------------------------------------------------------


def token_limit_reason(max_tokens: Any, level: str) -> str:
    """The reason of the generation error for a generation that used up
    ``max_tokens`` before its answer began."""
    return ("max_tokens {0} was used up before the answer began (reasoning "
            "effort {1}); raise max_tokens or lower the reasoning "
            "effort".format(max_tokens, level))


def parse_chat_response(model_name: str, response: Any, max_tokens: Any,
                        level: str) -> ChatAnswer:
    """The answer of a non-streaming chat response, read as data.

    The text is ``choices[0].message.content``, and the reasoning text is
    ``choices[0].message.reasoning_content`` when that is a non-empty
    string. ``max_tokens`` and ``level`` are those of the request, for the
    reason of a generation that ended at the token limit.

    Raises ``GenerationError`` for a response without a string
    ``content``, and for an empty ``content`` whose ``finish_reason`` is
    ``length``: the tokens were used up before the answer began, and an
    empty answer would hide that. An empty ``content`` with any other
    ``finish_reason`` is an empty answer.
    """
    choice = _first_choice(response)
    message = choice.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        raise GenerationError(model_name, NO_OUTPUT_REASON)
    finish_reason = _finish_reason(choice)
    if not content and finish_reason == FINISH_LENGTH:
        raise GenerationError(model_name, token_limit_reason(max_tokens, level))
    reasoning = message.get("reasoning_content")
    return ChatAnswer(
        text=content,
        reasoning_text=(
            reasoning if isinstance(reasoning, str) and reasoning else None),
        finish_reason=finish_reason)


def chunk_token(chunk: Any) -> Optional[str]:
    """The answer text a stream chunk carries: ``choices[0].delta.content``
    when that is a non-empty string, else ``None``. The role chunk, whose
    content is null, the final chunk, whose delta is empty, a chunk that
    carries reasoning only and a chunk without choices carry none."""
    delta = _first_choice(chunk).get("delta")
    content = delta.get("content") if isinstance(delta, dict) else None
    return content if isinstance(content, str) and content else None


def parse_stream_line(line: str) -> StreamEvent:
    """What one line of the engine's stream is.

    A line that does not start with ``data: `` is skipped: the empty line
    between two events, and the engine's keep-alive line ``:``. ``data:
    [DONE]`` is the end of the stream. A JSON object with the key
    ``error`` is the engine's error, after which the engine closes the
    stream without the end marker. A data line that is not a JSON object
    is a transport failure. Any other object is a chunk
    (:func:`chunk_token`).
    """
    if not line.startswith(_DATA_PREFIX):
        return StreamEvent(STREAM_SKIP)
    data = line[len(_DATA_PREFIX):].strip()
    if data == _STREAM_END:
        return StreamEvent(STREAM_DONE)
    try:
        chunk = json.loads(data)
    except (ValueError, RecursionError):
        chunk = None
    if not isinstance(chunk, dict):
        return StreamEvent(
            STREAM_TRANSPORT_FAILURE,
            message="the engine sent a data line that is not a JSON object")
    if "error" in chunk:
        return StreamEvent(
            STREAM_ERROR, message=_error_message(chunk["error"]))
    return StreamEvent(
        STREAM_CHUNK, token=chunk_token(chunk),
        finish_reason=_finish_reason(_first_choice(chunk)))


def _first_choice(response: Any) -> Dict[str, Any]:
    """``choices[0]`` of a response or a chunk, or an empty object when
    there is none."""
    choices = response.get("choices") if isinstance(response, dict) else None
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        return choices[0]
    return {}


def _finish_reason(choice: Mapping[str, Any]) -> Optional[str]:
    finish_reason = choice.get("finish_reason")
    return finish_reason if isinstance(finish_reason, str) else None


def _error_message(error: Any) -> str:
    """The text of an engine error: its ``message``, or the error itself
    when it has none."""
    message = error.get("message") if isinstance(error, dict) else error
    if isinstance(message, str) and message:
        return message
    text = json.dumps(error)
    return text if len(text) <= 300 else text[:297] + "..."


# ---------------------------------------------------------------------------
# The breakdown
# ---------------------------------------------------------------------------


def breakdown_from_response(response: Any,
                            image_supplied: bool) -> GenerationPhaseBreakdown:
    """The phase and token breakdown of a non-streaming response.

    The prefill and decode times are the engine's ``timings.prompt_ms`` and
    ``timings.predicted_ms``, rounded to whole milliseconds. The engine's
    prompt time does not include the wait for its slot, so the queueing
    time is unavailable and the prefill does not include it. The token
    counts are those of ``usage``; the output tokens count reasoning and
    answer together, because the engine reports no split, and the image
    tokens are unavailable. A value that is absent, or is not a
    non-negative number, is unavailable. Never raises.
    """
    timings = response.get("timings") if isinstance(response, dict) else None
    usage = response.get("usage") if isinstance(response, dict) else None
    if not isinstance(timings, dict):
        timings = {}
    if not isinstance(usage, dict):
        usage = {}
    finish_reason = _finish_reason(_first_choice(response))
    return GenerationPhaseBreakdown(
        queueing_ms=None,
        prefill_ms=_milliseconds(timings.get("prompt_ms")),
        decode_ms=_milliseconds(timings.get("predicted_ms")),
        prompt_tokens=_count(usage.get("prompt_tokens")),
        output_tokens=_count(usage.get("completion_tokens")),
        image_tokens=None,
        image_tokens_applicable=bool(image_supplied),
        truncated=(None if finish_reason is None
                   else finish_reason == FINISH_LENGTH),
        prefill_includes_queueing=False)


def _milliseconds(value: Any) -> Optional[int]:
    """A time as whole milliseconds, or ``None`` when it is not a finite
    number that is zero or more."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value < 0:
        return None
    return int(round(value))


def _count(value: Any) -> Optional[int]:
    """A token count, or ``None`` when it is not an integer that is zero or
    more."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value
