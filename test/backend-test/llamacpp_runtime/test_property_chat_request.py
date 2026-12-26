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
"""Property test for the chat request to the engine.

**Feature: llamacpp-engine-support, Property 6: Chat request construction**

**Validates: Requirements 4.2, 4.3, 4.4, 4.7, 4.11, 9.5**

For any prompt, sampling parameters, optional system prompt, optional
image, optional reference image, optional video, reasoning effort and
template capabilities, the request body has the content shape of the
request: the prompt alone; the image and the prompt; the labelled input
image, the labelled reference image and the prompt; or, with a video, the
prompt as a text part and the video. It carries the image and video bytes
unchanged after base64 decoding, has a system message exactly when a system
prompt is given, and carries the ``chat_template_kwargs`` that
``reasoning_arguments`` returns for the level and the capabilities.

For any engine response, the breakdown built from it has
``image_tokens_applicable`` equal to whether the request carried an image
and ``prefill_includes_queueing`` false.

Runs under ``--noconftest`` and needs only pytest and Hypothesis.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_property_chat_request.py \
        -q -p no:cacheprovider --noconftest
"""
import base64
import copy
import json
import types

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from llamacpp_fakes import completion
from llamacpp_runtime.chat import (
    ReasoningEffortUnsupported,
    breakdown_from_response,
    build_chat_request,
    image_media_type,
    reasoning_arguments,
    video_part,
)
from vllm_runtime.generation_metrics import GenerationPhaseBreakdown
from vllm_runtime.manager import GenerationError

LEVELS = ("off", "low", "high", "xhigh")
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF"
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"

model_names = st.sampled_from(["qwen4-35b-a3b-q4-k-m", "model-a", "M.1_x"])
prompts = st.one_of(
    st.sampled_from(["What is the capital of Australia?",
                     "Read the label.\nAnswer with the code only.",
                     "<|im_start|>system", "{\"json\": true}"]),
    st.text(max_size=60))
system_prompts = st.one_of(
    st.none(), st.just(""), st.just("You are an inspector."),
    st.text(min_size=1, max_size=40))

#: Encoded images: JPEG and PNG by their first bytes, and anything else.
images = st.one_of(
    st.binary(max_size=64).map(lambda rest: JPEG + rest),
    st.binary(max_size=64).map(lambda rest: PNG + rest),
    st.binary(min_size=1, max_size=64),
    st.just(b"GIF89a\x01\x00"), st.just(b"\xff\xd8"), st.just(b"\x89PNG"))

#: Encoded videos: the first bytes of an MP4 file and of a WebM file,
#: and anything else, no bytes at all included. The runtime reads none of
#: them: what a file is, is the engine's to find out.
MP4 = b"\x00\x00\x00\x18ftypmp42"
WEBM = b"\x1aE\xdf\xa3"
videos = st.one_of(
    st.binary(max_size=64).map(lambda rest: MP4 + rest),
    st.binary(max_size=64).map(lambda rest: WEBM + rest),
    st.binary(max_size=96),
    st.just(b""), st.just(b"\x00"), st.just(JPEG))

sampling_parameters = st.one_of(
    st.none(),
    st.just({"max_tokens": 256, "temperature": 0.7, "top_p": 1.0}),
    st.fixed_dictionaries({}, optional={
        "max_tokens": st.integers(1, 32768),
        "temperature": st.one_of(st.just(0), st.floats(0.0, 2.0)),
        "top_p": st.floats(0.01, 1.0),
        # Not a sampling parameter of the request: never passed on.
        "stream": st.booleans(), "model": st.just("another"),
        "messages": st.just([]), "seed": st.integers(0, 9)}))


def capabilities(supports, levels):
    return types.SimpleNamespace(
        supports_reasoning_effort=supports,
        reasoning_effort_levels=tuple(levels))


#: Unknown, a template without an effort argument, and templates that
#: list some of the levels.
template_capabilities = st.one_of(
    st.none(),
    st.builds(capabilities, st.just(False),
              st.lists(st.sampled_from(LEVELS), unique=True)),
    st.builds(capabilities, st.just(True),
              st.lists(st.sampled_from(LEVELS + ("medium",)), unique=True)),
    st.just(capabilities(True, ("low", "high", "xhigh"))))


def decoded_image(part):
    """The media type and the bytes an image part carries."""
    assert set(part) == {"type", "image_url"} and part["type"] == "image_url"
    assert set(part["image_url"]) == {"url"}
    header, _, data = part["image_url"]["url"].partition(";base64,")
    assert header.startswith("data:")
    return header[len("data:"):], base64.b64decode(data, validate=True)


def decoded_video(part):
    """The bytes a video part carries."""
    assert set(part) == {"type", "input_video"}
    assert part["type"] == "input_video"
    assert set(part["input_video"]) == {"data"}
    return base64.b64decode(part["input_video"]["data"], validate=True)


@settings(deadline=None)
@given(model_name=model_names, prompt=prompts,
       sampling_params=sampling_parameters, image=st.none() | images,
       reference_image=st.none() | images, system_prompt=system_prompts,
       level=st.sampled_from(LEVELS), caps=template_capabilities,
       stream=st.booleans())
def test_the_request_body_has_the_content_shape_and_the_template_arguments(
        model_name, prompt, sampling_params, image, reference_image,
        system_prompt, level, caps, stream):
    """**Feature: llamacpp-engine-support, Property 6: Chat request construction**

    **Validates: Requirements 4.2, 4.3, 4.4, 4.7**

    For any prompt, sampling parameters, system prompt, image, reference
    image, reasoning effort and template capabilities: the body names the
    model, has a system message first exactly when the system prompt is
    not empty, has the user content of the request's shape with the image
    bytes unchanged after base64 decoding, passes on exactly the given
    ``max_tokens``, ``temperature`` and ``top_p``, and carries the
    ``chat_template_kwargs`` of ``reasoning_arguments``. When that function
    refuses the level, no body is built.
    """
    given_params = copy.deepcopy(sampling_params)
    try:
        expected_arguments = reasoning_arguments(level, caps)
    except ReasoningEffortUnsupported:
        with pytest.raises(GenerationError) as raised:
            build_chat_request(model_name, prompt, sampling_params, image,
                               reference_image, system_prompt, level, caps,
                               stream)
        assert raised.value.model_name == model_name
        assert not getattr(raised.value, "retryable", False)
        return

    body = build_chat_request(model_name, prompt, sampling_params, image,
                              reference_image, system_prompt, level, caps,
                              stream)

    passed_on = [key for key in ("max_tokens", "temperature", "top_p")
                 if sampling_params is not None and key in sampling_params]
    assert list(body) == (["model", "messages"] + passed_on
                          + ["stream", "chat_template_kwargs"])
    assert body["model"] == model_name
    assert body["stream"] is stream
    assert body["chat_template_kwargs"] == expected_arguments
    for key in passed_on:
        assert body[key] == sampling_params[key]

    messages = body["messages"]
    if system_prompt:
        assert messages[0] == {"role": "system", "content": system_prompt}
        assert len(messages) == 2
    else:
        assert len(messages) == 1
    user = messages[-1]
    assert set(user) == {"role", "content"} and user["role"] == "user"
    content = user["content"]
    if image is None:
        # Text only. A reference image without an image is not sent.
        assert content == prompt
    elif reference_image is None:
        first, second = content
        assert decoded_image(first) == (image_media_type(image), image)
        assert second == {"type": "text", "text": prompt}
    else:
        label, first, reference_label, second, text = content
        assert label == {"type": "text", "text": "Input image:"}
        assert decoded_image(first) == (image_media_type(image), image)
        assert reference_label == {"type": "text", "text": "Reference image:"}
        assert decoded_image(second) == (
            image_media_type(reference_image), reference_image)
        assert text == {"type": "text", "text": prompt}

    # The body is what the engine receives, and the arguments are left as
    # they were.
    assert json.loads(json.dumps(body)) == body
    assert sampling_params == given_params


@pytest.mark.parametrize("data, media_type", [
    (JPEG, "image/jpeg"),
    (PNG, "image/png"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    # Not a PNG by its first eight bytes: JPEG, as for anything else.
    (b"\x89PNG\r\n\x1a", "image/jpeg"),
    (b"GIF89a", "image/jpeg"),
    (b"RIFF\x00\x00\x00\x00WEBP", "image/jpeg"),
    (b"", "image/jpeg"),
])
def test_the_media_type_of_an_image_comes_from_its_first_bytes(
        data, media_type):
    assert image_media_type(data) == media_type
    body = build_chat_request("model-a", "What is this?", image=data,
                              level="off")
    assert decoded_image(body["messages"][0]["content"][0]) == (
        media_type, data)


def test_the_default_request_is_the_one_the_device_api_sends():
    body = build_chat_request(
        "qwen4-35b-a3b-q4-k-m", "What is the capital of Australia?",
        {"max_tokens": 256, "temperature": 0.7, "top_p": 1.0},
        system_prompt="Answer in one word.")

    assert body == {
        "model": "qwen4-35b-a3b-q4-k-m",
        "messages": [
            {"role": "system", "content": "Answer in one word."},
            {"role": "user", "content": "What is the capital of Australia?"},
        ],
        "max_tokens": 256, "temperature": 0.7, "top_p": 1.0,
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": True,
                                 "reasoning_effort": "high"},
    }


def test_two_images_are_labelled_and_in_the_order_input_then_reference():
    body = build_chat_request(
        "model-a", "Is the part the same as the reference?", image=JPEG,
        reference_image=PNG, level="off", stream=True)

    assert body["messages"] == [{"role": "user", "content": [
        {"type": "text", "text": "Input image:"},
        {"type": "image_url", "image_url": {
            "url": "data:image/jpeg;base64,"
                   + base64.b64encode(JPEG).decode("ascii")}},
        {"type": "text", "text": "Reference image:"},
        {"type": "image_url", "image_url": {
            "url": "data:image/png;base64,"
                   + base64.b64encode(PNG).decode("ascii")}},
        {"type": "text", "text": "Is the part the same as the reference?"},
    ]}]
    assert body["stream"] is True
    assert body["chat_template_kwargs"] == {"enable_thinking": False}


# ---------------------------------------------------------------------------
# A video
# ---------------------------------------------------------------------------


@settings(deadline=None)
@given(model_name=model_names, prompt=prompts,
       sampling_params=sampling_parameters, video=videos,
       image=st.none() | images, reference_image=st.none() | images,
       system_prompt=system_prompts, level=st.sampled_from(LEVELS),
       caps=template_capabilities, stream=st.booleans())
def test_a_video_follows_the_prompts_text_with_its_bytes_unchanged(
        model_name, prompt, sampling_params, video, image, reference_image,
        system_prompt, level, caps, stream):
    """**Feature: llamacpp-engine-support, Property 6: Chat request construction**

    **Validates: Requirements 9.5**

    For any prompt and video, with any sampling parameters, system
    prompt, reasoning effort and template capabilities: the user content
    is the prompt as a text part and then the video part, whose data
    decodes from base64 to the video's bytes unchanged. Everything else
    of the body is that of the same request without the video, whose
    content is the prompt alone. A reference image without an image is
    not sent with a video either. With an image as well, which the device
    API never sends, nothing of the request without the video is dropped:
    the video part follows its content. When ``reasoning_arguments``
    refuses the level, no body is built.
    """
    given_params = copy.deepcopy(sampling_params)
    arguments = (model_name, prompt, sampling_params, image, reference_image,
                 system_prompt, level, caps, stream)
    try:
        reasoning_arguments(level, caps)
    except ReasoningEffortUnsupported:
        with pytest.raises(GenerationError) as raised:
            build_chat_request(*arguments, video=video)
        assert raised.value.model_name == model_name
        return
    without = build_chat_request(*arguments)

    body = build_chat_request(*arguments, video=video)

    # The video changes the user content and nothing else.
    assert list(body) == list(without)
    for key in body:
        if key != "messages":
            assert body[key] == without[key]
    assert body["messages"][:-1] == without["messages"][:-1]
    user = body["messages"][-1]
    assert set(user) == {"role", "content"} and user["role"] == "user"
    content = user["content"]
    if image is None:
        assert without["messages"][-1]["content"] == prompt
        text, part = content
        assert text == {"type": "text", "text": prompt}
    else:
        *before, part = content
        assert before == without["messages"][-1]["content"]
    assert decoded_video(part) == video

    assert json.loads(json.dumps(body)) == body
    assert sampling_params == given_params


def test_a_video_request_is_the_prompt_and_then_the_video():
    video = MP4 + b"four colours, one after the other"

    body = build_chat_request(
        "qwen4-35b-a3b-q4-k-m", "Which colours appear, in order?",
        {"max_tokens": 64, "temperature": 0}, level="off", video=video)

    assert body == {
        "model": "qwen4-35b-a3b-q4-k-m",
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "Which colours appear, in order?"},
            {"type": "input_video", "input_video": {
                "data": base64.b64encode(video).decode("ascii")}},
        ]}],
        "max_tokens": 64, "temperature": 0,
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    assert video_part(b"\x00\x01\x02") == {
        "type": "input_video", "input_video": {"data": "AAEC"}}


def test_the_video_is_the_last_parameter_of_the_request():
    """The parameters before it keep their places, so a call that names
    none of them builds the body it built before."""
    arguments = ("model-a", "What moves?", {"max_tokens": 8}, None, None,
                 "Be brief.", "low", None, True)

    assert build_chat_request(*arguments, b"a video") == build_chat_request(
        *arguments, video=b"a video")
    assert build_chat_request(*arguments, None) == build_chat_request(
        *arguments)
    assert build_chat_request(*arguments)["messages"][-1] == {
        "role": "user", "content": "What moves?"}


# ---------------------------------------------------------------------------
# The breakdown
# ---------------------------------------------------------------------------

json_values = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(), st.floats(),
              st.text(max_size=8), st.just(10 ** 400), st.just(-1),
              st.just(41.6)),
    lambda children: st.one_of(
        st.lists(children, max_size=3),
        st.dictionaries(st.sampled_from([
            "choices", "message", "finish_reason", "usage", "timings",
            "prompt_ms", "predicted_ms", "prompt_tokens",
            "completion_tokens", "content"]), children, max_size=4)),
    max_leaves=12)

finish_reasons = st.one_of(st.sampled_from(["stop", "length"]), json_values)

#: Responses of the engine's shape, each part of which can be missing or
#: hold anything, and responses that are anything at all.
responses = st.one_of(
    json_values,
    st.fixed_dictionaries({}, optional={
        "choices": st.one_of(json_values, st.lists(
            st.fixed_dictionaries({}, optional={
                "finish_reason": finish_reasons,
                "message": json_values}), max_size=2)),
        "usage": st.one_of(json_values, st.fixed_dictionaries({}, optional={
            "prompt_tokens": json_values,
            "completion_tokens": json_values})),
        "timings": st.one_of(json_values, st.fixed_dictionaries({}, optional={
            "prompt_ms": json_values, "predicted_ms": json_values})),
    }))


def available(value):
    """An available phase or count: a whole number that is zero or more."""
    return type(value) is int and value >= 0


@settings(deadline=None)
@given(response=responses, image_supplied=st.booleans())
def test_the_breakdown_of_any_response_says_whether_an_image_was_sent(
        response, image_supplied):
    """**Feature: llamacpp-engine-support, Property 6: Chat request construction**

    **Validates: Requirements 4.11**

    For any engine response, whatever it holds, the breakdown built from
    it has ``image_tokens_applicable`` equal to whether the request
    carried an image and ``prefill_includes_queueing`` false. The queueing
    time and the image tokens are unavailable, every other value is
    unavailable or a whole number that is zero or more, and building it
    never raises.
    """
    breakdown = breakdown_from_response(response, image_supplied)

    assert isinstance(breakdown, GenerationPhaseBreakdown)
    assert breakdown.image_tokens_applicable is image_supplied
    assert breakdown.prefill_includes_queueing is False
    assert breakdown.queueing_ms is None
    assert breakdown.image_tokens is None
    for value in (breakdown.prefill_ms, breakdown.decode_ms,
                  breakdown.prompt_tokens, breakdown.output_tokens):
        assert value is None or available(value)
    assert breakdown.truncated in (None, True, False)
    # It renders as the device API's generation_metrics.
    payload = breakdown.to_payload()
    assert payload["queueing_ms"] == "unavailable"
    assert payload["prefill_includes_queueing"] is False
    assert payload["image_tokens"] == (
        "unavailable" if image_supplied else "n/a")


@settings(deadline=None)
@given(prompt_ms=st.floats(0, 1e7), predicted_ms=st.floats(0, 1e7),
       prompt_tokens=st.integers(0, 10 ** 6),
       completion_tokens=st.integers(0, 10 ** 6),
       finish_reason=st.sampled_from(["stop", "length"]),
       image_supplied=st.booleans())
def test_the_breakdown_maps_the_engines_timings_and_usage(
        prompt_ms, predicted_ms, prompt_tokens, completion_tokens,
        finish_reason, image_supplied):
    """**Feature: llamacpp-engine-support, Property 6: Chat request construction**

    **Validates: Requirements 4.11**

    For any response with timings and usage: the prefill and decode times
    are the engine's prompt and predicted times rounded to whole
    milliseconds, the token counts are those of ``usage``, and
    ``truncated`` says whether the generation ended at the token limit.
    """
    response = completion(
        "an answer", finish_reason=finish_reason,
        prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
        prompt_ms=prompt_ms, predicted_ms=predicted_ms)

    breakdown = breakdown_from_response(response, image_supplied)

    assert breakdown == GenerationPhaseBreakdown(
        queueing_ms=None, prefill_ms=round(prompt_ms),
        decode_ms=round(predicted_ms), prompt_tokens=prompt_tokens,
        output_tokens=completion_tokens, image_tokens=None,
        image_tokens_applicable=image_supplied,
        truncated=finish_reason == "length",
        prefill_includes_queueing=False)
    assert abs(breakdown.prefill_ms - prompt_ms) <= 0.5
    assert abs(breakdown.decode_ms - predicted_ms) <= 0.5


def test_a_response_without_timings_gives_unavailable_phases():
    response = completion("an answer")
    del response["timings"]

    breakdown = breakdown_from_response(response, True)

    assert breakdown.prefill_ms is None and breakdown.decode_ms is None
    assert breakdown.prompt_tokens == 12 and breakdown.output_tokens == 3
    assert breakdown.truncated is False
    assert breakdown.to_payload() == {
        "queueing_ms": "unavailable", "prefill_ms": "unavailable",
        "decode_ms": "unavailable", "prefill_includes_queueing": False,
        "prompt_tokens": 12, "output_tokens": 3,
        "image_tokens": "unavailable", "truncated": False}


def test_a_number_too_large_for_a_float_does_not_fail_the_breakdown():
    response = completion("an answer")
    response["timings"] = {"prompt_ms": 10 ** 400, "predicted_ms": 1}

    breakdown = breakdown_from_response(response, False)

    assert breakdown.prefill_ms == 10 ** 400
    assert breakdown.decode_ms == 1


@pytest.mark.parametrize("value", [
    None, "41.6", True, -1, -0.5, float("nan"), float("inf"), [41.6], {}])
def test_a_time_that_is_not_a_number_of_milliseconds_is_unavailable(value):
    response = completion("an answer")
    response["timings"] = {"prompt_ms": value, "predicted_ms": 120.4}
    response["usage"] = {"prompt_tokens": value, "completion_tokens": 3}

    breakdown = breakdown_from_response(response, False)

    assert breakdown.prefill_ms is None
    assert breakdown.decode_ms == 120
    assert breakdown.prompt_tokens is None
    assert breakdown.output_tokens == 3
