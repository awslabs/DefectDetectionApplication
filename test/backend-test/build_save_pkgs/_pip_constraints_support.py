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
"""Shared helpers for the tests of the pinned Python packages of the JetPack 6
backend image (``src/backend/Dockerfile.jp6``; README.md, section 4.8).

The lists in ``src/backend/pip_constraints/jp6`` reach pip through the
variable ``PIP_CONSTRAINT``, set on each pip command of the Dockerfile. This
module reads the Dockerfile as text, finds every command that installs a
Python package, and says which list the command names and which list the
rules ask for.

A command installs a Python package when it is

* a ``pip install``: a word ``pip``, ``pip3`` or a path that ends in one of
  them, or the words ``-m pip``, with the word ``install`` after it (so not
  ``pip uninstall``, ``pip check`` or ``pip --version``);
* a ``<python> get-pip.py`` (not the ``wget`` or the ``rm`` of that file);
* a script of the build context (``./<path>.sh``, also when ``bash``, ``sh``,
  ``env`` or the like runs it) whose own text holds one of the two above
  outside its comment lines. The script is read to decide, so a new script
  with a pip call is found without a change here. A script that such a script
  runs is not followed.

The text that a ``sh -c '<text>'`` or ``bash -c '<text>'`` runs is read as
commands too.

The rules (``required_list``, ``violations``):

* the Edge_MCP_Server venv's pip, under ``/opt/dda/mcp-venv/bin/``, installs
  from its own lock and must not carry the variable;
* a command that names ``python3.11`` names ``requirements-py311.txt``;
* any other command names ``py310-before-vllm.constraints`` when its ``RUN``
  stands before the ``RUN`` that installs ``${VLLM_SPEC}``, and
  ``requirements-py310.txt`` from that ``RUN`` on;
* the variable stands in front of the command itself, with the list's full
  path in the image. An ``ENV`` or ``ARG`` that sets it would reach every
  later pip command, the venv's included;
* every line is an instruction that this module reads. The body of a
  here-document is not, so a pip command there would go unseen.

Text only: no docker, no pip, no network. The shell text of a ``RUN`` is split
into commands with the quote-aware scanner of ``_save_support``, after the
instruction's lines are joined as Docker joins them.
"""
import json
import os
import re
from collections import namedtuple

from _save_support import REPO_ROOT, logical_lines, split_segments, tokenize

BACKEND = os.path.join(REPO_ROOT, "src", "backend")
DOCKERFILE_REL = os.path.join("src", "backend", "Dockerfile.jp6")
LISTS_REL = os.path.join("src", "backend", "pip_constraints", "jp6")
#: The record of the lists: the sha256 of each, one line for each, as
#: ``sha256sum`` writes it. It stands with the suite's other records and not
#: beside the lists, whose directory holds the lists and nothing else. It is
#: named after the directory and not after a list: a record named after
#: ``requirements-py310.txt`` would have ``requirements`` in its name and end
#: in ``.txt``, and GitHub's dependency graph reads the files of this
#: repository that are named so as pip manifests. A record's lines are not
#: packages.
LISTS_RECORD_REL = os.path.join(
    "test", "backend-test", "build_save_pkgs", "baselines",
    "src_backend_pip_constraints_jp6.sha256.txt",
)
CHECK_SCRIPT = "check_pip_constraints.py"

VARIABLE = "PIP_CONSTRAINT"
#: Where ``COPY pip_constraints/jp6 ./pip_constraints/jp6`` puts the lists: the
#: Dockerfile sets no WORKDIR, so ``./`` is ``/``.
IMAGE_LISTS = "/pip_constraints/jp6"
LIST_PY310 = "requirements-py310.txt"
LIST_PY311 = "requirements-py311.txt"
LIST_PY310_BEFORE_VLLM = "py310-before-vllm.constraints"

PY310, PY311, MCP_VENV = "Python 3.10", "Python 3.11", "the Edge_MCP_Server venv"
MCP_VENV_BIN = "/opt/dda/mcp-venv/bin/"
VLLM_SPEC = "${VLLM_SPEC}"

Instruction = namedtuple("Instruction", "lineno keyword body")
Command = namedtuple("Command", "assignments words")
PipStep = namedtuple(
    "PipStep", "run lineno text assignments words interpreter constraint installs_vllm"
)

KEYWORDS = frozenset(
    "ADD ARG CMD COPY ENTRYPOINT ENV EXPOSE FROM HEALTHCHECK LABEL MAINTAINER ONBUILD RUN "
    "SHELL STOPSIGNAL USER VOLUME WORKDIR".split()
)
_CONTINUED = re.compile(r"(?<!\\)\\[ \t]*$")
_RUN_FLAGS = re.compile(r"^(?:--[a-z-]+(?:=\S+)?\s+)+")
_ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
_RESERVED = frozenset(
    {"if", "then", "else", "elif", "fi", "while", "until", "do", "done", "!", "{", "}"}
)
_PIP = re.compile(r"^(?:.*/)?pip[0-9.]*$")
_PYTHON = re.compile(r"^(?:.*/)?python[0-9.]*$|^python\$\{")
_SHELLS = frozenset({"bash", "sh", "dash"})
_RUNNERS = _SHELLS | frozenset({"source", ".", "env", "exec", "command", "time", "nice", "sudo"})
_SHELL_TEXT_OPTION = re.compile(r"^-[A-Za-z]*c$")
_SCRIPT_INSTALLS = re.compile(
    r"(?:^|[\s;&|(/])pip[0-9.]*\s+(?:\S+\s+)*?install(?:\s|$)"
    r"|-m\s+pip\s+(?:\S+\s+)*?install(?:\s|$)"
    r"|get-pip\.py"
)
_NAME = r"[a-z0-9]+(?:-[a-z0-9]+)*"
_HEADER_NAMES = re.compile(r"#\s{2,}(%s(?:,\s*%s)*),?" % (_NAME, _NAME))


def read_dockerfile():
    with open(os.path.join(REPO_ROOT, DOCKERFILE_REL), encoding="utf-8") as handle:
        return handle.read()


def instructions(text):
    """The instructions of a Dockerfile, each with the number of its first
    line. A continued instruction is joined as Docker joins it: the backslash
    and the line end are removed, and comment lines and blank lines inside it
    are dropped. An ``ONBUILD`` instruction is given as the instruction it
    holds."""
    result = []
    start, parts = None, []
    for lineno, line in enumerate(text.split("\n"), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if start is None:
            start = lineno
        continued = _CONTINUED.search(line)
        parts.append(line[: continued.start()] if continued else line)
        if not continued:
            result.append(_instruction(start, parts))
            start, parts = None, []
    if parts:
        result.append(_instruction(start, parts))
    return result


def _instruction(lineno, parts):
    keyword, _, body = "".join(parts).strip().partition(" ")
    if keyword.upper() == "ONBUILD":
        keyword, _, body = body.strip().partition(" ")
    return Instruction(lineno, keyword.upper(), body.strip())


def _exec_form(body):
    if not body.startswith("["):
        return None
    try:
        words = json.loads(body)
    except ValueError:
        return None
    if isinstance(words, list) and words and all(isinstance(word, str) for word in words):
        return words
    return None


def run_shell_text(body):
    """The text of a ``RUN`` that Docker gives to ``/bin/sh -c``: the body
    without the instruction's own flags (``--mount=...``). None for the exec
    form (a JSON array), which no shell reads."""
    body = _RUN_FLAGS.sub("", body)
    return None if _exec_form(body) is not None else body


def _shell_text_argument(words):
    """The text that a ``sh -c '<text>'`` style command gives its shell, or None."""
    for index, word in enumerate(words):
        if os.path.basename(word) in _SHELLS:
            for position in range(index + 1, len(words) - 1):
                if _SHELL_TEXT_OPTION.match(words[position]):
                    return words[position + 1]
    return None


def run_commands(body):
    """The simple commands of a ``RUN``'s body. Each is a ``Command``: the
    variable assignments that stand in front of the command word, in their
    order, and the words from the command word on (quotes dropped)."""
    body = _RUN_FLAGS.sub("", body)
    words = _exec_form(body)
    if words is not None:
        commands = [Command([], words)]
    else:
        commands = []
        pieces = [tok for _, line in logical_lines(body) for tok in tokenize(line)]
        for segment in split_segments(pieces):
            assignments, index = [], 0
            while index < len(segment):
                tok = segment[index]
                if tok.op:  # a redirect in front of the command takes its target with it
                    index += 2
                    continue
                if not tok.quoted and tok.text in _RESERVED:
                    index += 1
                    continue
                match = _ASSIGNMENT.match(tok.text)
                if not match:
                    break
                assignments.append((match.group(1), match.group(2)))
                index += 1
            words = [tok.text for tok in segment[index:] if not tok.op]
            if words:
                commands.append(Command(assignments, words))
    for command in list(commands):
        nested = _shell_text_argument(command.words)
        if nested is not None and nested != body:
            commands.extend(run_commands(nested))
    return commands


def _is_pip_install(words):
    # Any word, not only the first: `python3 -m pip install`, `env A=b pip install`.
    return any(
        _PIP.match(word) and "install" in words[index + 1:] for index, word in enumerate(words)
    )


def _is_get_pip(words):
    return any(
        _PYTHON.match(word)
        and any(os.path.basename(later) == "get-pip.py" for later in words[index + 1:])
        for index, word in enumerate(words)
    )


def script_installs(path):
    """Whether a shell script holds a pip install, or a run of get-pip.py,
    outside its comment lines."""
    with open(path, encoding="utf-8", errors="replace") as handle:
        return any(
            _SCRIPT_INSTALLS.search(line) for line in handle if not line.lstrip().startswith("#")
        )


def _runs_installing_script(words, context):
    candidates = words[:1]
    if os.path.basename(words[0]) in _RUNNERS:
        candidates = words[1:]
    for word in candidates:
        path = os.path.join(context, re.sub(r"^(?:\./|/)+", "", word))
        if word.endswith(".sh") and os.path.isfile(path) and script_installs(path):
            return True
    return False


def _interpreter(command):
    if any(word.startswith(MCP_VENV_BIN) for word in command.words):
        return MCP_VENV
    texts = [value for name, value in command.assignments if name != VARIABLE] + command.words
    return PY311 if any("python3.11" in text for text in texts) else PY310


def pip_steps(text, context=BACKEND):
    """Every command of the Dockerfile ``text`` that installs a Python
    package, in the file's order. ``context`` is the build context in which a
    script that a command runs is looked up.

    ``run`` counts the ``RUN`` instructions from 1, ``lineno`` is the first
    line of the step's ``RUN``, ``assignments`` and ``words`` are the command
    as ``run_commands`` gives it and ``text`` is the two joined, and
    ``constraint`` is the value of the variable on the command or None."""
    steps = []
    run = 0
    for instruction in instructions(text):
        if instruction.keyword != "RUN":
            continue
        run += 1
        for command in run_commands(instruction.body):
            words = command.words
            pip_install = _is_pip_install(words)
            if not (pip_install or _is_get_pip(words) or _runs_installing_script(words, context)):
                continue
            written = ["%s=%s" % pair for pair in command.assignments] + words
            steps.append(
                PipStep(
                    run=run,
                    lineno=instruction.lineno,
                    text=" ".join(written),
                    assignments=command.assignments,
                    words=words,
                    interpreter=_interpreter(command),
                    constraint=dict(command.assignments).get(VARIABLE),
                    installs_vllm=pip_install and any(VLLM_SPEC in word for word in words),
                )
            )
    return steps


def vllm_run(steps):
    """The number of the ``RUN`` that installs ``${VLLM_SPEC}``, or None."""
    runs = [step.run for step in steps if step.installs_vllm]
    return min(runs) if runs else None


def required_list(step, first_vllm_run):
    """The list that a pip step must name, or None for the venv, which keeps
    its own lock."""
    if step.interpreter == MCP_VENV:
        return None
    if step.interpreter == PY311:
        return LIST_PY311
    return LIST_PY310_BEFORE_VLLM if step.run < first_vllm_run else LIST_PY310


def violations(text, context=BACKEND):
    """What in the Dockerfile ``text`` breaks the rules of this module's
    docstring: one sentence each, naming the line of the instruction and the
    command. Empty when every pip step installs under its list."""
    found = []
    for instruction in instructions(text):
        if instruction.keyword not in KEYWORDS:
            found.append(
                "line %d: `%s %s` is not an instruction that this test reads (the body of a "
                "here-document?). A pip command there would go unseen: write the commands on "
                "the RUN line" % (instruction.lineno, instruction.keyword, instruction.body[:60])
            )
        if instruction.keyword in ("ENV", "ARG") and re.search(
            r"(?:^|\s)%s(?:[=\s]|$)" % VARIABLE, instruction.body
        ):
            found.append(
                "line %d: `%s %s` sets %s for every later pip command, the Edge_MCP_Server "
                "venv's included, which installs from its own lock: name the list in front "
                "of each pip command instead"
                % (instruction.lineno, instruction.keyword, instruction.body, VARIABLE)
            )
    steps = pip_steps(text, context)
    first_vllm_run = vllm_run(steps)
    if first_vllm_run is None:
        found.append(
            "no RUN installs %s with pip: the rule that says which list a Python 3.10 pip "
            "command names starts from that RUN" % VLLM_SPEC
        )
        return found
    for step in steps:
        want = required_list(step, first_vllm_run)
        where = "line %d: `%s`" % (step.lineno, step.text)
        if want is None:
            if step.constraint is not None:
                found.append(
                    "%s is the Edge_MCP_Server venv's install, which keeps its own lock: take "
                    "%s off the command" % (where, VARIABLE)
                )
        elif step.constraint is None:
            found.append(
                "%s installs for %s and names no list: put %s=%s/%s in front of the command"
                % (where, step.interpreter, VARIABLE, IMAGE_LISTS, want)
            )
        elif step.constraint != "%s/%s" % (IMAGE_LISTS, want):
            stage = ""
            if step.interpreter == PY310:
                stage = (
                    " before the vLLM layer"
                    if want == LIST_PY310_BEFORE_VLLM
                    else " from the vLLM layer on"
                )
            found.append(
                "%s names %s, but a pip command for %s%s takes %s/%s"
                % (where, step.constraint, step.interpreter, stage, IMAGE_LISTS, want)
            )
    return found


def check_commands(text):
    """The commands of the Dockerfile ``text`` that run the check script:
    ``[(run, lineno, interpreter word, [lists it is given])]``."""
    found = []
    run = 0
    for instruction in instructions(text):
        if instruction.keyword != "RUN":
            continue
        run += 1
        for command in run_commands(instruction.body):
            words = command.words
            if any(os.path.basename(word) == CHECK_SCRIPT for word in words[1:]):
                lists = [word for word in words[1:] if word.startswith(IMAGE_LISTS + "/")]
                found.append((run, instruction.lineno, words[0], lists))
    return found


def list_lines(name):
    """The lines of the list ``name`` that are neither blank nor comments."""
    with open(os.path.join(REPO_ROOT, LISTS_REL, name), encoding="utf-8") as handle:
        return [
            line for line in handle.read().splitlines() if line.strip() and not line.startswith("#")
        ]


def header_names(name):
    """The package names that the header of the list ``name`` gives on comment
    lines of their own, indented and separated by commas (``#   one, two,``),
    in the header's order. The header is the comment lines before the first
    line that is not a comment. ``py310-before-vllm.constraints`` names this
    way the packages that it holds at another version than
    ``requirements-py310.txt``."""
    names = []
    with open(os.path.join(REPO_ROOT, LISTS_REL, name), encoding="utf-8") as handle:
        for line in handle.read().splitlines():
            if not line.startswith("#"):
                break
            match = _HEADER_NAMES.fullmatch(line)
            if match:
                names.extend(part.strip() for part in match.group(1).split(","))
    return names
