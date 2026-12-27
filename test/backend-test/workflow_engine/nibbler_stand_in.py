# Copyright 2025 Amazon Web Services, Inc.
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
"""A local stand-in for one Nibbler server, for the device tests of the
``nibbler_inference`` node.

Standard library only. :class:`NibblerStandIn` listens on ``127.0.0.1``
on a free port and serves the part of the OpenAI Chat Completions API
that the node uses. Nibbler itself needs an NVIDIA RTX Spark or DGX Spark
machine, so the tests cannot run it.

It answers as the real Qwen4-35B-A3B server answered when its API was
measured on 2026-12-23:

- any path but ``/v1/chat/completions``: 404 ``{"error": {"message":
  "not found"}}``;
- a blank model name: 404 ``model_not_found``; any other name is taken
  and the answer names the server's own model;
- ``response_format`` other than ``{"type": "text"}``: 400;
- a completion with the keys ``id``, ``object``, ``created``, ``model``,
  ``choices[0].message`` (``content`` is ``null`` when empty, and
  ``reasoning_content`` is present only with reasoning),
  ``choices[0].finish_reason``, ``usage`` and ``timings``.

Two refusals were not measured, because that server had no API key and
took pictures: 401 ``authentication_error`` for a missing or wrong Bearer
token on a server with a key, and 400 ``invalid_request_error`` for a
picture on a server whose picture input is off. Their status, error type
and message are an assumption about the real servers. The node relies
only on the status not being 200 and quotes the message it is given.

A test scripts what the next accepted requests get (a completion, a
status with a body, a closed connection, raw bytes, each after an
optional delay); a request without a script gets a completion whose text
is :data:`DEFAULT_CONTENT`. Every request is recorded in ``requests``.
"""
import collections
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, NamedTuple, Optional

#: The model names of the two Nibbler servers.
QWEN_MODEL = "qwen4-35b-a3b-nibbler"
MISTRAL_MODEL = "mistral-5-nano"

#: The one path the stand-in serves.
CHAT_COMPLETIONS_PATH = "/v1/chat/completions"

#: The text of a completion that no test scripted.
DEFAULT_CONTENT = "ready"

#: ``usage`` and ``timings`` of every completion: the real server's
#: answer to a short text request with reasoning off.
USAGE = {
    "prompt_tokens": 30,
    "completion_tokens": 2,
    "total_tokens": 32,
    "prompt_tokens_details": {"cached_tokens": 0},
}
TIMINGS = {
    "cache_n": 0,
    "draft_n": 3,
    "draft_n_accepted": 0,
    "predicted_ms": 28.2,
    "predicted_n": 2,
    "predicted_per_second": 70.9,
    "predicted_per_token_ms": 14.105,
    "prompt_ms": 47.0,
    "prompt_n": 30,
    "prompt_per_second": 638.1,
}

_COMPLETION = "completion"
_STATUS = "status"
_CLOSED = "closed"
_RAW = "raw"


class RecordedRequest(NamedTuple):
    """One request the stand-in received. ``headers`` has its names in
    lower case; ``body`` is the parsed JSON body, or ``None`` when the
    body was not JSON."""

    path: str
    headers: Dict[str, str]
    body: Any


class _Scripted(NamedTuple):
    kind: str
    payload: Any
    delay_s: float


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # the stand-in logs nothing
        pass

    def handle(self):
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client left, for example after its timeout

    def do_POST(self):  # noqa: N802 - http.server naming
        stand_in = self.server.stand_in
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except ValueError:
            body = None
        stand_in.requests.append(RecordedRequest(
            path=self.path,
            headers={name.lower(): value
                     for name, value in self.headers.items()},
            body=body,
        ))
        refusal = stand_in.refusal(
            self.path, self.headers.get("Authorization"), body)
        if refusal is not None:
            self._send(*refusal)
            return
        scripted = stand_in.next_scripted()
        if scripted.delay_s and stand_in.stopping.wait(scripted.delay_s):
            self.close_connection = True
            return
        if scripted.kind == _CLOSED:
            self.close_connection = True
        elif scripted.kind == _RAW:
            self.wfile.write(scripted.payload)
            self.close_connection = True
        elif scripted.kind == _STATUS:
            self._send(*scripted.payload)
        else:
            self._send(200, stand_in.completion(**scripted.payload))

    def _send(self, status, body):
        if isinstance(body, bytes):
            data, content_type = body, "application/octet-stream"
        elif isinstance(body, str):
            data, content_type = body.encode("utf-8"), "text/plain"
        else:
            data, content_type = (
                json.dumps(body).encode("utf-8"), "application/json")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _has_picture(body: Dict[str, Any]) -> bool:
    for message in body.get("messages") or []:
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list) and any(
                isinstance(part, dict) and part.get("type") == "image_url"
                for part in content):
            return True
    return False


class NibblerStandIn:
    """A stand-in for the Nibbler server of ``model_id``.

    ``images`` is the server's picture input setting; ``api_key`` is the
    server's API key, or ``None`` for a server without one (Nibbler's
    default). Use it as a context manager, or call :meth:`start` and
    :meth:`stop`. ``base_url`` is ``http://127.0.0.1:<port>/v1`` once the
    stand-in has started, and keeps naming that port after it stopped.
    """

    def __init__(self, model_id: str, images: bool = True,
                 api_key: Optional[str] = None) -> None:
        self.model_id = model_id
        self.images = images
        self.api_key = api_key
        self.base_url: Optional[str] = None
        #: Every request received, refused ones included, in order.
        self.requests: List[RecordedRequest] = []
        #: Set by :meth:`stop`; ends the delay of a scripted answer.
        self.stopping = threading.Event()
        self._scripted = collections.deque()
        self._served = 0
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    # -- life cycle ---------------------------------------------------------

    def start(self) -> "NibblerStandIn":
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        server.daemon_threads = True
        server.stand_in = self
        self._server = server
        self.base_url = "http://127.0.0.1:{0}/v1".format(
            server.server_address[1])
        self._thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is None:
            return
        self.stopping.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()
        self._server = None

    def __enter__(self) -> "NibblerStandIn":
        return self.start()

    def __exit__(self, *exc_info) -> None:
        self.stop()

    # -- scripted answers ---------------------------------------------------

    def script_completion(self, content: Optional[str] = DEFAULT_CONTENT,
                          reasoning_content: Optional[str] = None,
                          finish_reason: str = "stop",
                          delay_s: float = 0.0) -> None:
        """The next accepted request without a script gets a completion
        with this ``content`` (empty or ``None`` is written as ``null``),
        ``reasoning_content`` and ``finish_reason``."""
        self._scripted.append(_Scripted(_COMPLETION, {
            "content": content,
            "reasoning_content": reasoning_content,
            "finish_reason": finish_reason,
        }, delay_s))

    def script_status(self, status: int, body: Any,
                      delay_s: float = 0.0) -> None:
        """... gets this HTTP status with ``body``: JSON for a dict or a
        list, text for a ``str``, the bytes themselves for ``bytes``."""
        self._scripted.append(_Scripted(_STATUS, (status, body), delay_s))

    def script_closed_connection(self, delay_s: float = 0.0) -> None:
        """... gets no answer: the connection is closed."""
        self._scripted.append(_Scripted(_CLOSED, None, delay_s))

    def script_raw(self, data: bytes, delay_s: float = 0.0) -> None:
        """... gets ``data`` written to the connection as it is, status
        line and headers included, and then the connection is closed."""
        self._scripted.append(_Scripted(_RAW, data, delay_s))

    # -- what the handler asks ----------------------------------------------

    def refusal(self, path: str, authorization: Optional[str], body: Any):
        """``(status, body)`` when the server refuses the request before
        it generates anything, else ``None``."""
        if path != CHAT_COMPLETIONS_PATH:
            return 404, {"error": {"message": "not found"}}
        if (self.api_key is not None
                and authorization != "Bearer " + self.api_key):
            return 401, {"error": {
                "type": "authentication_error",
                "message": "missing or wrong API key"}}
        if not isinstance(body, dict):
            return 400, {"error": {
                "type": "invalid_request_error",
                "message": "the request body is not a JSON object"}}
        model = body.get("model")
        if not isinstance(model, str) or not model.strip():
            return 404, {"error": {
                "type": "invalid_request_error",
                "param": None,
                "code": "model_not_found",
                "message": "model: send the name of a served model "
                           "({0})".format(self.model_id)}}
        if body.get("response_format", {"type": "text"}) != {"type": "text"}:
            return 400, {"error": {
                "type": "invalid_request_error",
                "message": "response_format: only {\"type\": \"text\"} is "
                           "served; this server has no grammar for JSON "
                           "output"}}
        if not self.images and _has_picture(body):
            return 400, {"error": {
                "type": "invalid_request_error",
                "message": "image input is not enabled on this server"}}
        return None

    def next_scripted(self) -> _Scripted:
        try:
            return self._scripted.popleft()
        except IndexError:
            return _Scripted(_COMPLETION, {
                "content": DEFAULT_CONTENT,
                "reasoning_content": None,
                "finish_reason": "stop",
            }, 0.0)

    def completion(self, content: Optional[str],
                   reasoning_content: Optional[str],
                   finish_reason: str) -> Dict[str, Any]:
        message: Dict[str, Any] = {
            "role": "assistant", "content": content if content else None}
        if reasoning_content:
            message["reasoning_content"] = reasoning_content
        self._served += 1
        return {
            "id": "chatcmpl-stand-in-{0}".format(self._served),
            "object": "chat.completion",
            "created": int(time.time()),
            "model": self.model_id,
            "choices": [{
                "index": 0,
                "message": message,
                "finish_reason": finish_reason,
            }],
            "usage": dict(USAGE),
            "timings": dict(TIMINGS),
        }
