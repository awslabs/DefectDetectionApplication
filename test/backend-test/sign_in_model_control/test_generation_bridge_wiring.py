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
"""How ``app.py`` gives the text-generation bridge the event loop that
serves the device API.

``app.py`` cannot be imported off a device (its import connects to
Greengrass), so the tests read its source, as ``test_model_control_wiring.py``
does: the statements of the ``__main__`` block are found in the syntax tree,
and the registration is compiled out of the file and run with a stand-in
loop.

Each test that runs the registration puts the bridge's registration back as
it found it.

Runs under ``--noconftest`` and needs pytest.
"""
import ast
import sys
import traceback
from pathlib import Path

import pytest

import endpoints
from endpoints import text_generation_bridge as bridge

APP_PATH = Path(bridge.__file__).resolve().parent.parent / "app.py"
TREE = ast.parse(APP_PATH.read_text(encoding="utf-8"), filename=str(APP_PATH))
FAILED = ("[TEXT GENERATION BRIDGE SETUP FAILED] the workflow engine sends its "
          "text-generation requests to the device API")


def main_block():
    found = [n for n in TREE.body if isinstance(n, ast.If) and isinstance(n.test, ast.Compare)
             and isinstance(n.test.left, ast.Name) and n.test.left.id == "__name__"]
    assert len(found) == 1
    return found[0].body


def source(node):
    return ast.unparse(node)


def _index(body, predicate, what):
    found = [i for i, node in enumerate(body) if predicate(node)]
    assert len(found) == 1, (what, found)
    return found[0]


def registration():
    """The statement that directly follows ``loop = asyncio.get_event_loop()``
    in the ``__main__`` block, which is to be the registration's ``try``."""
    body = main_block()
    loop = _index(body, lambda n: source(n) == "loop = asyncio.get_event_loop()", "the loop")
    statement = body[loop + 1]
    assert isinstance(statement, ast.Try), source(statement)
    return statement


class Logger:
    def __init__(self):
        self.lines = []

    def error(self, message, *args):
        self.lines.append(message % args if args else message)


def run_registration(loop):
    """Run the registration of ``app.py`` with ``loop``, and return the
    lines that it logged."""
    namespace = {"loop": loop, "logger": Logger(), "traceback": traceback}
    code = compile(ast.Module(body=[registration()], type_ignores=[]), str(APP_PATH), "exec")
    exec(code, namespace)  # nosec B102 - the file's own statement
    return namespace["logger"].lines


@pytest.fixture
def restored():
    """Puts the bridge's registration back as the test found it."""
    before, set_api_loop = bridge.api_loop(), bridge.set_api_loop
    yield
    set_api_loop(before)


def test_the_loop_is_registered_right_after_it_is_taken():
    assert [source(node) for node in registration().body] == [
        "from endpoints import text_generation_bridge",
        "text_generation_bridge.set_api_loop(loop)",
    ]


def test_the_registration_is_a_try_with_one_handler_and_no_finally():
    statement = registration()
    assert [source(handler.type) for handler in statement.handlers] == ["Exception"]
    assert not statement.orelse
    assert not statement.finalbody


def test_the_loop_is_registered_before_the_server_runs():
    body = main_block()
    registered = body.index(registration())
    run = _index(body, lambda n: isinstance(n, ast.Try) and "loop.run_until_complete(main())"
                 in source(n), "the run")
    assert registered < run


def test_a_failed_registration_is_logged_at_error():
    [handler] = registration().handlers
    logged = [node.func.attr for node in ast.walk(handler) if isinstance(node, ast.Call)
              and isinstance(node.func, ast.Attribute) and source(node.func.value) == "logger"]
    assert logged and set(logged) == {"error"}


def test_the_file_imports_the_bridge_nowhere_else():
    imports = [node for node in ast.walk(TREE)
               if isinstance(node, (ast.Import, ast.ImportFrom))
               and "text_generation_bridge" in source(node)]
    assert [source(node) for node in imports] == ["from endpoints import text_generation_bridge"]


def test_the_registration_gives_the_bridge_its_loop(restored):
    loop = object()
    assert run_registration(loop) == []
    assert bridge.api_loop() is loop


def test_a_registration_that_raises_is_contained(restored, monkeypatch):
    def refuse(loop):
        raise RuntimeError("the stand-in registration failed")

    monkeypatch.setattr(bridge, "set_api_loop", refuse)
    before = bridge.api_loop()
    lines = run_registration(object())
    assert lines[0] == FAILED
    assert "Traceback" in lines[1] and "the stand-in registration failed" in lines[1]
    assert len(lines) == 2
    assert bridge.api_loop() is before


def test_an_import_that_fails_is_contained(restored, monkeypatch):
    monkeypatch.delattr(endpoints, "text_generation_bridge")
    monkeypatch.setitem(sys.modules, "endpoints.text_generation_bridge", None)
    before = bridge.api_loop()
    lines = run_registration(object())
    assert lines[0] == FAILED
    assert "Traceback" in lines[1] and "text_generation_bridge" in lines[1]
    assert len(lines) == 2
    assert bridge.api_loop() is before
