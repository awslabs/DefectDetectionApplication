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
"""Fakes for the llama.cpp runtime tests (llamacpp-engine-support): a child
process, an engine HTTP server and a source of weight files. No test starts
a real engine, touches a GPU, needs the engine binary or makes a request
outside its process.

Standard library only, and Python 3.10 syntax, because the host suites and
the container suites import this one module.

:class:`FakePopen` stands in for ``subprocess.Popen``. Pass an instance as
the ``popen`` of an engine process. Each call records its arguments and
returns a :class:`FakeChild`, which behaves as its :class:`ChildScript`
says: it prints lines, exits at once or stays alive, obeys or ignores
``SIGTERM``, exits at ``SIGKILL`` or stays alive after it until the test
lets it exit, and by default serves a :class:`FakeEngine` on the ``--port``
of its command line, with the key of its ``--api-key-file``. A test ends a
child with ``child.exit(code)``, as a crash would::

    popen = FakePopen(by_model={"model-b": ChildScript(
        output=["invalid device: CUDA0"], exit_code=1)})
    ...
    popen.child_of("model-a").exit(139)
    popen.close()               # at the end of the test

:class:`FakeEngine` is a threaded HTTP server on ``127.0.0.1`` that answers
``GET /health``, ``GET /props``, ``POST /tokenize`` and
``POST /v1/chat/completions`` as scripted, records every request, and
records when each connection opened and closed::

    engine = popen.child_of("model-a").engine
    engine.health = [503, 503, 200]            # one status per poll
    engine.chat = [Json(completion("4")),      # one answer per request
                   Stream(stream_lines(["a", "b"])),
                   Json(completion("late"), hold=Hold())]
    engine.tokenize = lambda body: [1, 2] if body["parse_special"] else [3]
    ...
    engine.requests_to("/v1/chat/completions")[0].json()
    engine.connections[-1].wait_closed(1.0)

An answer is a :class:`Json`, :class:`Raw`, :class:`Stream` or
:class:`Close`. Each takes an optional :class:`Hold`, on which the server
waits before it answers, until the test releases it or the client closes
the connection. A ``Hold`` can also stand between two lines of a
``Stream``, which keeps the stream open.

:func:`weights_source` makes an in-process source for the weights step of
a load, which answers every request with 404 and records it. A manager of
a test gets ``bound_ensure_files(source)`` as its weights step: the real
step, which asks that source and never ``huggingface.co``::

    source = weights_source()
    manager = LlamaCppRuntimeManager(
        ..., ensure_files=bound_ensure_files(source), repair=no_repair)
    ...
    assert source.requests == []       # every file was in the store

:func:`no_repair` stands in for the repair of the runtime's directory,
which a manager that is given none runs on the device's own directory. It
changes nothing. Every manager of a test gets it, or a repair of the test
that stays inside the test's temporary directory.

No test runs as root, so none can give a file to the engine's user. An
engine process of a test therefore gets a ``fchown`` of the test in place
of ``os.fchown``, and the state directory it writes its key file into is
made by the test, as the repair makes it on a device. The tests of the
repair itself keep the owners and modes of their temporary tree in a
:class:`TreeOwners`, whose calls the repair gets in place of those of
``os``.

:class:`RuntimeHarness` puts the real runtime manager on these fakes, over
temporary directories, with a scripted GPU listing and component
configuration. It imports the runtime when it is created, not when this
module is imported::

    runtime = RuntimeHarness(tmp_path)
    runtime.stage("model-a")                  # model.json and the weights
    assert runtime.load("model-a").state.value == "READY"
    runtime.engine("model-a").chat = [Json(completion("4"))]
    text = asyncio.run(runtime.manager.generate("model-a", "2+2?"))
    assert runtime.weights_source.requests == []
    runtime.close()                           # at the end of the test
"""
import contextlib
import functools
import hashlib
import http.server
import json
import logging
import os
import random
import select
import signal
import socket
import socketserver
import stat
import subprocess
import threading
import time
import types

#: What ``/props`` answers by default: a chat template that takes a
#: reasoning effort at three levels.
DEFAULT_PROPS = {
    "chat_template_caps": {
        "supports_reasoning_effort": True,
        "reasoning_effort_levels": ["low", "high", "xhigh"],
    },
}

#: The longest a held answer waits when the test never releases it, so that
#: a failing test cannot hang the run.
HOLD_TIMEOUT_SECONDS = 10.0

_HEALTH_BODIES = {
    200: {"status": "ok"},
    503: {"error": {"code": 503, "message": "Loading model",
                    "type": "unavailable_error"}},
}


# ---------------------------------------------------------------------------
# Answers of the fake engine
# ---------------------------------------------------------------------------


class Hold:
    """A point at which the fake engine waits: until :meth:`release`, until
    the client closes the connection, or for ``timeout`` seconds."""

    def __init__(self, timeout=HOLD_TIMEOUT_SECONDS):
        self.timeout = timeout
        self.entered = threading.Event()
        self.released = threading.Event()

    def release(self):
        self.released.set()

    def wait_entered(self, timeout=5.0):
        """Wait until the engine has reached this point; True when it has."""
        return self.entered.wait(timeout)


class Json:
    """A JSON answer with a status."""

    def __init__(self, body, status=200, hold=None):
        self.body, self.status, self.hold = body, status, hold


class Raw:
    """An answer of exactly these bytes, for a body that is not JSON."""

    def __init__(self, body, status=200, content_type="application/json",
                 hold=None):
        self.body, self.status = body, status
        self.content_type, self.hold = content_type, hold


class Stream:
    """A server-sent event stream. Each text of ``lines`` is sent as one
    line followed by an empty line; ``bytes`` are sent as they are; a
    :class:`Hold` waits. ``end`` is ``"clean"`` (the response ends as HTTP
    requires and the connection stays usable) or ``"abort"`` (the engine
    closes the connection in the middle of the response)."""

    def __init__(self, lines, end="clean", hold=None):
        self.lines, self.end, self.hold = list(lines), end, hold


class Close:
    """No answer: the engine closes the connection."""

    def __init__(self, hold=None):
        self.hold = hold


def completion(content="ok", reasoning=None, finish_reason="stop",
               prompt_tokens=12, completion_tokens=3, prompt_ms=41.6,
               predicted_ms=120.4, model="model"):
    """The body of a non-streaming chat completion, with ``usage`` and
    ``timings`` as the engine reports them."""
    message = {"role": "assistant", "content": content}
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    return {
        "choices": [{"finish_reason": finish_reason, "index": 0,
                     "message": message}],
        "created": 1796860800, "model": model, "object": "chat.completion",
        "usage": {"completion_tokens": completion_tokens,
                  "prompt_tokens": prompt_tokens,
                  "total_tokens": prompt_tokens + completion_tokens},
        "timings": {"prompt_n": prompt_tokens, "prompt_ms": prompt_ms,
                    "predicted_n": completion_tokens,
                    "predicted_ms": predicted_ms},
    }


def chunk(delta, finish_reason=None):
    """One ``data:`` line of a stream: a chunk with this ``delta``."""
    return "data: " + json.dumps({
        "choices": [{"finish_reason": finish_reason, "index": 0,
                     "delta": delta}],
        "created": 1796860800, "object": "chat.completion.chunk"})


def stream_lines(tokens=("ok",), reasoning=(), finish_reason="stop",
                 done=True):
    """The lines of a stream as the engine sends them: the role chunk with
    a null content, one chunk per reasoning piece, one chunk per answer
    token, the final chunk with an empty delta and the finish reason, and
    ``data: [DONE]`` unless ``done`` is false."""
    lines = [chunk({"role": "assistant", "content": None})]
    lines += [chunk({"reasoning_content": piece}) for piece in reasoning]
    lines += [chunk({"content": token}) for token in tokens]
    lines.append(chunk({}, finish_reason))
    if done:
        lines.append("data: [DONE]")
    return lines


# ---------------------------------------------------------------------------
# The fake engine
# ---------------------------------------------------------------------------


class RecordedRequest:
    """One request the fake engine received."""

    def __init__(self, method, path, headers, body):
        self.method, self.path = method, path
        #: Header names in lower case.
        self.headers = headers
        self.body = body
        self.received_at = time.monotonic()

    def json(self):
        return json.loads(self.body.decode("utf-8"))


class FakeConnection:
    """One connection to the fake engine. ``opened_at`` and ``closed_at``
    are ``time.monotonic()`` values; ``closed_at`` is ``None`` while the
    connection is open. ``closed_by_client`` is true when the engine saw
    the client close while it was holding an answer."""

    def __init__(self):
        self.opened_at = time.monotonic()
        self.closed_at = None
        self.closed_by_client = False
        self.requests = []
        self._closed = threading.Event()

    def wait_closed(self, timeout=5.0):
        """Wait until the connection has closed; True when it has."""
        return self._closed.wait(timeout)


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):
        # As HTTPServer does, without its reverse lookup of the address.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    #: Ends a handler thread whose client neither sends nor closes.
    timeout = 30
    #: An answer goes out as two writes, the headers and the body. On a
    #: connection that a client uses again, the second would wait about
    #: 40 ms for the client's delayed acknowledgement of the first.
    disable_nagle_algorithm = True

    def log_message(self, format, *args):  # noqa: A002 - the base's name
        pass

    def handle(self):
        engine = self.server.engine
        self.record = engine._opened(self.connection)
        try:
            super().handle()
        except OSError:
            pass
        finally:
            engine._closed(self.record, self.connection)

    def do_GET(self):  # noqa: N802 - the base's name
        self._dispatch()

    def do_POST(self):  # noqa: N802 - the base's name
        self._dispatch()

    def _dispatch(self):
        engine = self.server.engine
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        request = RecordedRequest(
            self.command, self.path,
            {name.lower(): value for name, value in self.headers.items()},
            body)
        self.record.requests.append(request)
        answer = engine._answer(request)
        try:
            self._send(answer)
        except OSError:
            # The client went away while the answer was being written.
            self.close_connection = True

    # ------------------------------------------------------------ sending

    def _send(self, answer):
        hold = getattr(answer, "hold", None)
        if hold is not None and not self._wait(hold):
            return
        if isinstance(answer, Close):
            self.close_connection = True
        elif isinstance(answer, Stream):
            self._send_stream(answer)
        elif isinstance(answer, Raw):
            self._send_body(answer.status, answer.body, answer.content_type)
        else:
            self._send_body(answer.status,
                            json.dumps(answer.body).encode("utf-8"),
                            "application/json")

    def _send_body(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def _send_stream(self, answer):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.wfile.flush()
        for line in answer.lines:
            if isinstance(line, Hold):
                if not self._wait(line):
                    return
                continue
            data = (line if isinstance(line, bytes)
                    else (line + "\n\n").encode("utf-8"))
            self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
            self.wfile.flush()
        if answer.end == "abort":
            self.close_connection = True
        else:
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()

    def _wait(self, hold):
        """Wait at ``hold``. False when the client closed the connection,
        or the engine stopped, meanwhile; the handler then ends without an
        answer."""
        engine = self.server.engine
        hold.entered.set()
        deadline = time.monotonic() + hold.timeout
        while not hold.released.is_set() and time.monotonic() < deadline:
            if engine.stopped:
                break
            readable, _, _ = select.select([self.connection], [], [], 0.01)
            if not readable:
                continue
            try:
                data = self.connection.recv(1, socket.MSG_PEEK)
            except OSError:
                data = b""
            if not data:
                self.record.closed_by_client = not engine.stopped
                self.close_connection = True
                return False
            hold.released.wait(0.01)
        if engine.stopped:
            self.close_connection = True
            return False
        return True


class FakeEngine:
    """A scripted engine HTTP server on ``127.0.0.1`` (module docstring).

    Scripting, all of it changeable while the engine runs:

    * ``health``: a status, or a list of statuses, one per request, of
      which the last repeats.
    * ``props``: the JSON body of ``GET /props``, or an answer object.
    * ``tokenize``: ``None`` for one token per character of ``content``,
      or a function of the request's JSON body that returns the token
      list or an answer object.
    * ``chat``: a list of answer objects, one per request in order, or a
      function of the request's JSON body that returns one. A request
      beyond the list is answered ``ok``, as a stream when it asked for
      one.
    * ``api_key``: when set, every route but ``/health`` answers 401
      without ``Authorization: Bearer <key>``.

    Records: ``requests``, and ``connections`` in the order they opened.
    """

    def __init__(self, port=0, api_key=None, health=200, props=None):
        self.api_key = api_key
        self.health = health
        self.props = DEFAULT_PROPS if props is None else props
        self.tokenize = None
        self.chat = []
        self.requests = []
        self.connections = []
        self.stopped = False
        self._lock = threading.Lock()
        self._sockets = {}
        self._server = _Server(("127.0.0.1", port), _Handler)
        self._server.engine = self
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01},
            name="fake-engine-{0}".format(self.port), daemon=True)
        self._thread.start()

    @property
    def base_url(self):
        return "http://127.0.0.1:{0}".format(self.port)

    def stop(self):
        """Stop serving and close every open connection, as an engine that
        exits does. A request in flight ends without a complete answer."""
        with self._lock:
            if self.stopped:
                return
            self.stopped = True
            sockets = list(self._sockets.values())
        self._server.shutdown()
        self._server.server_close()
        for connection in sockets:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self._thread.join(timeout=5)

    def requests_to(self, path):
        """The recorded requests to ``path``, in order."""
        with self._lock:
            return [r for r in self.requests if r.path == path]

    # -------------------------------------------------- handler interface

    def _opened(self, connection):
        record = FakeConnection()
        with self._lock:
            self.connections.append(record)
            self._sockets[id(record)] = connection
        return record

    def _closed(self, record, connection):
        with self._lock:
            self._sockets.pop(id(record), None)
        record.closed_at = time.monotonic()
        record._closed.set()

    def _answer(self, request):
        with self._lock:
            self.requests.append(request)
        path = request.path.split("?", 1)[0]
        if path == "/health":
            return self._health()
        if self.api_key is not None and request.headers.get(
                "authorization") != "Bearer " + self.api_key:
            return Json({"error": {"code": 401, "message": "Invalid API Key",
                                   "type": "authentication_error"}}, 401)
        if path == "/props" and request.method == "GET":
            return self._as_answer(self.props)
        if path == "/tokenize" and request.method == "POST":
            return self._tokenize(request)
        if path == "/v1/chat/completions" and request.method == "POST":
            return self._chat(request)
        return Json({"error": {"code": 404, "message": "File Not Found",
                               "type": "not_found_error"}}, 404)

    @staticmethod
    def _as_answer(value):
        if isinstance(value, (Json, Raw, Stream, Close)):
            return value
        return Json(value)

    def _health(self):
        with self._lock:
            if isinstance(self.health, list):
                status = (self.health.pop(0) if len(self.health) > 1
                          else self.health[0])
            else:
                status = self.health
        return Json(_HEALTH_BODIES.get(status, {"status": "error"}), status)

    def _tokenize(self, request):
        body = request.json()
        if self.tokenize is None:
            return Json({"tokens": [ord(ch) for ch in body["content"]]})
        result = self.tokenize(body)
        if isinstance(result, (Json, Raw, Stream, Close)):
            return result
        return Json({"tokens": result})

    def _chat(self, request):
        body = request.json()
        if callable(self.chat):
            return self._as_answer(self.chat(body))
        with self._lock:
            answer = self.chat.pop(0) if self.chat else None
        if answer is not None:
            return self._as_answer(answer)
        if body.get("stream"):
            return Stream(stream_lines())
        return Json(completion(model=body.get("model", "model")))


# ---------------------------------------------------------------------------
# The fake child process
# ---------------------------------------------------------------------------


class ChildScript:
    """How a :class:`FakeChild` behaves.

    * ``output``: the lines it prints when it starts.
    * ``exit_code``: when not ``None``, it exits with this status as soon
      as it has printed its output, and serves no engine.
    * ``ignore_sigterm``: it stays alive after ``SIGTERM``; only ``kill()``
      ends it.
    * ``survive_sigkill``: it stays alive after ``SIGKILL`` as well, as a
      process does that the kernel cannot end at that moment. It exits
      later, when the test calls ``exit(code)``. Together with
      ``ignore_sigterm`` no signal ends it.
    * ``exit_delay``: seconds between ``SIGTERM`` and its exit.
    * ``engine``: whether it serves a :class:`FakeEngine` on its
      ``--port``, with ``health`` and ``props`` as that engine's script.
    * ``raises``: an exception that the ``Popen`` call itself raises.
    """

    def __init__(self, output=(), exit_code=None, ignore_sigterm=False,
                 exit_delay=0.0, engine=True, health=200, props=None,
                 raises=None, survive_sigkill=False):
        self.output = list(output)
        self.exit_code = exit_code
        self.ignore_sigterm = ignore_sigterm
        self.survive_sigkill = survive_sigkill
        self.exit_delay = exit_delay
        self.engine = engine
        self.health = health
        self.props = props
        self.raises = raises


def _option(argv, name):
    """The value that follows the option ``name`` in ``argv``, or None."""
    try:
        return argv[argv.index(name) + 1]
    except (ValueError, IndexError):
        return None


class FakeChild:
    """A fake engine process with the ``subprocess.Popen`` members the
    runtime uses: ``pid``, ``stdout``, ``returncode``, ``poll()``,
    ``wait()``, ``send_signal()``, ``terminate()`` and ``kill()``.

    For the test: ``argv`` and ``kwargs`` of the ``Popen`` call, ``engine``
    (its :class:`FakeEngine`, or ``None``), ``signals`` (each signal it
    received with the ``time.monotonic()`` of its arrival), ``print(line)``
    and ``exit(code)``.
    """

    def __init__(self, argv, kwargs, script, pid):
        self.argv, self.kwargs, self.script = list(argv), kwargs, script
        self.args = self.argv
        self.pid = pid
        self.returncode = None
        self.signals = []
        self.engine = None
        self._exited = threading.Event()
        self._lock = threading.Lock()
        self._writer = None
        self.stdout = None
        if kwargs.get("stdout") == subprocess.PIPE:
            read_end, write_end = os.pipe()
            self.stdout = os.fdopen(read_end, "rb")
            self._writer = os.fdopen(write_end, "wb", buffering=0)
        for line in script.output:
            self.print(line)
        if script.exit_code is not None:
            self.exit(script.exit_code)
        elif script.engine:
            self._serve()

    def _serve(self):
        port = _option(self.argv, "--port")
        key_file = _option(self.argv, "--api-key-file")
        api_key = None
        if key_file is not None:
            with open(key_file, encoding="utf-8") as handle:
                api_key = handle.read().strip()
        try:
            self.engine = FakeEngine(
                port=int(port), api_key=api_key, health=self.script.health,
                props=self.script.props)
        except OSError:
            # As the engine does when its port is taken.
            self.print("main: couldn't bind HTTP server socket, hostname: "
                       "127.0.0.1, port: {0}".format(port))
            self.exit(1)

    # ------------------------------------------------- the Popen members

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if not self._exited.wait(timeout):
            raise subprocess.TimeoutExpired(self.argv, timeout)
        return self.returncode

    def send_signal(self, signum):
        with self._lock:
            if self.returncode is not None:
                return
            self.signals.append((signum, time.monotonic()))
        if signum == signal.SIGKILL:
            if not self.script.survive_sigkill:
                self.exit(-signum)
        elif signum == signal.SIGTERM and not self.script.ignore_sigterm:
            if self.script.exit_delay:
                timer = threading.Timer(
                    self.script.exit_delay, self.exit, args=(-signum,))
                timer.daemon = True
                timer.start()
            else:
                self.exit(-signum)

    def terminate(self):
        self.send_signal(signal.SIGTERM)

    def kill(self):
        self.send_signal(signal.SIGKILL)

    # ------------------------------------------------------ for the test

    def print(self, line):
        """Write one line to the child's output."""
        try:
            if self._writer is not None:
                self._writer.write(line.encode("utf-8") + b"\n")
        except (OSError, ValueError):
            pass  # the child has exited, or nothing reads its output

    def exit(self, code):
        """End the child with this exit status, as a crash would: its
        engine stops answering and its output ends."""
        with self._lock:
            if self.returncode is not None:
                return
            self.returncode = code
        if self.engine is not None:
            self.engine.stop()
        if self._writer is not None:
            self._writer.close()
        self._exited.set()

    def received(self, signum):
        """Whether the child received this signal."""
        return any(number == signum for number, _ in self.signals)


class FakePopen:
    """Stands in for ``subprocess.Popen`` (module docstring).

    ``default`` is the :class:`ChildScript` of every child, and
    ``by_model`` gives a script to the children of a model, by the
    ``--alias`` of the command line. ``calls`` holds the ``(argv, kwargs)``
    of every call, ``children`` every child that was started.
    """

    def __init__(self, default=None, by_model=None):
        self.default = default if default is not None else ChildScript()
        self.by_model = dict(by_model or {})
        self.calls = []
        self.children = []
        self._lock = threading.Lock()

    def __call__(self, argv, **kwargs):
        script = self.by_model.get(_option(argv, "--alias"), self.default)
        with self._lock:
            self.calls.append((list(argv), kwargs))
            # Above the largest process id of the system, so that a signal
            # sent to it by mistake reaches no process.
            pid = 2 ** 22 + len(self.calls)
        if script.raises is not None:
            raise script.raises
        child = FakeChild(argv, kwargs, script, pid)
        with self._lock:
            self.children.append(child)
        return child

    def child_of(self, model_name):
        """The child that was started last for this model."""
        with self._lock:
            for child in reversed(self.children):
                if _option(child.argv, "--alias") == model_name:
                    return child
        raise LookupError("no child was started for " + model_name)

    def close(self):
        """End every child that is still alive. Call it when a test ends."""
        with self._lock:
            children = list(self.children)
        for child in children:
            child.exit(-signal.SIGKILL)


# ---------------------------------------------------------------------------
# Ports
# ---------------------------------------------------------------------------


def _is_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def free_port_range(count=4):
    """``(first, last)`` of ``count`` consecutive ports that are free on
    ``127.0.0.1`` now, for the engine ports of one test. They lie below the
    ports the system gives to outgoing connections, so no client connection
    of the test takes one of them."""
    chooser = random.Random()
    for _ in range(200):
        first = chooser.randrange(20000, 32000 - count)
        if all(_is_free(port) for port in range(first, first + count)):
            return first, first + count - 1
    raise RuntimeError("no {0} consecutive free ports found".format(count))


# ---------------------------------------------------------------------------
# A staged repository and the runtime manager on the fakes
# ---------------------------------------------------------------------------

#: The engine binary of a harness. Nothing reads its directory: the reader
#: of directory entries is :func:`root_owned_directory`.
SERVER_BIN = "/opt/dda/llama.cpp/bin/llama-server"

#: A made-up GPU UUID of the valid shape, and what the component
#: configuration of a harness holds.
GPU_UUID = "GPU-00000000-0000-0000-0000-000000000001"
DEFAULT_CONFIGURATION = {"StreamShadowName": "camera-shadow",
                         "TextGenerationGpus": ""}


def wait_until(condition, timeout=5.0, interval=0.001):
    """Poll ``condition`` until it holds; True when it did in time."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(interval)
    return bool(condition())


@contextlib.contextmanager
def root_logger_kept():
    """Leave the root logger as it was before the block. For the import
    of a module that a model component runs on the host, such as
    ``dda_triton.model_autostart_utils``: it calls ``logging.basicConfig``
    when it is imported, which would give every later test of the process
    a root logger at ``DEBUG`` with a handler of its own."""
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    try:
        yield
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)


def root_owned_directory(path):
    """Stands in for ``os.lstat`` on the engine's directory and its
    parents: each is a directory that only root can write, so a test needs
    no ``/opt`` and does not run as root."""
    return types.SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)


def weights_sha256(size):
    """The SHA-256 of the ``size`` bytes that :func:`write_weights` writes
    for a file of that size."""
    return hashlib.sha256(b"\0" * size).hexdigest()


def repository_document(model_name="model-a", projector=True, **settings):
    """A valid ``model.json`` document: one model file of 11 bytes, with
    ``projector`` a projector file of 7 bytes, and the engine settings
    with ``settings`` over them. Each file is registered with the SHA-256
    of the bytes :func:`write_weights` writes for it, so that the weights
    step of a load verifies a staged model's files."""
    files = [{"role": "model", "path": model_name + ".gguf", "size": 11,
              "sha256": weights_sha256(11)}]
    if projector:
        files.append({"role": "mmproj",
                      "path": "mmproj-" + model_name + ".gguf", "size": 7,
                      "sha256": weights_sha256(7)})
    configuration = {
        "ctx_size": 4096, "image_min_tokens": 1024, "image_max_tokens": None,
        "cache_ram_mib": 0, "target_gpu_memory_mib": None}
    configuration.update(settings)
    return {
        "schema_version": 1, "engine": "llamacpp", "model_name": model_name,
        "source": {"huggingface_repo": "org/" + model_name,
                   "revision": "a" * 40, "files": files},
        "engine_configuration": configuration,
    }


def weights_directory(weights_dir, document):
    """Where the weights store keeps the files of ``document``:
    ``{weights_dir}/{owner}--{name}/{revision}``."""
    source = document["source"]
    return os.path.join(
        weights_dir, source["huggingface_repo"].replace("/", "--"),
        source["revision"])


def write_weights(weights_dir, document):
    """Put a file of the registered size into the weights store for every
    file of ``document``. Returns the model's directory there."""
    directory = weights_directory(weights_dir, document)
    for entry in document["source"]["files"]:
        path = os.path.join(directory, entry["path"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(b"\0" * entry["size"])
    return directory


def stage_repository(model_dir, weights_dir, model_name="model-a",
                     projector=True, document=None, weights=True):
    """Stage a repository by hand: write ``{model_dir}/{model_name}/
    model.json`` and, unless ``weights`` is false, its files into the
    weights store. ``document`` is written as it is, valid or not; a text
    is written as the file's content. Returns the document."""
    if document is None:
        document = repository_document(model_name, projector)
    directory = os.path.join(model_dir, model_name)
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(directory, "model.json"), "w",
              encoding="utf-8") as handle:
        if isinstance(document, str):
            handle.write(document)
        else:
            json.dump(document, handle)
    if weights and isinstance(document, dict):
        write_weights(weights_dir, document)
    return document


def weights_source():
    """A new in-process source for the weights step of a load
    (``llamacpp_runtime.weights.ensure_files``). It answers every request
    with 404, and records the URL and the headers of each in its
    ``requests``, in order. So a model that is staged with its files loads
    without a request, and one that is staged without them fails at once,
    on any host."""
    def source(url, headers):
        source.requests.append((url, dict(headers)))
        return 404, {}, iter(())

    source.requests = []
    return source


def _no_wait(seconds, cancel):
    """The pause between two attempts of a download, in a test: none."""


def _one_tebibyte_free(path):
    return 2 ** 40


def bound_ensure_files(source):
    """The weights step for the manager of a test: the real
    ``llamacpp_runtime.weights.ensure_files``, bound to the in-process
    ``source(url, headers)``, to a wait that returns at once and to a
    free-space reader that reports 1 TiB. The clock is the real one. With
    it a load makes no request outside the test's process."""
    from llamacpp_runtime import weights

    return functools.partial(
        weights.ensure_files, source=source, wait=_no_wait,
        free_space=_one_tebibyte_free)


def no_repair(spec, engine_user, model_files_only=False):
    """The repair of the runtime's directory for the manager of a test:
    it looks at nothing, changes nothing and returns no change. The
    repair of a device works on that device's own directory, which no
    test may touch."""
    return []


class TreeOwners:
    """The owners and modes of the entries of a temporary tree, for a
    test of the repair of the runtime's directory
    (``llamacpp_runtime.ownership``).

    No test runs as root. It cannot give an entry to another user, and a
    directory that it made unreadable would stop its own repair. So what
    an entry has is kept here, by the entry's inode, and the repair gets
    the calls of this object in place of those of ``os`` that read or set
    an owner, a group or a mode::

        owners = TreeOwners()
        owners.give(path, 1001, 1001, 0o770)   # what a reading will find
        repair_runtime_directory(..., **owners.calls)
        assert owners.of(path) == (0, 0, 0o755)

    ``lstat``, ``stat`` and ``fstat`` answer with the entry's real kind,
    link count and inode, and with the owner, the group and the
    permission bits that are kept here for an entry that was given some.
    ``fchown`` and ``fchmod`` change what is kept and nothing on the file
    system. Each adds ``(call, inode, arguments)`` to ``recorded``.
    ``mkdir`` makes the directory and forgets what was kept for an entry
    that had its inode before.
    """

    def __init__(self):
        self._kept = {}
        self.recorded = []

    @staticmethod
    def _key(status):
        return status.st_dev, status.st_ino

    def _status(self, status):
        owner, group, mode = self._kept.get(self._key(status), (
            status.st_uid, status.st_gid, stat.S_IMODE(status.st_mode)))
        return types.SimpleNamespace(
            st_mode=stat.S_IFMT(status.st_mode) | mode, st_uid=owner,
            st_gid=group, st_nlink=status.st_nlink, st_ino=status.st_ino,
            st_dev=status.st_dev)

    def give(self, path, owner, group, mode):
        """Let a reading of the entry at ``path``, a symbolic link
        itself and not its target, find this owner, group and mode."""
        self._kept[self._key(os.lstat(path))] = (owner, group, mode)

    def of(self, path):
        """``(owner, group, mode)`` of the entry at ``path``, as a
        reading that follows no link finds them."""
        status = self._status(os.lstat(path))
        return status.st_uid, status.st_gid, stat.S_IMODE(status.st_mode)

    @property
    def calls(self):
        """The keyword arguments for ``repair_runtime_directory``."""
        return dict(lstat=self.lstat, stat=self.stat, fstat=self.fstat,
                    fchown=self.fchown, fchmod=self.fchmod, mkdir=self.mkdir)

    # --------------------------------------------- the calls of the repair

    def lstat(self, path):
        return self._status(os.lstat(path))

    def stat(self, path, **options):
        return self._status(os.stat(path, **options))

    def fstat(self, descriptor):
        return self._status(os.fstat(descriptor))

    def fchown(self, descriptor, owner, group):
        status = os.fstat(descriptor)
        _, _, mode = self.of_status(status)
        self._kept[self._key(status)] = (owner, group, mode)
        self.recorded.append(("fchown", status.st_ino, (owner, group)))

    def fchmod(self, descriptor, mode):
        status = os.fstat(descriptor)
        owner, group, _ = self.of_status(status)
        self._kept[self._key(status)] = (owner, group, mode)
        self.recorded.append(("fchmod", status.st_ino, (mode,)))

    def mkdir(self, path, mode=0o777, **options):
        os.mkdir(path, mode, **options)
        self._kept.pop(self._key(os.stat(
            path, follow_symlinks=False, **options)), None)

    def of_status(self, status):
        """``(owner, group, mode)`` for a status that ``os`` returned."""
        kept = self._status(status)
        return kept.st_uid, kept.st_gid, stat.S_IMODE(kept.st_mode)


class RuntimeHarness:
    """The runtime manager on the fakes (module docstring).

    ``root`` is an empty temporary directory. Each load starts a
    :class:`FakeChild` through ``popen``, which a test may replace before
    a load. The health poll and the ``/props`` read are the real ones.

    Scripting, all of it changeable between loads:

    * ``gpus``: what the GPU listing returns, a list of
      ``llamacpp_runtime.gpu.Gpu``. An exception is raised instead, and a
      function is called for the list.
    * ``config``: what the read of the component configuration returns;
      an exception is raised instead.
    * ``weights_source``: the source that the weights step of every load
      asks for a file that is not in the weights store, a
      :func:`weights_source` unless a test sets another
      ``source(url, headers)``.
    * ``engine_options``: keyword options of every engine process the
      manager creates (``health_probe``, ``start_timeout_s``, ``clock``,
      ``environ`` and the others of ``EngineProcess``). They hold no
      ``engine_user``, so the engines run with the device's ids, and a
      ``fchown`` that records its call in ``fchown_calls``.
    * ``engine_class``: the class of those engine processes,
      ``EngineProcess`` unless a test replaces it.

    ``processes`` holds every engine process the manager created.
    ``fchown_calls`` holds ``(inode, uid, gid)`` for every owner an engine
    process set: the file behind the descriptor it was called with, and
    the ids. ``state_dir`` and ``cuda_cache_dir`` are the engines' state
    directory and CUDA cache directory, which the harness makes, because
    an engine start makes no directory.

    Keyword arguments beyond ``popen`` and ``reasoning_setting`` go to the
    manager. Its weights step is ``bound_ensure_files`` on
    ``weights_source``, unless a test passes its own ``ensure_files``, and
    its repair is :func:`no_repair`, unless a test passes its own
    ``repair``.
    """

    def __init__(self, root, popen=None, reasoning_setting=None,
                 **manager_options):
        from llamacpp_runtime.engine_process import EngineProcess
        from llamacpp_runtime.gpu import Gpu
        from llamacpp_runtime.manager import LlamaCppRuntimeManager

        root = str(root)
        self.model_dir = os.path.join(root, "model_repo")
        self.weights_dir = os.path.join(root, "weights")
        self.state_dir = os.path.join(root, "run")
        self.cuda_cache_dir = os.path.join(root, "cuda_cache")
        os.makedirs(self.model_dir)
        os.makedirs(self.weights_dir)
        os.makedirs(self.state_dir, mode=0o700)
        os.makedirs(self.cuda_cache_dir, mode=0o700)
        self.popen = popen if popen is not None else FakePopen()
        self.gpus = [Gpu(index=0, uuid=GPU_UUID, name="Tesla PG500-216",
                         memory_total_mib=32768, memory_used_mib=10,
                         memory_free_mib=32484)]
        self.config = dict(DEFAULT_CONFIGURATION)
        self.fchown_calls = []
        self.engine_options = dict(
            lstat=root_owned_directory, environ={"PATH": "/usr/bin"},
            server_bin=SERVER_BIN, state_dir=self.state_dir,
            cuda_cache_dir=self.cuda_cache_dir, fchown=self._fchown,
            port_range=free_port_range(4), poll_interval_s=0.005,
            stop_grace_s=2.0)
        self.engine_class = EngineProcess
        self.processes = []
        self._popens = [self.popen]
        self.weights_source = weights_source()
        manager_options.setdefault("stop_grace_s", 2.0)
        # The real weights step, on the source this harness has at the
        # time of a request.
        manager_options.setdefault("ensure_files", bound_ensure_files(
            lambda url, headers: self.weights_source(url, headers)))
        # No load of a test works on the runtime's directory of the host
        # that runs it.
        manager_options.setdefault("repair", no_repair)
        self.manager = LlamaCppRuntimeManager(
            model_dir=self.model_dir, weights_dir=self.weights_dir,
            reasoning_setting=reasoning_setting, list_gpus=self._list_gpus,
            config_reader=self._read_config, engine_factory=self._engine,
            **manager_options)

    # ------------------------------------------- the manager's injections

    def _list_gpus(self):
        if isinstance(self.gpus, Exception):
            raise self.gpus
        if callable(self.gpus):
            return self.gpus()
        return list(self.gpus)

    def _read_config(self):
        if isinstance(self.config, Exception):
            raise self.config
        return self.config

    def _fchown(self, descriptor, uid, gid):
        """Stands in for ``os.fchown`` in the engine processes: it sets
        no owner, and records whose file it was called for."""
        self.fchown_calls.append((os.fstat(descriptor).st_ino, uid, gid))

    def _engine(self, spec, weights_dir, gpu_uuid, on_exit):
        options = dict(self.engine_options)
        popen = options.setdefault("popen", self.popen)
        if popen not in self._popens:
            self._popens.append(popen)
        process = self.engine_class(
            spec, weights_dir, gpu_uuid, on_exit, **options)
        self.processes.append(process)
        return process

    # ------------------------------------------------------- for the test

    def stage(self, model_name="model-a", **options):
        """:func:`stage_repository` into this harness's directories."""
        return stage_repository(
            self.model_dir, self.weights_dir, model_name, **options)

    def state(self, model_name="model-a"):
        """The name of the model's state."""
        return self.manager.state(model_name).state.value

    def wait_for_state(self, model_name, state, timeout=5.0):
        """Wait until the model is in the state of this name; True when it
        got there in time."""
        return wait_until(lambda: self.state(model_name) == state, timeout)

    def load(self, model_name="model-a", timeout=5.0):
        """Request the load and wait until the model has left ``LOADING``.
        Returns its status then."""
        self.manager.request_load(model_name)
        wait_until(lambda: self.state(model_name) != "LOADING", timeout)
        return self.manager.state(model_name)

    def child(self, model_name="model-a"):
        """The fake child that was started last for the model."""
        return self.popen.child_of(model_name)

    def engine(self, model_name="model-a"):
        """The fake engine of the model's child."""
        return self.child(model_name).engine

    def close(self):
        """Shut the manager down and end every child. Call it when a test
        ends."""
        self.manager.shutdown()
        for popen in self._popens:
            popen.close()
