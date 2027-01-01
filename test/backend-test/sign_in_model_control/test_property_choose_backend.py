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
"""**Feature: sign-in-model-control, Property 3: The choice of the backend**

For any answers of the two port waits and of the probes, ``choose_backend``
returns the listener's endpoint only if a probe returned True, returns the
device API's endpoint only if the device API's port was found open and no
probe returned True, and returns None only if neither holds. It never
returns the listener after a probe that returned False and none that
returned True.

Written for Python 3.8 as well. Hypothesis conventions of the directory:
``@settings(deadline=None)`` and no fixed number of examples.
"""
from hypothesis import given, settings
from hypothesis import strategies as st

from dda_triton import model_autostart_utils as helper

ANSWERS = st.one_of(st.booleans(), st.none(), st.sampled_from([0, 1, "", "yes"]))


@settings(deadline=None)
@given(listener_open=st.booleans(), device_api_open=st.booleans(),
       probes=st.lists(ANSWERS, min_size=2, max_size=2),
       request_by=st.sampled_from(["StartModel", "StopModel"]))
def test_the_choice_of_the_backend(listener_open, device_api_open, probes, request_by):
    waits, given_answers = [], []
    pending = list(probes)

    def waiter(host, port, requestBy):
        waits.append((host, port, requestBy))
        if port == helper.MODEL_CONTROL_PORT:
            return listener_open
        return device_api_open

    def probe(host, port, requestBy):
        assert (host, port, requestBy) == ("localhost", 8903, request_by)
        answer = pending.pop(0)
        given_answers.append(answer)
        return answer

    endpoint = helper.choose_backend(request_by, waiter=waiter, probe=probe)
    a_true = any(answer is True for answer in given_answers)
    a_false = any(answer is False for answer in given_answers)
    device_api_found_open = (("localhost", 5000, request_by) in waits) and device_api_open

    assert waits[0] == ("localhost", 8903, request_by)
    assert len(given_answers) <= 2
    if endpoint is not None and endpoint.kind == "model_control":
        assert a_true
        assert endpoint == helper.BackendEndpoint("localhost", 8903, "model_control")
    elif endpoint is not None:
        assert endpoint == helper.BackendEndpoint("localhost", 5000, "device_api")
        assert device_api_found_open and not a_true
    else:
        assert not a_true and not device_api_found_open
    if a_true:
        assert endpoint.kind == "model_control"
        assert given_answers[-1] is True, "the first True ends the choice"
    if a_false and not a_true:
        assert endpoint is None or endpoint.kind == "device_api"
