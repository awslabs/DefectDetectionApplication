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
"""The ``reasoning_effort`` field of the Text_Generation_API
(llamacpp-engine-support).

**Feature: llamacpp-engine-support, Property 24: The `reasoning_effort`
request field**

*For any* request body, the normalizer yields a finding on
``reasoning_effort`` exactly when the field is present and is not one of
the strings ``off``, ``low``, ``high`` and ``xhigh``, and a body without
the field normalizes to exactly its previous result. *For any* accepted
request with the field, the handler answers 422 with a finding on
``reasoning_effort`` and calls no generate method when the runtime has no
callable ``reasoning_supported`` or it returns false, and otherwise passes
the level to the runtime. *For any* level in the request and any device
setting, the llama.cpp manager sends the request's level. A non-streaming
response to a request whose only optional argument is ``reasoning_effort``
carries no ``image_used`` key.

**Validates: Requirements 4.17, 15.3**

This file has the property's part in the API. Its first two sentences are
two tests over drawn requests, and its last is a set of examples. The
third sentence is the runtime manager's and is tested with the manager.

* The normalizer. Every example is a body without the field and the same
  body with a value. The other fields of the body are drawn valid and
  invalid, each with the finding it is known to give, so the result for
  the body without the field is held against what the normalizer gave
  before the field existed. The value then adds one finding, or the key
  ``reasoning_effort``, and changes nothing else.
* The handlers. Accepted requests with a level go through both routes to
  a fake runtime of each kind: without ``reasoning_supported``, which is
  what the vLLM manager is, with one that returns false, and with one that
  returns true.
* The examples have the cases the two leave out: what counts as a method
  and as its answer, where the check stands among the handler's other
  checks, a request without the field, and ``image_used``.

The requests are sent as a direct caller sends them: to the route, with
nothing that tells the workflow engine from any other caller. One case
sends them from the loopback address, from which the workflow engine
calls, and from another address, and gets the same answer.

Needs the backend application, so it runs in the backend image, with the
Hypothesis profiles of this directory's conftest (25 examples, or 100 with
``HYPOTHESIS_PROFILE=ci``).
"""
import base64
import types
from collections import namedtuple

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

from endpoints import text_generation
from endpoints.text_generation import (
    GENERATION_DEFAULTS,
    normalize_generation_request,
)
from llamacpp_runtime import constants
from utils.auth import authorize_request
from vllm_runtime.manager import ModelState, ModelStatus

MODEL = "model-a"
GENERATE_URL = "/text-generation/{0}/generate".format(MODEL)
STREAM_URL = "/text-generation/{0}/generate-stream".format(MODEL)
URLS = {"generate": GENERATE_URL, "generate-stream": STREAM_URL}
PROMPT = "What is 2 plus 2?"
SYSTEM_PROMPT = "Answer with the number only."
ANSWER = "4"

#: A request with a level and nothing else that is optional.
WITH_A_LEVEL = {"prompt": PROMPT, "reasoning_effort": "low"}

IMAGE = b"\xff\xd8\xff\xe0 a jpeg image"
IMAGE_B64 = base64.b64encode(IMAGE).decode("ascii")

#: The answers to a request that is generated, as before the field
#: existed.
GENERATE_BODY = b'{"model_name":"model-a","generated_text":"4"}'
STREAM_BODY = 'data: {"token": "4"}\n\ndata: {"done": true}\n\n'

#: The model's ``max_model_len``, which bounds ``max_tokens``.
MODEL_MAX_LEN = 2048

LEVELS = ["off", "low", "high", "xhigh"]

#: Values that are not exactly one of the four level strings.
OTHER_VALUES = [
    None, "", "medium", "device", "none", "default", "auto", " low", "low ",
    "LOW", "Off", "xHigh", "high\n", "off,low", 0, 1, 3, 2.5, True, False,
    ["low"], {"level": "low"},
]

#: The finding on a value that is no level, and the finding on a level
#: that the runtime or the model cannot take.
NO_LEVEL = {
    "field": "reasoning_effort",
    "reason": "reasoning_effort must be one of off, low, high, xhigh"}
UNSUPPORTED = {
    "field": "reasoning_effort",
    "reason": "reasoning_effort is not supported by this model"}

#: A runtime without the method.
ABSENT = object()

#: The generate method the non-streaming handler calls for each kind of
#: runtime.
METHODS = {
    "generate": "generate",
    "breakdown": "generate_with_breakdown",
    "details": "generate_with_details",
}


def b64(data):
    return base64.b64encode(data).decode("ascii")


# ---------------------------------------------------------------------------
# Request bodies. Every drawn part carries what it is known to give, so no
# test asks the normalizer's own rules what to expect.
# ---------------------------------------------------------------------------

#: A body without the field: the fields the normalizer finds fault with,
#: in its order, and the normalized request of a body without a fault.
Fields = namedtuple("Fields", "body faults effective")

#: A request without the field that the API accepts, with the sampling
#: parameters and the generate arguments the runtime gets for it.
Accepted = namedtuple("Accepted", "body sampling arguments")

_PROMPTS = st.text(min_size=1, max_size=24)
_SAMPLING = (
    ("max_tokens", st.integers(min_value=1, max_value=MODEL_MAX_LEN),
     st.sampled_from([0, -1, MODEL_MAX_LEN + 1, "many", 1.5])),
    ("temperature",
     st.floats(min_value=0.0, max_value=2.0,
               allow_nan=False, allow_infinity=False),
     st.sampled_from([-0.5, 2.5, "hot"])),
    ("top_p",
     st.floats(min_value=0.0, max_value=1.0, exclude_min=True,
               allow_nan=False, allow_infinity=False),
     st.sampled_from([0.0, -1.0, 1.5, "p"])),
)

#: A value of the field, and whether it is one of the four levels.
_VALUES = st.one_of(
    st.sampled_from(LEVELS).map(lambda level: (level, True)),
    st.sampled_from(OTHER_VALUES).map(lambda value: (value, False)),
    st.text(max_size=12).filter(lambda text: text not in LEVELS).map(
        lambda text: (text, False)),
)


@st.composite
def other_fields(draw):
    """The prompt, the sampling parameters, the system prompt and the
    image of a body, each valid, invalid or left out."""
    body, faults = {}, []
    effective = dict(GENERATION_DEFAULTS)
    effective["model_name"] = MODEL

    if draw(st.integers(min_value=0, max_value=9)) < 9:
        body["prompt"] = effective["prompt"] = draw(_PROMPTS)
    else:
        if draw(st.booleans()):
            body["prompt"] = ""
        faults.append("prompt")

    for name, valid, invalid in _SAMPLING:
        choice = draw(st.sampled_from(["absent", "valid", "invalid"]))
        if choice == "valid":
            body[name] = effective[name] = draw(valid)
        elif choice == "invalid":
            body[name] = draw(invalid)
            faults.append(name)

    choice = draw(st.sampled_from(["absent", "valid", "invalid"]))
    if choice == "valid":
        data = draw(st.binary(min_size=1, max_size=32))
        body["image"] = b64(data)
        effective["image_bytes"] = data
    elif choice == "invalid":
        body["image"] = draw(st.sampled_from([None, 7, "", "!"]))
        faults.append("image")

    choice = draw(st.sampled_from(
        ["absent", "null", "empty", "text", "invalid"]))
    if choice == "null":
        body["system_prompt"] = None
    elif choice == "empty":
        body["system_prompt"] = ""
    elif choice == "text":
        body["system_prompt"] = effective["system_prompt"] = draw(_PROMPTS)
    elif choice == "invalid":
        body["system_prompt"] = draw(
            st.sampled_from([7, ["x"], True, {"a": 1}]))
        faults.append("system_prompt")
    return Fields(body, faults, effective)


@st.composite
def accepted_requests(draw):
    """A request without the field and without a finding: a prompt, and
    any of the sampling parameters, a system prompt, and one image or
    two."""
    body = {"prompt": draw(_PROMPTS)}
    sampling = dict(GENERATION_DEFAULTS)
    arguments = {}

    for name, valid, _invalid in _SAMPLING:
        if draw(st.booleans()):
            body[name] = sampling[name] = draw(valid)

    media = draw(st.sampled_from(["none", "image", "two images"]))
    if media != "none":
        data = draw(st.binary(min_size=1, max_size=32))
        body["image"] = b64(data)
        arguments["image"] = data
    if media == "two images":
        data = draw(st.binary(min_size=1, max_size=32))
        body["reference_image"] = b64(data)
        arguments["reference_image"] = data

    # A null and an empty system prompt count as none.
    choice = draw(st.sampled_from(["absent", "null", "empty", "text"]))
    if choice == "null":
        body["system_prompt"] = None
    elif choice == "empty":
        body["system_prompt"] = ""
    elif choice == "text":
        body["system_prompt"] = arguments["system_prompt"] = draw(_PROMPTS)
    return Accepted(body, sampling, arguments)


# ---------------------------------------------------------------------------
# The normalizer
# ---------------------------------------------------------------------------


def normalize(body):
    return normalize_generation_request(MODEL, body, MODEL_MAX_LEN)


@settings(deadline=None)
@given(fields=other_fields(), drawn=_VALUES)
def test_a_value_gets_a_finding_exactly_when_it_is_none_of_the_four_levels(
        fields, drawn):
    """**Feature: llamacpp-engine-support, Property 24: The
    `reasoning_effort` request field**

    A body without the field normalizes to its previous result. With the
    field, the result gains one finding on ``reasoning_effort`` exactly
    when the value is not one of the four level strings, and a level
    becomes the key ``reasoning_effort``. Nothing else in the result
    changes.

    **Validates: Requirements 4.17, 15.3**
    """
    value, is_level = drawn

    # Without the field: what the normalizer gave before it existed.
    before = normalize(dict(fields.body))
    if fields.faults:
        assert isinstance(before, list)
        assert [finding["field"] for finding in before] == fields.faults
    else:
        assert before == fields.effective

    result = normalize(dict(fields.body, reasoning_effort=value))

    if is_level and not fields.faults:
        assert result == dict(before, reasoning_effort=value)
        return
    assert isinstance(result, list)
    assert [finding for finding in result
            if finding["field"] == "reasoning_effort"] == (
                [] if is_level else [NO_LEVEL])
    assert [finding for finding in result
            if finding["field"] != "reasoning_effort"] == (
                before if fields.faults else [])


# ---------------------------------------------------------------------------
# The two handlers
# ---------------------------------------------------------------------------


class _Runtime:
    """A fake runtime.

    ``supported`` is the answer of its ``reasoning_supported``, an error
    for a method that raises it, or ``ABSENT`` for a runtime without the
    method, which is what the vLLM manager is. ``asked`` holds the model
    names the method was called with.

    ``shape`` names the generate method that the non-streaming handler
    calls. ``generate``: the runtime has ``generate`` and
    ``generate_stream`` alone. ``breakdown``: it has
    ``generate_with_breakdown`` as well, which are the generate methods
    of the vLLM manager. ``details``: it also has
    ``generate_with_details`` and the control-token check, which are
    those of the llama.cpp runtime manager; ``checks`` holds the calls
    of the check. ``calls`` holds every invocation of a generate method.

    ``image_capability`` is the answer of ``image_supported``, or ``None``
    for a runtime without that method.
    """

    def __init__(self, supported=ABSENT, shape="generate", status=None,
                 image_capability=None):
        self.status = status or ModelStatus(ModelState.READY)
        self.calls = []
        self.asked = []
        self.checks = []
        if supported is not ABSENT:
            self.reasoning_supported = self._capability(supported)
        if shape in ("breakdown", "details"):
            self.generate_with_breakdown = self._generate_with_breakdown
        if shape == "details":
            self.generate_with_details = self._generate_with_details
            self.validate_request_text = self._validate_request_text
        if image_capability is not None:
            self.image_supported = lambda model_name: image_capability

    def _capability(self, answer):
        def supported(model_name):
            self.asked.append(model_name)
            if isinstance(answer, BaseException):
                raise answer
            return answer
        return supported

    def _called(self, method, model_name, prompt, sampling_params, kwargs):
        self.calls.append((method, model_name, prompt,
                           dict(sampling_params), dict(kwargs)))

    def state(self, model_name):
        return self.status

    def engine_args(self, model_name):
        return {"max_model_len": MODEL_MAX_LEN}

    async def generate(self, model_name, prompt, sampling_params, **kwargs):
        self._called("generate", model_name, prompt, sampling_params, kwargs)
        return ANSWER

    async def generate_stream(
        self, model_name, prompt, sampling_params, **kwargs
    ):
        self._called(
            "generate_stream", model_name, prompt, sampling_params, kwargs)
        yield ANSWER

    async def _generate_with_breakdown(
        self, model_name, prompt, sampling_params, **kwargs
    ):
        self._called("generate_with_breakdown", model_name, prompt,
                     sampling_params, kwargs)
        return ANSWER, None

    async def _generate_with_details(
        self, model_name, prompt, sampling_params, **kwargs
    ):
        self._called("generate_with_details", model_name, prompt,
                     sampling_params, kwargs)
        return types.SimpleNamespace(
            text=ANSWER, breakdown=None, reasoning_text=None)

    async def _validate_request_text(self, model_name, fields):
        self.checks.append((model_name, dict(fields)))
        return []


def _application(runtime_of):
    app = FastAPI()
    app.include_router(text_generation.router)
    app.dependency_overrides[text_generation.get_runtime] = runtime_of
    app.dependency_overrides[authorize_request] = lambda: None
    return app


#: Hypothesis and function-scoped fixtures do not mix, so one client
#: serves every example of the property, and each example puts its
#: runtime here.
_HOLDER = {"runtime": None}
_CLIENT = TestClient(_application(lambda: _HOLDER["runtime"]))


def method_of(url, shape="generate"):
    """The generate method the handler behind ``url`` calls."""
    return "generate_stream" if url == STREAM_URL else METHODS[shape]


@settings(deadline=None)
@given(case=accepted_requests(),
       level=st.sampled_from(LEVELS),
       route=st.sampled_from(sorted(URLS)),
       shape=st.sampled_from(sorted(METHODS)),
       kind=st.sampled_from(["no method", "false", "true"]))
def test_a_level_reaches_the_runtime_exactly_when_the_runtime_takes_levels(
        case, level, route, shape, kind):
    """**Feature: llamacpp-engine-support, Property 24: The
    `reasoning_effort` request field**

    A request with a level, in either handler, is answered 422 with the
    finding on ``reasoning_effort`` and reaches no generate method when
    the runtime has no ``reasoning_supported`` or the method returns
    false. Otherwise the one generate method the handler calls gets the
    level as the keyword ``reasoning_effort``, beside the arguments the
    request had without it.

    **Validates: Requirements 4.17, 15.3**
    """
    supported = {"no method": ABSENT, "false": False, "true": True}[kind]
    runtime = _Runtime(supported, shape)
    _HOLDER["runtime"] = runtime
    body = dict(case.body, reasoning_effort=level)

    response = _CLIENT.post(URLS[route], json=body)

    if supported is not True:
        assert response.status_code == 422, response.text
        assert response.json() == {"findings": [UNSUPPORTED]}
        assert runtime.calls == []
        return
    assert response.status_code == 200, response.text
    assert runtime.calls == [(
        method_of(URLS[route], shape), MODEL, body["prompt"], case.sampling,
        dict(case.arguments, reasoning_effort=level))]


# ---------------------------------------------------------------------------
# Examples
# ---------------------------------------------------------------------------


@pytest.fixture(params=["generate", "generate-stream"])
def url(request):
    """Each case runs in both handlers."""
    return URLS[request.param]


def post(runtime, url, body):
    return TestClient(_application(lambda: runtime)).post(url, json=body)


def call(method, **arguments):
    """The one call a runtime gets for a request with ``PROMPT`` and the
    default sampling parameters."""
    return (method, MODEL, PROMPT, dict(GENERATION_DEFAULTS), arguments)


def test_the_four_values_are_the_levels_of_the_llamacpp_runtime():
    assert text_generation.REASONING_EFFORT_VALUES == (
        "off", "low", "high", "xhigh")
    assert (text_generation.REASONING_EFFORT_VALUES
            == constants.REASONING_EFFORT_LEVELS)


# What counts as a method, and as its answer.


@pytest.mark.parametrize("answer", [False, None, 0, "", []],
                         ids=["false", "none", "zero", "empty", "list"])
def test_a_model_that_takes_no_level_is_not_given_the_request_without_it(
        url, answer):
    runtime = _Runtime(answer, shape="details")

    response = post(runtime, url, WITH_A_LEVEL)

    assert response.status_code == 422, response.text
    assert response.json() == {"findings": [UNSUPPORTED]}
    assert response.headers["content-type"] == "application/json"
    assert runtime.asked == [MODEL]
    assert runtime.calls == []
    assert runtime.checks == []


@pytest.mark.parametrize("answer", [True, 1, "yes"])
def test_any_true_answer_of_the_method_lets_the_level_through(url, answer):
    runtime = _Runtime(answer)

    response = post(runtime, url, WITH_A_LEVEL)

    assert response.status_code == 200, response.text
    assert runtime.calls == [call(method_of(url), reasoning_effort="low")]
    assert runtime.asked == [MODEL]


@pytest.mark.parametrize("value", [None, True, "reasoning_supported", 7])
def test_an_attribute_that_is_not_callable_is_no_method(url, value):
    runtime = _Runtime()
    runtime.reasoning_supported = value

    response = post(runtime, url, WITH_A_LEVEL)

    assert response.status_code == 422, response.text
    assert response.json() == {"findings": [UNSUPPORTED]}
    assert runtime.calls == []


def test_a_method_that_raises_refuses_the_level(url):
    runtime = _Runtime(RuntimeError("the model table is gone"))

    response = post(runtime, url, WITH_A_LEVEL)

    assert response.status_code == 422, response.text
    assert response.json() == {"findings": [UNSUPPORTED]}
    assert runtime.asked == [MODEL]
    assert runtime.calls == []


# Where the check stands.


@pytest.mark.parametrize("value", [
    "medium", "device", "HIGH", " low", "low\n", "", None, 3, True, ["low"],
], ids=["another word", "device", "upper case", "space before",
        "line end after", "empty", "null", "number", "boolean", "list"])
def test_a_value_that_is_no_level_is_refused_before_the_runtime_is_asked(
        url, value):
    runtime = _Runtime(True, shape="details")

    response = post(
        runtime, url, {"prompt": PROMPT, "reasoning_effort": value})

    assert response.status_code == 422, response.text
    assert response.json() == {"findings": [NO_LEVEL]}
    assert runtime.asked == []
    assert runtime.calls == []
    assert runtime.checks == []


@pytest.mark.parametrize("status, category", [
    (ModelStatus(ModelState.LOADING, "starting engine"), "loading"),
    (ModelStatus(ModelState.STAGED), "loading"),
    (ModelStatus(ModelState.FAILED, "engine-exited: exit code 1"), "failed"),
    (ModelStatus(ModelState.UNLOADED), "unloaded"),
    (ModelStatus(ModelState.UNKNOWN), "unknown"),
])
def test_a_model_that_is_not_ready_answers_409_and_is_not_asked(
        url, status, category):
    runtime = _Runtime(False, status=status)

    response = post(runtime, url, WITH_A_LEVEL)

    assert response.status_code == 409, response.text
    assert response.json()["state"] == category
    assert runtime.asked == []
    assert runtime.calls == []


def test_a_level_the_runtime_takes_is_followed_by_the_control_token_check(
        url):
    runtime = _Runtime(True, shape="details")

    response = post(runtime, url, WITH_A_LEVEL)

    assert response.status_code == 200, response.text
    assert runtime.checks == [
        (MODEL, {"prompt": PROMPT, "system_prompt": None})]
    assert runtime.calls == [
        call(method_of(url, "details"), reasoning_effort="low")]


# A request without the field.


@pytest.mark.parametrize("shape", sorted(METHODS))
def test_a_request_without_the_field_never_asks_the_runtime(url, shape):
    runtime = _Runtime(RuntimeError("asked"), shape)

    response = post(runtime, url, {"prompt": PROMPT})

    assert response.status_code == 200, response.text
    assert runtime.calls == [call(method_of(url, shape))]
    assert runtime.asked == []


def test_a_request_without_the_field_is_answered_as_before(url):
    runtime = _Runtime(True, image_capability=True)

    response = post(runtime, url, {"prompt": PROMPT})

    assert response.status_code == 200, response.text
    if url == STREAM_URL:
        assert response.text == STREAM_BODY
    else:
        assert response.content == GENERATE_BODY
    assert runtime.calls == [call(method_of(url))]


# image_used.


@pytest.mark.parametrize("level", LEVELS)
def test_a_level_alone_adds_no_image_used(level):
    runtime = _Runtime(True, image_capability=True)

    response = post(
        runtime, GENERATE_URL, {"prompt": PROMPT, "reasoning_effort": level})

    assert response.status_code == 200, response.text
    assert response.content == GENERATE_BODY
    assert runtime.calls == [call("generate", reasoning_effort=level)]


@pytest.mark.parametrize("image_capability", [True, False])
@pytest.mark.parametrize("others", [
    {"system_prompt": SYSTEM_PROMPT},
    {"image": IMAGE_B64},
    {"image": IMAGE_B64, "reference_image": IMAGE_B64},
], ids=["system prompt", "image", "two images"])
def test_a_level_beside_another_optional_argument_keeps_image_used(
        others, image_capability):
    body = dict({"prompt": PROMPT}, **others)

    before = post(
        _Runtime(True, image_capability=image_capability), GENERATE_URL, body)
    with_a_level = post(
        _Runtime(True, image_capability=image_capability), GENERATE_URL,
        dict(body, reasoning_effort="off"))

    assert before.status_code == 200, before.text
    assert before.json() == {
        "model_name": MODEL, "generated_text": ANSWER,
        "image_used": image_capability}
    assert with_a_level.status_code == 200, with_a_level.text
    assert with_a_level.content == before.content


# Every caller.


class _CallerAt:
    """The application as a caller at ``address`` reaches it."""

    def __init__(self, app, address):
        self.app = app
        self.address = address

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            scope = dict(scope, client=self.address)
        await self.app(scope, receive, send)


@pytest.mark.parametrize("address", [
    ("127.0.0.1", 40000),
    ("2001:db8::17", 40000),
], ids=["loopback", "another host"])
def test_the_field_is_open_to_every_caller(url, address):
    runtime = _Runtime(True)
    client = TestClient(_CallerAt(_application(lambda: runtime), address))

    response = client.post(url, json=WITH_A_LEVEL)

    assert response.status_code == 200, response.text
    assert runtime.calls == [call(method_of(url), reasoning_effort="low")]
