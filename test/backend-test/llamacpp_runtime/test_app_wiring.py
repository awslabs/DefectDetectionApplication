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
"""How ``app.py`` wires the llama.cpp runtime (llamacpp-engine-support).

``app.py`` cannot be imported off a device: its import connects to
Greengrass. So every test takes what it tests out of the file's source.

* The module-scope statements are found in the syntax tree, and each one
  that decides something is run or evaluated, as it stands in the file,
  with every combination of its inputs: the probe call and the error line
  of an image that has both engines, the two conditions of the
  text-generation router, the router of the device reasoning setting, the
  start of the runtime and the health gate in ``__main__``, the feature
  the MCP supervisor gets, and the exit path.
* ``start_llamacpp_runtime`` is the real function, compiled out of the file
  and bound to a namespace in which a test sets ``LLAMACPP_AVAILABLE``, as
  ``test/backend-test/vllm_model_reload/
  test_preservation_vllm_model_reload.py`` does for the vLLM function. The
  reasoning setting, the manager and the Control_Server are the real
  classes, the setting without its database and the server without its
  listener. The modules that do not import on a host without the backend's
  packages, ``endpoints.text_generation``,
  ``endpoints.text_generation_settings`` and
  ``utils.feature_configs_utils``, are stand-ins. The manager's
  ``start_reload`` records that it was called and starts no thread: the
  real thread would wake after its start delay and request the load of
  every repository that is staged on the host that runs the suite.
* The real ``start_reload`` is called on a manager on the fakes, which
  has directories of its own.

No test depends on whether this host has the ``vllm`` wheel or the engine
binary.

Runs under ``--noconftest`` and needs pytest, FastAPI, uvicorn, Requests
and httpx.

**Validates: Requirements 3.1, 3.2, 3.8, 3.9, 3.10, 4.16, 4.18, 8.1, 8.6,
15.2**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_app_wiring.py \
        -q -p no:cacheprovider --noconftest
"""
import ast
import builtins
import logging
import os
import sys
import threading
import traceback
import types
from pathlib import Path

import pytest

import utils
from llamacpp_fakes import RuntimeHarness
from llamacpp_runtime import constants
from llamacpp_runtime import control_server as control_server_module
from llamacpp_runtime import manager as manager_module
from llamacpp_runtime import reasoning_setting as reasoning_setting_module
from utils import text_generation_engines

APP_PATH = (Path(text_generation_engines.__file__).resolve().parent.parent
            / "app.py")
TREE = ast.parse(APP_PATH.read_text(encoding="utf-8"), filename=str(APP_PATH))

ENGINE_BINARY = text_generation_engines.LLAMA_SERVER_BIN

BOTH_ENGINES_LINE = (
    "[LLAMACPP RUNTIME DISABLED] both the vllm package and the llama.cpp "
    "engine binary are present; only the vLLM runtime starts")
STARTED_LINE = "llama.cpp runtime manager started."
RELOAD_STARTED = "reload started"
RELOAD_THREAD = "llamacpp-reload"
FAILED_LINE = "[LLAMACPP RUNTIME STARTUP FAILED]"

ROUTER_IMPORT = "from endpoints import text_generation"
ROUTER_REGISTRATION = "app.include_router(text_generation.router)"
SETTINGS_IMPORT = "from endpoints import text_generation_settings"
SETTINGS_REGISTRATION = "app.include_router(text_generation_settings.router)"

#: Every pair of answers a condition on the two flags can be given.
FLAG_PAIRS = [(vllm, llamacpp)
              for vllm in (False, True) for llamacpp in (False, True)]


# ---------------------------------------------------------------------------
# Reading app.py
# ---------------------------------------------------------------------------


def run(statements, namespace):
    """Run statements of ``app.py``, as they stand in the file, in
    ``namespace``."""
    module = ast.Module(body=list(statements), type_ignores=[])
    exec(compile(module, str(APP_PATH), "exec"), namespace)  # nosec B102
    return namespace


def value_of(expression, **names):
    """The value of an expression of ``app.py`` with these names."""
    code = compile(ast.Expression(body=expression), str(APP_PATH), "eval")
    return eval(code, dict(names))  # nosec B307


def names_stored(node):
    return {child.id for child in ast.walk(node)
            if isinstance(child, ast.Name)
            and isinstance(child.ctx, ast.Store)}


def names_read(node):
    return {child.id for child in ast.walk(node)
            if isinstance(child, ast.Name)
            and isinstance(child.ctx, ast.Load)}


def outside_functions(node):
    """Every node below ``node`` that is not part of a function or a
    class: what runs when the file is imported or run."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef,
                              ast.ClassDef)):
            continue
        yield child
        yield from outside_functions(child)


def module_function(name):
    [function] = [node for node in TREE.body
                  if isinstance(node, ast.FunctionDef) and node.name == name]
    return function


def conditions_of(statement):
    """The module-scope ``if`` statements whose body holds ``statement``."""
    return [node for node in TREE.body if isinstance(node, ast.If)
            and any(ast.unparse(child) == statement for child in node.body)]


def occurrences(statement):
    """How often ``statement`` stands anywhere in the file."""
    return sum(1 for node in ast.walk(TREE)
               if isinstance(node, ast.stmt)
               and ast.unparse(node) == statement)


def main_guard():
    [guard] = [node for node in TREE.body if isinstance(node, ast.If)
               and names_read(node.test) == {"__name__"}]
    return guard


def exit_path():
    """What ``__main__`` runs when the server has ended: the ``finally`` of
    the one ``try`` statement there that has one."""
    [attempt] = [node for node in main_guard().body
                 if isinstance(node, ast.Try) and node.finalbody]
    return attempt.finalbody


def probe_assignment():
    [assignment] = [node for node in TREE.body
                    if isinstance(node, ast.Assign)
                    and "LLAMACPP_AVAILABLE" in names_stored(node)]
    return assignment


def probe_statements():
    """The statements that set the two flags: the import of the probe
    module, the probe call, and the error line of an image with both
    engines."""
    [probe_import] = [
        node for node in TREE.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        and "text_generation_engines" in ast.unparse(node)]
    [error_line] = [
        node for node in TREE.body if isinstance(node, ast.If)
        and "LLAMACPP RUNTIME DISABLED" in ast.unparse(node)]
    statements = [probe_import, probe_assignment(), error_line]
    assert statements == sorted(statements, key=lambda node: node.lineno)
    return statements


# ---------------------------------------------------------------------------
# The probe at module scope
# ---------------------------------------------------------------------------


def test_one_probe_call_sets_both_flags():
    assignment = probe_assignment()

    [target] = assignment.targets
    assert isinstance(target, ast.Tuple)
    assert [name.id for name in target.elts] == [
        "VLLM_AVAILABLE", "LLAMACPP_AVAILABLE"]
    call = assignment.value
    assert isinstance(call, ast.Call)
    assert ast.unparse(call.func) == "text_generation_engines.available_engines"
    assert [ast.unparse(argument) for argument in call.args] == [
        "importlib.util.find_spec", "os.access"]
    assert call.keywords == []
    # Nothing else in the file sets either flag.
    assert sorted(name.id for name in ast.walk(TREE)
                  if isinstance(name, ast.Name)
                  and isinstance(name.ctx, ast.Store)
                  and name.id.endswith("_AVAILABLE")) == [
        "LLAMACPP_AVAILABLE", "VLLM_AVAILABLE"]


@pytest.mark.parametrize("wheel", [False, True])
@pytest.mark.parametrize("binary", [False, True])
def test_the_probe_statements_set_the_flags_of_every_image(wheel, binary):
    errors = []
    namespace = {
        "importlib": types.SimpleNamespace(util=types.SimpleNamespace(
            find_spec=lambda name: (
                object() if wheel and name == "vllm" else None))),
        "os": types.SimpleNamespace(access=lambda path, mode: (
            binary and path == ENGINE_BINARY and mode == os.X_OK)),
        "logger": types.SimpleNamespace(error=errors.append),
    }

    run(probe_statements(), namespace)

    assert namespace["VLLM_AVAILABLE"] is wheel
    assert namespace["LLAMACPP_AVAILABLE"] is (binary and not wheel)
    # One error line, on an image that has both engines.
    assert errors == ([BOTH_ENGINES_LINE] if wheel and binary else [])


def test_nothing_outside_a_function_imports_the_runtime_package():
    imported = [ast.unparse(node) for node in outside_functions(TREE)
                if isinstance(node, (ast.Import, ast.ImportFrom))]

    assert "from utils import text_generation_engines" in imported
    assert [line for line in imported if "llamacpp_runtime" in line] == []


# ---------------------------------------------------------------------------
# The text-generation router
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("statement", [ROUTER_IMPORT, ROUTER_REGISTRATION])
def test_the_router_is_imported_and_registered_for_either_engine(statement):
    [condition] = conditions_of(statement)

    assert condition.orelse == []
    for vllm, llamacpp in FLAG_PAIRS:
        assert value_of(condition.test, VLLM_AVAILABLE=vllm,
                        LLAMACPP_AVAILABLE=llamacpp) is (vllm or llamacpp)
    # The statement stands under that condition and nowhere else.
    assert occurrences(statement) == 1


def test_no_other_statement_imports_the_router_module():
    imports = [node for node in ast.walk(TREE)
               if isinstance(node, ast.ImportFrom)
               and node.module == "endpoints"
               and any(alias.name == "text_generation"
                       for alias in node.names)]

    assert [ast.unparse(node) for node in imports] == [ROUTER_IMPORT]


# ---------------------------------------------------------------------------
# The router of the device reasoning setting
# ---------------------------------------------------------------------------


def test_the_settings_router_stands_under_the_llamacpp_flag_alone():
    [condition] = conditions_of(SETTINGS_IMPORT)

    assert [ast.unparse(node) for node in condition.body] == [
        SETTINGS_IMPORT, SETTINGS_REGISTRATION]
    assert condition.orelse == []
    for vllm, llamacpp in FLAG_PAIRS:
        assert value_of(condition.test, VLLM_AVAILABLE=vllm,
                        LLAMACPP_AVAILABLE=llamacpp) is llamacpp
    assert occurrences(SETTINGS_IMPORT) == 1
    assert occurrences(SETTINGS_REGISTRATION) == 1
    # Beside the text-generation router.
    [text_generation_router] = conditions_of(ROUTER_REGISTRATION)
    assert (TREE.body.index(condition)
            == TREE.body.index(text_generation_router) + 1)


@pytest.mark.parametrize("available", [False, True])
def test_the_settings_router_is_registered_exactly_with_the_engine(available):
    [condition] = conditions_of(SETTINGS_IMPORT)
    settings_module = types.SimpleNamespace(router=object())
    imports, registered = [], []

    def import_module(name, globals=None, locals=None, fromlist=(), level=0):
        imports.append((name, tuple(fromlist)))
        return types.SimpleNamespace(text_generation_settings=settings_module)

    run([condition], {
        "__builtins__": dict(vars(builtins), __import__=import_module),
        "LLAMACPP_AVAILABLE": available,
        "app": types.SimpleNamespace(include_router=registered.append),
    })

    # Without the engine the module is not even imported.
    assert imports == (
        [("endpoints", ("text_generation_settings",))] if available else [])
    assert registered == ([settings_module.router] if available else [])


# ---------------------------------------------------------------------------
# __main__: the start, the health gate and the MCP feature
# ---------------------------------------------------------------------------


def test_main_starts_the_runtime_after_the_vllm_runtime():
    statements = [ast.unparse(node) for node in main_guard().body]

    assert statements.count("vllm_server = start_vllm_runtime()") == 1
    assert statements.count("llamacpp_server = start_llamacpp_runtime()") == 1
    assert (statements.index("vllm_server = start_vllm_runtime()")
            < statements.index("llamacpp_server = start_llamacpp_runtime()"))
    assert occurrences("llamacpp_server = start_llamacpp_runtime()") == 1


def test_the_health_gate_covers_whichever_runtime_started():
    body = main_guard().body
    gates = [node for node in body if isinstance(node, ast.Expr)
             and isinstance(node.value, ast.Call)
             and ast.unparse(node.value.func) == "health.set_vllm_server"]

    [gate] = gates
    statements = [ast.unparse(node) for node in body]
    assert (statements.index("llamacpp_server = start_llamacpp_runtime()")
            < body.index(gate))
    [argument] = gate.value.args
    assert gate.value.keywords == []
    vllm_server, llamacpp_server = object(), object()
    for servers, armed in [
            ((None, None), None),
            ((vllm_server, None), vllm_server),
            ((None, llamacpp_server), llamacpp_server),
            ((vllm_server, llamacpp_server), vllm_server)]:
        assert value_of(argument, vllm_server=servers[0],
                        llamacpp_server=servers[1]) is armed
    # The gate is armed once in the file.
    assert sum(1 for node in ast.walk(TREE) if isinstance(node, ast.Call)
               and ast.unparse(node.func) == "health.set_vllm_server") == 1


def test_the_mcp_supervisor_gets_the_feature_for_either_engine():
    [start] = [node for node in ast.walk(main_guard())
               if isinstance(node, ast.Call)
               and ast.unparse(node.func) == "mcp_edge.start_supervisor"]
    [features] = [keyword.value for keyword in start.keywords
                  if keyword.arg == "features"]

    for vllm, llamacpp in FLAG_PAIRS:
        assert value_of(features, VLLM_AVAILABLE=vllm,
                        LLAMACPP_AVAILABLE=llamacpp) == (
            {"vllm"} if vllm or llamacpp else set())


# ---------------------------------------------------------------------------
# __main__: the exit path
# ---------------------------------------------------------------------------


class ExitServer:
    """Stands in for the started Control_Server when the backend exits.
    ``failing`` names the calls that raise."""

    def __init__(self, failing=()):
        self.failing = failing
        self.calls = []
        self.manager = types.SimpleNamespace(
            shutdown=lambda: self._called("shutdown"))

    def stop(self):
        self._called("stop")

    def _called(self, name):
        self.calls.append(name)
        if name in self.failing:
            raise RuntimeError("the {0} failed".format(name))


def llamacpp_exit_statements():
    return [node for node in exit_path()
            if "llamacpp_server" in names_read(node)]


@pytest.mark.parametrize("failing", [
    (), ("stop",), ("shutdown",), ("stop", "shutdown")])
def test_the_exit_path_stops_the_server_and_then_every_engine(failing):
    server = ExitServer(failing)
    errors = []

    run(llamacpp_exit_statements(), {
        "llamacpp_server": server, "traceback": traceback,
        "logger": types.SimpleNamespace(error=errors.append)})

    # Each of the two is contained, as the vLLM stop is: a server that does
    # not stop never keeps the engines running.
    assert server.calls == ["stop", "shutdown"]
    assert len(errors) == len(failing)
    for name, text in zip(failing, errors):
        assert "RuntimeError: the {0} failed".format(name) in text


def test_the_exit_path_does_nothing_without_a_started_runtime():
    # No logger and no traceback: neither is reached.
    run(llamacpp_exit_statements(), {"llamacpp_server": None})


def test_the_engines_are_stopped_before_the_process_exits():
    statements = exit_path()
    [stop] = llamacpp_exit_statements()
    [process_exit] = [node for node in statements
                      if "os._exit" in ast.unparse(node)]
    [vllm_stop] = [node for node in statements
                   if "vllm_server" in names_read(node)]

    assert isinstance(stop, ast.If)
    assert ast.unparse(stop.test) == "llamacpp_server is not None"
    assert (statements.index(vllm_stop) < statements.index(stop)
            < statements.index(process_exit))


# ---------------------------------------------------------------------------
# start_llamacpp_runtime
# ---------------------------------------------------------------------------


class _Events(logging.Handler):
    """Puts each log record, as ``("log", level, message)``, into the
    events of a test."""

    def __init__(self, events):
        super().__init__()
        self.events = events

    def emit(self, record):
        self.events.append(("log", record.levelname, record.getMessage()))


class Wiring:
    """What ``start_llamacpp_runtime`` reaches, with every step recorded in
    ``events`` in order, and the function itself.

    The setting, the manager and the Control_Server are the real classes,
    each with its construction recorded. The setting reads no database:
    its ``ensure_loaded`` returns ``setting_read``. The manager's
    ``start_reload`` records ``"reload started"`` and starts no thread.
    The server's ``start`` binds no port and raises ``start_error`` when a
    test sets one.
    ``imports`` holds the name of every module an ``import`` statement of
    the function asked for.
    """

    def __init__(self, monkeypatch):
        self.events = []
        self.imports = []
        self.settings = []
        self.managers = []
        self.servers = []
        self.setting_read = True
        self.start_error = None
        wiring = self

        class Setting(reasoning_setting_module.ReasoningEffortSetting):
            def __init__(self, *args, **kwargs):
                wiring.events.append("setting created")
                self.arguments = (args, kwargs)
                super().__init__(*args, **kwargs)
                wiring.settings.append(self)

            def ensure_loaded(self):
                wiring.events.append("setting read")
                return wiring.setting_read

        monkeypatch.setattr(
            reasoning_setting_module, "ReasoningEffortSetting", Setting)

        class Manager(manager_module.LlamaCppRuntimeManager):
            def __init__(self, *args, **kwargs):
                wiring.events.append("manager created")
                self.arguments = (args, kwargs)
                super().__init__(*args, **kwargs)
                wiring.managers.append(self)

            def start_reload(self, *args, **kwargs):
                wiring.events.append(RELOAD_STARTED)
                self.reload_arguments = (args, kwargs)

        class Server(control_server_module.ControlServer):
            def __init__(self, *args, **kwargs):
                self.arguments = (args, kwargs)
                super().__init__(*args, **kwargs)
                wiring.servers.append(self)

            def start(self, *args, **kwargs):
                wiring.events.append("server started")
                if wiring.start_error is not None:
                    raise wiring.start_error

        monkeypatch.setattr(manager_module, "LlamaCppRuntimeManager", Manager)
        monkeypatch.setattr(control_server_module, "ControlServer", Server)

        # The hooks. The modules that hold them need the backend's
        # packages, so each is a stand-in: two reached as names of app.py,
        # one imported by the function.
        self.text_generation = types.SimpleNamespace(
            set_runtime=lambda runtime: self.events.append(
                ("text_generation.set_runtime", runtime)))
        self.text_generation_settings = types.SimpleNamespace(
            set_reasoning_setting=lambda setting: self.events.append(
                ("text_generation_settings.set_reasoning_setting", setting)))
        feature_configs_utils = types.ModuleType("utils.feature_configs_utils")
        feature_configs_utils.set_vllm_manager = (
            lambda manager: self.events.append(
                ("feature_configs_utils.set_vllm_manager", manager)))
        monkeypatch.setitem(
            sys.modules, "utils.feature_configs_utils", feature_configs_utils)
        monkeypatch.setattr(
            utils, "feature_configs_utils", feature_configs_utils,
            raising=False)

        self.logger = logging.Logger("app")
        self.logger.addHandler(_Events(self.events))

    def _import(self, name, *args, **kwargs):
        self.imports.append(name)
        return builtins.__import__(name, *args, **kwargs)

    def function(self, available):
        """The real ``start_llamacpp_runtime``, bound to a namespace in
        which ``LLAMACPP_AVAILABLE`` is ``available``."""
        namespace = {
            "__builtins__": dict(vars(builtins), __import__=self._import),
            "LLAMACPP_AVAILABLE": available,
            "logger": self.logger,
            "traceback": traceback,
            "text_generation": self.text_generation,
            "text_generation_settings": self.text_generation_settings,
        }
        run([module_function("start_llamacpp_runtime")], namespace)
        return namespace["start_llamacpp_runtime"]

    def steps(self):
        """The events without the log lines."""
        return [event for event in self.events if event[0] != "log"]

    def log_lines(self):
        """The log lines, each as ``(level, message)``."""
        return [event[1:] for event in self.events if event[0] == "log"]


@pytest.fixture
def wiring(monkeypatch):
    return Wiring(monkeypatch)


def assert_contained(wiring, cause):
    """The start failed: two error lines, the marker and the traceback
    with ``cause``, and no hook was given a manager."""
    lines = wiring.log_lines()
    assert [level for level, _ in lines] == ["ERROR", "ERROR"]
    assert lines[0][1] == FAILED_LINE
    assert "Traceback (most recent call last)" in lines[1][1]
    assert cause in lines[1][1]
    assert not any(isinstance(step, tuple) for step in wiring.steps())


def test_the_function_follows_the_vllm_function():
    functions = [node.name for node in TREE.body
                 if isinstance(node, ast.FunctionDef)]

    assert (functions.index("start_llamacpp_runtime")
            == functions.index("start_vllm_runtime") + 1)


def test_without_the_engine_it_returns_none_imports_nothing_and_starts_no_thread(
        wiring):
    start = wiring.function(available=False)
    modules, threads = set(sys.modules), set(threading.enumerate())

    assert start() is None

    assert wiring.imports == []
    assert set(sys.modules) == modules
    assert set(threading.enumerate()) == threads
    # No manager, no server, no hook and no log line.
    assert wiring.events == []


def test_with_the_engine_it_installs_the_manager_and_returns_the_server(
        wiring):
    start = wiring.function(available=True)
    threads = set(threading.enumerate())

    server = start()

    [setting] = wiring.settings
    [manager] = wiring.managers
    assert wiring.servers == [server]
    assert server.manager is manager
    # The setting is read once, before anything is served, and installed
    # in its router once the manager is installed. The reload is started
    # last: the Control_Server's port is open and the manager is installed.
    assert wiring.events == [
        "setting created",
        "setting read",
        "manager created",
        "server started",
        ("text_generation.set_runtime", manager),
        ("feature_configs_utils.set_vllm_manager", manager),
        ("text_generation_settings.set_reasoning_setting", setting),
        RELOAD_STARTED,
        ("log", "INFO", STARTED_LINE),
    ]
    # With the delay and the schedule of a device.
    assert manager.reload_arguments == ((), {})
    # The package is imported inside the function.
    assert sorted(wiring.imports) == [
        "llamacpp_runtime.control_server", "llamacpp_runtime.manager",
        "llamacpp_runtime.reasoning_setting", "utils"]
    # The setting and the manager have their production defaults, the
    # manager has the setting, and the server has the port and the address
    # the health gate probes.
    assert setting.arguments == ((), {})
    assert manager.arguments == ((), {"reasoning_setting": setting})
    assert server.arguments == ((manager,), {})
    assert (server.host, server.port) == (
        "127.0.0.1", constants.LLAMACPP_RUNTIME_PORT)
    # Starting loads nothing: the manager's worker starts with a load.
    assert set(threading.enumerate()) == threads


def test_a_setting_that_cannot_be_read_does_not_stop_the_start(wiring):
    wiring.setting_read = False
    start = wiring.function(available=True)

    server = start()

    # The level stays the default until the load worker or a settings route
    # reads the row. The setting is installed all the same.
    [setting] = wiring.settings
    assert wiring.servers == [server]
    assert wiring.events.count("setting read") == 1
    assert wiring.events[-3:] == [
        ("text_generation_settings.set_reasoning_setting", setting),
        RELOAD_STARTED,
        ("log", "INFO", STARTED_LINE)]


@pytest.mark.parametrize("module", [
    "llamacpp_runtime.control_server",
    "llamacpp_runtime.manager",
    "llamacpp_runtime.reasoning_setting",
    "utils.feature_configs_utils",
])
def test_an_import_that_raises_is_contained(wiring, monkeypatch, module):
    # None in sys.modules makes the import of that module raise.
    monkeypatch.setitem(sys.modules, module, None)
    monkeypatch.delattr(utils, "feature_configs_utils")
    start = wiring.function(available=True)

    assert start() is None

    assert_contained(wiring, module)
    assert wiring.steps() == []


def test_a_control_server_that_cannot_start_is_contained(wiring):
    wiring.start_error = RuntimeError(
        "the llama.cpp Control_Server failed to start on 127.0.0.1:8902")
    start = wiring.function(available=True)

    assert start() is None

    # No runtime and no setting are installed, so the text-generation
    # routes and the settings routes answer 503.
    assert_contained(wiring, str(wiring.start_error))
    assert wiring.steps() == [
        "setting created", "setting read", "manager created",
        "server started"]


def test_a_manager_that_cannot_be_created_is_contained(wiring, monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("no such directory")

    monkeypatch.setattr(manager_module, "LlamaCppRuntimeManager", refuse)
    start = wiring.function(available=True)

    assert start() is None

    assert_contained(wiring, "OSError: no such directory")
    assert wiring.steps() == ["setting created", "setting read"]


def test_a_setting_that_raises_is_contained(wiring, monkeypatch):
    def refuse(*args, **kwargs):
        raise RuntimeError("no configuration database")

    monkeypatch.setattr(
        reasoning_setting_module, "ReasoningEffortSetting", refuse)
    start = wiring.function(available=True)

    assert start() is None

    assert_contained(wiring, "RuntimeError: no configuration database")
    assert wiring.steps() == []


# ---------------------------------------------------------------------------
# The reload that the start begins
# ---------------------------------------------------------------------------


def test_the_function_starts_the_reload_once_and_as_its_last_step():
    function = module_function("start_llamacpp_runtime")
    calls = [node for node in ast.walk(function)
             if isinstance(node, ast.Call)
             and ast.unparse(node.func).endswith("start_reload")]

    [call] = calls
    assert ast.unparse(call) == "manager.start_reload()"
    # Nothing else in the file starts it.
    assert occurrences("manager.start_reload()") == 1
    # In the body of the try, right before the line that says the manager
    # has started: a start that fails before never reaches it.
    [attempt] = [node for node in function.body if isinstance(node, ast.Try)]
    statements = [ast.unparse(node) for node in attempt.body]
    position = statements.index("manager.start_reload()")
    assert statements[position - 1] == (
        "text_generation_settings.set_reasoning_setting(reasoning_setting)")
    assert statements[position + 1:] == [
        "logger.info('llama.cpp runtime manager started.')",
        "return llamacpp_server"]


def reload_threads():
    return [thread for thread in threading.enumerate()
            if thread.name == RELOAD_THREAD]


def test_the_real_reload_is_one_thread_that_the_shutdown_ends(tmp_path):
    runtime = RuntimeHarness(tmp_path)
    try:
        runtime.stage("model-a")
        assert reload_threads() == []

        runtime.manager.start_reload()
        runtime.manager.start_reload()   # starts no second thread

        [thread] = reload_threads()
        assert thread.daemon and thread.is_alive()
        # It waits its start delay first, and requests nothing meanwhile.
        assert runtime.state("model-a") == "STAGED"

        runtime.manager.shutdown()

        assert not thread.is_alive()
        assert reload_threads() == []
        assert runtime.state("model-a") == "STAGED"
        assert runtime.popen.children == []
        # After the shutdown no reload is started.
        runtime.manager.start_reload()
        assert reload_threads() == []
    finally:
        runtime.close()
