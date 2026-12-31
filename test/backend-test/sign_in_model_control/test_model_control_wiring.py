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
"""How ``app.py`` starts and stops the model-control listener, and the
values that the backend's module and the model scripts' helper share.

``app.py`` cannot be imported off a device (its import connects to
Greengrass), so the tests read its source, as
``llamacpp_runtime/test_app_wiring.py`` does: ``start_model_control_server``
is compiled out of the file and run with a stand-in module; the statements
of the ``__main__`` block are found in the syntax tree.

Runs under ``--noconftest`` and needs pytest, FastAPI and uvicorn.
"""
import ast
import inspect
import sys
import types
from pathlib import Path

import pytest

from dda_triton import model_autostart_utils as helper
from dda_triton import model_control_server as mcs
from dda_triton import model_locks

APP_PATH = Path(mcs.__file__).resolve().parent.parent / "app.py"
TREE = ast.parse(APP_PATH.read_text(encoding="utf-8"), filename=str(APP_PATH))
FAILED = ("[MODEL CONTROL SERVER STARTUP FAILED] %s; the model components' scripts use the "
          "device API")


def module_function(name):
    found = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == name]
    assert len(found) == 1, name
    return found[0]


def main_block():
    found = [n for n in TREE.body if isinstance(n, ast.If) and isinstance(n.test, ast.Compare)
             and isinstance(n.test.left, ast.Name) and n.test.left.id == "__name__"]
    assert len(found) == 1
    return found[0].body


def source(node):
    return ast.unparse(node)


class Logger:
    def __init__(self):
        self.lines = []

    def error(self, message, *args):
        self.lines.append(message % args if args else message)


def run_start(monkeypatch, fake_module):
    if fake_module is None:
        monkeypatch.setitem(sys.modules, "dda_triton.model_control_server", None)
    else:
        monkeypatch.setitem(sys.modules, "dda_triton.model_control_server", fake_module)
    namespace = {"logger": Logger(), "traceback": __import__("traceback")}
    code = compile(ast.Module(body=[module_function("start_model_control_server")],
                              type_ignores=[]), str(APP_PATH), "exec")
    exec(code, namespace)  # nosec B102 - the file's own function
    return namespace["start_model_control_server"](), namespace["logger"].lines


def fake_module(start_raises=None):
    module = types.ModuleType("dda_triton.model_control_server")
    made = []

    class BackendOperations:
        pass

    class ModelControlServer:
        def __init__(self, operations):
            self.operations = operations
            self.started = False
            made.append(self)

        def start(self):
            if start_raises is not None:
                raise start_raises
            self.started = True

    module.BackendOperations = BackendOperations
    module.ModelControlServer = ModelControlServer
    module.made = made
    return module


def test_the_start_returns_the_started_server(monkeypatch):
    module = fake_module()
    server, lines = run_start(monkeypatch, module)
    assert server is module.made[0] and server.started
    assert isinstance(server.operations, module.BackendOperations)
    assert lines == []


def test_a_start_that_raises_is_contained(monkeypatch):
    error = RuntimeError("the model-control listener failed to start on 127.0.0.1:8903")
    server, lines = run_start(monkeypatch, fake_module(start_raises=error))
    assert server is None
    assert lines[0] == FAILED % error
    assert "Traceback" in lines[1] and "RuntimeError" in lines[1]


def test_an_import_that_fails_is_contained(monkeypatch):
    server, lines = run_start(monkeypatch, None)
    assert server is None
    assert lines[0].startswith("[MODEL CONTROL SERVER STARTUP FAILED] ")
    assert lines[0].endswith("; the model components' scripts use the device API")


def test_the_function_stands_beside_the_llamacpp_runtimes():
    names = [n.name for n in TREE.body if isinstance(n, ast.FunctionDef)]
    assert names.index("start_model_control_server") == names.index("start_llamacpp_runtime") + 1


def _index(body, predicate, what):
    found = [i for i, node in enumerate(body) if predicate(node)]
    assert len(found) == 1, (what, found)
    return found[0]


def test_the_listener_starts_after_the_mcp_supervisor_and_before_the_server_runs():
    body = main_block()
    start = _index(body, lambda n: source(n) == "model_control_server = start_model_control_server()",
                   "the start")
    supervisor = _index(body, lambda n: isinstance(n, ast.Try) and "mcp_edge.start_supervisor"
                        in source(n), "the MCP supervisor's try")
    loop = _index(body, lambda n: source(n) == "loop = asyncio.get_event_loop()", "the loop")
    assert supervisor < start < loop
    assert supervisor + 1 == start, "the start directly follows the MCP supervisor's try"
    calls = [n for n in ast.walk(TREE) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Name) and n.func.id == "start_model_control_server"]
    assert len(calls) == 1


def test_the_exit_path_stops_the_listener_before_the_mcp_child():
    body = main_block()
    run = _index(body, lambda n: isinstance(n, ast.Try) and "loop.run_until_complete(main())"
                 in source(n), "the run")
    final = body[run].finalbody
    stop = _index(final, lambda n: isinstance(n, ast.If)
                  and source(n.test) == "model_control_server is not None", "the stop")
    mcp = _index(final, lambda n: isinstance(n, ast.If)
                 and source(n.test) == "mcp_supervisor is not None", "the MCP child's stop")
    assert stop + 1 == mcp
    guarded = final[stop].body
    assert len(guarded) == 1 and isinstance(guarded[0], ast.Try)
    assert source(guarded[0].body[0]) == "model_control_server.stop()"
    assert [source(h.type) for h in guarded[0].handlers] == ["Exception"]
    assert not guarded[0].finalbody


def test_the_new_statements_read_neither_runtime_server():
    nodes = [module_function("start_model_control_server")]
    body = main_block()
    nodes += [n for n in body if "start_model_control_server()" in source(n)
              and not isinstance(n, ast.Try)]
    for node in nodes:
        names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
        assert not names & {"vllm_server", "llamacpp_server"}, source(node)


def test_the_module_and_the_helper_share_the_port_the_header_and_the_probe():
    assert mcs.DEFAULT_MODEL_CONTROL_PORT == helper.MODEL_CONTROL_PORT == 8903
    assert mcs.CONTROL_HEADER == helper.CONTROL_HEADER
    assert helper.CONTROL_HEADERS == {mcs.CONTROL_HEADER: mcs.CONTROL_HEADER_VALUE}
    assert mcs.PROBE_PATH == helper.PROBE_PATH


def test_the_backend_binds_127_0_0_1_and_the_scripts_name_localhost():
    assert mcs.MODEL_CONTROL_HOST == "127.0.0.1"
    assert helper.MODEL_CONTROL_HOST == "localhost"
    assert "host" not in inspect.signature(mcs.ModelControlServer).parameters
    assert mcs.ModelControlServer(object()).host == "127.0.0.1"


def test_the_name_pattern_is_the_model_locks_pattern():
    assert mcs.MODEL_NAME_PATTERN.pattern == model_locks._NAME_PATTERN.pattern


@pytest.mark.parametrize("name", ["model-a", "model-a.b_c-1", "model-" + "a" * 249])
def test_a_name_the_listener_accepts_is_a_lock_key(name):
    assert mcs.valid_model_name(name)
    assert model_locks.lock_key(name)
