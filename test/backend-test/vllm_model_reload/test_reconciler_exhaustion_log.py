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
"""The vLLM reconciler's last log line when its retries are exhausted.

When every load attempt of a pass has failed, the reconciler writes one
ERROR line. It used to say in every case that the model stays FAILED, with
the reason the runtime retains. That is what the runtime reports when a
load request arrived and failed there. When no load request reached the
runtime, the model is still STAGED: the runtime holds no failure and no
reason for it, and a staged model is reported as loading. The line now
says which of the two happened, by the state that the runtime reports when
the retries are over.

Three cases, each through ``VllmReconciler._reconcile_one`` with pytest's
``caplog``:

* nothing listens on the runtime's port and the model stays STAGED: the
  last ERROR line names the model, the number of attempts and STAGED, and
  does not say that the model stays FAILED;
* the runtime answers every load with 409 and the model is FAILED with a
  reason: the last ERROR line is the line of before, word for word;
* the model is UNKNOWN by then: the line names that state.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        --noconftest -q -p no:cacheprovider \
        test/backend-test/vllm_model_reload/test_reconciler_exhaustion_log.py
"""
import json
import logging
import socket
from types import SimpleNamespace

import vllm_runtime.reconciler as reconciler_module
from vllm_runtime.manager import ModelState, ModelStatus
from vllm_runtime.reconciler import VllmReconciler

MODEL = "model-reconciler-exhaustion-log"


class Manager:
    """Reports one status for every model, as the runtime's manager does
    through ``state``."""

    def __init__(self, state, reason=None):
        self._status = ModelStatus(state, reason)

    def state(self, model_name):
        return self._status


def closed_port():
    """A loopback port on which nothing listens."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def error_lines_of_one_pass(reconciler, caplog):
    """Run the reconciler on the model and return its ERROR lines."""
    with caplog.at_level(logging.INFO, logger=reconciler_module.logger.name):
        reconciler._reconcile_one(MODEL)
    return [record.getMessage() for record in caplog.records
            if record.levelno == logging.ERROR]


def test_the_line_when_no_load_request_reached_the_runtime(caplog):
    reconciler = VllmReconciler(
        Manager(ModelState.STAGED), port=closed_port(), backoff=(0, 0, 0),
        lifecycle_grace=0)

    errors = error_lines_of_one_pass(reconciler, caplog)

    # Four refused requests, each with a line of its own, then the last.
    assert len(errors) == 5
    assert all(
        "failed at the connection level" in line for line in errors[:4])
    last = errors[-1]
    assert "'{}'".format(MODEL) in last
    assert "4 attempts" in last
    assert "STAGED" in last
    assert "stays FAILED" not in last


def test_the_line_when_the_runtime_holds_a_failure(caplog):
    reason = "engine-construction-error: stand-in failure"
    answer = SimpleNamespace(
        status_code=409, text=json.dumps({"error": reason}))
    reconciler = VllmReconciler(
        Manager(ModelState.FAILED, reason), port=1, backoff=(0, 0, 0),
        lifecycle_grace=0, request_fn=lambda url, timeout=None: answer)

    errors = error_lines_of_one_pass(reconciler, caplog)

    assert errors[-1] == (
        "vLLM reconciler: model '{}' FAILED to reload after 4 attempts — "
        "automatic retries are exhausted; retained reason: {}. The model "
        "stays FAILED until an explicit load or a component restart "
        "re-drives it.".format(MODEL, reason))


def test_the_line_names_another_state(caplog):
    """The runtime no longer knows the name when the retries are over."""
    reconciler = VllmReconciler(
        Manager(ModelState.UNKNOWN), port=closed_port(), backoff=(),
        lifecycle_grace=0)

    errors = error_lines_of_one_pass(reconciler, caplog)

    last = errors[-1]
    assert "'{}'".format(MODEL) in last
    assert "UNKNOWN" in last
    assert "stays FAILED" not in last
