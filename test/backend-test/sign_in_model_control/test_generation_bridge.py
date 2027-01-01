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
"""The text-generation bridge: a caller on another thread of the backend
gets the answer of the generate route's function.

``endpoints/text_generation_bridge.py`` runs the function of
``POST /text-generation/{model_name}/generate`` on the event loop that serves
the device API, and returns its status and its payload to the thread that
asked. Here that loop runs on a thread of the test, and the module of the
route is a stand-in with ``get_runtime`` and ``generate_text``.

Each test that registers a loop puts the bridge's registration back as it
found it.

Runs under ``--noconftest`` and needs pytest and FastAPI.
"""
import ast
import asyncio
import importlib.util
import logging
import re
import sys
import threading
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.responses import JSONResponse

from endpoints import text_generation_bridge as bridge

MODEL = "model-a"
PROMPT = "Describe the part on the conveyor"
SYSTEM_PROMPT = "Answer in one sentence"
IMAGE_B64 = "c3RhbmQtaW4gaW1hZ2UgYnl0ZXM="
ANSWER = "The part has a scratch on its left edge"
RUNTIME = object()
NO_RUNTIME_DETAIL = "The vLLM runtime is not available on this device."
INTERNAL_ERROR = {"detail": "internal error; see the LocalServer log"}


class Route:
    """A stand-in for the module of the generate route. ``generate_text``
    records each call and the thread and the loop it ran on. Then it raises
    ``outcome`` when that is an exception, awaits it when it is a coroutine
    function, and returns it otherwise."""

    def __init__(self, outcome=None, no_runtime=None):
        self.outcome = outcome
        self.no_runtime = no_runtime
        self.calls = []
        self.threads = []
        self.loops = []

    def get_runtime(self):
        if self.no_runtime is not None:
            raise self.no_runtime
        return RUNTIME

    async def generate_text(self, model_name, body, runtime):
        self.calls.append((model_name, body, runtime))
        self.threads.append(threading.current_thread())
        self.loops.append(asyncio.get_running_loop())
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        if asyncio.iscoroutinefunction(self.outcome):
            return await self.outcome()
        return self.outcome


class LoopThread:
    """An event loop that runs on a thread of its own."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name="stand-in-api-loop",
                                       daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        if self.thread.is_alive():
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(timeout=10)
        self.loop.close()


@pytest.fixture
def registration():
    """Puts the bridge's registration back as the test found it."""
    before, set_api_loop = bridge.api_loop(), bridge.set_api_loop
    yield
    set_api_loop(before)


@pytest.fixture
def api(registration):
    """A running event loop, registered with the bridge as ``app.py``
    registers the loop that serves the device API."""
    running = LoopThread()
    running.start()
    bridge.set_api_loop(running.loop)
    yield running
    running.stop()


def use(monkeypatch, route):
    monkeypatch.setattr(bridge, "_text_generation_module", lambda: route)
    return route


def bridge_records(caplog, level):
    return [record for record in caplog.records
            if record.name == bridge.logger.name and record.levelno == level]


# ---------------------------------------------------------------------------
# The module and its registration
# ---------------------------------------------------------------------------

def test_the_module_imports_the_standard_library_alone_at_module_scope():
    tree = ast.parse(Path(bridge.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported and imported <= set(sys.stdlib_module_names), imported


def test_a_module_that_no_one_has_set_up_has_no_loop():
    spec = importlib.util.spec_from_file_location("text_generation_bridge_second_copy",
                                                  bridge.__file__)
    second_copy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(second_copy)
    assert second_copy.api_loop() is None


def test_the_registered_loop_is_the_one_that_was_set(registration):
    loop = object()
    bridge.set_api_loop(loop)
    assert bridge.api_loop() is loop
    bridge.set_api_loop(None)
    assert bridge.api_loop() is None


# ---------------------------------------------------------------------------
# The answer
# ---------------------------------------------------------------------------

def test_a_dict_of_the_route_function_is_answered_200(api, monkeypatch):
    route = use(monkeypatch, Route({"model_name": MODEL, "generated_text": ANSWER}))
    answer = bridge.generate(MODEL, {"prompt": PROMPT, "max_tokens": 64}, 10)
    assert answer == (200, {"model_name": MODEL, "generated_text": ANSWER})
    assert route.calls == [(MODEL, {"prompt": PROMPT, "max_tokens": 64}, RUNTIME)]


@pytest.mark.parametrize("status, content", [
    (409, {"model_name": MODEL, "state": "loading"}),
    (409, {"model_name": MODEL, "state": "failed", "reason": "the engine process exited"}),
    (422, {"field": "prompt", "reason": "prompt must be a non-empty string"}),
    (502, {"model_name": MODEL, "reason": "the engine process exited"}),
    (504, {"model_name": MODEL, "timeout_seconds": 120.0}),
])
def test_a_json_response_gives_its_status_and_its_decoded_body(api, monkeypatch, status, content):
    use(monkeypatch, Route(JSONResponse(status_code=status, content=content)))
    assert bridge.generate(MODEL, {"prompt": PROMPT}, 10) == (status, content)


def test_the_function_runs_on_the_registered_loop_and_its_thread(api, monkeypatch):
    route = use(monkeypatch, Route({"generated_text": ANSWER}))
    bridge.generate(MODEL, {"prompt": PROMPT}, 10)
    assert route.threads == [api.thread]
    assert route.loops == [api.loop]
    assert api.thread is not threading.current_thread()


def test_a_request_that_is_handed_over_before_the_loop_runs_waits_for_it(registration,
                                                                         monkeypatch):
    use(monkeypatch, Route({"generated_text": ANSWER}))
    not_yet_running = LoopThread()
    bridge.set_api_loop(not_yet_running.loop)
    answers = []
    asking = threading.Thread(
        target=lambda: answers.append(bridge.generate(MODEL, {"prompt": PROMPT}, 10)))
    try:
        asking.start()
        asking.join(timeout=0.2)
        assert asking.is_alive() and answers == []
        not_yet_running.start()
        asking.join(timeout=10)
    finally:
        not_yet_running.stop()
    assert answers == [(200, {"generated_text": ANSWER})]


# ---------------------------------------------------------------------------
# The two JSON round trips
# ---------------------------------------------------------------------------

def test_the_function_receives_the_body_as_a_request_carries_it(api, monkeypatch):
    route = use(monkeypatch, Route({"generated_text": ANSWER}))
    body = {"prompt": PROMPT, "max_tokens": 64, "extra": (1, 2), 7: "seven"}
    bridge.generate(MODEL, body, 10)
    [(_, received, _)] = route.calls
    assert received == {"prompt": PROMPT, "max_tokens": 64, "extra": [1, 2], "7": "seven"}
    assert isinstance(received["extra"], list)
    # A copy: what the function does to its body does not reach the caller's.
    received["prompt"] = "changed by the function"
    assert body == {"prompt": PROMPT, "max_tokens": 64, "extra": (1, 2), 7: "seven"}


def test_the_caller_receives_the_payload_as_an_answer_carries_it(api, monkeypatch):
    payload = {"generated_text": ANSWER, "generation_metrics": {"prefill_ms": 42, "parts": (1, 2)},
               3: "three"}
    use(monkeypatch, Route(payload))
    status, received = bridge.generate(MODEL, {"prompt": PROMPT}, 10)
    assert status == 200
    assert received == {"generated_text": ANSWER,
                        "generation_metrics": {"prefill_ms": 42, "parts": [1, 2]}, "3": "three"}
    assert isinstance(received["generation_metrics"]["parts"], list)
    assert received is not payload


@pytest.mark.parametrize("value, error", [(object(), TypeError), (float("nan"), ValueError)])
def test_a_body_that_json_does_not_carry_is_not_handed_over(api, monkeypatch, value, error):
    route = use(monkeypatch, Route({"generated_text": ANSWER}))
    with pytest.raises(error):
        bridge.generate(MODEL, {"prompt": PROMPT, "temperature": value}, 10)
    assert route.calls == []


# ---------------------------------------------------------------------------
# The 503 and the 500
# ---------------------------------------------------------------------------

def test_a_backend_without_a_runtime_is_answered_503(api, monkeypatch, caplog):
    route = use(monkeypatch, Route(
        no_runtime=HTTPException(status_code=503, detail=NO_RUNTIME_DETAIL)))
    with caplog.at_level(logging.INFO, logger=bridge.logger.name):
        answer = bridge.generate(MODEL, {"prompt": PROMPT}, 10)
    assert answer == (503, {"detail": NO_RUNTIME_DETAIL})
    assert route.calls == []
    assert bridge_records(caplog, logging.ERROR) == []
    [line] = bridge_records(caplog, logging.INFO)
    assert "answered 503" in line.getMessage()


def test_an_exception_of_the_route_function_is_answered_500_and_logged_with_its_traceback(
        api, monkeypatch, caplog):
    use(monkeypatch, Route(RuntimeError("the stand-in function failed")))
    with caplog.at_level(logging.INFO, logger=bridge.logger.name):
        answer = bridge.generate(MODEL, {"prompt": PROMPT}, 10)
    assert answer == (500, INTERNAL_ERROR)
    [error] = bridge_records(caplog, logging.ERROR)
    assert MODEL in error.getMessage()
    assert error.exc_info is not None and error.exc_info[0] is RuntimeError
    assert "the stand-in function failed" in caplog.text
    [line] = bridge_records(caplog, logging.INFO)
    assert "answered 500" in line.getMessage()


def test_a_route_module_that_cannot_be_imported_is_answered_500(api, monkeypatch, caplog):
    def no_module():
        raise ImportError("the stand-in module cannot be imported")

    monkeypatch.setattr(bridge, "_text_generation_module", no_module)
    with caplog.at_level(logging.INFO, logger=bridge.logger.name):
        answer = bridge.generate(MODEL, {"prompt": PROMPT}, 10)
    assert answer == (500, INTERNAL_ERROR)
    [error] = bridge_records(caplog, logging.ERROR)
    assert error.exc_info[0] is ImportError


def test_a_payload_that_json_does_not_carry_is_answered_500(api, monkeypatch):
    use(monkeypatch, Route({"generated_text": object()}))
    assert bridge.generate(MODEL, {"prompt": PROMPT}, 10) == (500, INTERNAL_ERROR)


# ---------------------------------------------------------------------------
# A request that is not handed over
# ---------------------------------------------------------------------------

def test_generate_raises_when_no_loop_is_registered(registration, monkeypatch):
    route = use(monkeypatch, Route({"generated_text": ANSWER}))
    bridge.set_api_loop(None)
    with pytest.raises(RuntimeError, match="no event loop"):
        bridge.generate(MODEL, {"prompt": PROMPT}, 10)
    assert route.calls == []


def test_generate_raises_when_the_registered_loop_is_closed(registration, monkeypatch):
    route = use(monkeypatch, Route({"generated_text": ANSWER}))
    closed = asyncio.new_event_loop()
    closed.close()
    bridge.set_api_loop(closed)
    with pytest.raises(RuntimeError, match="closed"):
        bridge.generate(MODEL, {"prompt": PROMPT}, 10)
    assert route.calls == []


def test_generate_raises_on_the_thread_that_runs_the_registered_loop(api, monkeypatch):
    route = use(monkeypatch, Route({"generated_text": ANSWER}))

    async def ask_on_the_loop():
        return bridge.generate(MODEL, {"prompt": PROMPT}, 10)

    asked = asyncio.run_coroutine_threadsafe(ask_on_the_loop(), api.loop)
    with pytest.raises(RuntimeError, match="own event loop"):
        asked.result(30)
    assert route.calls == []


# ---------------------------------------------------------------------------
# The time limit
# ---------------------------------------------------------------------------

def test_no_answer_within_the_limit_raises_the_built_in_timeout_error(api, monkeypatch):
    release = threading.Event()
    finished = threading.Event()

    async def generation():
        while not release.is_set():
            await asyncio.sleep(0.01)
        finished.set()
        return {"generated_text": ANSWER}

    route = use(monkeypatch, Route(generation))
    try:
        with pytest.raises(TimeoutError) as raised:
            bridge.generate(MODEL, {"prompt": PROMPT}, 0.25)
        assert raised.type is TimeoutError
        assert "'{0}'".format(MODEL) in str(raised.value)
        assert "0.25 s" in str(raised.value)
        assert len(route.calls) == 1
        # The generation is not cancelled: it goes on and ends by itself.
        assert not finished.is_set()
    finally:
        release.set()
    assert finished.wait(10)


# ---------------------------------------------------------------------------
# The log line
# ---------------------------------------------------------------------------

def test_one_info_line_names_the_model_the_status_and_the_duration_and_nothing_of_the_request(
        api, monkeypatch, caplog):
    use(monkeypatch, Route({"model_name": MODEL, "generated_text": ANSWER}))
    body = {"prompt": PROMPT, "image": IMAGE_B64, "system_prompt": SYSTEM_PROMPT}
    with caplog.at_level(logging.DEBUG, logger=bridge.logger.name):
        bridge.generate(MODEL, body, 10)
    records = [record for record in caplog.records if record.name == bridge.logger.name]
    assert [record.levelno for record in records] == [logging.INFO]
    line = records[0].getMessage()
    assert re.fullmatch(
        r"text generation for the workflow engine: model 'model-a' answered 200 in \d+ ms", line)
    for text in (PROMPT, IMAGE_B64, SYSTEM_PROMPT, ANSWER):
        assert text not in line


def test_a_model_name_with_a_line_break_stays_on_the_one_line(api, monkeypatch, caplog):
    use(monkeypatch, Route({"generated_text": ANSWER}))
    with caplog.at_level(logging.INFO, logger=bridge.logger.name):
        bridge.generate("model-a\nanother line", {"prompt": PROMPT}, 10)
    [line] = bridge_records(caplog, logging.INFO)
    assert "\n" not in line.getMessage()
    assert "model 'model-a\\nanother line' answered 200" in line.getMessage()
