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
"""The routes of the device reasoning setting (llamacpp-engine-support).

``GET /text-generation/settings`` answers with the reasoning effort of the
device's llama.cpp requests, and ``PUT
/text-generation/settings/reasoning-effort`` changes it. The Deployed
models page of the device UI uses both. Like every other device router,
the paths carry no ``/api`` prefix, and every request goes through
``authorize_request``.

``app.py`` registers the router only on an image whose text-generation
engine is llama.cpp, and installs the started runtime's
``ReasoningEffortSetting`` through :func:`set_reasoning_setting`. This
module imports nothing of the ``llamacpp_runtime`` package when it is
imported: the setting arrives as an object, and the handler that needs
the package's exception class imports it when it runs.

A level that the setting refuses is answered with one fixed text,
``INVALID_LEVEL_REASON``, whatever was refused. The answer holds nothing
of the request and nothing of an error's text.

Both handlers and the dependency are plain functions, which FastAPI runs
on its thread pool, so their database I/O does not block the event loop.
"""
import json
from typing import Any, Dict, Mapping, Optional

from fastapi import Body, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from endpoints.route.access_log_router import get_api_router

#: The message of the 422 and the reason of its finding, for every value
#: that is refused. It is a literal, because this module imports nothing
#: of ``llamacpp_runtime`` when it is imported. A test holds it equal to
#: the sentence built from the runtime's levels.
INVALID_LEVEL_REASON = "level must be one of off, low, high, xhigh"

_reasoning_setting: Optional[Any] = None


def set_reasoning_setting(setting: Optional[Any]) -> None:
    """Install the setting the routes serve (``app.py`` calls this with
    the started runtime's ``ReasoningEffortSetting``; ``None`` uninstalls
    it)."""
    global _reasoning_setting
    _reasoning_setting = setting


def get_reasoning_setting() -> Any:
    """FastAPI dependency resolving the installed setting. Tests override
    it or install a setting of their own.

    503 when no setting is installed, which is the case when the runtime
    failed to start. Otherwise the setting reads its stored row first,
    unless it has been read, so a request after a failed read reads the
    row again and is answered with the stored level."""
    setting = _reasoning_setting
    if setting is None:
        raise HTTPException(
            status_code=503,
            detail="The reasoning effort setting is not available on this "
                   "device: the llama.cpp runtime did not start.",
        )
    setting.ensure_loaded()
    return setting


def _request_actor(request: Request) -> Optional[str]:
    """The account name the request was authorized as, recorded with a
    change; None under open access. The rule of the trigger-switch routes
    (``workflow_engine/api.py``)."""
    decision = getattr(request.state, "auth_decision", None)
    if decision is None or getattr(decision, "source", None) == "anonymous":
        return None
    username = getattr(decision, "username", None)
    return username if isinstance(username, str) and username else None


def _body_from_bytes(body: Any, content_type: Optional[str]) -> Any:
    """The body of the ``PUT`` as its handler reads it.

    The handler declares its body as any value. FastAPI parses a body
    that is sent as JSON, and one FastAPI version (0.109.2) also parses a
    body sent with no content type, while a later one (0.162.5) hands that
    body to the handler as ``bytes``. This function makes both answer
    alike:

    * an empty ``bytes`` body is ``None``, as an empty body is for either
      version;
    * a non-empty ``bytes`` body of a request without a content type is
      parsed as JSON here. When it does not decode or parse, the error is
      the ``RequestValidationError`` FastAPI raises for a body that is not
      JSON, which the app's handler answers with 400;
    * any other body is returned as it is. A ``bytes`` body that came with
      a content type other than JSON is not parsed, by either version.
    """
    if not isinstance(body, bytes):
        return body
    if not body:
        return None
    if content_type:
        return body
    try:
        return json.loads(body)
    except ValueError as error:
        # json.JSONDecodeError and UnicodeDecodeError are both ValueErrors.
        if isinstance(error, json.JSONDecodeError):
            position, message, document = error.pos, error.msg, error.doc
        else:
            position, message, document = (
                getattr(error, "start", 0), str(error), body)
        raise RequestValidationError(
            [{
                "type": "json_invalid",
                "loc": ("body", position),
                "msg": "JSON decode error",
                "input": {},
                "ctx": {"error": message},
            }],
            body=document,
        ) from error


router = get_api_router()


@router.get("/text-generation/settings")
def get_text_generation_settings(
    setting: Any = Depends(get_reasoning_setting),
) -> Dict[str, Any]:
    """The device reasoning setting: ``{"reasoningEffort": {"level",
    "default", "levels", "updatedAt", "updatedBy"}}``. ``updatedAt``
    (epoch milliseconds) and ``updatedBy`` are null until the level is
    changed. 503 when no setting is installed."""
    return setting.status()


@router.put("/text-generation/settings/reasoning-effort")
def put_reasoning_effort(
    request: Request,
    body: Any = Body(default=None),
    setting: Any = Depends(get_reasoning_setting),
):
    """Store ``{"level": <level>}`` as the device's reasoning effort and
    answer with the document of ``GET /text-generation/settings``. The
    level applies to the next request that names none; nothing restarts.

    * 422 ``{"message", "findings": [{"field": "level", "reason"}]}`` when
      the body is not a JSON object, an empty body included, or its
      ``level`` is absent or not exactly one of ``off``, ``low``, ``high``
      and ``xhigh``. The message and the reason are
      ``INVALID_LEVEL_REASON``, whatever was refused. The setting decides
      whether a level is valid, and nothing is read from its error.
    * 400 ``{"message", "request_id"}``, from the app's handler, when a
      non-empty body is sent as JSON, or with no content type, and does
      not parse as JSON.
    * 503 with the reason when the level cannot be stored.

    In each of these cases nothing changes. The account of the request's
    credential is stored with the change; it is null under open access.
    """
    from llamacpp_runtime.reasoning_setting import ReasoningSettingUnavailable

    body = _body_from_bytes(body, request.headers.get("content-type"))
    level = body.get("level") if isinstance(body, Mapping) else None
    try:
        return setting.set(level, _request_actor(request))
    except ValueError:
        return JSONResponse(
            status_code=422,
            content={
                "message": INVALID_LEVEL_REASON,
                "findings": [
                    {"field": "level", "reason": INVALID_LEVEL_REASON}],
            },
        )
    except ReasoningSettingUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
