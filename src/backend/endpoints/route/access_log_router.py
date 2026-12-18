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

import time
from typing import Callable

from fastapi import APIRouter, Request, Response, HTTPException, Depends
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
import structlog
from asgi_correlation_id.context import correlation_id
from starlette.background import BackgroundTask
from uvicorn.protocols.utils import get_path_with_query_string

import logging

from exceptions.api.base_types.validation_exception import ValidationException
from exceptions.handlers.exception_handlers import _body_for_log
from utils.auth import authorize_request

logger = logging.getLogger(__name__)

access_logger = structlog.stdlib.get_logger("api.access")

def log_info(process_time_ns, req_body, status_code):
    structlog.contextvars.clear_contextvars()
    # These context vars will be added to all log entries emitted during the request
    request_id = correlation_id.get()
    structlog.contextvars.bind_contextvars(request_id=request_id)

    url = get_path_with_query_string(req_body.scope)
    # ``Request.client`` is None whenever the ASGI scope carries no peer address.
    # Uvicorn's ProxyHeadersMiddleware rewrites scope["client"], and a transport
    # that exposes no peername leaves it unset, so this is reachable in normal
    # operation -- it is not a "cannot happen" case.
    #
    # Dereferencing it unguarded took the entire backend down on a Jetson Thor
    # (DLAP-701) after a reboot: a workflow component POSTing
    # /workflows/registrations arrived with client=None, log_info raised
    # AttributeError AFTER the route had already returned 200, the except branch
    # in AccessLogRoute called log_info a second time so it raised again, and
    # each escaping exception then spent ~45 s of GIL inside structlog's rich
    # traceback renderer pretty-printing the whole ASGI scope. Requests arrived
    # faster than they drained, so /health and the model components' StartModel
    # calls all timed out and the blue-plate model never reached READY.
    #
    # Access logging must never be able to fail the request it is logging.
    client = req_body.client
    client_host = client.host if client is not None else None
    client_port = client.port if client is not None else None
    http_method = req_body.method
    http_version = req_body.scope["http_version"]

    # "-" for an absent peer, following the common access-log convention, while
    # the structured network.client fields stay None rather than a fake value.
    display_host = client_host if client_host is not None else "-"
    display_port = client_port if client_port is not None else "-"

    access_logger.info(
        f"""{display_host}:{display_port} - "{http_method} {url} HTTP/{http_version}" {status_code}""",
        http={
            "url": url,
            "status_code": status_code,
            "method": http_method,
            "request_id": request_id,
            "version": http_version,
        },
        network={"client": {"ip": client_host, "port": client_port}},
        duration=f"{process_time_ns / 10 ** 6}ms",
    )

def exception_status_code(request: Request, exc: Exception) -> int:
    '''
        The status the access line names for a request whose route raised: the status the
        application answers for the exception. The line is written before the exception
        handler answers, so the status is worked out here from what the handlers that app.py
        registers do (exceptions/handlers/exception_handlers.py):

        - An HTTPException carries the status of its answer.
        - A request that fails FastAPI's validation raises RequestValidationError, which is
          answered with 400.
        - An exception of a type the application has a handler for (ValidationException,
          PipelineExecutionException, GrpcException, ...) carries, as status_code, the status
          that handler answers. The handler is the one Starlette picks: that of the first of
          the exception's classes, in method resolution order, that has one.
        - Anything else is answered with 500. So is an exception whose handler fails on it:
          the handler for unhandled errors then answers. The handler's own calls on the
          exception are made here, and an error of one gives 500.
          - request_validation_exception_handler walks each error's input and the request's
            body, level by level, and makes the text of its answer from them. It fails on a
            body that is nested several hundred levels deep.
          - Each handler of the application's own types names the exception in its log line
            and puts the exception's text into a JSON answer, which is written as UTF-8.
            validation_exception_handler takes that text from as_validation_exception. So
            such a handler fails on an as_validation_exception that fails or is not
            implemented (GreengrassOperationException), and on a message that cannot be
            written as UTF-8, such as one that names a file whose name is not UTF-8.

        Limits:

        - The 400 of a RequestValidationError is the answer of the handler that app.py
          registers, and it is not looked up. On an application that uses this route class
          without that handler, FastAPI's own handler answers 422 and the line says 400.
        - The calls of a failed validation are made here a few calls deeper than the
          handler makes them, so they fail on a body that is nested slightly less deeply
          than the handler fails on: one level less under Python 3.10 and 3.11. For such a
          body the line says 500 and the client receives 400. And the body is walked, and
          the text of the error made, once more for each failed validation.
        - The handler's calls are not made for an HTTPException. Its line names its
          status, as it did before this function, also when http_exception_handler fails
          on a detail that cannot be written as UTF-8 and the client receives 500.
        - The status is worked out from the exception. What fails after the line is
          written, and not because of the exception, is not seen. The newer FastAPI of the
          JetPack 6 image runs the cleanup of a dependency with yield (the get_db functions
          close their database session there) after this route class has written the line.
          When that cleanup fails for a request whose route raised, the client receives 500
          and the line names the status worked out here. Under the FastAPI that
          requirements.txt pins the cleanup runs inside the route handler, and the line
          says 500.

        test/backend-test/api-endpoints/test_access_log_status.py holds cases for each
        handler, and compares the status of the line with the status the client receives.
    '''
    if isinstance(exc, HTTPException):
        return exc.status_code
    if isinstance(exc, RequestValidationError):
        try:
            # The handler's own calls on the exception, in its order.
            errors = exc.errors()
            safe_errors = [dict(error, input=_body_for_log(error["input"])) if "input" in error
                           else error for error in errors]
            _body_for_log(exc.body)
            text = str(exc) if safe_errors == errors else str(safe_errors)
            text.encode("utf-8")
        except Exception:  # noqa: BLE001 - the handler fails on it, whatever it raises
            return 500
        return 400
    handlers = getattr(request.scope.get("app"), "exception_handlers", None) or {}
    handled_as = next((cls for cls in type(exc).__mro__ if cls in handlers), Exception)
    if handled_as is Exception:
        return 500
    try:
        # The handler's own calls on the exception, in its order.
        text = str(exc)
        if handled_as is ValidationException:
            text = str(exc.as_validation_exception())
        text.encode("utf-8")
    except Exception:  # noqa: BLE001 - the handler fails on it, whatever it raises
        return 500
    status_code = getattr(exc, "status_code", None)
    return status_code if isinstance(status_code, int) else 500

# This wraps the normal router to add some custom functionality around every request, a-la Coral Interceptor.
# https://fastapi.tiangolo.com/how-to/custom-request-and-route/#custom-request-and-apiroute-class
class AccessLogRoute(APIRoute):
    def get_route_handler(self) -> Callable:
        original_route_handler = super().get_route_handler()

        async def custom_route_handler(request: Request) -> Response:

            start_time_ns = time.perf_counter_ns()
            try:
                response: Response = await original_route_handler(request)
                process_time_ns = time.perf_counter_ns() - start_time_ns
                log_info(process_time_ns, request, response.status_code)
                response.headers["X-Process-Time"] = str(process_time_ns / 10 ** 9)
                return response
            except Exception as e:
                process_time_ns = time.perf_counter_ns() - start_time_ns
                status_code = exception_status_code(request, e)
                log_info(process_time_ns, request, status_code)
                raise e

        return custom_route_handler


def get_api_router():
    # authorize_request is attached unconditionally: it evaluates the
    # (Local_Login_Configuration x Existing_Token_Auth) decision matrix per
    # request instead of freezing the decision at import time, so runtime
    # configuration changes take effect without a restart (Requirement 11.2).
    # The (disabled, not-configured) row allows every request, preserving
    # today's open-access behavior exactly (Requirements 9.1, 9.3).
    return APIRouter(route_class=AccessLogRoute, dependencies=[Depends(authorize_request)])
