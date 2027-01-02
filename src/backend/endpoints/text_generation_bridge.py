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
"""The text-generation bridge: the generate route's function, for a caller
inside the backend.

A workflow's VLM/LLM Inference node and a score job of prompt tuning run on
threads of the backend and ask it for a generation. While the station's
local login or token authentication is on, the device API asks every request
for a credential, and these callers hold none. For them the bridge runs the
function of ``POST /text-generation/{model_name}/generate``
(``endpoints.text_generation.generate_text``) on the event loop that serves
the device API. So a request passes the route's own validation, READY check,
control-token check, retry rule and time limit, and the generation runs on
the loop on which the route runs it. The bridge opens no listener, and the
route on the device API asks for a credential as before.

``app.py`` registers the loop with :func:`set_api_loop` before the server
runs. The workflow engine's invoker
(``workflow_engine.output_bindings._default_llm_invoker``) calls
:func:`generate` only while a loop is registered and
:func:`device_api_asks_for_credential` is true. In every other case it posts
to the device API, as it does in a backend without this module.

This module imports the standard library alone at module scope, so the
invoker's import of it brings nothing else into a process. FastAPI, the
device API's authorization and the route's module are imported inside the
functions that need them.
"""
import asyncio
import concurrent.futures
import json
import logging
import time

logger = logging.getLogger(__name__)

INTERNAL_ERROR_DETAIL = "internal error; see the LocalServer log"

_api_loop = None


def set_api_loop(loop):
    """Register the event loop that serves the device API. ``None`` takes
    the registration away."""
    global _api_loop
    _api_loop = loop


def api_loop():
    """The registered loop, or ``None`` when there is none."""
    return _api_loop


def device_api_asks_for_credential():
    """Whether the device API refuses a request that carries no credential.

    The answer is the device API's own: ``utils.auth.authorize_credential``
    is asked about a request without a credential. It returns with neither
    sign-in on, and raises its 401, before it makes any request of its own,
    with local login or token authentication on. It is asked at every call,
    so a change of the station's sign-in setting shows at the next one.
    """
    from fastapi import HTTPException
    from utils.auth import authorize_credential

    try:
        authorize_credential(None)
    except HTTPException:
        return True
    return False


def _text_generation_module():
    """The module of the generate route. A test puts a stand-in here."""
    from endpoints import text_generation

    return text_generation


def _as_json_carries_it(value):
    """``value`` after one JSON encoding and decoding, which is what the
    other end of an HTTP exchange receives. Raises for a value that JSON
    does not carry."""
    return json.loads(json.dumps(value, allow_nan=False))


async def handle(model_name, body):
    """``(status_code, payload)`` of the generate route's function for one
    request. Runs on the event loop that serves the device API.

    A backend without a text-generation runtime answers 503 with the text
    of the route's own refusal. A ``dict`` of the function is the payload of
    a 200, and a ``JSONResponse`` gives its status and its body; either way
    the payload has the value types that an HTTP answer has. Any other
    exception is logged with its traceback and answered 500.

    One INFO line names the model, the status and the duration. Nothing of
    the prompt, of an image or of the answer is logged.
    """
    started = time.monotonic()
    try:
        status_code, payload = await _route_answer(model_name, body)
    except Exception:  # noqa: BLE001 - answered 500, which the caller records
        logger.exception("text generation for the workflow engine: model %r failed", model_name)
        status_code, payload = 500, {"detail": INTERNAL_ERROR_DETAIL}
    logger.info("text generation for the workflow engine: model %r answered %s in %d ms",
                model_name, status_code, int((time.monotonic() - started) * 1000))
    return status_code, payload


async def _route_answer(model_name, body):
    from fastapi import HTTPException
    from fastapi.responses import JSONResponse

    text_generation = _text_generation_module()
    try:
        runtime = text_generation.get_runtime()
    except HTTPException as error:
        return error.status_code, {"detail": error.detail}
    answer = await text_generation.generate_text(model_name, body, runtime)
    if isinstance(answer, JSONResponse):
        return answer.status_code, json.loads(answer.body)
    return 200, _as_json_carries_it(answer)


def generate(model_name, body, timeout_s):
    """``(status_code, payload)`` of the generate route's function, for a
    caller on another thread of the backend.

    The body passes through one JSON encoding and decoding, so the function
    receives what the route receives. The request is handed to the
    registered loop, and its answer is awaited for ``timeout_s`` seconds. A
    request that is handed over before the loop runs waits for it.

    Raises ``RuntimeError`` when no loop is registered, when the loop is
    closed, and when the calling thread runs the registered loop, where the
    call would wait for itself. Raises the built-in ``TimeoutError`` when no
    answer has come in time. The generation is not cancelled then, as a
    client's time limit does not end the route's work.
    """
    loop = _api_loop
    if loop is None:
        raise RuntimeError("the text-generation bridge has no event loop")
    if loop.is_closed():
        raise RuntimeError("the text-generation bridge's event loop is closed")
    if _running_loop() is loop:
        raise RuntimeError("the text-generation bridge was called on its own event loop's "
                           "thread, where it would wait for itself")
    answer = asyncio.run_coroutine_threadsafe(handle(model_name, _as_json_carries_it(body)), loop)
    try:
        return answer.result(timeout_s)
    except concurrent.futures.TimeoutError:
        # A class of its own under Python 3.10, the built-in one from 3.11 on.
        raise TimeoutError("text generation for model '{0}' gave no answer within {1} s".format(
            model_name, timeout_s)) from None


def _running_loop():
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None
