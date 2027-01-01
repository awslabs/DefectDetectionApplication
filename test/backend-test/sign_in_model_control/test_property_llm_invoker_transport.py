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
"""**Feature: sign-in-model-control, Property 5: The invoker's outcome does not depend on the transport**

For any invocation and any sequence of answers, each a status with a JSON
object as its payload, ``_default_llm_invoker`` does the same whether it
hands its requests to the text-generation bridge or posts them to the device
API. It sends the same bodies with the same time limit, the same number of
times. It waits the same times for a model that is loading. It calls the
metrics sink with the same values. And it returns the same text, or raises
an error of the same type with the same text.

The two transports are stand-ins that give out the same answers in order.
The HTTP stand-in gives a payload as the JSON text of an answer, which the
invoker decodes, and the bridge's stand-in gives it as the value that the
bridge returns. The invoker's clock is a stand-in too: no wait is slept, and
the budget of the wait for a loading model ends at the same request on every
way. The HTTP call is made in the two cases in which the invoker makes it:
in a process without a registered loop, and with a loop while the device API
asks for no credential.

Hypothesis conventions of the directory: ``@settings(deadline=None)`` and no
fixed number of examples (the directory runs ``--noconftest``).
"""
import json
from unittest import mock

from hypothesis import given, settings
from hypothesis import strategies as st

from endpoints import text_generation_bridge as bridge
from workflow_engine import output_bindings
from workflow_engine.output_bindings import TEXT_GENERATION_URL, _default_llm_invoker

BRIDGE = "the bridge"
HTTP_WITHOUT_A_LOOP = "HTTP, no loop registered"
HTTP_WITHOUT_A_SIGN_IN = "HTTP, a loop registered and no credential asked for"

TEXT = st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=30)
JSON_LEAVES = st.one_of(st.none(), st.booleans(), st.integers(-2 ** 40, 2 ** 40),
                        st.floats(allow_nan=False, allow_infinity=False), TEXT)
JSON_VALUES = st.recursive(
    JSON_LEAVES,
    lambda inner: st.one_of(st.lists(inner, max_size=3),
                            st.dictionaries(TEXT, inner, max_size=3)),
    max_leaves=6)
JSON_OBJECTS = st.dictionaries(TEXT, JSON_VALUES, max_size=4)


def objects_with(**keys):
    """JSON objects that hold these keys, with values of these strategies,
    beside any others."""
    return st.builds(lambda others, chosen: dict(others, **chosen), JSON_OBJECTS,
                     st.fixed_dictionaries(keys))


#: An answer of a model that is loading, for which the invoker waits.
LOADING = st.tuples(st.just(409), objects_with(state=st.just("loading")))
#: A 200: with a text, with a text and metrics, with a value that is no text,
#: and without any of the keys that the invoker reads.
GENERATED = st.tuples(st.just(200), st.one_of(
    objects_with(generated_text=TEXT),
    objects_with(generated_text=TEXT, generation_metrics=JSON_VALUES),
    objects_with(generated_text=JSON_VALUES),
    JSON_OBJECTS))
#: Every other answer, a 409 for a model in another state among them.
OTHER = st.tuples(
    st.sampled_from([400, 401, 403, 404, 409, 422, 500, 502, 503, 504]),
    st.one_of(JSON_OBJECTS, objects_with(state=st.sampled_from(["failed", "unknown", "unloaded"]))))
ANSWERS = st.lists(st.one_of(LOADING, LOADING, GENERATED, OTHER), max_size=6)

MODEL_NAMES = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_.", min_size=1, max_size=20)
PARAMETERS = st.fixed_dictionaries({}, optional={
    "max_tokens": st.one_of(st.none(), st.integers(1, 4096)),
    "temperature": st.one_of(st.none(), st.floats(0.0, 2.0)),
    "top_p": st.one_of(st.none(), st.floats(0.0, 1.0)),
    "modelName": TEXT,
})
OPTIONAL_TEXT = st.one_of(st.none(), TEXT)
#: The budget of the wait for a loading model, in seconds: none, one wait,
#: two waits, and the invoker's own.
BUDGETS = st.sampled_from([0, 5, 10, output_bindings.LLM_LOADING_BUDGET_SEC])
SINKS = st.sampled_from(["no sink", "a sink", "a sink that raises"])


class Clock:
    """In the place of the invoker's ``time``: a wait moves the clock on and
    is recorded, and nothing is slept."""

    def __init__(self):
        self.now = 0.0
        self.waits = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


class HttpAnswer:
    """An HTTP answer with a JSON body, with the parts the invoker reads."""

    def __init__(self, status_code, payload):
        self.status_code = status_code
        self.text = json.dumps(payload)

    def json(self):
        return json.loads(self.text)


def invoke(way, invocation, answers, budget, sink):
    """Run the invoker on one way, and return what its caller and the other
    end of the transport see of the run."""
    left = list(answers)
    requests = []
    sink_calls = []
    clock = Clock()

    def metrics_sink(metrics):
        sink_calls.append(metrics)
        if sink == "a sink that raises":
            raise ValueError("the stand-in sink failed")

    def post(url, json=None, timeout=None):
        assert way != BRIDGE, "an HTTP call on the bridge's way"
        assert url == TEXT_GENERATION_URL.format(model_name=invocation["model_name"])
        requests.append((dict(json), timeout))
        return HttpAnswer(*left.pop(0))

    def generate(model_name, body, timeout_s):
        assert way == BRIDGE, "a call of the bridge on the HTTP way"
        assert model_name == invocation["model_name"]
        requests.append((dict(body), timeout_s))
        status, payload = left.pop(0)
        return status, json.loads(json.dumps(payload))

    before = bridge.api_loop()
    bridge.set_api_loop(None if way == HTTP_WITHOUT_A_LOOP else object())
    try:
        with mock.patch.object(bridge, "device_api_asks_for_credential", lambda: way == BRIDGE), \
                mock.patch.object(bridge, "generate", generate), \
                mock.patch.object(output_bindings, "post_to_text_generation_api", post), \
                mock.patch.object(output_bindings, "time", clock), \
                mock.patch.object(output_bindings, "LLM_LOADING_BUDGET_SEC", budget):
            try:
                outcome = ("returned", _default_llm_invoker(
                    metrics_sink=None if sink == "no sink" else metrics_sink, **invocation))
            except AssertionError:
                raise
            except Exception as error:  # noqa: BLE001 - the outcome under comparison
                outcome = ("raised", type(error).__name__, str(error))
    finally:
        bridge.set_api_loop(before)
    return {"outcome": outcome, "requests": requests, "waits": clock.waits,
            "metrics sink calls": sink_calls, "answers not asked for": len(left)}


@settings(deadline=None)
@given(model_name=MODEL_NAMES, prompt=TEXT, parameters=PARAMETERS, image_b64=OPTIONAL_TEXT,
       reference_b64=OPTIONAL_TEXT, system_prompt=OPTIONAL_TEXT, answers=ANSWERS,
       budget=BUDGETS, sink=SINKS)
def test_the_invoker_does_the_same_through_the_bridge_as_over_http(
        model_name, prompt, parameters, image_b64, reference_b64, system_prompt, answers,
        budget, sink):
    invocation = {"model_name": model_name, "prompt": prompt, "parameters": parameters,
                  "image_b64": image_b64, "reference_b64": reference_b64,
                  "system_prompt": system_prompt}
    # A last answer that ends every run, so that a sequence of loading
    # answers alone does not run out.
    answers = answers + [(200, {"generated_text": "the last answer"})]

    through_the_bridge = invoke(BRIDGE, invocation, answers, budget, sink)
    over_http = invoke(HTTP_WITHOUT_A_LOOP, invocation, answers, budget, sink)
    over_http_without_a_sign_in = invoke(HTTP_WITHOUT_A_SIGN_IN, invocation, answers, budget, sink)

    assert through_the_bridge == over_http
    assert over_http_without_a_sign_in == over_http
    assert through_the_bridge["requests"], "every run sends one request at least"
