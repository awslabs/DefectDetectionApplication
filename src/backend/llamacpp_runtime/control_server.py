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
"""The Control_Server of the llama.cpp runtime (llamacpp-engine-support).

A model component's preparation script asks the runtime, over loopback
HTTP, to load the repository it staged and to unload it again. The routes
have the paths of the Triton model-control extension, which the vLLM
runtime's server also uses:

==========================================  ==================================
Route                                       Answer
==========================================  ==================================
``POST /v2/repository/models/{m}/load``     200 ``{name, state: "READY"}``;
                                            202 ``{name, state: "LOADING"}``;
                                            409 ``{name, state: "FAILED",
                                            reason}`` when ``model.json`` is
                                            invalid; 409 ``{name, state:
                                            "UNKNOWN"}`` when the name is not
                                            staged
``POST /v2/repository/models/{m}/unload``   200 ``{name, unloaded}``; 500
                                            ``{name, state, reason}`` when
                                            an engine process of the model
                                            is still running after
                                            ``SIGKILL``
``GET /v2/repository/index``                every known model with its state
                                            and, when it has one, its reason
``GET /v2/models/{m}/ready``                200 when the model is ``READY``,
                                            else 409 with its state
==========================================  ==================================

A model name that does not match the model-name pattern is answered 422. A
load request answers at once and does not wait for the load. There is no
generate route: generation goes through the device's text-generation API,
in the same process.

Two entry points, as in ``vllm_runtime/server.py``:

* :func:`create_app`: the FastAPI app over a manager, which a test drives
  with FastAPI's ``TestClient``, with no port bound.
* :class:`ControlServer`: the app in a uvicorn server on a daemon thread,
  bound to ``127.0.0.1`` only.
"""
import logging
import re
import threading
import time
from typing import Any, Dict, Optional

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, Response

from llamacpp_runtime.constants import (
    LLAMACPP_RUNTIME_HOST,
    LLAMACPP_RUNTIME_PORT,
    MODEL_NAME_PATTERN,
)
from llamacpp_runtime.manager import EngineStopFailed, LlamaCppRuntimeManager
from vllm_runtime.manager import ModelState, ModelStatus

logger = logging.getLogger(__name__)

#: The status of the answer to a load request, by the state the request
#: answered with. Any other state is a 409.
_LOAD_STATUS = {ModelState.READY: 200, ModelState.LOADING: 202}


def _check(model_name: str) -> None:
    """Answer 422 for a name in a path that is no model name."""
    if re.fullmatch(MODEL_NAME_PATTERN, model_name) is None:
        raise HTTPException(
            status_code=422,
            detail="the model name must match {0}".format(MODEL_NAME_PATTERN))


def _status_payload(model_name: str, status: ModelStatus,
                    with_reason: bool = True) -> Dict[str, Any]:
    """A model's state as a body: ``{name, state}``, and ``reason`` when
    the status has one."""
    payload: Dict[str, Any] = {"name": model_name, "state": status.state.value}
    if with_reason and status.reason:
        payload["reason"] = status.reason
    return payload


def create_app(manager: LlamaCppRuntimeManager) -> FastAPI:
    """The app with the four routes over one manager. No port is bound
    here."""
    app = FastAPI(title="llama.cpp runtime control", docs_url=None,
                  redoc_url=None, openapi_url=None)

    @app.post("/v2/repository/models/{model_name}/load")
    async def load(model_name: str):
        _check(model_name)
        status = await manager.load(model_name)
        code = _LOAD_STATUS.get(status.state, 409)
        # The reason of a model that is LOADING is a progress phrase, which
        # the model list carries; the answer to the request is the state.
        return JSONResponse(status_code=code, content=_status_payload(
            model_name, status, with_reason=code == 409))

    @app.post("/v2/repository/models/{model_name}/unload")
    def unload(model_name: str):
        # A plain function, which FastAPI runs on a worker thread: the
        # unload waits until the engine has exited, and a load request for
        # another model is answered meanwhile. Unloading a model that is
        # not tracked succeeds, so a component's shutdown can always ask.
        _check(model_name)
        try:
            unloaded = manager.unload(model_name)
        except EngineStopFailed as failure:
            # The model is unloaded, and an engine process of it is still
            # running: an error, with the state the name reports now.
            return JSONResponse(status_code=500, content={
                "name": model_name,
                "state": manager.state(model_name).state.value,
                "reason": failure.reason})
        return {"name": model_name, "unloaded": unloaded}

    @app.get("/v2/repository/index")
    async def repository_index():
        return [_status_payload(name, status)
                for name, status in sorted(manager.list_models().items())]

    @app.get("/v2/models/{model_name}/ready")
    async def ready(model_name: str):
        _check(model_name)
        status = manager.state(model_name)
        if status.state is ModelState.READY:
            return Response(status_code=200)
        return JSONResponse(
            status_code=409, content=_status_payload(model_name, status))

    return app


class ControlServer:
    """The Control_Server: uvicorn on a daemon thread, started and stopped
    by ``app.py``.

    It listens on ``127.0.0.1`` only (``LLAMACPP_RUNTIME_HOST``): the
    routes are for the model components of the device and never for the
    network. Only the port can be chosen (``LLAMACPP_RUNTIME_PORT``). The
    ``host`` and ``port`` attributes are what the health endpoint's probe
    reads, and ``manager`` is the manager the backend shuts down when it
    exits.
    """

    def __init__(self, manager: LlamaCppRuntimeManager,
                 port: int = LLAMACPP_RUNTIME_PORT) -> None:
        self.manager = manager
        self.app = create_app(manager)
        self.host = LLAMACPP_RUNTIME_HOST
        self.port = port
        self._server: Optional[uvicorn.Server] = None
        self._thread: Optional[threading.Thread] = None

    def start(self, startup_timeout_seconds: float = 15.0) -> None:
        """Start serving on ``127.0.0.1:{port}`` and return once the
        listener is up. Raises ``RuntimeError`` when the server does not
        come up, for example because the port is taken. Does nothing while
        the server runs."""
        if self._thread is not None and self._thread.is_alive():
            return
        config = uvicorn.Config(
            self.app, host=self.host, port=self.port, log_config=None,
            access_log=False,
            # The plain asyncio loop, as for the backend's main server and
            # the vLLM runtime's: uvicorn's default would install the
            # uvloop policy for the whole process where uvloop is
            # installed, which breaks the main thread's event loop.
            loop="asyncio")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(
            target=self._serve, args=(self._server,),
            name="llamacpp-control-http", daemon=True)
        self._thread.start()
        deadline = time.monotonic() + startup_timeout_seconds
        while not self._server.started:
            if not self._thread.is_alive():
                raise RuntimeError(
                    "the llama.cpp Control_Server failed to start on "
                    "{0}:{1}".format(self.host, self.port))
            if time.monotonic() > deadline:
                raise RuntimeError(
                    "the llama.cpp Control_Server did not start within "
                    "{0} s on {1}:{2}".format(
                        startup_timeout_seconds, self.host, self.port))
            time.sleep(0.02)
        logger.info("llama.cpp Control_Server listening on %s:%s",
                    self.host, self.port)

    @staticmethod
    def _serve(server: uvicorn.Server) -> None:
        try:
            server.run()
        except SystemExit:
            # How uvicorn ends when it cannot bind its port, after it has
            # logged the cause. start() reports the thread that ended.
            pass

    def stop(self, shutdown_timeout_seconds: float = 10.0) -> None:
        """Ask the server to exit and wait for its thread. Safe to call
        when the server was never started or has stopped."""
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(shutdown_timeout_seconds)
            if self._thread.is_alive():
                logger.warning(
                    "the llama.cpp Control_Server's thread did not exit "
                    "within %s s", shutdown_timeout_seconds)
        self._server = None
        self._thread = None
