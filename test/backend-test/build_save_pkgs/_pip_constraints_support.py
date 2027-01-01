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
"""Shared helpers for the tests of the pinned Python packages of the
LocalServer backend images (``src/backend/Dockerfile.jp6`` and the
Dockerfiles of ``VARIANTS``; README.md, section 4.8).

The lists in ``src/backend/pip_constraints/<image>`` reach pip through the
variable ``PIP_CONSTRAINT``, set on each pip command of the image's
Dockerfile. This module reads a Dockerfile as text, finds every command that
installs a Python package, and says which list the command names and which
list the rules ask for.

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

The rules for the JetPack 6 image, which has two interpreters
(``required_list``, ``violations``; a name of this module that names no image
means that one):

* the Edge_MCP_Server venv's pip, under ``/opt/dda/mcp-venv/bin/``, installs
  from its own lock and must not carry the variable;
* a command of the Rainier-VL engine's venv, under
  ``/opt/dda/rainier/venv/bin/``, names
  ``requirements-rainier-engine-py310.txt``, the list of what that venv
  holds, and no other, wherever its ``RUN`` stands. The venv installs from
  hash locks of its own, and the list holds it to their versions
  (``test_rainier_engine_locks.py``);
* a command that names ``python3.11`` names ``requirements-py311.txt``;
* any other command names ``py310-before-vllm.constraints`` when its ``RUN``
  stands before the ``RUN`` that installs ``${VLLM_SPEC}``, and
  ``requirements-py310.txt`` from that ``RUN`` on;
* the variable stands in front of the command itself, with the list's full
  path in the image. An ``ENV`` or ``ARG`` that sets it would reach every
  later pip command, the Edge_MCP_Server venv's included;
* every line is an instruction that this module reads. The body of a
  here-document is not, so a pip command there would go unseen.

The rules for an image with one interpreter (``VARIANTS``,
``required_list_of``, ``violations_of``). A ``Variant`` describes such an
image: its Dockerfile, the directory of its lists, where the Dockerfile puts
them in the image, their record, and which list a command names:

* the Edge_MCP_Server venv's pip names none, as above;
* in an image that holds the Rainier-VL engine's venv (``rainier_venv``: the
  JetPack 7 image) a command of that venv, under
  ``/opt/dda/rainier/venv/bin/``, names the list of what the venv holds and
  no other, wherever its ``RUN`` stands, as above. That list says what a
  finished environment holds, as ``final`` says what the finished image
  holds, and no later step replaces a version of it;
* in an image with one list (``final``) every other command names it;
* in an image whose vLLM layer is built by a script (``vllm_script``) a
  command names ``before_vllm`` when its ``RUN`` stands before the ``RUN``
  that runs the script, ``vllm_layer`` in that ``RUN``, and ``final`` after
  it. ``final`` says what the finished image holds. The version of a wheel
  that such a build compiles holds the day of the build, so the lists name
  it without its local label and the check is given ``--day-not-compared``
  for it (``day_not_compared``);
* the variable stands in front of the command, no ``ENV`` or ``ARG`` sets it,
  and every line is an instruction that this module reads, as above;
* no step of a build changes a list, with one exception. A Dockerfile that
  also builds an image which the lists do not describe (``only_where``:
  ``src/backend/Dockerfile`` builds the amd64 image and the generic arm64
  component) empties its copy of the lists in a build that they do not
  describe, in the ``RUN`` after their ``COPY`` and before the first pip
  step, so that pip holds no version there, and runs the check only in a
  build that they describe. ``apt_snapshot/use_apt_snapshot.sh`` with the
  word ``applies`` says which build that is, from the image's snapshots file
  (``other_build_problems``).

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
#: What the virtual environment of the Rainier-VL engine holds.
LIST_RAINIER_ENGINE_PY310 = "requirements-rainier-engine-py310.txt"

PY310, PY311, MCP_VENV = "Python 3.10", "Python 3.11", "the Edge_MCP_Server venv"
MCP_VENV_BIN = "/opt/dda/mcp-venv/bin/"
#: The virtual environment of the Rainier-VL engine: an interpreter of its
#: own, whose pip commands name the list of that environment.
RAINIER_VENV = "the Rainier-VL engine's venv"
RAINIER_VENV_BIN = "/opt/dda/rainier/venv/bin/"
VLLM_SPEC = "${VLLM_SPEC}"

Variant = namedtuple(
    "Variant",
    "name dockerfile_rel lists_rel image_lists record_rel final before_vllm vllm_layer "
    "vllm_script day_not_compared only_where rainier_venv",
)
#: The option of ``check_pip_constraints.py`` for a package that the image
#: build compiles, and the letters that stand for the day in its value.
DAY_OPTION = "--day-not-compared"
DAY = "YYYYMMDD"


def _variant(name, dockerfile, final, before_vllm=None, vllm_layer=None, vllm_script=None,
             day_not_compared=(), only_where=None, rainier_venv=None):
    return Variant(
        name=name,
        dockerfile_rel=os.path.join("src", "backend", dockerfile),
        lists_rel=os.path.join("src", "backend", "pip_constraints", name),
        # No Dockerfile sets a WORKDIR, so `COPY pip_constraints/<name>
        # ./pip_constraints/<name>` puts the lists here.
        image_lists="/pip_constraints/%s" % name,
        # Named after the directory, as the record of the JetPack 6 lists is.
        record_rel=os.path.join(
            "test", "backend-test", "build_save_pkgs", "baselines",
            "src_backend_pip_constraints_%s.sha256.txt" % name),
        final=final,
        before_vllm=before_vllm,
        vllm_layer=vllm_layer,
        vllm_script=vllm_script,
        # The packages that the image build compiles from a source tree it
        # has changed: their version holds the day of the build, the lists
        # name the part before the `+`, and the check is given the option.
        day_not_compared=tuple(day_not_compared),
        # For a Dockerfile that also builds an image which the lists do not
        # describe: the snapshots file, by its path in the image, that says
        # which build the lists are for. None when the Dockerfile builds one
        # image.
        only_where=only_where,
        # The list of what the virtual environment of the Rainier-VL engine
        # holds, which every pip command of that environment names. None for
        # an image without that environment. It is a field of its own and
        # not one of the lists above: it says what a finished environment
        # holds, as `final` does for the image, and no step replaces a
        # version of it.
        rainier_venv=rainier_venv,
    )


#: The images with one interpreter, by the name of their directory of lists.
#: The JetPack 6 image is not among them: it has two interpreters and the
#: rules of ``required_list``.
VARIANTS = {
    variant.name: variant
    for variant in (
        _variant("jp5", "Dockerfile.jp5", LIST_PY311),
        _variant(
            "jp7", "Dockerfile.jp7", LIST_PY311,
            before_vllm="py311-before-vllm.constraints",
            vllm_layer="py311-vllm-layer.constraints",
            vllm_script="install_vllm_gpu.sh",
            day_not_compared=("vllm",),
            rainier_venv="requirements-rainier-engine-py312.txt",
        ),
        # src/backend/Dockerfile also builds the generic arm64 component,
        # whose installs hold no version.
        _variant(
            "amd64", "Dockerfile", LIST_PY311,
            only_where="/apt_snapshot/amd64/snapshots",
        ),
        _variant("amd64nvidia", "Dockerfile.x86_64_nvidia", LIST_PY311),
    )
}

#: The script that says, with the word ``applies``, whether an image is the
#: one that a snapshots file is for.
APPLIES_SCRIPT = "/apt_snapshot/use_apt_snapshot.sh"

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


def read_dockerfile(rel=DOCKERFILE_REL):
    with open(os.path.join(REPO_ROOT, rel), encoding="utf-8") as handle:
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
    if any(word.startswith(RAINIER_VENV_BIN) for word in command.words):
        return RAINIER_VENV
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
    """The list that a pip step must name, or None for the Edge_MCP_Server
    venv, which keeps its own lock."""
    if step.interpreter == MCP_VENV:
        return None
    if step.interpreter == RAINIER_VENV:
        return LIST_RAINIER_ENGINE_PY310
    if step.interpreter == PY311:
        return LIST_PY311
    return LIST_PY310_BEFORE_VLLM if step.run < first_vllm_run else LIST_PY310


def _unread_or_set_for_every_step(text):
    """The violations that no pip step is needed for: a line that this module
    does not read as an instruction, and an ``ENV`` or ``ARG`` that sets the
    variable."""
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
    return found


def violations(text, context=BACKEND):
    """What in the Dockerfile ``text`` breaks the rules of this module's
    docstring: one sentence each, naming the line of the instruction and the
    command. Empty when every pip step installs under its list."""
    found = _unread_or_set_for_every_step(text)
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


def lists_of(variant):
    """The names of the variant's lists, in the order in which its Dockerfile
    uses them first: the lists of the image's interpreter, and then the list
    of the Rainier-VL engine's venv where the image holds one."""
    return tuple(
        name
        for name in (
            variant.before_vllm, variant.vllm_layer, variant.final, variant.rainier_venv)
        if name)


def vllm_layer_run(variant, steps):
    """The number of the ``RUN`` that runs the variant's vLLM build script, or
    None: the variant has no such script, or no ``RUN`` runs it."""
    runs = [
        step.run
        for step in steps
        if variant.vllm_script
        and any(os.path.basename(word) == variant.vllm_script for word in step.words)
    ]
    return min(runs) if runs else None


def required_list_of(variant, step, layer_run):
    """The list that a pip step of the variant's Dockerfile must name, and the
    words that say where the step stands: ``(name, words)``. The name is None
    for the Edge_MCP_Server venv, which keeps its own lock."""
    if step.interpreter == MCP_VENV:
        return None, ""
    if step.interpreter == RAINIER_VENV and variant.rainier_venv:
        return variant.rainier_venv, " for %s" % RAINIER_VENV
    if variant.vllm_script is None:
        return variant.final, ""
    if step.run < layer_run:
        return variant.before_vllm, " before the vLLM layer"
    if step.run == layer_run:
        return variant.vllm_layer, " of the vLLM layer"
    return variant.final, " after the vLLM layer"


def violations_of(variant, text, context=BACKEND):
    """What in ``text``, a Dockerfile of ``variant``, breaks the rules for an
    image with one interpreter: one sentence each, naming the line of the
    instruction and the command. Empty when every pip step installs under
    its list."""
    found = _unread_or_set_for_every_step(text)
    steps = pip_steps(text, context)
    layer_run = vllm_layer_run(variant, steps)
    if variant.vllm_script is not None and layer_run is None:
        found.append(
            "no RUN runs %s: the rule that says which list a pip command names starts from "
            "that RUN" % variant.vllm_script
        )
        return found
    for step in steps:
        want, stage = required_list_of(variant, step, layer_run)
        where = "line %d: `%s`" % (step.lineno, step.text)
        if want is None:
            if step.constraint is not None:
                found.append(
                    "%s is the Edge_MCP_Server venv's install, which keeps its own lock: take "
                    "%s off the command" % (where, VARIABLE)
                )
        elif step.constraint is None:
            found.append(
                "%s installs a Python package%s and names no list: put %s=%s/%s in front of "
                "the command" % (where, stage, VARIABLE, variant.image_lists, want)
            )
        elif step.constraint != "%s/%s" % (variant.image_lists, want):
            found.append(
                "%s names %s, but a pip command%s takes %s/%s"
                % (where, step.constraint, stage, variant.image_lists, want)
            )
    return found


def applies_command(variant):
    """The command that exits with 0 in a build that the variant's lists
    describe, and with 1 in any other."""
    return "sh %s %s applies" % (APPLIES_SCRIPT, variant.only_where)


def steps_that_name_the_lists(text):
    """The ``RUN`` instructions of the Dockerfile ``text`` that name a
    directory of lists other than as the value of the variable or as the list
    that the check script is given: ``[(lineno, the body on one line)]``.
    Only such a step can change a list in the image."""
    found = []
    for instruction in instructions(text):
        if instruction.keyword != "RUN":
            continue
        body = " ".join(instruction.body.split())
        rest = re.sub(r"%s=\S+" % VARIABLE, "", body)
        rest = re.sub(r"%s \S+" % re.escape(CHECK_SCRIPT), "", rest)
        if "pip_constraints/" in rest:
            found.append((instruction.lineno, body))
    return found


def other_build_problems(variant, text, context=BACKEND):
    """What in ``text``, a Dockerfile of ``variant``, breaks the rule for the
    builds that the lists do not describe: one sentence each. Empty when no
    step changes a list but the one that empties the lists in such a build,
    and when the check runs only in a build that the lists describe."""
    found = []
    naming = steps_that_name_the_lists(text)
    if variant.only_where is None:
        for lineno, body in naming:
            found.append(
                "line %d: `%s` names the lists outside a pip command and the check. No step of "
                "this image's build changes a list: the lists say what the image holds"
                % (lineno, body))
        return found
    applies = applies_command(variant)
    emptying = 'if ! %s; then for list in %s/*; do : > "$list"; done;' % (
        applies, variant.image_lists)
    wanted = [
        lineno for lineno, body in naming if body.startswith(emptying) and body.endswith("; fi")]
    for lineno, body in naming:
        if lineno not in wanted:
            found.append(
                "line %d: `%s` names the lists outside a pip command and the check, and is not "
                "the step that empties them in a build that they do not describe (`%s ... fi`)"
                % (lineno, body, emptying))
    copies = [
        instruction.lineno
        for instruction in instructions(text)
        if instruction.keyword == "COPY"
        and instruction.body.split() == [
            "pip_constraints/%s" % variant.name, "./pip_constraints/%s" % variant.name]
    ]
    steps = pip_steps(text, context)
    first = min(step.lineno for step in steps) if steps else None
    if len(wanted) != 1:
        found.append(
            "%d RUN instructions empty the lists in a build that they do not describe, not one "
            "(`RUN %s ... fi`). %s also builds an image that the lists do not describe: without "
            "that step pip would hold its packages to the versions of another image"
            % (len(wanted), emptying, variant.dockerfile_rel))
    elif len(copies) != 1 or first is None or not copies[0] < wanted[0] < first:
        found.append(
            "line %d: the step that empties the lists in a build that they do not describe "
            "stands after the COPY of the lists (line %s) and before the first pip step (line "
            "%s), so that no pip step of such a build reads a list" % (
                wanted[0], copies[0] if len(copies) == 1 else "?", first))
    for _, lineno, words in check_command_words(text):
        body = " ".join([i for i in instructions(text) if i.lineno == lineno][0].body.split())
        guarded = 'if %s; then %s || rc=1; else echo "check_pip_constraints: skipped' % (
            applies, " ".join(words))
        if guarded not in body:
            found.append(
                "line %d: the check runs only in a build that the lists describe, and any other "
                "build says that it skips it (`%s ...`): in another build the lists are empty, "
                "and the check would report every package" % (lineno, guarded))
    return found


def check_command_words(text):
    """The commands of the Dockerfile ``text`` that run the check script:
    ``[(run, lineno, [the command's words, from the interpreter on])]``."""
    found = []
    run = 0
    for instruction in instructions(text):
        if instruction.keyword != "RUN":
            continue
        run += 1
        for command in run_commands(instruction.body):
            words = command.words
            if any(os.path.basename(word) == CHECK_SCRIPT for word in words[1:]):
                found.append((run, instruction.lineno, words))
    return found


def check_commands(text, image_lists=IMAGE_LISTS):
    """The commands of the Dockerfile ``text`` that run the check script:
    ``[(run, lineno, interpreter word, [lists it is given])]``. A list is a
    word that names a file of ``image_lists``."""
    return [
        (run, lineno, words[0], [word for word in words[1:] if word.startswith(image_lists + "/")])
        for run, lineno, words in check_command_words(text)
    ]


def list_lines(name, lists_rel=LISTS_REL):
    """The lines of the list ``name`` that are neither blank nor comments."""
    with open(os.path.join(REPO_ROOT, lists_rel, name), encoding="utf-8") as handle:
        return [
            line for line in handle.read().splitlines() if line.strip() and not line.startswith("#")
        ]


def header_names(name, lists_rel=LISTS_REL):
    """The package names that the header of the list ``name`` gives on comment
    lines of their own, indented and separated by commas (``#   one, two,``),
    in the header's order. The header is the comment lines before the first
    line that is not a comment. ``py310-before-vllm.constraints`` names this
    way the packages that it holds at another version than
    ``requirements-py310.txt``."""
    names = []
    with open(os.path.join(REPO_ROOT, lists_rel, name), encoding="utf-8") as handle:
        for line in handle.read().splitlines():
            if not line.startswith("#"):
                break
            match = _HEADER_NAMES.fullmatch(line)
            if match:
                names.extend(part.strip() for part in match.group(1).split(","))
    return names
