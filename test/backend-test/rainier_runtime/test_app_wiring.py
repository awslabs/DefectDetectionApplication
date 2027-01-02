# Copyright 2027 Amazon Web Services, Inc.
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

"""How ``app.py`` starts the GPU_Power_Watch, registers its route and installs
the watch in the surfaces that show a Standstill (rainier-vl-engine-support,
design DD19).

``app.py`` cannot be imported off a device: its import connects to
Greengrass. So every test takes what it tests out of the file's source, as
``test/backend-test/llamacpp_runtime/test_app_wiring.py`` does.

* The module-scope statements are found in the syntax tree, and each one
  that decides something is run or evaluated, as it stands in the file, with
  every value of its input: the probe statement of ``RAINIER_TARGET``, and
  the condition under which the router of ``endpoints/gpu_power.py`` is
  imported and included. Run on an app of the test's own, the two register
  ``GET /system/gpu-power`` exactly where ``DDA_RAINIER_TARGET`` names a
  target.
* ``start_gpu_power_watch`` is the real function, compiled out of the file
  and bound to a namespace in which a test sets ``RAINIER_TARGET``. The
  watch is the real class with its construction recorded. Its ``start``
  records that it was called and starts no thread: the real thread would
  read this host's ``/sys``. The route's module is a stand-in that records
  what its setter is given, and the setter of the Load_Watchdog's report
  path is replaced in the real module by a function that records it. The
  module of the feature-config list needs the backend's packages, so the
  function finds a stand-in of it, whose one setter is held against the
  module's source. The router of the Text_Generation_API is the real
  module, reached as a name of ``app.py`` where either engine is
  available, with its setter replaced by a function that records. One
  case runs the function with the real route module and a real thread over
  a sysfs of the test's own, one with the real Load_Watchdog module, whose
  snapshot builder then asks the watch that the function started, and one
  with the real router of the Text_Generation_API, whose list then
  answers that watch's Standstill.
* The route is the real router of ``endpoints/gpu_power.py`` on an app of
  the test's own, with no watch, with a stand-in and with a real watch over
  a sysfs of the test's own.
* Where the variable comes from: the Startup step of the two JetPack
  recipes sets it, and the compose file hands it to the backend's service
  of those stations.

No test reads this host's ``/sys``, and none depends on what this host's
environment holds.

Runs under ``--noconftest`` and needs pytest, FastAPI, httpx, PyYAML and
Hypothesis, which ``test_gpu_power_watch.py`` imports: the stations of this
file are built by its ``Sysfs`` and its ``Station``.

**Validates: Requirements 19.11, 20.1, 20.3**

Run (finite, non-watch):

    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/rainier_runtime/test_app_wiring.py \
        -q -p no:cacheprovider --noconftest
"""

import ast
import builtins
import logging
import sys
import threading
import traceback
import types
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

import utils
from dda_triton import gpu_power_watch as watch_module
from dda_triton import load_watchdog
from endpoints import gpu_power, text_generation
from endpoints.route.access_log_router import get_api_router
from test_gpu_power_watch import (
    EPOCH, JP6, JP7, TARGETS, Station, Sysfs, iso, set_status, wait_for, watch_threads)
from utils import text_generation_engines

APP_PATH = (Path(text_generation_engines.__file__).resolve().parent.parent
            / "app.py")
TREE = ast.parse(APP_PATH.read_text(encoding="utf-8"), filename=str(APP_PATH))
REPO_ROOT = APP_PATH.parent.parent.parent

VARIABLE = "DDA_RAINIER_TARGET"
ROUTE = "/system/gpu-power"
#: What the route answers until a watch is installed.
NO_WATCH = {"runtime_status": "unknown", "standstill_since": None, "railgating": "unknown"}

PROBE_IMPORT = "from utils import text_generation_engines"
ROUTER_IMPORT = "from endpoints import gpu_power"
ROUTER_REGISTRATION = "app.include_router(gpu_power.router)"
WATCH_IMPORT = "from dda_triton.gpu_power_watch import GpuPowerWatch"
WATCHDOG_IMPORT = "from dda_triton import load_watchdog"
FEATURE_CONFIGS_IMPORT = "from utils import feature_configs_utils"
TEXT_GENERATION_REGISTRATION = "app.include_router(text_generation.router)"
TEXT_GENERATION_SETTER = "text_generation.set_gpu_power_watch(watch)"

#: What the probe of the two engines can give: an image has the vLLM
#: runtime, the llama.cpp runtime, or neither. Where it has one, ``app.py``
#: imports and registers the router of the Text_Generation_API.
ENGINES = [(False, False), (True, False), (False, True)]
ENGINE_IDS = ["no-engine", "vllm", "llamacpp"]
START = "gpu_power_watch = start_gpu_power_watch()"
STARTED_LINE = "GPU power watch started."
FAILED_LINE = "[GPU POWER WATCH STARTUP FAILED]"

#: What a recipe's Startup step can leave in the variable, and the target
#: that the probe takes from it: none where the variable is absent, is empty
#: or holds anything but one of the two targets.
ENVIRONMENTS = [
    ({}, None),
    ({VARIABLE: ""}, None),
    ({VARIABLE: JP6}, JP6),
    ({VARIABLE: JP7}, JP7),
    ({VARIABLE: "arm64_jp5"}, None),
    ({VARIABLE: "arm64_nvidia"}, None),
    ({VARIABLE: "ARM64_JP6"}, None),
    ({VARIABLE: " arm64_jp7"}, None),
    ({"RAINIER_TARGET": JP6}, None),
]
ENVIRONMENT_IDS = ["absent", "empty", JP6, JP7, "arm64_jp5", "arm64_nvidia", "upper-case",
                   "with-a-blank", "another-variable"]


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


def module_statement(statement):
    """The one module-scope statement of the file with this text."""
    [node] = [node for node in TREE.body if ast.unparse(node) == statement]
    return node


def conditions_of(statement):
    """The module-scope ``if`` statements whose body holds ``statement``."""
    return [node for node in TREE.body if isinstance(node, ast.If)
            and any(ast.unparse(child) == statement for child in node.body)]


def occurrences(statement):
    """How often ``statement`` stands anywhere in the file."""
    return sum(1 for node in ast.walk(TREE)
               if isinstance(node, ast.stmt)
               and ast.unparse(node) == statement)


def imports_the_router_module(node):
    """Whether a statement imports ``endpoints.gpu_power``, or a name of
    it, in any of the forms of an import."""
    if isinstance(node, ast.ImportFrom):
        return node.module == "endpoints.gpu_power" or (
            node.module == "endpoints"
            and any(alias.name == "gpu_power" for alias in node.names))
    if isinstance(node, ast.Import):
        return any(alias.name == "endpoints.gpu_power" for alias in node.names)
    return False


def main_guard():
    [guard] = [node for node in TREE.body if isinstance(node, ast.If)
               and names_read(node.test) == {"__name__"}]
    return guard


def probe_assignment():
    [assignment] = [node for node in TREE.body
                    if isinstance(node, ast.Assign)
                    and "RAINIER_TARGET" in names_stored(node)]
    return assignment


def probe_statements():
    """The statements that set the target: the import of the probe module,
    and the probe call."""
    statements = [module_statement(PROBE_IMPORT), probe_assignment()]
    assert statements == sorted(statements, key=lambda node: node.lineno)
    return statements


# ---------------------------------------------------------------------------
# The probe at module scope
# ---------------------------------------------------------------------------


def test_one_probe_call_sets_the_target():
    assignment = probe_assignment()

    [target] = assignment.targets
    assert isinstance(target, ast.Name) and target.id == "RAINIER_TARGET"
    call = assignment.value
    assert isinstance(call, ast.Call)
    assert ast.unparse(call.func) == "text_generation_engines.rainier_target"
    assert [ast.unparse(argument) for argument in call.args] == ["os.environ"]
    assert call.keywords == []
    # Nothing else in the file sets the target, in a function either.
    assert [name.id for name in ast.walk(TREE)
            if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store)
            and name.id == "RAINIER_TARGET"] == ["RAINIER_TARGET"]
    assert not [node for node in ast.walk(TREE)
                if isinstance(node, (ast.Global, ast.Nonlocal))
                and "RAINIER_TARGET" in node.names]


def test_the_probe_stands_beside_the_probe_of_the_two_engines():
    """At import: behind the statement that sets ``VLLM_AVAILABLE`` and
    ``LLAMACPP_AVAILABLE``, and before the app is made."""
    [flags] = [node for node in TREE.body if isinstance(node, ast.Assign)
               and "LLAMACPP_AVAILABLE" in names_stored(node)]
    made = module_statement("app = FastAPI()")

    assert (TREE.body.index(flags) < TREE.body.index(probe_assignment())
            < TREE.body.index(made))


@pytest.mark.parametrize("environment, target", ENVIRONMENTS, ids=ENVIRONMENT_IDS)
def test_the_probe_statements_give_the_target_of_every_environment(environment, target):
    namespace = run(probe_statements(), {
        "os": types.SimpleNamespace(environ=dict(environment))})

    assert namespace["RAINIER_TARGET"] == target
    assert target is None or target in TARGETS


def test_nothing_outside_a_function_imports_the_watch():
    imported = [ast.unparse(node) for node in outside_functions(TREE)
                if isinstance(node, (ast.Import, ast.ImportFrom))]

    assert PROBE_IMPORT in imported
    assert [line for line in imported
            if "gpu_power_watch" in line or "rainier_runtime" in line] == []
    # One statement of the file imports the watch, and it stands in the
    # function that starts it.
    [statement] = [node for node in ast.walk(TREE)
                   if isinstance(node, (ast.Import, ast.ImportFrom))
                   and "gpu_power_watch" in ast.unparse(node)]
    assert ast.unparse(statement) == WATCH_IMPORT
    assert statement in list(ast.walk(module_function("start_gpu_power_watch")))


# ---------------------------------------------------------------------------
# The router of the GPU's power status
# ---------------------------------------------------------------------------


def test_the_router_stands_under_the_target_alone():
    [condition] = conditions_of(ROUTER_IMPORT)

    assert [ast.unparse(node) for node in condition.body] == [
        ROUTER_IMPORT, ROUTER_REGISTRATION]
    assert condition.orelse == []
    # The condition reads the target and neither flag of an engine.
    assert names_read(condition.test) == {"RAINIER_TARGET"}
    for target in (None,) + TARGETS:
        assert value_of(condition.test, RAINIER_TARGET=target) is (target is not None)
    # Each statement stands under that condition and nowhere else.
    assert occurrences(ROUTER_IMPORT) == 1
    assert occurrences(ROUTER_REGISTRATION) == 1


def test_the_router_stands_behind_the_two_of_the_text_generation_api():
    """Behind the statement that includes the text-generation router and the
    one of the reasoning setting, which a test of the llama.cpp runtime
    holds next to each other."""
    [condition] = conditions_of(ROUTER_IMPORT)
    [text_generation] = conditions_of("app.include_router(text_generation.router)")
    [settings] = conditions_of("app.include_router(text_generation_settings.router)")

    assert (TREE.body.index(text_generation) < TREE.body.index(settings)
            < TREE.body.index(condition))


def test_no_other_statement_imports_the_router_module():
    """The function that starts the watch reaches the module through the
    name that this one statement binds, as the functions of the runtimes
    reach the text-generation router's."""
    assert [ast.unparse(node) for node in ast.walk(TREE)
            if imports_the_router_module(node)] == [ROUTER_IMPORT]


@pytest.mark.parametrize("target", (None,) + TARGETS)
def test_the_router_is_imported_and_registered_exactly_with_a_target(target):
    [condition] = conditions_of(ROUTER_IMPORT)
    router_module = types.SimpleNamespace(router=object())
    imports, registered = [], []

    def import_module(name, globals=None, locals=None, fromlist=(), level=0):
        imports.append((name, tuple(fromlist)))
        return types.SimpleNamespace(gpu_power=router_module)

    run([condition], {
        "__builtins__": dict(vars(builtins), __import__=import_module),
        "RAINIER_TARGET": target,
        "app": types.SimpleNamespace(include_router=registered.append),
    })

    # Without a target the module is not even imported.
    assert imports == ([("endpoints", ("gpu_power",))] if target else [])
    assert registered == ([router_module.router] if target else [])


def served(app):
    """A client of ``app``. What ``get_api_router()`` makes every request of
    a device router depend on is not the subject of this file. It is
    replaced here by a function that does nothing, so that no test depends
    on what this host has configured."""
    for dependency in get_api_router().dependencies:
        app.dependency_overrides[dependency.dependency] = lambda: None
    return TestClient(app)


@pytest.fixture
def install():
    """Installs a watch in the route's module, as ``app.py`` does, and
    restores what was installed before."""
    earlier = gpu_power._watch
    yield gpu_power.set_watch
    gpu_power.set_watch(earlier)


@pytest.mark.parametrize("environment, target", ENVIRONMENTS, ids=ENVIRONMENT_IDS)
def test_the_route_is_registered_exactly_where_the_variable_names_a_target(
        environment, target, install):
    """The probe statements and the router's statement of ``app.py``, as
    they stand in the file, on an app of the test's own: what a station
    serves on the path, by what its recipe left in the variable."""
    install(None)
    app = FastAPI()

    run(probe_statements() + conditions_of(ROUTER_IMPORT), {
        "os": types.SimpleNamespace(environ=dict(environment)), "app": app})

    response = served(app).get(ROUTE)
    paths = app.openapi()["paths"]
    if target is None:
        # No route on the path: the station answers as it did before.
        assert response.status_code == 404, response.text
        assert paths == {}
    else:
        assert response.status_code == 200, response.text
        assert response.json() == NO_WATCH
        assert {path: sorted(operations) for path, operations in paths.items()} == {
            ROUTE: ["get"]}


# ---------------------------------------------------------------------------
# The route
# ---------------------------------------------------------------------------


@pytest.fixture
def client():
    """The router on an app of the test's own."""
    app = FastAPI()
    app.include_router(gpu_power.router)
    return served(app)


class ReadingWatch:
    """Stands in for the watch behind the route: ``reading`` answers the
    document that a test gives it, and counts how often it was asked."""

    def __init__(self, document):
        self.document = document
        self.asked = 0

    def reading(self):
        self.asked += 1
        return dict(self.document)


def test_the_router_has_the_one_route_and_comes_from_get_api_router():
    assert [(route.path, sorted(route.methods)) for route in gpu_power.router.routes] == [
        (ROUTE, ["GET"])]
    # What get_api_router() gives every device router: its route class, and
    # what each request depends on.
    device_router = get_api_router()
    assert gpu_power.router.route_class is device_router.route_class
    dependencies = [dependency.dependency for dependency in device_router.dependencies]
    assert dependencies
    assert [dependency.dependency
            for dependency in gpu_power.router.dependencies] == dependencies
    [route] = gpu_power.router.routes
    assert isinstance(route, device_router.route_class)


def test_without_a_watch_the_route_answers_unknown_and_null(client, install):
    install(None)

    for _ in range(2):
        response = client.get(ROUTE)
        assert response.status_code == 200, response.text
        assert response.json() == NO_WATCH


@pytest.mark.parametrize("target", TARGETS)
def test_the_answer_without_a_watch_is_the_reading_of_a_watch_that_has_not_read(
        tmp_path, target):
    """The route's module imports nothing of the watch, so it writes the
    word out. Here the two are held equal."""
    assert gpu_power.UNKNOWN == watch_module.UNKNOWN
    watch = watch_module.GpuPowerWatch(target, sysfs=str(tmp_path))

    assert watch.reading() == NO_WATCH


@pytest.mark.parametrize("document", [
    {"runtime_status": "active", "standstill_since": None, "railgating": "0"},
    {"runtime_status": "suspended", "standstill_since": None, "railgating": "1"},
    {"runtime_status": "suspending", "standstill_since": iso(EPOCH), "railgating": "unknown"},
    {"runtime_status": "unknown", "standstill_since": None, "railgating": "unknown"},
], ids=["active", "suspended", "standstill", "unknown"])
def test_with_a_watch_the_route_answers_its_reading(client, install, document):
    watch = ReadingWatch(document)
    install(watch)

    response = client.get(ROUTE)

    assert response.status_code == 200, response.text
    assert response.json() == document
    # One reading for one request.
    assert watch.asked == 1


@pytest.mark.parametrize("target", TARGETS)
def test_the_route_answers_what_the_watch_read_last(client, install, tmp_path, target):
    """A real watch over a sysfs of the test's own, through a Standstill and
    its end. The route reads no file: a status that the watch has not read
    yet is not in its answer."""
    station = Station(tmp_path, target)
    install(station.watch)
    switch = "0" if target == JP6 else "unknown"

    assert client.get(ROUTE).json() == NO_WATCH

    station.poll("active")
    assert client.get(ROUTE).json() == {
        "runtime_status": "active", "standstill_since": None, "railgating": switch}

    first = station.clock.wall() + 1.0
    station.polls(*["suspending"] * 4)
    assert client.get(ROUTE).json() == {
        "runtime_status": "suspending", "standstill_since": None, "railgating": switch}
    station.poll("suspending")
    assert client.get(ROUTE).json() == {
        "runtime_status": "suspending", "standstill_since": iso(first), "railgating": switch}

    set_status(station.device, "active")
    assert client.get(ROUTE).json()["runtime_status"] == "suspending"
    station.poll()
    assert client.get(ROUTE).json() == {
        "runtime_status": "active", "standstill_since": None, "railgating": switch}


def test_set_watch_with_none_takes_the_watch_out(client, install):
    install(ReadingWatch({"runtime_status": "active", "standstill_since": None,
                          "railgating": "0"}))
    assert client.get(ROUTE).json()["runtime_status"] == "active"

    install(None)

    assert client.get(ROUTE).json() == NO_WATCH


def test_the_route_module_imports_nothing_of_the_watch():
    """The watch arrives through ``set_watch``. So an import of the route's
    module, which ``app.py`` makes when it is imported on a station with a
    target, brings neither the watch nor the Load_Watchdog, whose constants
    the watch imports."""
    tree = ast.parse(Path(gpu_power.__file__).read_text(encoding="utf-8"))
    imported = [ast.unparse(node) for node in ast.walk(tree)
                if isinstance(node, (ast.Import, ast.ImportFrom))]

    assert imported == [
        "from typing import Any, Dict, Optional",
        "from endpoints.route.access_log_router import get_api_router"]


# ---------------------------------------------------------------------------
# __main__: the start of the watch
# ---------------------------------------------------------------------------


def test_main_starts_the_watch_behind_the_fork_hook_and_before_the_runtimes():
    statements = [ast.unparse(node) for node in main_guard().body]

    assert statements.count(START) == 1
    position = statements.index(START)
    # Behind the two statements that install the fork hook, which a test of
    # the vLLM engine's lifecycle holds to be the first of the block.
    assert statements[:2] == [
        "from utils import fork_signal_hygiene", "fork_signal_hygiene.install()"]
    assert position >= 2
    # Before the runtimes.
    assert (position < statements.index("vllm_server = start_vllm_runtime()")
            < statements.index("llamacpp_server = start_llamacpp_runtime()"))
    # Nothing else in the file calls the function.
    assert sum(1 for node in ast.walk(TREE) if isinstance(node, ast.Call)
               and ast.unparse(node.func) == "start_gpu_power_watch") == 1
    assert occurrences(START) == 1


def test_the_function_stands_before_the_functions_of_the_runtimes():
    """Outside the run of functions that tests of the llama.cpp runtime and
    of the model-control listener hold next to each other, which begins with
    ``start_vllm_runtime``."""
    functions = [node.name for node in TREE.body
                 if isinstance(node, ast.FunctionDef)]

    assert (functions.index("start_gpu_power_watch")
            < functions.index("start_vllm_runtime"))


# ---------------------------------------------------------------------------
# start_gpu_power_watch
# ---------------------------------------------------------------------------


class _Events(logging.Handler):
    """Puts each log record, as ``("log", level, message)``, into the
    events of a test."""

    def __init__(self, events):
        super().__init__()
        self.events = events

    def emit(self, record):
        self.events.append(("log", record.levelname, record.getMessage()))


def feature_configs_stand_in(monkeypatch, set_gpu_power_watch):
    """Puts a stand-in of ``utils.feature_configs_utils`` where an import
    statement of ``app.py`` finds it, with the one setter that the function
    calls. The real module imports the client of Greengrass, which only a
    backend image holds."""
    module = types.ModuleType("utils.feature_configs_utils")
    module.set_gpu_power_watch = set_gpu_power_watch
    monkeypatch.setitem(sys.modules, "utils.feature_configs_utils", module)
    monkeypatch.setattr(utils, "feature_configs_utils", module, raising=False)
    return module


class Wiring:
    """What ``start_gpu_power_watch`` reaches, with every step recorded in
    ``events`` in order, and the function itself.

    The watch is the real class, with its construction recorded. Its
    ``start`` records ``"watch started"`` and starts no thread, and raises
    ``start_error`` when a test sets one. The route's module is a stand-in:
    its ``set_watch`` records what it is given, and raises ``setter_error``
    when a test sets one. The Load_Watchdog's module is the real one, which
    the function imports, with its ``set_gpu_power_watch`` replaced by a
    function that records what it is given, so nothing is installed in the
    module. The module of the feature-config list is a stand-in
    (:func:`feature_configs_stand_in`) that records what its setter is
    given. The router of the Text_Generation_API is the real module, with
    its ``set_gpu_power_watch`` replaced by a function that records.
    ``imports`` holds the name of every module an ``import`` statement of
    the function asked for.
    """

    def __init__(self, monkeypatch):
        self.events = []
        self.imports = []
        self.watches = []
        self.start_error = None
        self.setter_error = None
        wiring = self

        class Watch(watch_module.GpuPowerWatch):
            def __init__(self, *args, **kwargs):
                wiring.events.append("watch created")
                self.arguments = (args, kwargs)
                super().__init__(*args, **kwargs)
                wiring.watches.append(self)

            def start(self, *args, **kwargs):
                wiring.events.append("watch started")
                if wiring.start_error is not None:
                    raise wiring.start_error
                return self

        monkeypatch.setattr(watch_module, "GpuPowerWatch", Watch)

        def set_watch(watch):
            if self.setter_error is not None:
                raise self.setter_error
            self.events.append(("gpu_power.set_watch", watch))

        self.gpu_power = types.SimpleNamespace(set_watch=set_watch)
        # The name has to be there: a setter that the module lacks fails
        # the test here.
        monkeypatch.setattr(
            load_watchdog, "set_gpu_power_watch",
            lambda watch: self.events.append(
                ("load_watchdog.set_gpu_power_watch", watch)))
        feature_configs_stand_in(
            monkeypatch, lambda watch: self.events.append(
                ("feature_configs_utils.set_gpu_power_watch", watch)))
        monkeypatch.setattr(
            text_generation, "set_gpu_power_watch",
            lambda watch: self.events.append(
                ("text_generation.set_gpu_power_watch", watch)))

        self.logger = logging.Logger("app")
        self.logger.addHandler(_Events(self.events))

    def _import(self, name, *args, **kwargs):
        self.imports.append(name)
        return builtins.__import__(name, *args, **kwargs)

    def function(self, target, vllm=False, llamacpp=False):
        """The real ``start_gpu_power_watch``, bound to a namespace in which
        ``RAINIER_TARGET`` is ``target`` and the flags of the two engines
        are ``vllm`` and ``llamacpp``. Without a target the namespace has
        no ``gpu_power``, and without an engine it has no
        ``text_generation``, as ``app.py`` has none on such a station."""
        namespace = {
            "__builtins__": dict(vars(builtins), __import__=self._import),
            "RAINIER_TARGET": target,
            "VLLM_AVAILABLE": vllm,
            "LLAMACPP_AVAILABLE": llamacpp,
            "logger": self.logger,
            "traceback": traceback,
        }
        if target is not None:
            namespace["gpu_power"] = self.gpu_power
        if vllm or llamacpp:
            namespace["text_generation"] = text_generation
        run([module_function("start_gpu_power_watch")], namespace)
        return namespace["start_gpu_power_watch"]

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
    """The start failed: two error lines, the marker and the traceback with
    ``cause``, and no setter was given a watch."""
    lines = wiring.log_lines()
    assert [level for level, _ in lines] == ["ERROR", "ERROR"]
    assert lines[0][1] == FAILED_LINE
    assert "Traceback (most recent call last)" in lines[1][1]
    assert cause in lines[1][1]
    assert not any(isinstance(step, tuple) for step in wiring.steps())


def test_without_a_target_it_returns_none_imports_nothing_and_starts_no_thread(wiring):
    start = wiring.function(None)
    modules, threads = set(sys.modules), set(threading.enumerate())

    assert start() is None

    assert wiring.imports == []
    assert set(sys.modules) == modules
    assert set(threading.enumerate()) == threads
    # No watch, no setter and no log line.
    assert wiring.events == []


@pytest.mark.parametrize("target", TARGETS)
def test_with_a_target_it_starts_the_watch_installs_it_and_returns_it(wiring, target):
    start = wiring.function(target)

    watch = start()

    assert wiring.watches == [watch]
    # The watch is started before it is installed, so a surface never asks a
    # watch that does not run. Each surface is given the one watch.
    assert wiring.events == [
        "watch created",
        "watch started",
        ("gpu_power.set_watch", watch),
        ("load_watchdog.set_gpu_power_watch", watch),
        ("feature_configs_utils.set_gpu_power_watch", watch),
        ("log", "INFO", STARTED_LINE),
    ]
    # The watch of the station's target, with its production defaults: this
    # host's /sys and the two clocks of the process.
    assert watch.arguments == ((target,), {})
    assert watch.target == target
    # The watch's module is imported inside the function, and so is the
    # module of each surface that app.py has under no name of its own.
    assert wiring.imports == ["dda_triton.gpu_power_watch", "dda_triton", "utils"]


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("vllm, llamacpp", ENGINES, ids=ENGINE_IDS)
def test_the_router_of_the_text_generation_api_gets_the_watch_where_it_is_registered(
        wiring, target, vllm, llamacpp):
    start = wiring.function(target, vllm=vllm, llamacpp=llamacpp)

    watch = start()

    assert wiring.watches == [watch]
    # Behind the other surfaces, and only on an image that has an engine:
    # on any other, app.py has not imported the router's module.
    assert wiring.steps()[2:] == [
        ("gpu_power.set_watch", watch),
        ("load_watchdog.set_gpu_power_watch", watch),
        ("feature_configs_utils.set_gpu_power_watch", watch),
    ] + ([("text_generation.set_gpu_power_watch", watch)] if vllm or llamacpp else [])
    # The function imports nothing for it: it reaches the router's module
    # through the name that the one import statement of app.py binds.
    assert wiring.imports == ["dda_triton.gpu_power_watch", "dda_triton", "utils"]


def test_the_router_gets_the_watch_under_the_condition_of_its_registration():
    """One statement of ``app.py`` imports the router's module, under the
    flags of the two engines, and a test of the llama.cpp runtime holds it
    to be the only one. So the function calls the setter under the same
    condition, and has no import of the module."""
    function = module_function("start_gpu_power_watch")
    [setter] = [node for node in ast.walk(function) if isinstance(node, ast.If)
                and any(ast.unparse(child) == TEXT_GENERATION_SETTER for child in node.body)]
    [registration] = conditions_of(TEXT_GENERATION_REGISTRATION)

    assert [ast.unparse(node) for node in setter.body] == [TEXT_GENERATION_SETTER]
    assert setter.orelse == []
    assert ast.unparse(setter.test) == ast.unparse(registration.test)
    assert names_read(setter.test) == {"VLLM_AVAILABLE", "LLAMACPP_AVAILABLE"}
    for vllm, llamacpp in ENGINES + [(True, True)]:
        assert value_of(setter.test, VLLM_AVAILABLE=vllm, LLAMACPP_AVAILABLE=llamacpp) is (
            vllm or llamacpp)
    # The setter stands in that one place, and no statement of the function
    # imports the module of the router.
    assert occurrences(TEXT_GENERATION_SETTER) == 1
    assert not [ast.unparse(node) for node in ast.walk(function)
                if isinstance(node, (ast.Import, ast.ImportFrom))
                and "text_generation" in ast.unparse(node)]


@pytest.mark.parametrize("module", [
    "dda_triton.gpu_power_watch",
    "dda_triton.load_watchdog",
    "utils.feature_configs_utils",
])
def test_an_import_that_raises_is_contained(wiring, monkeypatch, module):
    # None in sys.modules makes the import of that module raise, once the
    # package no longer holds it as an attribute.
    package, _, name = module.rpartition(".")
    monkeypatch.setitem(sys.modules, module, None)
    monkeypatch.delattr(sys.modules[package], name)
    start = wiring.function(JP6)

    assert start() is None

    # Every import stands before the watch is made: nothing was started.
    assert_contained(wiring, module)
    assert wiring.steps() == []


def test_a_watch_that_cannot_be_made_is_contained(wiring):
    """The real class refuses a target that is none of its two. The probe
    gives no such target; the case shows that the function hands its target
    to the watch, and that a constructor that raises is contained."""
    start = wiring.function("arm64_jp5")

    assert start() is None

    assert_contained(wiring, "ValueError: the GPU_Power_Watch has no target 'arm64_jp5'")
    assert wiring.steps() == ["watch created"]
    assert wiring.watches == []


@pytest.mark.parametrize("target", TARGETS)
def test_a_thread_that_cannot_be_started_is_contained(wiring, target):
    wiring.start_error = RuntimeError("can't start new thread")
    start = wiring.function(target)

    assert start() is None

    # Nothing is installed, so the route answers `unknown`.
    assert_contained(wiring, "RuntimeError: can't start new thread")
    assert wiring.steps() == ["watch created", "watch started"]


def test_a_setter_that_raises_is_contained(wiring):
    wiring.setter_error = RuntimeError("the route's module took no watch")
    start = wiring.function(JP7)

    assert start() is None

    assert_contained(wiring, "RuntimeError: the route's module took no watch")
    assert wiring.steps() == ["watch created", "watch started"]


def test_the_function_installs_the_watch_behind_everything_that_can_fail():
    """In the body of the ``try``: the imports, then the watch made and
    started, then the setters, then the line that says so. A start that
    fails before the setters installs nothing."""
    function = module_function("start_gpu_power_watch")
    [attempt] = [node for node in function.body if isinstance(node, ast.Try)]

    assert [ast.unparse(node) for node in attempt.body] == [
        WATCH_IMPORT,
        WATCHDOG_IMPORT,
        FEATURE_CONFIGS_IMPORT,
        "watch = GpuPowerWatch(RAINIER_TARGET).start()",
        "gpu_power.set_watch(watch)",
        "load_watchdog.set_gpu_power_watch(watch)",
        "feature_configs_utils.set_gpu_power_watch(watch)",
        "if VLLM_AVAILABLE or LLAMACPP_AVAILABLE:\n    " + TEXT_GENERATION_SETTER,
        "logger.info('GPU power watch started.')",
        "return watch",
    ]
    # One handler, for every exception, and no finally.
    assert [ast.unparse(handler.type) for handler in attempt.handlers] == ["Exception"]
    assert not attempt.orelse and not attempt.finalbody
    # Before the try, the function only asks for the target.
    assert [ast.unparse(node) for node in function.body
            if not isinstance(node, ast.Try)
            and not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))] == [
        "if RAINIER_TARGET is None:\n    return None"]


def test_the_module_of_the_feature_config_list_has_the_setter_of_its_stand_in():
    """The stand-in has one function, which ``app.py`` calls. The real
    module, read and not imported, has a function of that name, which
    takes the watch."""
    path = APP_PATH.parent / "utils" / "feature_configs_utils.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    [setter] = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                and node.name == "set_gpu_power_watch"]
    assert [argument.arg for argument in setter.args.args] == ["watch"]
    assert not (setter.args.posonlyargs or setter.args.kwonlyargs
                or setter.args.vararg or setter.args.kwarg)


@pytest.mark.parametrize("target", TARGETS)
def test_the_started_watch_serves_the_route(
        tmp_path, monkeypatch, client, install, target):
    """The function of ``app.py`` with the real route module and a real
    thread, over a sysfs of the test's own: what the thread reads is what
    the route answers."""
    sysfs = Sysfs(tmp_path)
    sysfs.add_gpu(target, status="suspended")

    class OnTheTestsSysfs(watch_module.GpuPowerWatch):
        def __init__(self, target):
            super().__init__(target, sysfs=sysfs.root)

    monkeypatch.setattr(watch_module, "GpuPowerWatch", OnTheTestsSysfs)
    install(None)
    # The function installs the watch in the real module of the
    # Load_Watchdog as well: what that module held is put back.
    monkeypatch.setattr(load_watchdog, "_gpu_power_watch", None)
    feature_configs_stand_in(monkeypatch, lambda watch: None)
    namespace = run([module_function("start_gpu_power_watch")], {
        "RAINIER_TARGET": target, "VLLM_AVAILABLE": False, "LLAMACPP_AVAILABLE": False,
        "logger": logging.Logger("app"), "traceback": traceback, "gpu_power": gpu_power})
    assert client.get(ROUTE).json() == NO_WATCH
    assert not watch_threads()

    watch = namespace["start_gpu_power_watch"]()

    try:
        assert isinstance(watch, OnTheTestsSysfs)
        expected = {"runtime_status": "suspended", "standstill_since": None,
                    "railgating": "0" if target == JP6 else "unknown"}
        assert wait_for(lambda: client.get(ROUTE).json() == expected), client.get(ROUTE).json()
        assert watch.reading() == expected
        [thread] = watch_threads()
        assert thread.daemon is True
    finally:
        if watch is not None:
            watch.stop()
    assert wait_for(lambda: not watch_threads())


@pytest.mark.parametrize("target", TARGETS)
def test_the_report_path_asks_the_watch_that_the_function_started(
        tmp_path, monkeypatch, target):
    """The function of ``app.py`` with the real module of the Load_Watchdog,
    whose snapshot builder makes every document of the shadow
    ``dda-model-status``. Before the start a document has no key of a
    Standstill, as on a station without a target. After it every document
    has the key, with what the started watch reports, through a Standstill
    and its end."""
    station = Station(tmp_path / "station", target)

    class Started:
        """Stands in for the class: it gives the watch of the test's
        station, whose reads the test makes, and starts no thread."""

        def __init__(self, target):
            assert target == station.target

        def start(self):
            return station.watch

    monkeypatch.setattr(watch_module, "GpuPowerWatch", Started)
    monkeypatch.setattr(load_watchdog, "_gpu_power_watch", None)
    monkeypatch.setattr(load_watchdog, "_WATCHDOG", None)
    feature_configs_stand_in(monkeypatch, lambda watch: None)
    namespace = run([module_function("start_gpu_power_watch")], {
        "RAINIER_TARGET": target, "VLLM_AVAILABLE": False, "LLAMACPP_AVAILABLE": False,
        "logger": logging.Logger("app"), "traceback": traceback,
        "gpu_power": types.SimpleNamespace(set_watch=lambda watch: None)})

    def document():
        return load_watchdog.build_model_status_snapshot(
            {}, records_dir=str(tmp_path), repo_dir=str(tmp_path))

    assert "gpuStandstill" not in document()

    assert namespace["start_gpu_power_watch"]() is station.watch

    assert document()["gpuStandstill"] is None
    first = station.clock.wall() + 1.0
    station.into_standstill()
    assert document()["gpuStandstill"] == {
        "since": iso(first), "runtimeStatus": "suspending"}
    station.poll("active")
    assert document()["gpuStandstill"] is None


@pytest.mark.parametrize("vllm, llamacpp", ENGINES, ids=ENGINE_IDS)
def test_the_list_of_the_text_generation_api_answers_the_started_watch(
        tmp_path, monkeypatch, vllm, llamacpp):
    """The function of ``app.py`` with the real module of the
    Text_Generation_API's router. On an image with an engine the list of
    that router answers the Standstill of the watch that the function
    started. On an image without one the function does not reach for the
    module, which ``app.py`` has not imported there."""
    station = Station(tmp_path / "station", JP6)

    class Started:
        """Stands in for the class: it gives the watch of the test's
        station, whose reads the test makes, and starts no thread."""

        def __init__(self, target):
            assert target == station.target

        def start(self):
            return station.watch

    monkeypatch.setattr(watch_module, "GpuPowerWatch", Started)
    monkeypatch.setattr(load_watchdog, "_gpu_power_watch", None)
    monkeypatch.setattr(text_generation, "_gpu_power_watch", None)
    feature_configs_stand_in(monkeypatch, lambda watch: None)
    names = {"RAINIER_TARGET": JP6, "VLLM_AVAILABLE": vllm, "LLAMACPP_AVAILABLE": llamacpp,
             "logger": logging.Logger("app"), "traceback": traceback,
             "gpu_power": types.SimpleNamespace(set_watch=lambda watch: None)}
    if vllm or llamacpp:
        names["text_generation"] = text_generation
    namespace = run([module_function("start_gpu_power_watch")], names)
    app = FastAPI()
    app.include_router(text_generation.router)
    app.dependency_overrides[text_generation.get_runtime] = lambda: types.SimpleNamespace(
        list_models=lambda: {"llm": "READY"})
    listed = served(app)
    as_before = [{"model_name": "llm", "state": "ready"}]

    assert namespace["start_gpu_power_watch"]() is station.watch

    assert listed.get("/text-generation/models").json() == as_before
    station.into_standstill()
    assert listed.get("/text-generation/models").json() == (
        [{"model_name": "llm", "state": "unavailable", "reason": station.watch.reason()}]
        if vllm or llamacpp else as_before)
    station.poll("active")
    assert listed.get("/text-generation/models").json() == as_before


# ---------------------------------------------------------------------------
# Where the variable comes from: the recipes and the compose file
# ---------------------------------------------------------------------------

#: The recipes whose Startup step names a target. ``recipe.yaml`` is the
#: working copy of the recipe of the target that is built, which tests of
#: main hold equal to the JetPack 6 recipe.
RECIPE_TARGETS = {
    "recipe-arm64-jp6.yaml": JP6,
    "recipe-arm64-jp7.yaml": JP7,
    "recipe.yaml": JP6,
}
#: The backend's service of the profile that a JetPack station starts.
JETPACK_SERVICE = "backend_tegra_gpu_enabled"
COMPOSE_ENTRY = "DDA_RAINIER_TARGET=${DDA_RAINIER_TARGET:-}"


def recipe_names():
    names = sorted(path.name for path in REPO_ROOT.glob("recipe*.yaml"))
    assert set(RECIPE_TARGETS) <= set(names) and len(names) >= 8, names
    return names


def startup_environment(name):
    """``SetEnv`` of the Startup step of a recipe's one manifest."""
    recipe = yaml.safe_load((REPO_ROOT / name).read_text(encoding="utf-8"))
    [manifest] = recipe["Manifests"]
    return manifest["Lifecycle"]["Startup"].get("SetEnv") or {}


def compose_services():
    compose = yaml.safe_load(
        (REPO_ROOT / "src" / "docker-compose.yaml").read_text(encoding="utf-8"))
    return compose["services"]


def entries_of(service):
    """The entries of a service's ``environment`` that name the variable."""
    environment = service.get("environment") or []
    if isinstance(environment, dict):
        environment = ["%s=%s" % item for item in environment.items()]
    return [str(entry) for entry in environment
            if str(entry).split("=", 1)[0].strip() == VARIABLE]


@pytest.mark.parametrize("name", sorted(RECIPE_TARGETS))
def test_the_startup_of_a_jetpack_recipe_names_its_target(name):
    value = startup_environment(name).get(VARIABLE)

    assert value == RECIPE_TARGETS[name]
    # It is a target of the probe, and so of the watch.
    assert text_generation_engines.rainier_target({VARIABLE: value}) == value
    assert value in (watch_module.TARGET_JP6, watch_module.TARGET_JP7)
    # The recipe names the variable in that one place.
    assert (REPO_ROOT / name).read_text(encoding="utf-8").count(VARIABLE) == 1


def test_no_recipe_of_another_target_names_the_variable():
    others = [name for name in recipe_names() if name not in RECIPE_TARGETS]

    assert len(others) >= 5, others
    for name in others:
        assert VARIABLE not in (REPO_ROOT / name).read_text(encoding="utf-8"), name


def test_the_compose_file_hands_the_variable_to_the_backend_of_a_jetpack_station():
    services = compose_services()

    # With an empty default: under a recipe that sets nothing the value is
    # empty, which the probe takes for no target, and Compose has no unset
    # variable to warn of.
    assert entries_of(services[JETPACK_SERVICE]) == [COMPOSE_ENTRY]
    assert services[JETPACK_SERVICE]["profiles"] == ["tegra"]
    assert text_generation_engines.rainier_target({VARIABLE: ""}) is None
    # No backend service of another profile names it.
    others = [name for name in services
              if name.startswith("backend_") and name != JETPACK_SERVICE]
    assert others
    for name in others:
        assert entries_of(services[name]) == [], name
