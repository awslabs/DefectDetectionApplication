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
"""Static rules for the llama.cpp runtime package (llamacpp-engine-support).

Seven rules. The first six are read from the syntax tree of the source
files and the seventh from their text. Nothing of the backend is imported.

1. No module of ``src/backend/llamacpp_runtime/`` imports ``torch``,
   ``pynvml`` or ``ctypes``. The backend process never initializes CUDA or
   NVML: the GPU is touched only by the processes the package starts.
2. No module under ``src/backend`` outside the package imports
   ``llamacpp_runtime`` at module scope. So an image without the engine
   binary, which carries the package's directory, never loads it:
   ``app.py`` imports it inside ``start_llamacpp_runtime()`` and the
   settings router inside a handler.
3. Every ``subprocess`` call in the package passes an argument list and no
   ``shell=True``.
4. ``reasoning_setting.py`` imports ``sqlalchemy``, ``dao`` and
   ``stream_ingest`` only inside functions, so the package imports where
   SQLAlchemy is not installed.
5. Every module of the package, and ``test/backend-test/llamacpp_fakes.py``,
   parses with ``ast.parse(source, feature_version=(3, 10))``: the JetPack 6
   image runs them under Python 3.10. Under a later interpreter this refuses
   what ``feature_version`` refuses, exception groups among it; under
   Python 3.10 it is exact.
6. No module of the package calls ``os.chmod``, ``os.chown`` or
   ``os.lchown``, or imports one of the three by name. The owner and the
   mode of an entry that exists change only through ``os.fchown`` and
   ``os.fchmod``, on the descriptor of the entry that was examined: a path
   can lead to another entry by the time a call is made with it.
7. No module of the package holds the text ``DDA_SYSTEM_USER_ID`` or
   ``DDA_SYSTEM_GROUP_ID``. The user an engine runs as comes from the two
   literals of ``constants.py`` alone, and from no variable of the
   backend's environment.

How the rules read a file:

* An import is an ``import`` or ``from`` statement, or a call of
  ``importlib.import_module`` or ``__import__`` with a literal name. Inside
  the package such a call with any other argument breaks rule 1, because its
  module cannot be read.
* Module scope is everything that runs when the module is imported: what
  stands outside every function body, the body of a class and the
  decorators, defaults and annotations of a function among it.
* A ``subprocess`` call is a call of ``Popen``, ``run``, ``call``,
  ``check_call`` or ``check_output``, written out or reached through the
  one indirection the package uses: a parameter whose default is one of the
  five, called itself or stored as ``self.<name>`` and called as
  ``self.<name>(...)``. Any other use of the five, of ``getoutput`` and
  ``getstatusoutput`` (which always run a shell) and of asyncio's
  subprocess functions breaks the rule, so that no call goes unread.
* A call passes an argument list when its command, the one positional
  argument or the ``args`` keyword, is a list, a call of ``list``, a call
  of a function of the module that is annotated to return ``List[str]``, a
  parameter annotated ``List[str]``, or a name its function binds only to
  such expressions. It passes no ``shell`` when nothing but the command is
  passed by position, it has no ``shell`` keyword other than the literal
  ``False``, and every ``**`` argument is a dictionary whose keys the
  function shows, ``shell`` not among them.
* A use of ``chmod``, ``chown`` or ``lchown`` is an attribute of that name
  on any object, so ``shutil.chown`` and the ``chmod`` of a path object
  count as well; an import of the name from any module, or of every name
  of ``os``; and a ``getattr`` with the name as a string literal.

The second half of the file gives each rule sources that break it and
sources that keep it.

Runs under ``--noconftest`` and needs only pytest.

**Validates: Requirements 5.6, 15.2, 17.2, 17.5, 17.10**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_static_rules.py \
        -q -p no:cacheprovider --noconftest
"""
import ast
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND = REPO_ROOT / "src" / "backend"
PACKAGE = BACKEND / "llamacpp_runtime"
FAKES = REPO_ROOT / "test" / "backend-test" / "llamacpp_fakes.py"

PACKAGE_NAME = "llamacpp_runtime"
GPU_LIBRARIES = frozenset({"torch", "pynvml", "ctypes"})
DATABASE_MODULES = frozenset({"sqlalchemy", "dao", "stream_ingest"})
PYTHON_3_10 = (3, 10)
#: The calls that set an owner or a mode by a path.
BY_PATH = frozenset({"chmod", "chown", "lchown"})
#: The backend's variables that hold the ids of the DDA system user.
SYSTEM_USER_VARIABLES = ("DDA_SYSTEM_USER_ID", "DDA_SYSTEM_GROUP_ID")

LAUNCHERS = frozenset({"Popen", "run", "call", "check_call", "check_output"})
SHELL_LAUNCHERS = frozenset({"getoutput", "getstatusoutput"})
ASYNCIO_LAUNCHERS = frozenset(
    {"create_subprocess_exec", "create_subprocess_shell"})
ARGUMENT_LIST_TYPES = frozenset({"List[str]", "list[str]", "typing.List[str]"})

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


# ---------------------------------------------------------------------------
# Reading the files
# ---------------------------------------------------------------------------


def package_modules():
    modules = sorted(PACKAGE.rglob("*.py"))
    assert PACKAGE / "__init__.py" in modules
    return modules


def other_backend_modules():
    return [path for path in sorted(BACKEND.rglob("*.py"))
            if PACKAGE not in path.parents]


def source_of(path):
    return path.read_text(encoding="utf-8")


def tree_of(path):
    return ast.parse(source_of(path), filename=str(path))


def name_of(path):
    return path.relative_to(REPO_ROOT).as_posix()


def broken_files(paths, rule):
    """``{file: what breaks the rule}`` for the files that break it."""
    found = {name_of(path): rule(path) for path in paths}
    return {name: problems for name, problems in found.items() if problems}


def nodes_with_function(tree):
    """Every node of the tree with the innermost function whose body holds
    it, or None for a node at module scope."""
    stack = [(tree, None)]
    while stack:
        node, function = stack.pop()
        yield node, function
        body = ()
        if isinstance(node, _FUNCTIONS):
            body = node.body if isinstance(node.body, list) else [node.body]
        for child in ast.iter_child_nodes(node):
            inside = any(child is statement for statement in body)
            stack.append((child, node if inside else function))


def imports(tree):
    """``(module, node, function)`` for every import of the tree: the
    dotted name without the dots of a relative import, or None for an
    import call whose name is not a string literal."""
    for node, function in nodes_with_function(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, node, function
        elif isinstance(node, ast.ImportFrom):
            modules = ([node.module] if node.module
                       else [alias.name for alias in node.names])
            for module in modules:
                yield module, node, function
        elif isinstance(node, ast.Call) and _is_import_function(node.func):
            name = node.args[0] if node.args else None
            literal = (isinstance(name, ast.Constant)
                       and isinstance(name.value, str))
            yield (name.value if literal else None), node, function


def _is_import_function(function):
    if isinstance(function, ast.Name):
        return function.id in ("__import__", "import_module")
    return (isinstance(function, ast.Attribute)
            and function.attr == "import_module")


def top_level(module):
    return module.split(".")[0]


def by_line(problems):
    """``(line, text)`` pairs as texts, in the order of their lines."""
    return ["line {0}: {1}".format(line, text)
            for line, text in sorted(problems, key=lambda pair: pair[0])]


# ---------------------------------------------------------------------------
# The rules, each for one module
# ---------------------------------------------------------------------------


def gpu_library_imports(tree):
    """Rule 1: the imports of a GPU library, and the import calls whose
    module cannot be read."""
    problems = []
    for module, node, _ in imports(tree):
        if module is None:
            problems.append((node.lineno, "imports a module whose name is "
                                          "not a string literal"))
        elif top_level(module) in GPU_LIBRARIES:
            problems.append((node.lineno, "imports " + module))
    return by_line(problems)


def module_scope_imports(tree, names):
    """Rules 2 and 4: the imports at module scope of a module whose
    top-level name is one of ``names``."""
    return by_line(
        (node.lineno, "imports {0} at module scope".format(module))
        for module, node, function in imports(tree)
        if function is None and module is not None
        and top_level(module) in names)


def subprocess_rule(tree):
    """Rule 3: ``(lines, problems)``, the lines of the module's
    ``subprocess`` calls and what breaks the rule."""
    parents = {child: node for node in ast.walk(tree)
               for child in ast.iter_child_nodes(node)}
    functions = dict(nodes_with_function(tree))
    annotations = _annotation_nodes(tree)
    returns = {node.name: ast.unparse(node.returns) for node in tree.body
               if isinstance(node, _DEFINITIONS) and node.returns is not None}
    modules, members = _subprocess_names(tree)
    launches, injected, problems = [], [], []

    def problem(node, text):
        problems.append((node.lineno, text))

    for node in ast.walk(tree):
        if node in annotations:
            continue
        parent = parents.get(node)
        if isinstance(node, ast.ImportFrom):
            imported = {alias.name for alias in node.names}
            if node.module == "subprocess" and "*" in imported:
                problem(node, "imports every name of subprocess")
            if imported & ASYNCIO_LAUNCHERS:
                problem(node, "imports a subprocess function of asyncio, "
                              "which this rule does not read")
            continue
        if isinstance(node, ast.Name) and node.id in modules:
            if not (isinstance(parent, ast.Attribute)
                    and parent.value is node):
                problem(node, "hands the subprocess module on")
            continue
        if isinstance(node, ast.Attribute) and node.attr == "subprocess":
            problem(node, "reaches subprocess through another module")
            continue
        if isinstance(node, ast.Attribute) and node.attr in ASYNCIO_LAUNCHERS:
            problem(node, "starts a process through asyncio, which this "
                          "rule does not read")
            continue
        member = _subprocess_member(node, modules, members)
        if member in SHELL_LAUNCHERS:
            problem(node, "subprocess.{0} runs a shell".format(member))
        elif member in LAUNCHERS:
            parameter = (_parameter_with_default(parent, node)
                         if isinstance(parent, ast.arguments) else None)
            if isinstance(parent, ast.Call) and parent.func is node:
                launches.append(parent)
            elif parameter is not None:
                injected.append((parents[parent], parameter))
            else:
                problem(node, "hands subprocess.{0} on in a way this rule "
                              "cannot follow".format(member))

    for function, parameter in injected:
        calls, lost = _calls_of_injected(function, parameter, parents)
        launches.extend(calls)
        for node in lost:
            problem(node, "hands the launcher {0!r} on in a way this rule "
                          "cannot follow".format(parameter))

    launches = list({id(call): call for call in launches}.values())
    for call in launches:
        for text in _launch_problems(call, functions[call], parents, returns):
            problem(call, "{0}(...) {1}".format(ast.unparse(call.func), text))
    return sorted(call.lineno for call in launches), by_line(problems)


def _annotation_nodes(tree):
    """The nodes of every annotation: a type is not a use."""
    found = set()
    for node in ast.walk(tree):
        for annotation in (getattr(node, "annotation", None),
                           getattr(node, "returns", None)):
            if annotation is not None:
                found.update(ast.walk(annotation))
    return found


def _subprocess_names(tree):
    """The names the module binds to ``subprocess`` and, by local name,
    the members it imports from it."""
    modules, members = set(), {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.asname or alias.name for alias in node.names
                           if alias.name == "subprocess")
        elif (isinstance(node, ast.ImportFrom) and node.level == 0
              and node.module == "subprocess"):
            members.update({alias.asname or alias.name: alias.name
                            for alias in node.names})
    return modules, members


def _subprocess_member(node, modules, members):
    if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
            and node.value.id in modules):
        return node.attr
    if (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
            and node.id in members):
        return members[node.id]
    return None


def _parameter_with_default(arguments, default):
    """The name of the parameter whose default is ``default``, or None."""
    positional = arguments.posonlyargs + arguments.args
    defaults = arguments.defaults
    pairs = list(zip(positional[len(positional) - len(defaults):], defaults))
    pairs += list(zip(arguments.kwonlyargs, arguments.kw_defaults))
    for parameter, value in pairs:
        if value is default:
            return parameter.arg
    return None


def _is_self_attribute(node):
    return (isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name) and node.value.id == "self")


def _calls_of_injected(function, parameter, parents):
    """``(calls, lost)`` for a launcher a function takes as ``parameter``:
    the calls of the parameter and of the ``self`` attributes it is stored
    in, anywhere in the function's class, and the uses that are neither a
    call nor such a store."""
    calls, lost, attributes = [], [], set()
    for node in ast.walk(function):
        if not (isinstance(node, ast.Name) and node.id == parameter):
            continue
        parent = parents[node]
        if isinstance(parent, ast.Call) and parent.func is node:
            calls.append(parent)
        elif (isinstance(parent, ast.Assign) and parent.value is node
              and len(parent.targets) == 1
              and _is_self_attribute(parent.targets[0])):
            attributes.add(parent.targets[0].attr)
        else:
            lost.append(node)
    owner = function
    while owner is not None and not isinstance(owner, ast.ClassDef):
        owner = parents.get(owner)
    if attributes and owner is None:
        lost.append(function)
    for node in ast.walk(owner) if owner is not None else ():
        if not (_is_self_attribute(node) and node.attr in attributes
                and isinstance(node.ctx, ast.Load)):
            continue
        parent = parents[node]
        if isinstance(parent, ast.Call) and parent.func is node:
            calls.append(parent)
        else:
            lost.append(node)
    return calls, lost


def _launch_problems(call, function, parents, returns):
    """What breaks rule 3 in one ``subprocess`` call."""
    problems = []
    for keyword in call.keywords:
        if keyword.arg == "shell":
            if not (isinstance(keyword.value, ast.Constant)
                    and keyword.value.value is False):
                problems.append("passes shell")
        elif keyword.arg is None:
            names = _keyword_names(keyword.value, function, parents)
            if names is None:
                problems.append("passes keywords this rule cannot read")
            elif "shell" in names:
                problems.append("passes shell among its ** keywords")
    if len(call.args) > 1 or any(
            isinstance(argument, ast.Starred) for argument in call.args):
        problems.append("passes more than its command by position")
    command = call.args[0] if call.args else next(
        (keyword.value for keyword in call.keywords
         if keyword.arg == "args"), None)
    if command is None or not _is_argument_list(
            command, function, parents, returns, frozenset()):
        problems.append("does not pass an argument list")
    return problems


def _values_bound(function, name, parents):
    """The expressions a function assigns to ``name``, or None when it also
    binds the name in another way (a loop, an unpacking, ``+=``)."""
    values = []
    for node in ast.walk(function):
        if not (isinstance(node, ast.Name) and node.id == name
                and isinstance(node.ctx, ast.Store)):
            continue
        parent = parents[node]
        if isinstance(parent, ast.Assign) and parent.targets == [node]:
            values.append(parent.value)
        elif (isinstance(parent, ast.AnnAssign) and parent.target is node
              and parent.value is not None):
            values.append(parent.value)
        else:
            return None
    return values


def _is_argument_list(expression, function, parents, returns, seen):
    if isinstance(expression, (ast.List, ast.ListComp)):
        return True
    if (isinstance(expression, ast.Call)
            and isinstance(expression.func, ast.Name)):
        return (expression.func.id == "list"
                or returns.get(expression.func.id) in ARGUMENT_LIST_TYPES)
    if not (isinstance(expression, ast.Name)
            and isinstance(function, _DEFINITIONS)
            and expression.id not in seen):
        return False
    arguments = function.args
    parameters = {
        parameter.arg: parameter.annotation for parameter in
        arguments.posonlyargs + arguments.args + arguments.kwonlyargs}
    values = _values_bound(function, expression.id, parents)
    if expression.id in parameters:
        annotation = parameters[expression.id]
        return (values == [] and annotation is not None
                and ast.unparse(annotation) in ARGUMENT_LIST_TYPES)
    return bool(values) and all(
        _is_argument_list(value, function, parents, returns,
                          seen | {expression.id})
        for value in values)


def _literal_keys(value):
    """The keys of ``dict(key=value, ...)`` or of a dictionary with string
    literals as its keys, or None for any other expression."""
    if (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
            and value.func.id == "dict" and not value.args
            and all(keyword.arg is not None for keyword in value.keywords)):
        return {keyword.arg for keyword in value.keywords}
    if isinstance(value, ast.Dict) and all(
            isinstance(key, ast.Constant) and isinstance(key.value, str)
            for key in value.keys):
        return {key.value for key in value.keys}
    return None


def _keyword_names(expression, function, parents):
    """The keywords a ``**expression`` argument gives a call, or None when
    the function does not show them: a dictionary as above, or a name the
    function binds only to such dictionaries and uses for nothing but
    ``name.update(key=value, ...)``, ``name["key"] = value`` and ``**name``.
    """
    names = _literal_keys(expression)
    if names is not None:
        return names
    if not (isinstance(expression, ast.Name)
            and isinstance(function, _DEFINITIONS)):
        return None
    values = _values_bound(function, expression.id, parents)
    keys = [_literal_keys(value) for value in values or ()]
    if not keys or None in keys:
        return None
    names = set().union(*keys)
    for node in ast.walk(function):
        if not (isinstance(node, ast.Name) and node.id == expression.id
                and isinstance(node.ctx, ast.Load)):
            continue
        parent = parents[node]
        call = parents.get(parent)
        if isinstance(parent, ast.keyword) and parent.arg is None:
            continue
        if (isinstance(parent, ast.Attribute) and parent.attr == "update"
                and isinstance(call, ast.Call) and call.func is parent
                and not call.args
                and all(keyword.arg is not None for keyword in call.keywords)):
            names.update(keyword.arg for keyword in call.keywords)
        elif (isinstance(parent, ast.Subscript) and parent.value is node
              and isinstance(parent.ctx, ast.Store)
              and isinstance(parent.slice, ast.Constant)
              and isinstance(parent.slice.value, str)):
            names.add(parent.slice.value)
        else:
            return None
    return names


def python_3_10_error(source):
    """Rule 5: why the source does not parse as Python 3.10, or None."""
    try:
        ast.parse(source, feature_version=PYTHON_3_10)
    except SyntaxError as error:
        return "line {0}: {1}".format(error.lineno, error.msg)
    return None


def by_path_uses(tree):
    """Rule 6: the uses of ``chmod``, ``chown`` and ``lchown``."""
    problems = []

    def problem(node, text):
        problems.append((node.lineno, text))

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in BY_PATH:
            problem(node, "uses " + ast.unparse(node))
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in BY_PATH:
                    problem(node, "imports {0} from {1}".format(
                        alias.name, node.module))
                elif alias.name == "*" and node.module == "os":
                    problem(node, "imports every name of os")
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
              and node.func.id == "getattr" and len(node.args) > 1
              and isinstance(node.args[1], ast.Constant)
              and node.args[1].value in BY_PATH):
            problem(node, "reaches {0} through getattr".format(
                node.args[1].value))
    return by_line(problems)


def system_user_variables(source):
    """Rule 7: the variables of the DDA system user that the source
    names, in code, in a comment or in a docstring."""
    return [name for name in SYSTEM_USER_VARIABLES if name in source]


# ---------------------------------------------------------------------------
# The seven rules on the repository
# ---------------------------------------------------------------------------


def test_no_module_of_the_package_imports_torch_pynvml_or_ctypes():
    assert broken_files(
        package_modules(),
        lambda path: gpu_library_imports(tree_of(path))) == {}


def test_no_module_outside_the_package_imports_it_at_module_scope():
    modules = other_backend_modules()

    # The scan holds the two files that import the package inside
    # functions, and nothing of the package itself.
    assert BACKEND / "app.py" in modules
    assert BACKEND / "endpoints" / "text_generation_settings.py" in modules
    assert not set(modules) & set(package_modules())
    assert broken_files(
        modules,
        lambda path: module_scope_imports(tree_of(path), {PACKAGE_NAME})) == {}


def test_every_subprocess_call_passes_an_argument_list_and_no_shell():
    read = {name_of(path): subprocess_rule(tree_of(path))
            for path in package_modules()}

    assert {name: problems for name, (_, problems) in read.items()
            if problems} == {}
    # The rule has read the two places where the package starts a process:
    # the GPU listing and the engine.
    for module in ("gpu.py", "engine_process.py"):
        lines, _ = read[name_of(PACKAGE / module)]
        assert lines, module


def test_the_reasoning_setting_imports_its_database_modules_in_functions():
    tree = tree_of(PACKAGE / "reasoning_setting.py")

    assert module_scope_imports(tree, DATABASE_MODULES) == []


def test_the_package_and_the_fakes_parse_as_python_3_10():
    assert broken_files(
        package_modules() + [FAKES],
        lambda path: python_3_10_error(source_of(path))) == {}


def test_no_module_of_the_package_sets_an_owner_or_a_mode_by_a_path():
    assert broken_files(
        package_modules(),
        lambda path: by_path_uses(tree_of(path))) == {}
    # The scan holds the three modules that do set an owner or a mode:
    # each through a descriptor.
    for module in ("ownership.py", "weights.py", "engine_process.py"):
        calls = {ast.unparse(node) for node in ast.walk(
            tree_of(PACKAGE / module)) if isinstance(node, ast.Attribute)}
        assert "os.fchown" in calls, module


def test_no_module_of_the_package_names_the_dda_system_users_variables():
    assert broken_files(
        package_modules(),
        lambda path: system_user_variables(source_of(path))) == {}
    # The engine's ids are two literals of the constants.
    constants = ast.parse(source_of(PACKAGE / "constants.py"))
    assert {ast.unparse(node) for node in constants.body
            if isinstance(node, ast.Assign)} >= {
        "ENGINE_UID = 71000", "ENGINE_GID = 71000"}


# ---------------------------------------------------------------------------
# What each rule reports
# ---------------------------------------------------------------------------


def tree(source):
    return ast.parse(textwrap.dedent(source))


@pytest.mark.parametrize("source", [
    "import torch",
    "import torch.cuda as cuda",
    "from torch import cuda",
    "from ctypes import cdll",
    "import os, ctypes.util",
    "def listing():\n    import pynvml\n",
    "class Listing:\n    import pynvml\n",
    "import importlib\nimportlib.import_module('torch')",
    "from importlib import import_module\nimport_module('pynvml.smi')",
    "__import__('ctypes')",
    "import importlib\ndef load(name):\n    importlib.import_module(name)\n",
])
def test_rule_1_reports_a_gpu_library_however_it_is_imported(source):
    assert gpu_library_imports(tree(source))


@pytest.mark.parametrize("source", [
    "import os\nimport subprocess",
    "from llamacpp_runtime import constants, gpu",
    "from . import gpu",
    "import torchlike\nfrom pynvml_stub import smi",
    "LIBRARY = 'torch'\n# import ctypes",
    "import importlib\nimportlib.import_module('requests')",
])
def test_rule_1_accepts_other_imports(source):
    assert gpu_library_imports(tree(source)) == []


@pytest.mark.parametrize("source", [
    "import llamacpp_runtime",
    "import llamacpp_runtime.manager as manager",
    "from llamacpp_runtime import constants",
    "from llamacpp_runtime.manager import LlamaCppRuntimeManager",
    "from . import llamacpp_runtime",
    "from ..llamacpp_runtime import manager",
    "if AVAILABLE:\n    from llamacpp_runtime import manager\n",
    "try:\n    import llamacpp_runtime\nexcept ImportError:\n    pass\n",
    "class Wiring:\n    from llamacpp_runtime import constants\n",
    "import importlib\nimportlib.import_module('llamacpp_runtime.manager')",
    "def start(manager=__import__('llamacpp_runtime')):\n    pass\n",
    "@__import__('llamacpp_runtime').register\ndef start():\n    pass\n",
])
def test_rule_2_reports_an_import_that_runs_with_the_module(source):
    assert module_scope_imports(tree(source), {PACKAGE_NAME})


@pytest.mark.parametrize("source", [
    "def start():\n    from llamacpp_runtime.manager import Manager\n",
    "async def handler():\n    import llamacpp_runtime.reasoning_setting\n",
    "class Wiring:\n    def start(self):\n        import llamacpp_runtime\n",
    "def start():\n    def inner():\n        import llamacpp_runtime\n",
    "load = lambda: __import__('llamacpp_runtime')",
    "from utils import text_generation_engines",
    "import llamacpp_runtime_tools\nfrom vllm_runtime import manager",
    "'''The llamacpp_runtime package is imported elsewhere.'''",
])
def test_rule_2_accepts_an_import_inside_a_function(source):
    assert module_scope_imports(tree(source), {PACKAGE_NAME}) == []


#: The shape of the package's own calls: a command from an annotated
#: parameter, and a launcher that is injected, stored and called with a
#: command from an annotated function and keywords from a dictionary.
KEEPS_RULE_3 = [
    "import subprocess\nsubprocess.run(['nvidia-smi', '-L'], timeout=10)\n",
    "import subprocess\nsubprocess.check_output(args=['ls'], shell=False)\n",
    """
    import subprocess
    from typing import List

    def run(argv: List[str], timeout: float):
        return subprocess.run(argv, stdout=subprocess.PIPE, timeout=timeout)
    """,
    """
    import subprocess as sp

    def start(name):
        argv = ['engine', name]
        argv = list(argv)
        options = {'cwd': '/'}
        options['env'] = {}
        return sp.Popen(argv, **options)
    """,
    """
    import subprocess
    from typing import List, Optional

    def build_argv(name) -> List[str]:
        return ['engine', name]

    class Engine:
        def __init__(self, *, popen=subprocess.Popen):
            self._popen = popen
            self._child: Optional[subprocess.Popen] = None

        def start(self, name, run_as):
            argv = build_argv(name)
            options = dict(cwd='/', stdin=subprocess.DEVNULL)
            if run_as is not None:
                options.update(user=run_as[0], extra_groups=[])
            self._child = self._popen(argv, **options)
    """,
]

BREAKS_RULE_3 = [
    "import subprocess\nsubprocess.run('nvidia-smi -L', shell=True)\n",
    "import subprocess\nsubprocess.run(['nvidia-smi', '-L'], shell=True)\n",
    "import subprocess\nsubprocess.run(['ls'], shell=FLAG)\n",
    "import subprocess\nsubprocess.run('nvidia-smi')\n",
    "import subprocess\nsubprocess.run(f'ls {directory}')\n",
    "import subprocess\nsubprocess.run()\n",
    "import subprocess\nCOMMAND = ['ls']\nsubprocess.run(COMMAND)\n",
    "import subprocess\ndef run(argv):\n    subprocess.run(argv)\n",
    "import subprocess\ndef run(argv: str):\n    subprocess.run(argv)\n",
    """
    import subprocess

    def run(name):
        argv = ['engine', name]
        argv = ' '.join(argv)
        subprocess.run(argv)
    """,
    """
    import subprocess

    def run(parts):
        for argv in parts:
            subprocess.run(argv)
    """,
    "import subprocess\ndef run(options):\n"
    "    subprocess.run(['ls'], **options)\n",
    "import subprocess\nsubprocess.run(['ls'], **{'shell': True})\n",
    """
    import subprocess

    def run():
        options = dict(cwd='/', shell=True)
        subprocess.run(['ls'], **options)
    """,
    """
    import subprocess

    def run(flag):
        options = {}
        options['shell'] = flag
        subprocess.run(['ls'], **options)
    """,
    """
    import subprocess

    def run(extra):
        options = dict(cwd='/')
        options.update(extra)
        subprocess.run(['ls'], **options)
    """,
    "import subprocess\n"
    "subprocess.Popen(['ls'], -1, None, None, None, None, None, True, True)\n",
    "import subprocess\nsubprocess.Popen(*COMMAND)\n",
    "import subprocess\nsubprocess.getoutput('ls')\n",
    "from subprocess import check_output as output\noutput('ls', shell=True)\n",
    "from subprocess import *\nrun('ls')\n",
    "import subprocess\nstart = subprocess.Popen\nstart('ls', shell=True)\n",
    "import subprocess\nlaunch(subprocess.run)\n",
    "import subprocess\ngetattr(subprocess, 'run')('ls', shell=True)\n",
    "from llamacpp_runtime import gpu\n"
    "gpu.subprocess.run('ls', shell=True)\n",
    "import asyncio\nasyncio.create_subprocess_shell('ls')\n",
    "from asyncio import create_subprocess_exec as start\nstart('ls')\n",
    """
    import subprocess

    class Engine:
        def __init__(self, popen=subprocess.Popen):
            self._popen = popen

        def start(self, name):
            return self._popen('engine ' + name, shell=True)
    """,
    """
    import subprocess

    class Engine:
        def __init__(self, popen=subprocess.Popen):
            self._popen = popen

        def start(self, name):
            return launch(self._popen, name)
    """,
    """
    import subprocess

    def start(name, popen=subprocess.Popen):
        return launch(popen, name)
    """,
]


@pytest.mark.parametrize("source", KEEPS_RULE_3)
def test_rule_3_accepts_an_argument_list_without_a_shell(source):
    lines, problems = subprocess_rule(tree(source))

    assert problems == []
    assert len(lines) == 1


@pytest.mark.parametrize("source", BREAKS_RULE_3)
def test_rule_3_reports_a_call_it_cannot_accept(source):
    _, problems = subprocess_rule(tree(source))

    assert problems


def test_rule_3_reports_each_fault_of_a_call_with_its_line():
    _, problems = subprocess_rule(tree("""
        import subprocess

        def run(command, options):
            subprocess.run(command, shell=True, **options)
        """))

    assert problems == [
        "line 5: subprocess.run(...) passes shell",
        "line 5: subprocess.run(...) passes keywords this rule cannot read",
        "line 5: subprocess.run(...) does not pass an argument list",
    ]


@pytest.mark.parametrize("source", [
    "import sqlalchemy",
    "from sqlalchemy.orm import Session",
    "from dao.sqlite_db.sqlite_db_operations import SessionLocal",
    "from stream_ingest.models import DeviceSetting",
    "class Setting:\n    from stream_ingest import models\n",
])
def test_rule_4_reports_a_database_import_at_module_scope(source):
    assert module_scope_imports(tree(source), DATABASE_MODULES)


def test_rule_4_accepts_a_database_import_inside_a_method():
    assert module_scope_imports(tree("""
        import logging
        from llamacpp_runtime.constants import REASONING_SETTING_KEY

        class Setting:
            def _sessions(self):
                from dao.sqlite_db.sqlite_db_operations import SessionLocal
                return SessionLocal

            def _read_row(self, session):
                from stream_ingest.models import DeviceSetting
                return session.get(DeviceSetting, REASONING_SETTING_KEY)
        """), DATABASE_MODULES) == []


def test_rule_5_reports_syntax_that_python_3_10_does_not_have():
    assert python_3_10_error(
        "try:\n    pass\nexcept* ValueError:\n    pass\n") is not None
    assert python_3_10_error(
        "match level:\n    case 'off':\n        pass\n") is None
    assert python_3_10_error("level: str | None = None\n") is None


@pytest.mark.parametrize("source", [
    "import os\nos.chown(path, 1000, 1000)\n",
    "import os\nos.chmod(path, 0o700)\n",
    "import os\nos.lchown(path, 1000, 1000)\n",
    "import os\nos.chown(path, uid, gid, follow_symlinks=False)\n",
    "import os as system\nsystem.chmod(path, 0o700)\n",
    "from os import chown\n",
    "from os import chmod as set_mode\nset_mode(path, 0o700)\n",
    "from os import *\n",
    "import shutil\nshutil.chown(path, 'user')\n",
    "from shutil import chown\n",
    "from pathlib import Path\nPath(directory).chmod(0o700)\n",
    "import os\nset_owner = os.chown\n",
    "import os\ndef start(chown=os.chown):\n    pass\n",
    "import os\ngetattr(os, 'lchown')(path, 1000, 1000)\n",
    """
    import os

    class Engine:
        def prepare(self):
            os.makedirs(self.state_dir, mode=0o700, exist_ok=True)
            os.chmod(self.state_dir, 0o700)
    """,
])
def test_rule_6_reports_an_owner_or_a_mode_that_is_set_by_a_path(source):
    assert by_path_uses(tree(source))


@pytest.mark.parametrize("source", [
    "import os\nos.fchown(descriptor, 0, 0)\nos.fchmod(descriptor, 0o600)\n",
    "import os\nfchown = os.fchown\nfchmod = os.fchmod\n",
    "import os\ndef write(key, fchown=os.fchown):\n"
    "    fchown(descriptor, 71000, 71000)\n",
    "import os\nos.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent)\n"
    "os.mkdir(name, 0o755, dir_fd=parent)\n",
    "class Engine:\n    def start(self):\n"
    "        self._fchown(descriptor, 0, 0)\n",
    "'''No module calls os.chmod, os.chown or os.lchown.'''\n"
    "# os.chown(path, 0, 0)\n",
    "CALLS = ('chmod', 'chown', 'lchown')\n",
])
def test_rule_6_accepts_an_owner_and_a_mode_set_through_a_descriptor(source):
    assert by_path_uses(tree(source)) == []


def test_rule_6_reports_each_use_with_its_line():
    assert by_path_uses(tree("""
        import os
        from os import lchown

        def prepare(path):
            os.chmod(path, 0o700)
            getattr(os, 'chown')(path, 0, 0)
        """)) == [
        "line 3: imports lchown from os",
        "line 6: uses os.chmod",
        "line 7: reaches chown through getattr",
    ]


@pytest.mark.parametrize("source", [
    "RUN_AS_USER_VARIABLE = 'DDA_SYSTEM_USER_ID'\n",
    "import os\ngroup = os.environ.get('DDA_SYSTEM_GROUP_ID')\n",
    "# The engine runs as DDA_SYSTEM_USER_ID.\n",
    "'''The ids come from DDA_SYSTEM_USER_ID and DDA_SYSTEM_GROUP_ID.'''\n",
])
def test_rule_7_reports_the_variables_wherever_a_source_names_them(source):
    assert system_user_variables(source)


def test_rule_7_accepts_a_source_that_names_neither():
    assert system_user_variables(
        "ENGINE_UID = 71000\nENGINE_GID = 71000\n"
        "# The DDA system user is not the engine's user.\n"
        "ADMIN = 'DDA_ADMIN_USER_ID'\n") == []
