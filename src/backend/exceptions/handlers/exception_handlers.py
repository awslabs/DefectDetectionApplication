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
import sys

from collections.abc import Mapping
from typing import Union

from fastapi import Request
from fastapi.exceptions import RequestValidationError, HTTPException

from fastapi.responses import JSONResponse
from fastapi.responses import Response
from asgi_correlation_id import correlation_id

import logging

from exceptions.api.base_types.validation_exception import ValidationException

logger = logging.getLogger(__name__)

def get_request_id():
    return correlation_id.get()
 

#: Names that mark a query string as one that may carry a credential: stream
#: camera credentials and the like (rtsp-rtmp-stream-cameras Requirement 6.1).
#: A query string that holds one of them is not logged.
_SENSITIVE_BODY_KEYS = frozenset({"credentials", "password", "passwd", "urlsecret", "secret", "token"})

#: What the answer and the log record of a failed validation hold of each
#: error: its type, its place in the request and what is wrong there, each
#: taken as it is. They hold nothing else of an error, and so not its
#: ``input``, the value that failed.
_ERROR_FIELDS = ("type", "loc", "msg")


def _error_fields(error):
    """``type``, ``loc`` and ``msg`` of one validation error, as far as it
    has them. An error that is not a mapping has none."""
    if not isinstance(error, Mapping):
        return {}
    return {field: error[field] for field in _ERROR_FIELDS if field in error}


def _text_for_log(value):
    """``value``, or a notice in its place when it is text that names a
    sensitive key."""
    if isinstance(value, (bytes, str)):
        text = value.decode("utf-8", "replace") if isinstance(value, bytes) else value
        if any(key in text.lower() for key in _SENSITIVE_BODY_KEYS):
            return "[body withheld: it may contain credentials]"
    return value


async def request_validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """
    Answers a request that fails FastAPI's validation with 400.

    The answer's message and the log record name each error by its type, its
    place in the request and what is wrong there: the error's ``type``,
    ``loc`` and ``msg``, taken as they are. Both are made from the errors and
    not from the text of the exception, which FastAPI words differently from
    version to version. Neither holds an error's ``input``, the value that
    failed, and the log record does not hold the body of the request.
    """
    errors = [_error_fields(error) for error in exc.errors()]
    # A query string naming a sensitive key is withheld from the log; any other
    # query keeps its exact QueryParams(...) text.
    query_params = request.query_params
    query_text = str(query_params)
    logged_query = _text_for_log(query_text)
    logger.error({"errors": errors,
                  "query_params": query_params if logged_query == query_text else logged_query})
    message = "{} validation error(s): {}".format(len(errors), errors)
    return JSONResponse({'message': message, 'request_id': get_request_id()}, status_code = 400)


async def http_exception_handler(request: Request, exc: HTTPException) -> Union[JSONResponse, Response]:
    """
    This is a wrapper to the default HTTPException handler of FastAPI.
    This function will be called when a HTTPException is explicitly raised.
    """
    return JSONResponse({'message':str(exc.detail), 'request_id': get_request_id()}, status_code = exc.status_code)

async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """
    This middleware will log all unhandled exceptions.
    Unhandled exceptions are all exceptions that are not HTTPExceptions, RequestValidationErrors or custom Exceptions.
    """
    exception_type, exception_value, exception_traceback = sys.exc_info()

    logger.error("Uncaught Exception", exc_info=(exception_type, exception_value, exception_traceback))

    return JSONResponse({'message': "Internal Server Error.", 'request_id': get_request_id()}, status_code=500)

def api_exception_logger(request: Request, exc):
    url = f"{request.url.path}?{request.query_params}" if request.query_params else request.url.path
    exception_type, exception_value, exception_traceback = sys.exc_info()
    exception_name = getattr(exception_type, "__name__", None)
    logger.warning(
        f'"{request.method} {url}" Caught Exception <{exception_name}: {exception_value}. Code: 400',
        exc_info=(exception_type, exception_value, exception_traceback)
    )

async def validation_exception_handler(request: Request, exc: ValidationException) -> JSONResponse:
    api_exception_logger(request, exc)
    err_msg = "The server is unable to process the request because of a validation error. Error: " + f"'{str(exc.as_validation_exception())}'"
    return JSONResponse({'message':err_msg, 'request_id': get_request_id()}, status_code = exc.status_code)

async def pipeline_execution_exception_handler(request: Request, exc) -> JSONResponse:
    api_exception_logger(request, exc)
    err_msg = "The server is unable to process the request because of a pipeline processing error. Error: " + f"'{str(exc)}' " + "Check the pipeline and retry again."
    return JSONResponse({'message':err_msg, 'request_id': get_request_id()}, status_code = exc.status_code)


async def pipeline_syntax_exception_handler(request: Request, exc) -> JSONResponse:
    api_exception_logger(request, exc)
    err_msg = "The server is unable to process the request because of a pipeline syntax error. Error: " + f"'{str(exc)}' " + "Check the pipeline syntax and retry again."
    return JSONResponse({'message':err_msg, 'request_id': get_request_id()}, status_code = exc.status_code)

async def captured_image_exception_handler(request: Request, exc) -> JSONResponse:
    api_exception_logger(request, exc)
    err_msg = "The server is unable to process image. Error: " + f"'{str(exc)}' " + "Check the error message and retry again."
    return JSONResponse({'message':err_msg, 'request_id': get_request_id()}, status_code = exc.status_code)

async def image_not_found_exception_handler(request: Request, exc) -> JSONResponse:
    api_exception_logger(request, exc)
    err_msg = "The server is unable to find image on location. Error: " + f"'{str(exc)}' " + "Check the error message and retry again."
    return JSONResponse({'message':err_msg, 'request_id': get_request_id()}, status_code = exc.status_code)

async def grpc_exception_handler(request: Request, exc) -> JSONResponse:
    api_exception_logger(request, exc)
    err_msg = "The server received an error from Amazon Lookout for Vision Edge Agent. Error: " + f"'{str(exc)}'" + " Check the error message and retry again."
    return JSONResponse({'message':err_msg, 'request_id': get_request_id()}, status_code = exc.status_code)

async def aravis_camera_exception_handler(request: Request, exc) -> JSONResponse:
    api_exception_logger(request, exc)
    err_msg = "The server received an error from camera. Check error message and retry again. Make sure camera is not unplugged and not connected to another device. Error: " + f"'{str(exc)}' "
    return JSONResponse({'message':err_msg, 'request_id': get_request_id()}, status_code = exc.status_code)

