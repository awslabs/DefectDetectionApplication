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
"""The ``video`` field of the Text_Generation_API, as a property
(llamacpp-engine-support).

**Feature: llamacpp-engine-support, Property 17: Video field validation**

*For any* request body, the normalizer yields a finding on ``video``
exactly when the value is not a string, is not base64, decodes to nothing,
exceeds the limit, or comes with an image; and a body without ``video``
normalizes to exactly its previous result. *For any* accepted
non-streaming request, the response carries ``video_used: true`` and no
``image_used`` when the request carried ``video``, and, when it did not,
carries ``image_used`` exactly when it carried ``image``,
``reference_image`` or ``system_prompt``, as before. A generate-stream
request emits only ``token``, ``done`` and ``error`` events whether or not
it carried ``video``.

**Validates: Requirements 9.1, 9.2, 9.3, 9.5, 9.7, 15.3**

Three tests, one for each sentence.

* The normalizer. Every example is a body without ``video`` and the same
  body with one. The other fields of the body are drawn valid and invalid,
  each with the finding it is known to give, so the result for the body
  without the video is held against what the normalizer gave before the
  field existed: the same normalized request, key for key, or findings on
  the same fields in the same order. The video then adds one finding with
  its reason, or the key ``video_bytes``, and changes nothing else.
* The response. Accepted requests go through the generate route to a fake
  runtime that takes a video and a reasoning level.
* The stream. The same requests go through the generate-stream route to a
  fake whose stream gives tokens and then ends or fails.

The size limit is tried with a small ``TEXT_GEN_MAX_VIDEO_BYTES`` and not
with 32 MiB of data. Images are drawn larger than that limit, so the first
test also shows that the limit of a video does not bound an image.

Needs the backend application, so it runs in the backend image, with the
Hypothesis profiles of this directory's conftest (25 examples, or 100 with
``HYPOTHESIS_PROFILE=ci``).
"""
import base64
import json
import os
from collections import namedtuple

from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

from endpoints import text_generation
from endpoints.text_generation import (
    GENERATION_DEFAULTS,
    normalize_generation_request,
)
from utils.auth import authorize_request
from vllm_runtime.manager import GenerationError, ModelState, ModelStatus

MODEL = "model-a"
GENERATE_URL = "/text-generation/{0}/generate".format(MODEL)
STREAM_URL = "/text-generation/{0}/generate-stream".format(MODEL)
ANSWER = "red, green, blue, yellow"

#: The limit of a decoded video in the first test, small enough that a
#: video above it is cheap to draw.
CAP = 64

#: The model's ``max_model_len``, which bounds ``max_tokens``.
MODEL_MAX_LEN = 2048

LEVELS = ["off", "low", "high", "xhigh"]

#: The reasons of the findings on ``video``.
NOT_A_STRING = "video must be a base64-encoded string"
NOT_BASE64 = "video is not valid base64"
ZERO_BYTES = "video decodes to zero bytes"
WITH_AN_IMAGE = "video cannot be sent together with image or reference_image"


def too_large(size):
    return ("video decodes to {0} bytes, exceeding the maximum of {1} "
            "bytes".format(size, CAP))


#: Values of a base64 field that are no string.
NO_STRINGS = [
    None, 0, 1, -7, 3.5, True, False, [], ["YQ=="], {}, {"data": "YQ=="}]

#: Strings that are not base64: a character outside the alphabet, a wrong
#: length, padding in the wrong place, and text around a valid value.
NOT_BASE64_STRINGS = ["!", "abc", "a", "YQ ==", "=YQ=", "\u00e9", "YQ==\n"]


def b64(data):
    return base64.b64encode(data).decode("ascii")


# ---------------------------------------------------------------------------
# Request bodies. Every drawn part carries what it is known to give, so no
# test asks the normalizer's own rules what to expect.
# ---------------------------------------------------------------------------

#: A ``video`` value, the reason of the finding the value itself gives or
#: ``None``, and the bytes a valid value decodes to.
Video = namedtuple("Video", "value reason decoded")

#: The fields of a body other than the image fields and ``video``: the
#: fields the normalizer finds fault with before the image fields and
#: after them, in its order, and the keys these fields give the normalized
#: request.
Fields = namedtuple("Fields", "body before after effective")

#: The ``image`` and ``reference_image`` fields of a body: the fields the
#: normalizer finds fault with, in its order, and the keys of the
#: normalized request.
Images = namedtuple("Images", "body findings effective")

#: A request the API accepts, with the sampling parameters and the
#: generate arguments the runtime gets for it.
Accepted = namedtuple("Accepted", "body sampling arguments")

_MAX_TOKENS = st.integers(min_value=1, max_value=MODEL_MAX_LEN)
_TEMPERATURES = st.floats(
    min_value=0.0, max_value=2.0, allow_nan=False, allow_infinity=False)
_TOP_PS = st.floats(
    min_value=0.0, max_value=1.0, exclude_min=True,
    allow_nan=False, allow_infinity=False)
_PROMPTS = st.text(min_size=1, max_size=24)
_SAMPLING = (
    ("max_tokens", _MAX_TOKENS,
     st.sampled_from([0, -1, MODEL_MAX_LEN + 1, "many", 1.5])),
    ("temperature", _TEMPERATURES, st.sampled_from([-0.5, 2.5, "hot"])),
    ("top_p", _TOP_PS, st.sampled_from([0.0, -1.0, 1.5, "p"])),
)


@st.composite
def videos(draw):
    """A ``video`` value: valid, at the limit, above it, empty, no string,
    or no base64."""
    kind = draw(st.sampled_from([
        "valid", "at the limit", "too large", "empty", "no string",
        "not base64"]))
    if kind == "valid":
        data = draw(st.binary(min_size=1, max_size=CAP))
        return Video(b64(data), None, data)
    if kind == "at the limit":
        data = draw(st.binary(min_size=CAP, max_size=CAP))
        return Video(b64(data), None, data)
    if kind == "too large":
        data = draw(st.binary(min_size=CAP + 1, max_size=2 * CAP))
        return Video(b64(data), too_large(len(data)), None)
    if kind == "empty":
        # Valid base64 that decodes to nothing.
        return Video("", ZERO_BYTES, None)
    if kind == "no string":
        return Video(draw(st.sampled_from(NO_STRINGS)), NOT_A_STRING, None)
    # A valid value with a character outside the alphabet after it never
    # decodes.
    appended = b64(draw(st.binary(max_size=12))) + "!"
    return Video(
        draw(st.sampled_from(NOT_BASE64_STRINGS + [appended])),
        NOT_BASE64, None)


@st.composite
def other_fields(draw):
    """The prompt, the sampling parameters and the system prompt of a
    body, each valid, invalid or left out."""
    body, before, after = {}, [], []
    effective = dict(GENERATION_DEFAULTS)
    effective["model_name"] = MODEL

    if draw(st.integers(min_value=0, max_value=9)) < 9:
        body["prompt"] = effective["prompt"] = draw(_PROMPTS)
    else:
        if draw(st.booleans()):
            body["prompt"] = ""
        before.append("prompt")

    for name, valid, invalid in _SAMPLING:
        choice = draw(st.sampled_from(["absent", "valid", "invalid"]))
        if choice == "valid":
            body[name] = effective[name] = draw(valid)
        elif choice == "invalid":
            body[name] = draw(invalid)
            before.append(name)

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
        after.append("system_prompt")
    return Fields(body, before, after, effective)


@st.composite
def image_fields(draw):
    """The ``image`` and ``reference_image`` fields of a body, each valid,
    invalid or left out. A valid image can be larger than ``CAP``."""
    body, findings, effective = {}, [], {}
    invalid = st.sampled_from(NO_STRINGS + NOT_BASE64_STRINGS + [""])
    image = draw(st.sampled_from(["absent", "valid", "invalid"]))
    reference = draw(st.sampled_from(["absent", "valid", "invalid"]))

    if image == "valid":
        data = draw(st.binary(min_size=1, max_size=3 * CAP))
        body["image"] = b64(data)
        effective["image_bytes"] = data
    elif image == "invalid":
        body["image"] = draw(invalid)
        findings.append("image")

    if reference == "valid":
        data = draw(st.binary(min_size=1, max_size=3 * CAP))
        body["reference_image"] = b64(data)
        effective["reference_image_bytes"] = data
        if image != "valid":
            # A reference image needs a valid image beside it.
            findings.append("reference_image")
    elif reference == "invalid":
        body["reference_image"] = draw(invalid)
        findings.append("reference_image")
    return Images(body, findings, effective)


@st.composite
def accepted_requests(draw):
    """A request without a finding: a prompt, and any of the sampling
    parameters, a system prompt, a reasoning level, and an image, two
    images or a video."""
    body = {"prompt": draw(_PROMPTS)}
    sampling = dict(GENERATION_DEFAULTS)
    arguments = {}

    for name, valid, _invalid in _SAMPLING:
        if draw(st.booleans()):
            body[name] = sampling[name] = draw(valid)

    media = draw(st.sampled_from(["none", "image", "two images", "video"]))
    if media in ("image", "two images"):
        data = draw(st.binary(min_size=1, max_size=3 * CAP))
        body["image"] = b64(data)
        arguments["image"] = data
    if media == "two images":
        data = draw(st.binary(min_size=1, max_size=3 * CAP))
        body["reference_image"] = b64(data)
        arguments["reference_image"] = data
    if media == "video":
        data = draw(st.binary(min_size=1, max_size=3 * CAP))
        body["video"] = b64(data)
        arguments["video"] = data

    # A null and an empty system prompt count as none.
    choice = draw(st.sampled_from(["absent", "null", "empty", "text"]))
    if choice == "null":
        body["system_prompt"] = None
    elif choice == "empty":
        body["system_prompt"] = ""
    elif choice == "text":
        body["system_prompt"] = arguments["system_prompt"] = draw(_PROMPTS)

    if draw(st.booleans()):
        level = draw(st.sampled_from(LEVELS))
        body["reasoning_effort"] = arguments["reasoning_effort"] = level
    return Accepted(body, sampling, arguments)


# ---------------------------------------------------------------------------
# The normalizer
# ---------------------------------------------------------------------------


def normalize(body):
    """The normalizer's result for ``body`` with the limit of a video at
    ``CAP`` bytes."""
    previous = os.environ.get("TEXT_GEN_MAX_VIDEO_BYTES")
    os.environ["TEXT_GEN_MAX_VIDEO_BYTES"] = str(CAP)
    try:
        return normalize_generation_request(MODEL, body, MODEL_MAX_LEN)
    finally:
        if previous is None:
            del os.environ["TEXT_GEN_MAX_VIDEO_BYTES"]
        else:
            os.environ["TEXT_GEN_MAX_VIDEO_BYTES"] = previous


@settings(deadline=None)
@given(fields=other_fields(), images=image_fields(), video=videos())
def test_a_video_gets_a_finding_exactly_when_the_api_cannot_take_it(
        fields, images, video):
    """**Feature: llamacpp-engine-support, Property 17: Video field
    validation**

    A body without ``video`` normalizes to its previous result. With a
    video, the result gains one finding on ``video`` exactly when the
    value is no string, is no base64, decodes to nothing, is above the
    limit, or stands beside an ``image`` or ``reference_image`` field,
    and a video without a finding becomes ``video_bytes``. Nothing else
    in the result changes.

    **Validates: Requirements 9.1, 9.2, 9.3, 9.7, 15.3**
    """
    body = dict(fields.body, **images.body)
    faults = fields.before + images.findings + fields.after

    # Without the video: what the normalizer gave before the field
    # existed.
    before = normalize(dict(body))
    if faults:
        assert isinstance(before, list)
        assert [finding["field"] for finding in before] == faults
    else:
        assert before == dict(fields.effective, **images.effective)

    # With it. The finding for a video beside an image field is given
    # only to a value that has no finding of its own, whatever the image
    # field holds.
    reason = video.reason
    if reason is None and images.body:
        reason = WITH_AN_IMAGE
    result = normalize(dict(body, video=video.value))

    if reason is None and not faults:
        assert result == dict(before, video_bytes=video.decoded)
        return
    assert isinstance(result, list)
    assert [finding for finding in result if finding["field"] == "video"] == (
        [] if reason is None else [{"field": "video", "reason": reason}])
    assert [finding for finding in result if finding["field"] != "video"] == (
        before if faults else [])


# ---------------------------------------------------------------------------
# The two routes
# ---------------------------------------------------------------------------


class _Runtime:
    """A READY runtime that takes a video and a reasoning level, as the
    llama.cpp runtime manager does for a model with a projector.

    ``image_capability`` is the answer of its ``image_supported``, or
    ``None`` for a runtime without that method. Its stream gives
    ``tokens`` and then fails with the reason ``failure`` when it has
    one. ``calls`` holds every generate and generate-stream invocation.
    """

    def __init__(self, image_capability=None, tokens=(), failure=None):
        self.tokens = list(tokens)
        self.failure = failure
        self.calls = []
        if image_capability is not None:
            self.image_supported = lambda model_name: image_capability

    def state(self, model_name):
        return ModelStatus(ModelState.READY)

    def engine_args(self, model_name):
        return {"max_model_len": MODEL_MAX_LEN}

    def video_supported(self, model_name):
        return True

    def reasoning_supported(self, model_name):
        return True

    async def generate(self, model_name, prompt, sampling_params, **kwargs):
        self.calls.append(("generate", model_name, prompt,
                           dict(sampling_params), dict(kwargs)))
        return ANSWER

    async def generate_stream(
        self, model_name, prompt, sampling_params, **kwargs
    ):
        self.calls.append(("generate_stream", model_name, prompt,
                           dict(sampling_params), dict(kwargs)))
        for token in self.tokens:
            yield token
        if self.failure is not None:
            raise GenerationError(model_name, self.failure)


def _make_client(holder):
    app = FastAPI()
    app.include_router(text_generation.router)
    app.dependency_overrides[text_generation.get_runtime] = (
        lambda: holder["runtime"])
    app.dependency_overrides[authorize_request] = lambda: None
    return TestClient(app)


#: Hypothesis and function-scoped fixtures do not mix, so one client
#: serves every example, and each example puts its runtime here.
_HOLDER = {"runtime": None}
_CLIENT = _make_client(_HOLDER)


def events_of(text):
    """The events of a stream's body, each as its JSON document."""
    chunks = text.split("\n\n")
    assert chunks.pop() == "", text
    events = []
    for chunk in chunks:
        assert chunk.startswith("data: "), text
        events.append(json.loads(chunk[len("data: "):]))
    return events


@settings(deadline=None)
@given(case=accepted_requests(),
       image_capability=st.sampled_from([None, True, False]))
def test_an_accepted_request_reports_its_video_or_its_image_as_before(
        case, image_capability):
    """**Feature: llamacpp-engine-support, Property 17: Video field
    validation**

    The response to a request with a video has ``video_used: true`` and no
    ``image_used``. The response to a request without one has
    ``image_used`` exactly when the request carried ``image``,
    ``reference_image`` or ``system_prompt``, with the value the runtime's
    ``image_supported`` gives, and no ``video_used``. A reasoning level
    adds no key. The runtime gets each optional argument exactly when the
    request carried it.

    **Validates: Requirements 9.5, 9.7, 15.3**
    """
    runtime = _Runtime(image_capability)
    _HOLDER["runtime"] = runtime

    response = _CLIENT.post(GENERATE_URL, json=case.body)

    assert response.status_code == 200, response.text
    answer = response.json()
    keys = {"model_name", "generated_text"}
    if "video" in case.arguments:
        keys.add("video_used")
        assert answer["video_used"] is True
    elif {"image", "reference_image", "system_prompt"} & set(case.arguments):
        keys.add("image_used")
        assert answer["image_used"] is bool(image_capability)
    assert set(answer) == keys
    assert answer["model_name"] == MODEL
    assert answer["generated_text"] == ANSWER
    assert runtime.calls == [(
        "generate", MODEL, case.body["prompt"], case.sampling,
        case.arguments)]


@settings(deadline=None)
@given(case=accepted_requests(),
       tokens=st.lists(st.text(max_size=8), max_size=4),
       failure=st.one_of(st.none(), st.text(min_size=1, max_size=24)))
def test_a_stream_has_token_done_and_error_events_and_no_others(
        case, tokens, failure):
    """**Feature: llamacpp-engine-support, Property 17: Video field
    validation**

    The stream of an accepted request is one ``token`` event for each
    token and then one ``done`` event, or one ``error`` event when the
    generation fails, whatever the request carried: no event has another
    key, and none says whether a video or an image was used.

    **Validates: Requirements 9.5, 9.7, 15.3**
    """
    runtime = _Runtime(True, tokens, failure)
    _HOLDER["runtime"] = runtime

    response = _CLIENT.post(STREAM_URL, json=case.body)

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    last = {"done": True} if failure is None else {
        "error": {"reason": failure}}
    assert events_of(response.text) == [
        {"token": token} for token in tokens] + [last]
    assert runtime.calls == [(
        "generate_stream", MODEL, case.body["prompt"], case.sampling,
        case.arguments)]
