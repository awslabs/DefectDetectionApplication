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
"""The model-control listener: the loopback endpoint of the vision model
components' own scripts.

A vision model component's Startup (``model_convertor.py``) and Shutdown
(``convert_model_cleanup.py``) run on the host and ask the backend to load
and to unload the component's model. The device API on port 5000 (or 5443)
answers them 401, or not at all, once the station's local login or token
authentication is on, because the scripts hold no credential. This listener
serves the three requests that the scripts send, with the paths and the
answer fields of the device API's routes, on ``127.0.0.1`` alone:

===========================================================  ==============================
Route                                                        Answer
===========================================================  ==============================
``GET /model-control``                                       200 ``{service, api}``, the
                                                             probe of the scripts' helper
``GET /feature-configurations``                              200 the state of each vision
                                                             model; 500 when the Triton
                                                             index could not be read
``GET /feature-configurations/models/{modelName}/start``     200 ``{type, modelName,
                                                             status}``; the 400, 403 and
                                                             409 of the device API's route
``GET /feature-configurations/models/{modelName}/stop``      200 ``{type, modelName,
                                                             status}``; the 400 and 403 of
                                                             the device API's route
===========================================================  ==============================

It serves a request only when the peer is a loopback address, the ``Host``
header names the listener's own address, the request carries the control
header ``X-DDA-Model-Control: 1`` and it carries no ``Origin`` header. A web
page can send none of that to another origin without a preflight, which the
listener never permits. Every answer carries the control header, so that the
scripts' helper can tell the listener from another program on its port.

The load and the unload call the device API's own route functions, so a
start or a stop does here what it does there, with the same statuses.

This module imports FastAPI, uvicorn and the standard library at module
scope and nothing else of the backend, so a test imports it without an
image. ``triton_setup.py`` does not seed it to the host: it runs in the
backend's process alone.
"""
import ipaddress
import logging
import re
import threading
import time

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

MODEL_CONTROL_HOST = "127.0.0.1"
DEFAULT_MODEL_CONTROL_PORT = 8903
CONTROL_HEADER = "X-DDA-Model-Control"
CONTROL_HEADER_VALUE = "1"
PROBE_PATH = "/model-control"

#: The names that the model locks accept (``dda_triton/model_locks.py``); a
#: test holds the two patterns equal.
MODEL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$")

#: The refusal codes, in the order in which ``admission_refusal`` applies them.
REFUSAL_CODES = ("loopback_only", "invalid_host", "missing_control_header", "invalid_origin")

PROBE_ANSWER = {"service": "dda-model-control", "api": 1}
STATES_FAILED_DETAIL = "the model states could not be read; see the LocalServer log"
INTERNAL_ERROR_DETAIL = "internal error; see the LocalServer log"
INVALID_NAME_DETAIL = ("invalid model name: a model name starts with 'model-' and holds "
                       "letters, digits, '.', '_' and '-' alone")

_HIDDEN_PREFIXES = ("base_", "marshal_", ".")
_LOGGED_NAME_LENGTH = 64
_CONTROL_HEADER_KEY = CONTROL_HEADER.lower().encode("latin-1")


def admission_refusal(peer_host, host_header, control_header, origin_header, port):
    """None when the request may be served, else the code of the refusal.

    The rules apply in the order of :data:`REFUSAL_CODES`, and the first
    that applies gives the code: the peer is not a loopback address (a
    value that is no address counts as not loopback); the ``Host`` header is
    not ``127.0.0.1:<port>`` or ``localhost:<port>``; the control header is
    not ``1``; an ``Origin`` header is present. Pure.
    """
    if not _is_loopback(peer_host):
        return "loopback_only"
    if host_header not in ("127.0.0.1:{0}".format(port), "localhost:{0}".format(port)):
        return "invalid_host"
    if control_header != CONTROL_HEADER_VALUE:
        return "missing_control_header"
    if origin_header is not None:
        return "invalid_origin"
    return None


def _is_loopback(peer_host):
    if not isinstance(peer_host, str):
        return False
    try:
        return ipaddress.ip_address(peer_host).is_loopback
    except ValueError:
        return False


def valid_model_name(name):
    """Whether a load or an unload may be asked for this name: it starts
    with ``model-`` and the model locks accept it. Pure."""
    return (isinstance(name, str) and name.startswith("model-")
            and MODEL_NAME_PATTERN.fullmatch(name) is not None)


def state_entries(index, recorded=()):
    """The state list for a Triton index and the recorded models.

    ``index`` maps a name to ``(state, reason)``, as
    ``TritonEdgeClient.index_states()`` returns it. The list holds one entry
    for each name of the index that does not start with ``base_``,
    ``marshal_`` or ``.``, and one ``UNKNOWN`` entry for each name of
    ``recorded`` that the index does not hold, sorted by name. An entry has
    the fields that the scripts read from the device API's list; its
    ``defaultConfiguration`` holds the ``failureReason`` of an
    ``UNAVAILABLE`` model of the index that has a reason. Pure.
    """
    entries = {}
    for name, (state, reason) in index.items():
        if name.startswith(_HIDDEN_PREFIXES):
            continue
        configuration = {}
        if state == "UNAVAILABLE" and reason:
            configuration["failureReason"] = reason
        entries[name] = _entry(name, state, configuration)
    for name in recorded:
        if name not in index:
            entries[name] = _entry(name, "UNKNOWN", {})
    return [entries[name] for name in sorted(entries)]


def _entry(name, state, configuration):
    return {"type": "TritonModel", "modelName": name, "status": state,
            "defaultConfiguration": configuration}


def _logged_name(name):
    if valid_model_name(name):
        return name
    return repr(name[:_LOGGED_NAME_LENGTH])


def create_app(operations, port=DEFAULT_MODEL_CONTROL_PORT):
    """The ASGI app of the listener: the FastAPI app with the four routes,
    behind the admission. No port is bound.

    ``operations`` has ``states()``, ``load(model_name)`` and
    ``unload(model_name)``, as :class:`BackendOperations` has them. The model
    routes are plain functions, which FastAPI runs on worker threads, so a
    slow unload does not hold up a state read.
    """
    app = FastAPI(title="DDA model-control listener", docs_url=None, redoc_url=None,
                  openapi_url=None)

    @app.get(PROBE_PATH)
    def probe():
        return dict(PROBE_ANSWER)

    @app.get("/feature-configurations")
    def model_states():
        try:
            entries = operations.states()
        except Exception as error:  # noqa: BLE001 - the script counts the state as unknown
            logger.warning("model-control: the model states could not be read: %s", error)
            return JSONResponse(status_code=500, content={"detail": STATES_FAILED_DETAIL})
        logger.debug("model-control: state read, %d models", len(entries))
        return entries

    @app.get("/feature-configurations/models/{modelName}/start")
    def start_model(modelName: str):
        return _model_request("load", modelName, operations.load)

    @app.get("/feature-configurations/models/{modelName}/stop")
    def stop_model(modelName: str):
        return _model_request("unload", modelName, operations.unload)

    return _Admission(app, port)


def _model_request(kind, model_name, operation):
    if not valid_model_name(model_name):
        logger.info("model-control: %s of %s answered %s", kind, _logged_name(model_name), 400)
        return JSONResponse(status_code=400, content={"detail": INVALID_NAME_DETAIL})
    try:
        result = operation(model_name)
    except HTTPException as error:
        logger.info("model-control: %s of %s answered %s", kind, model_name, error.status_code)
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail},
                            headers=getattr(error, "headers", None))
    except Exception:  # noqa: BLE001 - answered 500, the script tries again or goes on
        logger.exception("model-control: %s of %s failed", kind, model_name)
        return JSONResponse(status_code=500, content={"detail": INTERNAL_ERROR_DETAIL})
    logger.info("model-control: %s of %s answered %s", kind, model_name, 200)
    return result


class _Admission:
    """The admission, an ASGI callable around the inner app.

    A ``lifespan`` scope passes through. An ``http`` scope is judged by
    :func:`admission_refusal`: a refused request is answered 403 with
    ``{"detail": "<code>"}`` and never reaches the inner app, and an
    admitted one does, with the control header added to the start of its
    answer. Every other scope type is refused without the inner app: a
    ``websocket`` scope with ``websocket.close``.
    """

    def __init__(self, app, port):
        self.app = app
        self.port = port

    async def __call__(self, scope, receive, send):
        kind = scope.get("type")
        if kind == "lifespan":
            await self.app(scope, receive, send)
            return
        if kind == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if kind != "http":
            return
        client = scope.get("client")
        peer = client[0] if client else None
        code = admission_refusal(peer, _single_header(scope, b"host"),
                                 _single_header(scope, _CONTROL_HEADER_KEY),
                                 _first_header(scope, b"origin"), self.port)
        if code is not None:
            logger.warning("model-control: refused a request from %s: %s", peer, code)
            await _send_refusal(send, code)
            return

        async def send_with_control_header(message):
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers") or [])
                headers.append((_CONTROL_HEADER_KEY, CONTROL_HEADER_VALUE.encode("latin-1")))
                message = dict(message, headers=headers)
            await send(message)

        await self.app(scope, receive, send_with_control_header)


def _header_values(scope, key):
    return [value.decode("latin-1") for name, value in scope.get("headers") or ()
            if name.lower() == key]


def _single_header(scope, key):
    """The header's value, or None when the request has none or several."""
    values = _header_values(scope, key)
    return values[0] if len(values) == 1 else None


def _first_header(scope, key):
    values = _header_values(scope, key)
    return values[0] if values else None


async def _send_refusal(send, code):
    body = ('{"detail": "%s"}' % code).encode("latin-1")
    await send({"type": "http.response.start", "status": 403, "headers": [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("latin-1")),
        (_CONTROL_HEADER_KEY, CONTROL_HEADER_VALUE.encode("latin-1")),
    ]})
    await send({"type": "http.response.body", "body": body})


class ModelControlServer:
    """The listener's app in a uvicorn server on a daemon thread, started and
    stopped by ``app.py``.

    It binds ``127.0.0.1`` alone (:data:`MODEL_CONTROL_HOST`, which no
    argument changes); only the port can be chosen. ``proxy_headers=False``
    keeps the scope's ``client`` the connection's own peer, so that a
    forwarding header cannot name another peer to the admission.
    """

    def __init__(self, operations, port=DEFAULT_MODEL_CONTROL_PORT):
        self.operations = operations
        self.app = create_app(operations, port=port)
        self.host = MODEL_CONTROL_HOST
        self.port = port
        self._server = None
        self._thread = None
        self._stop_requested = None

    def start(self, startup_timeout_seconds=15.0):
        """Start serving on ``127.0.0.1:{port}`` and return once the port
        accepts connections. Raises ``RuntimeError`` when the server does not
        come up, for example because the port is taken; uvicorn logs the
        operating system's error itself. Does nothing while the server runs."""
        if self._thread is not None and self._thread.is_alive():
            return
        config = uvicorn.Config(
            self.app, host=self.host, port=self.port, log_config=None, access_log=False,
            # The plain asyncio loop, as for the backend's other servers: the
            # default would install the uvloop policy for the whole process.
            loop="asyncio",
            proxy_headers=False)
        server = uvicorn.Server(config)
        stop_requested = threading.Event()
        thread = threading.Thread(target=self._serve, args=(server, stop_requested),
                                  name="model-control-http", daemon=True)
        self._server, self._thread, self._stop_requested = server, thread, stop_requested
        thread.start()
        deadline = time.monotonic() + startup_timeout_seconds
        while not server.started:
            if not thread.is_alive():
                raise RuntimeError("the model-control listener failed to start on {0}:{1}".format(
                    self.host, self.port))
            if time.monotonic() > deadline:
                stop_requested.set()
                server.should_exit = True
                raise RuntimeError(
                    "the model-control listener did not start within {0} s on {1}:{2}".format(
                        startup_timeout_seconds, self.host, self.port))
            time.sleep(0.02)
        logger.info("model-control listener listening on %s:%s", self.host, self.port)

    def _serve(self, server, stop_requested):
        try:
            server.run()
        except SystemExit:
            # How uvicorn ends when it cannot bind its port, after it has
            # logged the cause. start() reports the thread that ended.
            pass
        except Exception:  # noqa: BLE001 - logged below, the backend runs on
            logger.debug("the model-control listener's server raised", exc_info=True)
        if server.started and not stop_requested.is_set():
            logger.error(
                "model-control listener on %s:%s ended; the model components' scripts use the "
                "device API until the backend restarts", self.host, self.port)

    def stop(self, shutdown_timeout_seconds=10.0):
        """Ask the server to exit and wait for its thread. Safe to call when
        the server was never started or has ended."""
        if self._stop_requested is not None:
            self._stop_requested.set()
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(shutdown_timeout_seconds)
            if self._thread.is_alive():
                logger.warning("model-control listener on %s:%s did not stop within %s s",
                               self.host, self.port, shutdown_timeout_seconds)
        self._server = None
        self._thread = None
        self._stop_requested = None


class BackendOperations:
    """The three operations of the running backend.

    ``load`` and ``unload`` call the device API's own route functions,
    ``start_feature_config`` and ``stop_feature_configs`` of
    ``endpoints/feature_config.py``, so that a start or a stop does here what
    it does there, with its 400, 403 and 409. ``states`` lists the vision
    models as the device API's list does, from the Triton index and the
    recorded load outcomes, without the models of the LLM runtime and
    without reading the models' configurations.

    Each function of the backend is a constructor argument whose default is
    the backend's own function, imported at its first use, so that a test
    passes stand-ins and the module imports without the backend's packages.
    ``unlisted_recorded_models(listed)`` returns the names of the published
    models that ``listed`` lacks and whose Startup recorded an outcome.
    """

    def __init__(self, start_feature_config=None, stop_feature_configs=None, get_is_triton=None,
                 triton_repo_has_models=None, index_states=None, unlisted_recorded_models=None):
        self._start_feature_config = start_feature_config
        self._stop_feature_configs = stop_feature_configs
        self._get_is_triton = get_is_triton
        self._triton_repo_has_models = triton_repo_has_models
        self._index_states = index_states
        self._unlisted_recorded_models = unlisted_recorded_models

    def states(self):
        """The state list (:func:`state_entries`): empty on a device without
        Triton, and without touching Triton while the repository holds no
        model (creating the server for an empty repository blocks)."""
        if not (self._get_is_triton or _backend_get_is_triton)():
            return []
        if not (self._triton_repo_has_models or _backend_triton_repo_has_models)():
            return []
        index = (self._index_states or _backend_index_states)()
        recorded = []
        try:
            recorded = list((self._unlisted_recorded_models or _backend_unlisted_recorded_models)(
                list(index)))
        except Exception as error:  # noqa: BLE001 - as in the device API's list
            logger.warning("model-control: the recorded models could not be read: %s", error)
        return state_entries(index, recorded)

    def load(self, model_name):
        """``{type, modelName, status}`` of the device API's start function;
        its ``HTTPException`` passes through."""
        return _fields((self._start_feature_config or _backend_start_feature_config())(model_name))

    def unload(self, model_name):
        """``{type, modelName, status}`` of the device API's stop function;
        its ``HTTPException`` passes through."""
        return _fields((self._stop_feature_configs or _backend_stop_feature_configs())(model_name))


def _fields(result):
    if isinstance(result, dict):
        return {key: result.get(key) for key in ("type", "modelName", "status")}
    return {key: getattr(result, key, None) for key in ("type", "modelName", "status")}


def _backend_start_feature_config():
    from endpoints.feature_config import start_feature_config
    return start_feature_config


def _backend_stop_feature_configs():
    from endpoints.feature_config import stop_feature_configs
    return stop_feature_configs


def _backend_get_is_triton():
    from utils.get_is_triton import get_is_triton
    return get_is_triton()


def _backend_triton_repo_has_models():
    from utils import feature_configs_utils
    return feature_configs_utils.triton_repo_has_models()


def _backend_index_states():
    from dda_triton.triton_edge_client import TritonEdgeClient
    return TritonEdgeClient.get_instance().index_states()


def _backend_unlisted_recorded_models(listed):
    from dda_triton import load_watchdog, model_status_records
    from dda_triton.constants import TRITON_MODEL_DIR
    from dda_triton.triton_edge_client import TritonEdgeClient
    repo_dir = getattr(TritonEdgeClient.get_instance(), "model_dir", None) or TRITON_MODEL_DIR
    return [name for name, _record in model_status_records.unlisted_recorded_models(
        listed, repo_dir, records_dir=load_watchdog.records_dir())]
