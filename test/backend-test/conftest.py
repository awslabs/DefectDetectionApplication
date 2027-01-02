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
import pytest
import unittest.mock as mock
import mock_logger
from unittest.mock import patch
from mock_gi import bogus_gi_module

import pydantic
from typing import List
import shutil
from constants import EXAMPLE_IMAGE_LIST
import os
import sarge
_import = __import__
os.environ["TRITON_INSTALL_DIR"]= "/opt/tritonserver"
# Needed since triton will look for the correct interpreter to run the python backend with.

# Derive PYTHONHOME from the live interpreter rather than hard-coding a single
# layout. Triton uses PYTHONHOME to locate the interpreter that runs its python
# backend, so it must resolve to the running 3.11 interpreter. The original
# value was the interpreter executable path; sys.executable is the
# layout-independent equivalent and preserves that exact form, resolving to
# /usr/bin/python3.11 on the deadsnakes (JP5/JP6) images and
# /usr/local/bin/python3.11 on the from-source generic image.
import sys
os.environ["PYTHONHOME"] = sys.executable

# Hypothesis profiles: cap property tests at 25 examples for fast local runs.
# Explicit @settings(max_examples=...) decorators on individual tests take
# precedence over the profile; keep them at or below this budget. Override
# with HYPOTHESIS_PROFILE=ci for a larger run. Mirrors the setup in
# workflow_engine/conftest.py ("engine-fast"/"ci"), which remains compatible.
from hypothesis import settings as _hyp_settings

_hyp_settings.register_profile("fast", max_examples=25, deadline=None)
_hyp_settings.register_profile("ci", max_examples=100)
_hyp_settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "fast"))


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "timing: records decode costs on the device under test (rfdetr-seg-support "
        "spike S6); skipped unless DDA_SEG_TIMING=1 is set.",
    )
def import_mocker(name, *args,**kwargs):
    if name == 'dda_logging.logger':
        return mock_logger
    elif name == 'asgi_correlation_id':
        return mock.Mock()
    elif name == 'asgi_correlation_id.context':
        return mock.Mock()
    else:
        return _import(name,*args,**kwargs)


@pytest.fixture(autouse=True)
def mock_log_fixture():
    with mock.patch('builtins.__import__', side_effect=import_mocker):
        mock_add_middleware = patch('fastapi.FastAPI.add_middleware').start()
        mock_add_middleware.return_value = None
        mock_request_id = patch('exceptions.handlers.exception_handlers.get_request_id').start()
        mock_request_id.return_value = 'test'
        mock_path = patch('fastapi.Path').start()
        mock_path.return_value = True
        patch('pydantic.RootModel',pydantic.BaseModel, create=True).start()
        yield

@pytest.fixture(scope="function")
def caplog(request, caplog):
    """Expose pytest's caplog to unittest-style classes as ``self.caplog``
    while still returning the real fixture, so plain pytest tests that take
    ``caplog`` as a parameter receive it (previously they got None, which
    broke any test written against vanilla caplog semantics)."""
    if request.cls is not None:
        request.cls.caplog = caplog
    return caplog

@pytest.fixture(scope="session",autouse=True)
def setup_teardown_actions():
    test_dir = "test/backend-test/utils"
    infer_out_dir = "inference_out_for_test/"
    pytest.infer_out_path_orig = os.path.join(os.getcwd(), test_dir, infer_out_dir)
    pytest.infer_out_path = os.path.join(os.getcwd(), test_dir, 'tmp/')
    if os.path.exists(pytest.infer_out_path):
        shutil.rmtree(pytest.infer_out_path)
    shutil.copytree(pytest.infer_out_path_orig, pytest.infer_out_path)

    sorted_files = [EXAMPLE_IMAGE_LIST[key] for key in sorted(EXAMPLE_IMAGE_LIST, reverse=True)]

    for file_name in sorted_files:
        source_file_path = os.path.join(pytest.infer_out_path_orig, file_name)
        destination_file_path = os.path.join(pytest.infer_out_path, file_name)

        if os.path.exists(destination_file_path):
            os.remove(destination_file_path)
            
        shutil.copy2(source_file_path, pytest.infer_out_path)

    yield
    
    if os.path.exists(pytest.infer_out_path):
        shutil.rmtree(pytest.infer_out_path)


# Import-origin check.
# The tests must exercise the backend of the checkout this conftest belongs
# to. Every backend image keeps its own copy of the backend in /, and a
# sys.path entry ahead of the checkout's src/backend makes a test import that
# copy instead: the run then passes or fails on code that is not under test.
# After each test, fail if a top-level backend module was imported from a file
# outside the checkout. Each name is reported once per run. Modules without a
# file (test doubles placed in sys.modules) and names the checkout's backend
# does not have are not judged. A --noconftest run does not load this check.
_CHECKOUT_ROOT = os.path.realpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
)


def _backend_top_level_names(backend_dir):
    """Importable top-level names of the checkout's backend: its packages and
    its modules."""
    names = set()
    try:
        entries = os.listdir(backend_dir)
    except OSError:  # no backend next to these tests: nothing to judge
        return names
    for entry in entries:
        path = os.path.join(backend_dir, entry)
        if os.path.isfile(os.path.join(path, "__init__.py")):
            names.add(entry)
        elif entry.endswith(".py") and entry != "__init__.py" and os.path.isfile(path):
            names.add(entry[:-3])
    return names


_BACKEND_NAMES = _backend_top_level_names(os.path.join(_CHECKOUT_ROOT, "src", "backend"))
_REPORTED_OUTSIDE = set()


def _backend_modules_outside_checkout(names):
    """(name, file) of each named module that was imported from a file outside
    the checkout."""
    inside = os.path.join(_CHECKOUT_ROOT, "")
    outside = []
    for name in sorted(names):
        path = getattr(sys.modules.get(name), "__file__", None)
        if isinstance(path, str) and not os.path.realpath(path).startswith(inside):
            outside.append((name, path))
    return outside


@pytest.fixture(autouse=True)
def backend_imported_from_checkout():
    yield
    outside = _backend_modules_outside_checkout(_BACKEND_NAMES - _REPORTED_OUTSIDE)
    if outside:
        _REPORTED_OUTSIDE.update(name for name, _ in outside)
        pytest.fail(
            "backend code was imported from outside the checkout (%s): %s. "
            "This run did not test the checkout's backend. See \"Running the "
            "backend tests inside the flask-app image\" in test/README.md."
            % (_CHECKOUT_ROOT, "; ".join("%s imported from %s" % item for item in outside)),
            pytrace=False,
        )


# The Triton model templates in src/backend/dda_triton/resources_for_copy put
# DDA_APP_ROOT, default "/", first on sys.path when they are loaded, and some
# tests load them by path. In a backend image "/" holds the image's copy of
# the backend. Unless the caller set the variable, point it at the checkout's
# backend, so that loading a template does not put the image's copy first.
os.environ.setdefault("DDA_APP_ROOT", os.path.join(_CHECKOUT_ROOT, "src", "backend"))


# FastAPI's memory of dependency functions.
# FastAPI 0.162.5, 0.168.0 and 0.168.5 remember what kind of callable each
# dependency is (a generator, an async generator, a coroutine function), in
# three caches of fastapi.dependencies.models. Each is an lru_cache of 4096
# entries, and the key of an entry holds the dependency function itself.
# FastAPI 0.109.2 has no such cache. So a function that a test puts into
# app.dependency_overrides stays alive after the test has ended, and with it
# whatever the function closes over, such as the session factory of a
# workflow engine test with its open sqlite database. In one process that
# runs every test of this directory the open files then number more than a
# thousand, and tests that run late in the process can fail for it, far from
# the tests that left the files open.
# After each test, empty the three caches. FastAPI fills them again at the
# next request, so a test loses nothing but the memory of the tests before
# it. The module is taken from sys.modules and not imported here: where no
# test has loaded FastAPI there is nothing to empty. A FastAPI without one of
# the caches, or with another name for it, is left as it is. A --noconftest
# run does not load this fixture.
_FASTAPI_CALLABLE_CACHES = (
    "_is_gen_callable_cached",
    "_is_async_gen_callable_cached",
    "_is_coroutine_callable_cached",
)


@pytest.fixture(autouse=True)
def fastapi_callable_caches_emptied():
    yield
    models = sys.modules.get("fastapi.dependencies.models")
    for name in _FASTAPI_CALLABLE_CACHES:
        cache_clear = getattr(getattr(models, name, None), "cache_clear", None)
        if callable(cache_clear):
            cache_clear()
