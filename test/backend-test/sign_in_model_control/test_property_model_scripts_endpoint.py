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
"""**Feature: sign-in-model-control, Property 4: A script does the same against either endpoint**

For any scripted backend (a sequence of states of the model, and the
statuses of its start and stop answers), the Startup and the Shutdown send
the same requests in the same order, apart from the host and the port, wait
the same times, write the same load outcome record, leave the same
repository entries and return the same exit code, whether the endpoint is
the model-control listener's or the device API's.

Each run uses the stand-in backend of ``triton_cleanup_wedge/fakes.py`` and
a stand-in clock; ``choose_backend`` is replaced by one that gives the
endpoint of the run. Written for Python 3.8 as well. Hypothesis conventions
of the directory: ``@settings(deadline=None)`` and no fixed number of
examples.
"""
import os
import shutil
import signal
import tempfile
import time
from unittest import mock

from hypothesis import given, settings
from hypothesis import strategies as st

import dda_triton.convert_model_cleanup as ccm
import dda_triton.model_convertor as mc
from dda_triton import model_autostart_utils as helper
from dda_triton import model_status_records as records
from triton_cleanup_wedge.fakes import FakeBackend, FakeTime, write_entry, write_fixture_model

M = "model-property-endpoint"
ENDPOINTS = {
    "model_control": helper.BackendEndpoint("localhost", 8903, "model_control"),
    "device_api": helper.BackendEndpoint("localhost", 5000, "device_api"),
}
STATES = st.sampled_from(["UNKNOWN", "LOADING", "READY", "UNAVAILABLE", "UNLOADING", None])
SCRIPTS = st.fixed_dictionaries({
    "states": st.lists(STATES, min_size=1, max_size=6),
    "start_status": st.sampled_from([200, 403, 409, 500]),
    "stop_status": st.sampled_from([200, 403, 500]),
    "failure_reason": st.one_of(st.none(), st.just("the model file is missing")),
})


def backend_for(script):
    states = [s for s in script["states"]]
    backend = FakeBackend(states={M: states}, start_status=script["start_status"],
                          stop_status=script["stop_status"],
                          failure_reasons=({M: script["failure_reason"]}
                                           if script["failure_reason"] else None))
    return backend


def paths(backend, endpoint):
    prefix = "http://{0}:{1}".format(endpoint.host, endpoint.port)
    out = []
    for call in backend.calls:
        assert call["url"].startswith(prefix + "/"), call["url"]
        out.append((call["url"][len(prefix):], call["timeout"]))
    return out


def run_startup(script, kind):
    work = tempfile.mkdtemp(prefix="model-scripts-property-")
    try:
        repo = os.path.join(work, "repo")
        records_dir = os.path.join(work, "records")
        deployed = write_fixture_model(os.path.join(work, "deployed"))
        backend = backend_for(script)
        ft = FakeTime()
        endpoint = ENDPOINTS[kind]
        previous = signal.getsignal(signal.SIGTERM)
        with mock.patch.object(time, "monotonic", ft.monotonic), \
                mock.patch.object(time, "sleep", ft.sleep), \
                mock.patch.object(mc, "TRITON_MODEL_DIR", repo), \
                mock.patch.object(records, "MODEL_STATUS_DIR", records_dir), \
                mock.patch.object(mc, "capture_pb_stub_missing_file", lambda m, since: None), \
                mock.patch.object(mc.requests, "get", backend.get), \
                mock.patch.object(mc, "wait_for_server", lambda *a, **k: True), \
                mock.patch.object(mc, "choose_backend", lambda requestBy, waiter=None: endpoint):
            try:
                code = mc.main(["--unarchived_model_path", deployed, "--model_version", "8.0.0",
                                "--model_name", M])
            finally:
                signal.signal(signal.SIGTERM, previous)
        record = records.read_load_outcomes(records_dir).get(M)
        if record is not None:
            record = {k: v for k, v in record.items()
                      if k not in ("startupStartedAt", "recordedAt", "writtenAt")}
        entries = sorted(os.listdir(repo)) if os.path.isdir(repo) else []
        return code, paths(backend, endpoint), list(ft.sleeps), record, entries
    finally:
        shutil.rmtree(work, ignore_errors=True)


def run_shutdown(script, kind):
    work = tempfile.mkdtemp(prefix="model-scripts-property-")
    try:
        repo = os.path.join(work, "repo")
        write_entry(repo, M)
        backend = backend_for(script)
        ft = FakeTime()
        endpoint = ENDPOINTS[kind]
        with mock.patch.object(ccm, "choose_backend", lambda requestBy, waiter=None: endpoint), \
                mock.patch.object(ccm.requests, "get", backend.get):
            result = ccm.release_model(M, repo=repo, clock=ft.monotonic, sleep=ft.sleep,
                                       lock_dir=os.path.join(work, "locks"),
                                       records_dir=os.path.join(work, "records"))
        entries = sorted(n for n in os.listdir(repo) if not n.startswith(".trash-"))
        return result, paths(backend, endpoint), list(ft.sleeps), entries
    finally:
        shutil.rmtree(work, ignore_errors=True)


@settings(deadline=None)
@given(script=SCRIPTS)
def test_the_startup_does_the_same_against_either_endpoint(script):
    listener = run_startup(script, "model_control")
    device_api = run_startup(script, "device_api")
    assert listener == device_api


@settings(deadline=None)
@given(script=SCRIPTS)
def test_the_shutdown_does_the_same_against_either_endpoint(script):
    listener = run_shutdown(script, "model_control")
    device_api = run_shutdown(script, "device_api")
    assert listener == device_api
