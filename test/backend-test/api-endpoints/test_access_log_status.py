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
"""The status in the access line of a request whose route raised.

``AccessLogRoute`` writes the access line before the application's exception
handler answers, so it works the status out from the exception
(``exception_status_code`` in ``endpoints/route/access_log_router.py``). It
relies on what each handler answers. These tests hold it to that: they send
requests through the route class on an app with the exception handlers
``app.py`` registers, and compare the status of the access line, in its text
and in its ``http.status_code`` field, with the status the client receives.

* ``app.py`` cannot be imported off a device, so its
  ``app.add_exception_handler`` calls are read from its source and made
  here with the classes and handlers it names. A handler that ``app.py``
  registers in another way stops this file. Only ``app.py`` is read: a
  handler that another module registers on the application has no case
  here and fails no test.
* ``CASES`` has an entry for each exception class ``app.py`` registers a
  handler for. A test fails when a handler is registered without one.
* A handler that fails on its exception leaves the answer to the handler
  for unhandled errors, and the client receives 500. ``CASES`` has such an
  exception for each handler of the application's own exception types: one
  with a message that cannot be written as UTF-8.
* The handler of a failed validation answers a body however deeply it is
  nested: it cuts what it logs and echoes at a fixed depth. ``CASES`` has a
  body nested more deeply than that, and a test holds the answer on both
  sides of the cut.
* A request that succeeds, an ``HTTPException`` and an error nobody handles
  have the status in their line that they had before the line took the
  status of other exceptions.

Passes with the conftest and under ``--noconftest``, under the FastAPI that
``src/backend/requirements.txt`` pins and under the newer one of the
JetPack 6 image. The Build gate suites workflow runs it under the first
only, and no build runs it. Needs pytest, FastAPI, httpx, uvicorn,
structlog, asgi-correlation-id, PyYAML, marshmallow and grpcio.

Run (finite, non-watch):

    PYTHONPATH=src/backend python3 -m pytest \
        test/backend-test/api-endpoints/test_access_log_status.py \
        -q -p no:cacheprovider --noconftest
"""
import ast
import builtins
import importlib
from pathlib import Path

import grpc
import pytest
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from endpoints.route import access_log_router
from exceptions.api.aravis_camera_exception import AravisCameraException
from exceptions.api.aravis_camera_not_found import AravisCameraNotFound
from exceptions.api.aravis_camera_open_error import AravisCameraOpenError
from exceptions.api.base_types.conflict_exception import ConflictException
from exceptions.api.base_types.validation_exception import ValidationException
from exceptions.api.captured_images_exception import (
    CapturedImageException,
    ImageNotFoundException,
)
from exceptions.api.grpc_exceptions import GrpcException
from exceptions.api.gst_pipeline_exception import (
    PipelineExecutionException,
    PipelineSyntaxException,
)
from exceptions.api.triton_exceptions import FileSaveException, GreengrassOperationException
from exceptions.api.unexpected_type_exception import UnexpectedTypeException
from exceptions.handlers import exception_handlers

APP_PATH = Path(access_log_router.__file__).resolve().parents[2] / "app.py"


# ---------------------------------------------------------------------------
# Reading app.py
# ---------------------------------------------------------------------------

def read_app_py():
    """The ``(exception class, handler)`` names of each
    ``app.add_exception_handler`` call of ``app.py``, in its order, and for
    each name ``app.py`` imports at module scope its module and attribute.
    A handler registered in another way is an error: this file would not
    see it. So is any use of the attribute ``exception_handlers``, where
    the application keeps its handlers."""
    tree = ast.parse(APP_PATH.read_text(encoding="utf-8"), filename=str(APP_PATH))
    imported = {
        alias.asname or alias.name: (node.module, alias.name)
        for node in tree.body if isinstance(node, ast.ImportFrom)
        for alias in node.names}
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "exception_handlers":
            raise AssertionError(
                "app.py:{0} uses {1}, where the application keeps its exception handlers: "
                "this file does not read a handler put there".format(
                    node.lineno, ast.unparse(node)))
        if not isinstance(node, ast.Call):
            continue
        method = node.func.attr if isinstance(node.func, ast.Attribute) else None
        if (method == "add_exception_handler" and len(node.args) == 2
                and all(isinstance(argument, ast.Name) for argument in node.args)):
            calls.append((node.lineno, node.args[0].id, node.args[1].id))
        elif (method in ("add_exception_handler", "exception_handler")
              or any(keyword.arg == "exception_handlers" for keyword in node.keywords)):
            raise AssertionError(
                "app.py:{0} registers an exception handler in a way this file does not "
                "read: {1}".format(node.lineno, ast.unparse(node)))
    return [(cls, handler) for _, cls, handler in sorted(calls)], imported


def named_in_app_py(name):
    """The object ``app.py`` calls ``name``: what it imports under that
    name at module scope, or the builtin."""
    if name in IMPORTED:
        module, attribute = IMPORTED[name]
        return getattr(importlib.import_module(module), attribute)
    assert hasattr(builtins, name), (
        "app.py registers an exception handler with {0}, which it does not import at "
        "module scope: this file cannot make that registration".format(name))
    return getattr(builtins, name)


REGISTERED, IMPORTED = read_app_py()
#: The registrations of ``app.py`` as (exception class, handler). Made here,
#: while this file is imported: the conftest replaces the import of
#: ``asgi_correlation_id`` during a test.
HANDLERS = [(named_in_app_py(class_name), named_in_app_py(handler_name))
            for class_name, handler_name in REGISTERED]


# ---------------------------------------------------------------------------
# The cases
# ---------------------------------------------------------------------------

class Case:
    """A request, the status the client receives for it, and the exception
    its route raises when the request does not fail by itself."""

    def __init__(self, name, status, raises=None, method="GET", path="/raises", **request):
        self.name, self.status, self.raises = name, status, raises
        self.method, self.path, self.request = method, path, request


class BrokenValidationException(ValidationException):
    """A ``ValidationException`` whose ``as_validation_exception`` fails, the
    way that of ``CapturedImageException`` would: it reads ``self.message``,
    which the constructor does not set. No handler is registered for it, so
    ``validation_exception_handler`` answers it."""

    def as_validation_exception(self):
        return ValidationException(self.message, self.status_code)


class UnprintableValidationException(ValidationException):
    """A ``ValidationException`` whose own text cannot be made, while its
    ``as_validation_exception`` works. ``validation_exception_handler``
    names the exception in its log line before it makes its answer, and
    fails with it."""

    def __str__(self):
        raise RuntimeError("no text")

    def as_validation_exception(self):
        return ValidationException("not ready", self.status_code)


#: A message that names a file whose name is not UTF-8, as a folder listing
#: gives the name: the byte that is not UTF-8 becomes a lone surrogate, which
#: cannot be written as UTF-8. A handler that puts the message into its JSON
#: answer fails on it, and the client receives 500.
UNWRITABLE = "moved to " + b"caf\xe9.jpg".decode("utf-8", "surrogateescape")

#: For each exception class that ``app.py`` registers a handler for: requests
#: that handler answers, each with the status the client receives.
CASES = {
    "RequestValidationError": [
        Case("a query value that is not a whole number", 400, path="/items?limit=many"),
        Case("a path value that is not a whole number", 400, path="/items/many"),
        Case("a body value that is not a whole number", 400, method="POST", path="/items",
             json={"limit": "many"}),
        Case("a body that is not JSON", 400, method="POST", path="/items",
             content=b'{"limit": ', headers={"content-type": "application/json"}),
        Case("RequestValidationError raised by the route", 400, lambda: RequestValidationError(
            [{"type": "json_invalid", "loc": ("body", 0), "msg": "JSON decode error",
              "input": {}}])),
        # request_validation_exception_handler copies 500 levels of a body for its log line
        # and its answer. 700 is between that and the depth from which FastAPI cannot read
        # a body and answers 400 itself, about 960 under Python 3.10 and 3.11.
        Case("a body nested more deeply than the handler copies it", 400, method="POST",
             path="/items", content=b'{"limit": ' + b"[" * 700 + b"]" * 700 + b"}",
             headers={"content-type": "application/json"}),
    ],
    "HTTPException": [
        Case("HTTPException", 409, lambda: HTTPException(status_code=409, detail="in use")),
        Case("FileSaveException, an HTTPException", 400, lambda: FileSaveException("no space")),
    ],
    "Exception": [
        Case("RuntimeError", 500, lambda: RuntimeError("an error nobody handles")),
        # It carries 400, and no handler is registered for it.
        Case("ConflictException", 500, lambda: ConflictException("in use")),
    ],
    "ValidationException": [
        Case("UnexpectedTypeException", 400, lambda: UnexpectedTypeException("not a camera")),
        Case("UnexpectedTypeException with 500", 500,
             lambda: UnexpectedTypeException("not a camera", status_code=500)),
        Case("AravisCameraNotFound", 404, lambda: AravisCameraNotFound("no such camera")),
        # It carries 400. validation_exception_handler fails on a type without
        # as_validation_exception, so the client receives 500.
        Case("GreengrassOperationException", 500,
             lambda: GreengrassOperationException("no deployment")),
        # It carries 409. Its as_validation_exception fails, and
        # validation_exception_handler with it, so the client receives 500.
        Case("a subtype whose as_validation_exception fails", 500,
             lambda: BrokenValidationException("not ready", status_code=409)),
        # It carries 409. validation_exception_handler fails on its text.
        Case("a subtype whose own text cannot be made", 500,
             lambda: UnprintableValidationException("not ready", status_code=409)),
        # It carries 404. Here and below: the handler fails on the message.
        Case("AravisCameraNotFound with a message that cannot be written as UTF-8", 500,
             lambda: AravisCameraNotFound(UNWRITABLE)),
    ],
    "PipelineExecutionException": [
        Case("PipelineExecutionException", 400, lambda: PipelineExecutionException("failed")),
        Case("PipelineExecutionException with 503", 503,
             lambda: PipelineExecutionException("recovering", status_code=503)),
        Case("PipelineExecutionException with a message that cannot be written as UTF-8", 500,
             lambda: PipelineExecutionException(UNWRITABLE)),
    ],
    "PipelineSyntaxException": [
        Case("PipelineSyntaxException", 400, lambda: PipelineSyntaxException("no such element")),
        Case("PipelineSyntaxException with a message that cannot be written as UTF-8", 500,
             lambda: PipelineSyntaxException(UNWRITABLE)),
    ],
    "CapturedImageException": [
        Case("CapturedImageException", 400, lambda: CapturedImageException("corrupted")),
        Case("CapturedImageException with 422", 422,
             lambda: CapturedImageException("corrupted", status_code=422)),
        Case("CapturedImageException with 422 and a message that cannot be written as UTF-8", 500,
             lambda: CapturedImageException(UNWRITABLE, status_code=422)),
    ],
    "ImageNotFoundException": [
        Case("ImageNotFoundException", 442, lambda: ImageNotFoundException("no image")),
        Case("ImageNotFoundException with a message that cannot be written as UTF-8", 500,
             lambda: ImageNotFoundException(UNWRITABLE)),
    ],
    "GrpcException": [
        Case("GrpcException, NOT_FOUND", 404,
             lambda: GrpcException("no model", grpc.StatusCode.NOT_FOUND)),
        Case("GrpcException, INVALID_ARGUMENT", 400,
             lambda: GrpcException("no input", grpc.StatusCode.INVALID_ARGUMENT)),
        Case("GrpcException, INTERNAL", 500, lambda: GrpcException("failed")),
        Case("GrpcException, NOT_FOUND, with a message that cannot be written as UTF-8", 500,
             lambda: GrpcException(UNWRITABLE, grpc.StatusCode.NOT_FOUND)),
    ],
    "AravisCameraException": [
        Case("AravisCameraException", 404, lambda: AravisCameraException("unplugged")),
        Case("AravisCameraOpenError", 422, lambda: AravisCameraOpenError("held open")),
        Case("AravisCameraException with a message that cannot be written as UTF-8", 500,
             lambda: AravisCameraException(UNWRITABLE)),
    ],
}


ALL_CASES = [pytest.param(case, id="{0}: {1}".format(class_name, case.name))
             for class_name, cases in CASES.items() for case in cases]


# ---------------------------------------------------------------------------
# The application and its access log
# ---------------------------------------------------------------------------

class Item(BaseModel):
    limit: int


class AccessLog:
    """Stands in for the ``api.access`` logger: keeps what ``log_info``
    hands it, the text of each line and its fields."""

    def __init__(self):
        self.lines = []

    def info(self, text, **fields):
        self.lines.append((text, fields))

    def statuses(self):
        """Of each line, the status its text ends with and the status in
        its ``http.status_code`` field."""
        return [(int(text.rsplit('" ', 1)[1]), fields["http"]["status_code"])
                for text, fields in self.lines]


@pytest.fixture
def access_log(monkeypatch):
    log = AccessLog()
    monkeypatch.setattr(access_log_router, "access_logger", log)
    return log


def make_app(raises=None):
    """An app with the exception handlers ``app.py`` registers, and routes
    built on ``AccessLogRoute``. ``GET /raises`` raises what ``raises``
    makes."""
    app = FastAPI()
    for exception_class, handler in HANDLERS:
        app.add_exception_handler(exception_class, handler)
    router = APIRouter(route_class=access_log_router.AccessLogRoute)

    @router.get("/raises")
    def raise_it():
        raise raises()

    @router.get("/items")
    def list_items(limit: int = 10):
        return {"limit": limit}

    @router.get("/items/{limit}")
    def get_item(limit: int):
        return {"limit": limit}

    @router.post("/items")
    def add_item(item: Item):
        return {"limit": item.limit}

    app.include_router(router)
    return app


def send(case):
    """The answer the client receives for the request of ``case``."""
    client = TestClient(make_app(case.raises), raise_server_exceptions=False)
    return client.request(case.method, case.path, **case.request)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_every_handler_app_py_registers_has_its_cases():
    registered = [class_name for class_name, _ in REGISTERED]

    assert registered, "no app.add_exception_handler call was found in app.py"
    assert sorted(registered) == sorted(CASES), (
        "app.py registers an exception handler for a class without cases here, or cases "
        "are left over for a class it no longer registers. The access line takes its "
        "status from the exception (exception_status_code in endpoints/route/"
        "access_log_router.py), so each handler needs a case that compares the two.")


@pytest.mark.parametrize("case", ALL_CASES)
def test_the_access_line_names_the_status_the_client_receives(case, access_log):
    response = send(case)

    assert response.status_code == case.status
    assert access_log.statuses() == [(case.status, case.status)]


def test_a_request_that_succeeds_keeps_its_line(access_log):
    for case in (Case("a query value", 200, path="/items?limit=5"),
                 Case("a path value", 200, path="/items/5"),
                 Case("a body value", 200, method="POST", path="/items", json={"limit": 5})):
        response = send(case)
        assert response.status_code == 200
        assert response.json() == {"limit": 5}
        assert "x-process-time" in response.headers

    assert access_log.statuses() == [(200, 200)] * 3


def test_an_http_exception_of_starlette_has_its_status_in_the_line(access_log):
    """``app.py`` registers no handler for it. FastAPI answers it with a
    handler of its own."""
    response = send(Case("Starlette's HTTPException", 418,
                         lambda: StarletteHTTPException(status_code=418)))

    assert response.status_code == 418
    assert access_log.statuses() == [(418, 418)]


def test_a_body_the_framework_cannot_read_has_its_status_in_the_line(access_log):
    """No backend code raises Starlette's ``HTTPException``. FastAPI does,
    with 400, inside the route for a body it cannot read: here a JSON body
    that is not valid UTF-8."""
    response = send(Case("a JSON body that is not valid UTF-8", 400, method="POST",
                         path="/items", content=b'{"limit": "\xff"}',
                         headers={"content-type": "application/json"}))

    assert response.status_code == 400
    assert access_log.statuses() == [(400, 400)]


def test_the_validation_handler_cuts_what_it_echoes_at_its_bound(access_log):
    """The answer of a failed validation echoes the value that failed. A list
    nested 500 levels deep is echoed whole. One level more, and a notice
    stands for what the handler cut. A lower bound would change answers
    that clients receive, so the two depths are written out here."""
    for depth, cut in ((500, False), (501, True)):
        response = send(Case("a nested list", 400, method="POST", path="/items",
                             content=b'{"limit": ' + b"[" * depth + b"]" * depth + b"}",
                             headers={"content-type": "application/json"}))
        message = response.json()["message"]

        assert response.status_code == 400
        assert (exception_handlers._NESTED_TOO_DEEPLY in message) is cut
        assert ("[" * depth in message) is not cut

    assert access_log.statuses() == [(400, 400)] * 2


def test_a_request_without_an_application_has_the_status_of_an_unhandled_error():
    """No handler can be looked up for it, and working the status out does
    not fail the request."""
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
    status_of = access_log_router.exception_status_code

    assert status_of(request, UnexpectedTypeException("not a camera")) == 500
    assert status_of(request, HTTPException(status_code=404)) == 404
    assert status_of(request, RequestValidationError([])) == 400
