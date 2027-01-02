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
"""The Text_Generation_API during a Standstill
(rainier-vl-engine-support, design DD19 and DD20).

A Standstill is a power transition of the GPU that does not end: a
generate request would wait on a GPU that does not answer. The
GPU_Power_Watch reports it, and ``app.py`` installs the watch with
``text_generation.set_gpu_power_watch``.

* While an installed watch reports a Standstill, ``generate`` and
  ``generate-stream`` answer 503 ``{"model_name", "reason"}`` with the
  watch's text, before the request is validated and before anything of it
  reaches the runtime, and the list answers every entry as
  ``{"model_name", "state": "unavailable", "reason"}``.
* With no watch installed, with a watch that reports no Standstill, and
  once a Standstill has ended, the three routes answer as before.
* The first request that a Standstill refuses is logged at WARNING, once
  for each Standstill.

The runtime is a fake in the shape of the vLLM manager that records
every call, so a test sees that nothing reached it. The watch is the
stand-in of ``gpu_standstill_fakes``, and in one case the real watch over
a sysfs of the test's own.

Runs as the step "Text-generation handler suites" of the required check
runs this directory: under ``--noconftest``, with pytest, FastAPI and
httpx.

**Validates: Requirements 19.11, 20.1, 20.2**
"""
import contextlib
import json
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from endpoints import text_generation
from gpu_standstill_fakes import FakeWatch, RealWatch
from utils.auth import authorize_request
from vllm_runtime.manager import ModelState, ModelStatus

MODEL = "model-a"
LIST_URL = "/text-generation/models"
GENERATE_URL = "/text-generation/{0}/generate"
STREAM_URL = "/text-generation/{0}/generate-stream"
BOTH = pytest.mark.parametrize("url", [GENERATE_URL, STREAM_URL], ids=["generate", "stream"])

PROMPT = "What is 2 plus 2?"
TEXT = "4"
TOKENS = ["4", "."]

#: What the stand-in reports during the Standstill of these tests.
STANDSTILL = {"since": "the time of the first read", "runtimeStatus": "suspending"}
#: The station's models as the list reports them outside a Standstill.
LISTED = [
    {"model_name": MODEL, "state": "ready"},
    {"model_name": "model-failed", "state": "failed", "reason": "CUDA out of memory"},
    {"model_name": "model-loading", "state": "loading"},
]


class _Runtime:
    """A runtime in the shape of the vLLM manager, with one model in each
    of three states. ``calls`` holds the name of every method that a
    handler called."""

    def __init__(self):
        self.calls = []
        self.models = {
            "model-loading": ModelStatus(ModelState.LOADING),
            MODEL: ModelStatus(ModelState.READY),
            "model-failed": ModelStatus(ModelState.FAILED, reason="CUDA out of memory"),
        }

    def list_models(self):
        self.calls.append("list_models")
        return dict(self.models)

    def state(self, model_name):
        self.calls.append("state")
        return self.models.get(model_name, ModelStatus(ModelState.UNKNOWN))

    def engine_args(self, model_name):
        self.calls.append("engine_args")
        return {"max_model_len": 4096}

    async def generate(self, model_name, prompt, sampling_params, **kwargs):
        self.calls.append("generate")
        return TEXT

    async def generate_stream(self, model_name, prompt, sampling_params, **kwargs):
        self.calls.append("generate_stream")
        for token in TOKENS:
            yield token


@pytest.fixture
def runtime():
    return _Runtime()


@pytest.fixture
def client(runtime):
    app = FastAPI()
    app.include_router(text_generation.router)
    app.dependency_overrides[text_generation.get_runtime] = lambda: runtime
    app.dependency_overrides[authorize_request] = lambda: None
    return TestClient(app)


@pytest.fixture
def install(monkeypatch):
    """Installs a watch in the router's module, as ``app.py`` does, and
    puts back what the module held when the test ends. The module starts
    without a Standstill that it has logged."""
    monkeypatch.setattr(text_generation, "_gpu_power_watch", text_generation._gpu_power_watch)
    monkeypatch.setattr(text_generation, "_standstill_logged_since", None)
    return text_generation.set_gpu_power_watch


class _CollectingHandler(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


@contextlib.contextmanager
def collected():
    """The records that the handlers' module logs."""
    handler = _CollectingHandler()
    logger = text_generation.logger
    earlier = logger.level
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        yield handler.records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(earlier)


def sse(*events):
    """The body of a stream with these events."""
    return "".join("data: {0}\n\n".format(json.dumps(event)) for event in events)


def assert_served(client, runtime):
    """Both generate routes and the list answer as they do on a station
    without a watch, and each request reaches the runtime."""
    response = client.post(GENERATE_URL.format(MODEL), json={"prompt": PROMPT})
    assert response.status_code == 200, response.text
    assert response.json() == {"model_name": MODEL, "generated_text": TEXT}
    response = client.post(STREAM_URL.format(MODEL), json={"prompt": PROMPT})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text == sse(*[{"token": token} for token in TOKENS], {"done": True})
    response = client.get(LIST_URL)
    assert response.status_code == 200, response.text
    assert response.json() == LISTED
    assert runtime.calls == ["engine_args", "state", "generate",
                             "engine_args", "state", "generate_stream", "list_models"]
    del runtime.calls[:]


# ---------------------------------------------------------------------------
# generate and generate-stream
# ---------------------------------------------------------------------------


@BOTH
def test_a_request_in_a_standstill_is_answered_503_and_does_not_reach_the_runtime(
        client, runtime, install, url):
    watch = FakeWatch(STANDSTILL)
    install(watch)

    response = client.post(url.format(MODEL), json={"prompt": PROMPT})

    assert response.status_code == 503, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"model_name": MODEL, "reason": watch.reason()}
    # Not even the model's state or its limits were asked for.
    assert runtime.calls == []


@BOTH
@pytest.mark.parametrize("name, body, outside", [
    # A body that validation refuses.
    (MODEL, {}, 422),
    (MODEL, {"prompt": PROMPT, "max_tokens": "many"}, 422),
    # Models that are not ready, and one that the runtime does not know.
    ("model-loading", {"prompt": PROMPT}, 409),
    ("model-failed", {"prompt": PROMPT}, 409),
    ("model-unknown", {"prompt": PROMPT}, 409),
], ids=["no-prompt", "bad-field", "loading", "failed", "unknown"])
def test_the_503_stands_before_every_other_answer(
        client, runtime, install, url, name, body, outside):
    """The Standstill is asked for first: a request that would be refused
    for its body or for its model's state is answered 503 as well."""
    assert client.post(url.format(name), json=body).status_code == outside
    del runtime.calls[:]
    watch = FakeWatch(STANDSTILL)
    install(watch)

    response = client.post(url.format(name), json=body)

    assert response.status_code == 503, response.text
    assert response.json() == {"model_name": name, "reason": watch.reason()}
    assert runtime.calls == []


@pytest.mark.parametrize("watch", [None, FakeWatch()], ids=["no-watch", "no-standstill"])
def test_outside_a_standstill_the_routes_answer_as_before(client, runtime, install, watch):
    install(watch)

    assert_served(client, runtime)


def test_once_a_standstill_has_ended_the_routes_answer_as_before(client, runtime, install):
    watch = FakeWatch(STANDSTILL)
    install(watch)
    assert client.post(GENERATE_URL.format(MODEL), json={"prompt": PROMPT}).status_code == 503

    watch.current = None

    assert_served(client, runtime)


def test_set_gpu_power_watch_with_none_takes_the_watch_out(client, runtime, install):
    install(FakeWatch(STANDSTILL))
    assert client.post(GENERATE_URL.format(MODEL), json={"prompt": PROMPT}).status_code == 503

    install(None)

    assert_served(client, runtime)


@BOTH
def test_the_watchs_text_alone_says_whether_a_standstill_lasts(
        client, runtime, install, url):
    """The watch's text is None once a Standstill has ended. A handler asks
    for it once and goes by it, as the list does: with a text the request
    is refused, and without one it is served, whatever the watch says a
    moment before or after."""
    class Ended(FakeWatch):
        """Its Standstill has ended by the time its text is asked for."""

        def reason(self):
            return None

    install(Ended(STANDSTILL))
    with collected() as records:
        response = client.post(url.format(MODEL), json={"prompt": PROMPT})
    assert response.status_code == 200, response.text
    assert [name for name in runtime.calls if name.startswith("generate")] == [
        "generate" if url == GENERATE_URL else "generate_stream"]
    assert records == []
    del runtime.calls[:]

    class Ending(FakeWatch):
        """Its Standstill ends right after its text was given."""

        def standstill(self):
            return None

    watch = Ending(STANDSTILL)
    install(watch)
    with collected() as records:
        response = client.post(url.format(MODEL), json={"prompt": PROMPT})
    assert response.status_code == 503, response.text
    assert response.json() == {"model_name": MODEL, "reason": watch.reason()}
    assert runtime.calls == []
    # Nothing tells that Standstill from another one: it is not logged.
    assert records == []


# ---------------------------------------------------------------------------
# The list
# ---------------------------------------------------------------------------


def test_the_list_in_a_standstill_answers_every_entry_as_unavailable(client, runtime, install):
    watch = FakeWatch(STANDSTILL)
    install(watch)

    response = client.get(LIST_URL)

    assert response.status_code == 200, response.text
    # Each model, whatever its state, with the three keys and no other.
    assert response.json() == [
        {"model_name": name, "state": "unavailable", "reason": watch.reason()}
        for name in (MODEL, "model-failed", "model-loading")]
    assert runtime.calls == ["list_models"]


@pytest.mark.parametrize("watch", [None, FakeWatch()], ids=["no-watch", "no-standstill"])
def test_the_list_outside_a_standstill_is_the_list_of_before(client, install, watch):
    install(watch)

    response = client.get(LIST_URL)

    assert response.status_code == 200, response.text
    assert response.json() == LISTED


def test_the_list_of_a_station_without_a_model_is_empty_in_a_standstill(
        client, runtime, install):
    runtime.models = {}
    install(FakeWatch(STANDSTILL))

    assert client.get(LIST_URL).json() == []


# ---------------------------------------------------------------------------
# The log
# ---------------------------------------------------------------------------


def test_the_first_request_that_a_standstill_refuses_is_logged_once(client, install):
    watch = FakeWatch(STANDSTILL)
    install(watch)

    with collected() as records:
        for url in (GENERATE_URL, STREAM_URL, GENERATE_URL):
            assert client.post(url.format(MODEL), json={"prompt": PROMPT}).status_code == 503
        # The list refuses nothing, and logs nothing.
        assert client.get(LIST_URL).status_code == 200

        assert [(record.levelname, record.getMessage()) for record in records] == [
            ("WARNING", "Text generation is refused while the GPU's power management stands "
                        "still; the requests are answered 503. " + watch.reason())]
        del records[:]

        # Outside a Standstill nothing is logged, and the next Standstill
        # is logged again, once.
        watch.current = None
        assert client.post(GENERATE_URL.format(MODEL), json={"prompt": PROMPT}).status_code == 200
        assert records == []
        watch.current = {"since": "the time of a later read", "runtimeStatus": "resuming"}
        for url in (STREAM_URL, GENERATE_URL):
            assert client.post(url.format(MODEL), json={"prompt": PROMPT}).status_code == 503

        assert [(record.levelname, watch.reason() in record.getMessage())
                for record in records] == [("WARNING", True)]


# ---------------------------------------------------------------------------
# The real watch
# ---------------------------------------------------------------------------


def test_the_real_watch_through_a_standstill_and_its_end(client, runtime, install, tmp_path):
    """The GPU_Power_Watch itself, over a sysfs of the test's own: the text
    of the 503 and of the list is the watch's, which tells the operator to
    reboot the device."""
    real = RealWatch(tmp_path)
    install(real.watch)
    assert_served(client, runtime)

    real.begin()

    text = real.watch.reason()
    assert text.startswith("The GPU's power status has read suspending for 4 s")
    assert text.endswith("reboot the device.")
    for url in (GENERATE_URL, STREAM_URL):
        response = client.post(url.format(MODEL), json={"prompt": PROMPT})
        assert response.status_code == 503, response.text
        assert response.json() == {"model_name": MODEL, "reason": text}
    assert client.get(LIST_URL).json() == [
        {"model_name": entry["model_name"], "state": "unavailable", "reason": text}
        for entry in LISTED]
    assert runtime.calls == ["list_models"]
    del runtime.calls[:]

    real.end()

    assert_served(client, runtime)
