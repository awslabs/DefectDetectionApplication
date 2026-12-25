"""Whether the device can render a text template of an output node.

Four output nodes render a text template over a run's values on the
device: ``mqtt_publish`` (``payload_template`` with ``payload_format``
text), ``s3_upload`` (``destination``), ``opcua_write`` and
``modbus_write`` (``value_template``). The device does it with
``render_template`` (``src/backend/workflow_engine/output_bindings.py``),
which replaces the dotted placeholders and then formats the template
with ``str.format``. Some templates fail there whatever the run's values
are, so their node can never send. :func:`text_template_problem` finds
them from the template's text, for the validator.

The rule: a template has a problem when no run values exist with which
``render_template`` returns. Run values are JSON data under names: text,
numbers, booleans, null, lists and objects.

The function follows ``render_template`` step by step and takes the run
values that suit the template best:

1. A template that is exactly one placeholder renders.
2. A template that ``str.format`` cannot read fails for its own text.
3. A dotted placeholder that ``str.format`` does not read as a field of
   its own (between doubled braces, inside another placeholder) is
   refused by the device when it names a run value. So it is taken to
   name none, and it stays in the template as its own text.
4. A placeholder in the format specification of another one is refused
   when its first key is a run value. So that key is taken to be none,
   which ``inference_json`` cannot be: every run has it.
5. Each field that ``str.format`` then reads is evaluated with Python's
   own formatter, as ``str.format`` does it: for no run value of the
   field's name (the device then formats the text ``{name}``), and for
   a value of every JSON kind that the field's own indexes allow. All
   fields of one name must render with one value. A field that fails
   for all of them fails on the device for every run.

Two things to know about the answer:

- A key that holds a brace is taken for the key of no run value.
  ``str.format`` reads the text in brackets as a key, braces and all,
  so ``{items[{width}]}`` renders when the run value ``items`` is an
  object with the key ``{width}``. A run value can have such a key: a
  trigger's JSON payload can carry any key. The template is reported
  all the same, because what its author meant, the value of one
  placeholder as the index of another, never renders.
- A format specification is judged by the Python that runs this module.
  The device's Python may be another version: 3.10, on JetPack 6, does
  not know the ``z`` option of 3.11. Such a template is not reported.

``render_template`` is not imported here: the device's module is not
part of this package, and the Portal does not hold it. The two are held
together by a test of the device suite, which renders templates with
the device's function and compares
(``test/backend-test/workflow_engine/
test_text_template_rule_matches_device.py``). :func:`rendering_values`
is for that test: the run values with which the device renders a
template that has no problem.
"""

from __future__ import annotations

import re
import string
import sys
from _string import formatter_field_name_split
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from .anomaly_invocation import resolve_field_path

#: The kinds of problem, by what the author has to change.
#:
#: - ``not_a_format_string``: ``str.format`` cannot read the template,
#:   for example because of a single brace that is meant as text.
#: - ``between_doubled_braces``: a dotted placeholder stands between
#:   doubled braces, ``{{llm.<id>.generated_text}}``.
#: - ``inside_another_placeholder``: a placeholder stands inside another
#:   one, ``{count:{width}}``.
#: - ``json_object_in_single_braces``: the template is a JSON object
#:   whose own braces are single, so they are read as a placeholder.
#: - ``no_value_fits``: a placeholder that no run value can fill, such
#:   as ``{}``, ``{0}`` beside other text, or ``{count!x}``.
KIND_NOT_A_FORMAT_STRING = "not_a_format_string"
KIND_BETWEEN_DOUBLED_BRACES = "between_doubled_braces"
KIND_INSIDE_ANOTHER_PLACEHOLDER = "inside_another_placeholder"
KIND_JSON_OBJECT_IN_SINGLE_BRACES = "json_object_in_single_braces"
KIND_NO_VALUE_FITS = "no_value_fits"

#: ``render_template`` reads a template that is exactly ``{name}`` as
#: that run value, and a dotted placeholder segment by segment. The two
#: expressions are the device's (``_SINGLE_PLACEHOLDER``,
#: ``_DOTTED_PLACEHOLDER``).
_SINGLE_PLACEHOLDER = re.compile(r"^\{(\w+)\}$")
_DOTTED_PLACEHOLDER = re.compile(
    r"\{([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+)\}")

#: The error of ``str.format_map`` for ``{}`` and ``{0}``.
_POSITIONAL = "Format string contains positional fields"

#: The end of a format error: "... for object of type 'str'".
_FOR_A_KIND_OF_VALUE = re.compile(r" for object of type '[^']*'$")

#: A placeholder written inside the index of another one, ``{a[{b}]}``.
_PLACEHOLDER_IN_A_KEY = re.compile(r"\{[^{}]+\}")

#: The run value that ``render_template`` always adds.
_ALWAYS_A_RUN_VALUE = "inference_json"

#: Width and precision of a format specification are cut to this before
#: a format call, so that a template cannot make the validator build a
#: large text. A specification is valid or not whatever the two numbers
#: are, up to the two limits that ``str.format`` itself refuses.
_MAX_PAD = 64
_INT_MAX = 2 ** 31 - 1

#: A field is not judged, and its template not reported, when it indexes
#: beyond this position or is nested deeper than this: the value that
#: would prove it renders is not built.
_MAX_INDEX = 1024
_MAX_STEPS = 32

_FORMATTER = string.Formatter()


@dataclass(frozen=True)
class TextTemplateProblem:
    """Why a text template renders for no run values.

    ``kind`` is one of the ``KIND_*`` constants. ``placeholder`` is the
    text at fault as the template holds it (empty for
    ``not_a_format_string``). ``detail`` is the error that the device
    raises, where one error says it. ``message`` says what is wrong and
    what to write instead.
    """

    kind: str
    placeholder: str
    detail: str
    message: str


class _NotJudged(Exception):
    """The template holds a field that this module does not judge."""


class _Field:
    """One replacement field that ``str.format`` reads once the dotted
    placeholders are their own text."""

    __slots__ = ("text", "first", "steps", "conversion", "spec",
                 "refused_if_resolves", "nested", "error")

    def __init__(self, text: str) -> None:
        #: The field as the template holds it, for the message.
        self.text = text
        #: The name that is looked up in the run values.
        self.first: Any = ""
        #: The attribute and index steps after it: ``(is_attribute, key)``.
        self.steps: List[Tuple[bool, Any]] = []
        self.conversion: Optional[str] = None
        #: The format specification, with the fields in it filled in.
        self.spec = ""
        #: The dotted name that must not resolve (between doubled braces).
        self.refused_if_resolves: Optional[str] = None
        #: The first placeholder that stands inside this one, if any.
        self.nested: Optional[str] = None
        #: Why the field fails whatever the value is, if it does.
        self.error: Optional[str] = None


class _Need:
    """What the fields ask of one value: a run value, or an item of one."""

    __slots__ = ("uses", "items")

    def __init__(self) -> None:
        #: ``(steps, conversion, spec)`` of the fields that read this value.
        self.uses: List[Tuple[List[Tuple[bool, Any]], Optional[str], str]] = []
        #: Index or key -> what is asked of that item.
        self.items: Dict[Any, "_Need"] = {}


def text_template_problem(template: Any) -> Optional[TextTemplateProblem]:
    """The problem of a text template that the device can render for no
    run values, or ``None``.

    ``None`` for a value that is not text (``render_template`` returns
    it as it is) and for a template that some run values render. Never
    raises.
    """
    return _judge(template)[0]


def rendering_values(template: Any) -> Optional[Dict[str, Any]]:
    """Run values with which the device renders ``template``.

    ``None`` when the template has a problem, and when it holds a field
    that this module does not judge. For the test that compares this
    module with the device's ``render_template``.
    """
    return _judge(template)[1]


def _judge(
    template: Any,
) -> Tuple[Optional[TextTemplateProblem], Optional[Dict[str, Any]]]:
    if not isinstance(template, str):
        return None, {}
    match = _SINGLE_PLACEHOLDER.match(template)
    if match:
        return None, {match.group(1): "x"}
    if _DOTTED_PLACEHOLDER.fullmatch(template):
        return None, {}
    try:
        for _ in _FORMATTER.parse(template):
            pass
    except ValueError as error:
        return _problem(KIND_NOT_A_FORMAT_STRING, "", str(error)), None
    try:
        fields, absent = _fields(template)
        asked: Dict[Any, List[_Field]] = {}
        for field in fields:
            asked.setdefault(field.first, []).append(field)
        values: Dict[str, Any] = {}
        for first, of_name in asked.items():
            found, value = _run_value(first, of_name, first in absent)
            if not found:
                return _blame(fields, first, first in absent), None
            if value is not _ABSENT:
                values[first] = value
        return None, values
    except _NotJudged:
        return None, None
    except Exception:  # noqa: BLE001 - the validator never fails on a template
        return None, None


# --------------------------------------------------------------------------
# The fields of a template
# --------------------------------------------------------------------------

def _field_spans(template: str) -> List[Tuple[int, int]]:
    """Where the replacement fields of a format string start and end.

    ``string.Formatter().parse`` gives the fields without their places.
    This reads the same grammar for a text that the parser has accepted,
    so it has no error cases.
    """
    spans = []
    position, end = 0, len(template)
    while position < end:
        char = template[position]
        if char not in "{}":
            position += 1
        elif template[position + 1] == char:
            position += 2
        else:
            start = position
            position += 1
            while template[position] not in "}!:":
                if template[position] == "[":
                    position = template.index("]", position)
                position += 1
            if template[position] == "!":
                position += 2
            if template[position] == ":":
                depth = 1
                while depth:
                    position += 1
                    if template[position] == "{":
                        depth += 1
                    elif template[position] == "}":
                        depth -= 1
            position += 1
            spans.append((start, position))
    return spans


def _as_text(placeholder: "re.Match") -> str:
    """A dotted placeholder as its own text, which is what the device
    puts in for one that names no run value."""
    return "{{" + placeholder.group(1) + "}}"


def _fields(template: str) -> Tuple[List[_Field], Set[str]]:
    """The fields that ``str.format`` reads when no dotted placeholder
    names a run value, and the names that must not be run values."""
    spans = _field_spans(template)
    starts = {start for start, _ in spans}
    fields: List[Tuple[int, _Field]] = []
    absent: Set[str] = set()

    span_index = 0
    for placeholder in _DOTTED_PLACEHOLDER.finditer(template):
        if placeholder.start() in starts:
            continue  # a field of its own: the value, or its own text
        while span_index < len(spans) and \
                spans[span_index][1] <= placeholder.start():
            span_index += 1
        if span_index < len(spans) and \
                spans[span_index][0] < placeholder.start():
            continue  # inside another field: read with that field below
        # Between doubled braces. As its own text it stands in three
        # braces, and str.format reads the name as a field.
        field = _Field(placeholder.group(0))
        field.refused_if_resolves = placeholder.group(1)
        _read_name(field, placeholder.group(1))
        fields.append((placeholder.start(), field))

    for start, end in spans:
        text = template[start:end]
        if _DOTTED_PLACEHOLDER.fullmatch(text):
            continue
        field = _Field(text)
        inside = _DOTTED_PLACEHOLDER.search(text, 1)
        if inside:
            field.nested = inside.group(0)
        (_, name, spec, conversion), = _FORMATTER.parse(
            "{" + _DOTTED_PLACEHOLDER.sub(_as_text, text[1:-1]) + "}")
        field.conversion = conversion
        _read_name(field, name)
        if field.error is None:
            _read_spec(field, spec, absent)
        fields.append((start, field))

    fields.sort(key=lambda item: item[0])
    return [field for _, field in fields], absent


def _read_name(field: _Field, name: str) -> None:
    try:
        first, rest = formatter_field_name_split(name)
        field.steps = list(rest)
    except ValueError as error:
        field.error = str(error)
        return
    if len(field.steps) > _MAX_STEPS:
        raise _NotJudged()
    field.first = first
    if first == "" or isinstance(first, int):
        field.error = _POSITIONAL
    for is_attribute, key in field.steps:
        if not is_attribute and isinstance(key, str) and \
                ("{" in key or "}" in key):
            # A key with a brace in it is taken for the key of no run
            # value, though a run value can have one (module docstring).
            field.error = (
                "a key that holds a brace is taken for the key of no run "
                "value")
            inside = _PLACEHOLDER_IN_A_KEY.search(key)
            if field.nested is None and inside:
                field.nested = inside.group(0)


def _read_spec(field: _Field, spec: str, absent: Set[str]) -> None:
    """Fill in the fields of a format specification, as ``str.format``
    does before it applies the specification. Their first keys are no
    run values (the device refuses the template when one is), so each
    stands for its own text."""
    if "{" not in spec:
        field.spec = _bounded(spec)
        return
    parts = []
    try:
        for literal, name, inner_spec, conversion in _FORMATTER.parse(spec):
            parts.append(literal)
            if name is None:
                continue
            if field.nested is None:
                field.nested = "{" + name + "}"
            first, rest = formatter_field_name_split(name)
            steps = list(rest)
            if first == "" or isinstance(first, int):
                raise ValueError(_POSITIONAL)
            if "{" in inner_spec:
                raise ValueError("Max string recursion exceeded")
            if first == _ALWAYS_A_RUN_VALUE:
                raise ValueError(
                    "{0} is a value of every run".format(_ALWAYS_A_RUN_VALUE))
            if len(steps) > _MAX_STEPS:
                raise _NotJudged()
            absent.add(first)
            value = _walk("{" + first + "}", steps)
            value = _FORMATTER.convert_field(value, conversion)
            parts.append(format(value, _bounded(inner_spec)))
    except _NotJudged:
        raise
    except Exception as error:  # noqa: BLE001 - any error fails the field
        field.error = str(error) or type(error).__name__
        return
    field.spec = _bounded("".join(parts))


def _bounded(spec: str) -> str:
    """``spec`` with its width and its precision cut to ``_MAX_PAD``.

    Follows the order in which ``str.format`` reads a specification:
    fill and alignment, sign, ``z``, ``#``, ``0``, width, grouping,
    precision, type. A number that ``str.format`` refuses for its size
    is left as it is, so that it is still refused.
    """
    end = len(spec)
    position = 0
    fill = end >= 2 and spec[1] in "<>=^"
    if fill:
        position = 2
    elif end >= 1 and spec[0] in "<>=^":
        position = 1
    if position < end and spec[position] in "+- ":
        position += 1
    if position < end and spec[position] == "z":
        position += 1
    if position < end and spec[position] == "#":
        position += 1
    if not fill and position < end and spec[position] == "0":
        position += 1
    width_end = position
    while width_end < end and spec[width_end].isdecimal():
        width_end += 1
    parts = [spec[:position], _cut(spec[position:width_end], sys.maxsize)]
    position = width_end
    if position < end and spec[position] in ",_":
        position += 1
    if position < end and spec[position] == ".":
        position += 1
        parts.append(spec[width_end:position])
        precision_end = position
        while precision_end < end and spec[precision_end].isdecimal():
            precision_end += 1
        parts.append(_cut(spec[position:precision_end], _INT_MAX))
        position = precision_end
    else:
        parts.append(spec[width_end:position])
    parts.append(spec[position:])
    return "".join(parts)


def _cut(digits: str, refused_above: int) -> str:
    if digits and _MAX_PAD < int(digits) <= refused_above:
        return str(_MAX_PAD)
    return digits


# --------------------------------------------------------------------------
# A run value for the fields of one name
# --------------------------------------------------------------------------

#: Stands for "no run value of that name": the device then formats the
#: placeholder's own text, ``{name}``.
_ABSENT = object()


def _walk(value: Any, steps: List[Tuple[bool, Any]]) -> Any:
    """The attribute and index steps of a field name, as
    ``string.Formatter.get_field`` takes them."""
    for is_attribute, key in steps:
        value = getattr(value, key) if is_attribute else value[key]
    return value


def _renders(value: Any, steps: List[Tuple[bool, Any]],
             conversion: Optional[str], spec: str) -> Optional[str]:
    """``None`` when a field renders ``value``, else the error."""
    try:
        format(_FORMATTER.convert_field(_walk(value, steps), conversion), spec)
    except Exception as error:  # noqa: BLE001 - any error fails the field
        return "{0}: {1}".format(type(error).__name__, error)
    return None


def _need_of(fields: List[_Field]) -> _Need:
    need = _Need()
    for field in fields:
        node = need
        steps = field.steps
        while steps and not steps[0][0]:
            key = steps[0][1]
            if isinstance(key, int) and key > _MAX_INDEX:
                raise _NotJudged()
            node = node.items.setdefault(key, _Need())
            steps = steps[1:]
        node.uses.append((steps, field.conversion, field.spec))
    return need


def _fits(need: _Need, value: Any) -> bool:
    for steps, conversion, spec in need.uses:
        if _renders(value, steps, conversion, spec) is not None:
            return False
    for key, item_need in need.items.items():
        try:
            item = value[key]
        except Exception:  # noqa: BLE001 - no such item
            return False
        if not _fits(item_need, item):
            return False
    return True


def _values_for(need: _Need) -> Iterator[Any]:
    """Values that render every field of ``need``: one of each JSON kind
    that does, the plainest first. A list or an object holds what the
    fields index and nothing else."""
    indexes = [key for key in need.items if isinstance(key, int)]
    length = max(indexes) + 1 if indexes else 0
    for value in ("x" * max(length, 1), 7, 0.5, True, None):
        if _fits(need, value):
            yield value
    if len(indexes) == len(need.items):
        items = []
        for index in range(length):
            found, item = _first(_values_for(need.items[index])) \
                if index in need.items else (True, None)
            if not found:
                break
            items.append(item)
        else:
            if _fits(need, items):
                yield items
    if not indexes:
        entries = {}
        for key, item_need in need.items.items():
            found, item = _first(_values_for(item_need))
            if not found:
                break
            entries[key] = item
        else:
            if _fits(need, entries):
                yield entries


def _first(values: Iterator[Any]) -> Tuple[bool, Any]:
    for value in values:
        return True, value
    return False, None


def _run_value(first: str, fields: List[_Field],
               must_be_absent: bool) -> Tuple[bool, Any]:
    """``(found, value)``: a value of the name ``first`` with which all
    its fields render, ``_ABSENT`` for no run value of that name."""
    if any(field.error is not None for field in fields):
        return False, None
    need = _need_of(fields)
    if first != _ALWAYS_A_RUN_VALUE and _fits(need, "{" + first + "}"):
        return True, _ABSENT
    if must_be_absent:
        return False, None
    refused = [field.refused_if_resolves for field in fields
               if field.refused_if_resolves is not None]
    for value in _values_for(need):
        if not any(resolve_field_path({first: value}, name)[0]
                   for name in refused):
            return True, value
    return False, None


# --------------------------------------------------------------------------
# What the author is told
# --------------------------------------------------------------------------

def _blame(fields: List[_Field], first: Any,
           must_be_absent: bool) -> TextTemplateProblem:
    """The problem of the first field of the template that fails on its
    own. When each field renders alone, the fields of ``first`` ask for
    values that no one value is."""
    for field in fields:
        if field.error is not None or \
                not _run_value(field.first, [field], False)[0]:
            return _field_problem(field)
    name = "{" + str(first) + "}"
    if must_be_absent:
        return _problem(
            KIND_NO_VALUE_FITS, name,
            "the name also stands inside another placeholder, where the "
            "device fails the node when it is a value of the run")
    return _problem(
        KIND_NO_VALUE_FITS, name,
        "the placeholders of this name ask for values of different kinds")


def _field_problem(field: _Field) -> TextTemplateProblem:
    if field.refused_if_resolves is not None:
        return _problem(KIND_BETWEEN_DOUBLED_BRACES, field.text, "")
    if field.text[1:].lstrip().startswith('"'):
        return _problem(KIND_JSON_OBJECT_IN_SINGLE_BRACES, field.text, "")
    if field.nested is not None:
        return _problem(KIND_INSIDE_ANOTHER_PLACEHOLDER, field.nested,
                        field.text)
    detail = field.error
    if detail is None:
        # The error for no run value of that name. A format error names
        # the kind of value it was raised for, which is left out: the
        # field fails for every kind.
        detail = _renders("{" + str(field.first) + "}", field.steps,
                          field.conversion, field.spec) or ""
        detail = _FOR_A_KIND_OF_VALUE.sub("", detail.partition(": ")[2])
    return _problem(KIND_NO_VALUE_FITS, field.text, detail)


def _shown(text: str, limit: int = 60) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "\u2026"


def _problem(kind: str, placeholder: str, detail: str) -> TextTemplateProblem:
    if kind == KIND_NOT_A_FORMAT_STRING:
        message = (
            "the device cannot read the template ({0}); a brace that is "
            "meant as text is written doubled, {{{{ or }}}}".format(detail))
    elif kind == KIND_BETWEEN_DOUBLED_BRACES:
        message = (
            "placeholder {0} stands between doubled braces, where the "
            "device fails the node instead of putting the value in; write "
            "it in single braces, {0}, or in three braces, {{{{{0}}}}}, for "
            "braces around the value".format(placeholder))
    elif kind == KIND_INSIDE_ANOTHER_PLACEHOLDER:
        message = (
            "placeholder {0} stands inside another placeholder, {1}, where "
            "the device fails the node instead of putting the value in; "
            "write it outside any other placeholder".format(
                placeholder, _shown(detail)))
    elif kind == KIND_JSON_OBJECT_IN_SINGLE_BRACES:
        message = (
            "the template holds a JSON object written with single braces, "
            "{0}, and the device reads the object's own braces as a "
            "placeholder, which fails the node; write the object's braces "
            "doubled, {{{{ and }}}}, and its placeholders in single "
            "braces".format(_shown(placeholder)))
    else:
        message = (
            "placeholder {0} fails the node for every value ({1})".format(
                _shown(placeholder), detail))
        name = placeholder[1:-1].partition("!")[0].partition(":")[0]
        if detail == _POSITIONAL:
            message += (
                "; a placeholder holds the name of a run value, such as "
                "{is_anomalous}")
        elif _DOTTED_PLACEHOLDER.fullmatch("{" + name + "}"):
            message += (
                "; a placeholder whose name has a dot takes no conversion "
                "and no format specification: write {{{0}}}".format(name))
    return TextTemplateProblem(kind, placeholder, detail, message)
