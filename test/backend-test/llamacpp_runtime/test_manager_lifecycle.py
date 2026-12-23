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
"""The life of a llama.cpp model in the runtime manager
(llamacpp-engine-support).

The real manager and its load worker on ``llamacpp_fakes.RuntimeHarness``:
a fake child per load, which serves a fake engine on the port of its
command line; the real health poll and ``/props`` read; and a scripted GPU
listing and component configuration. No engine runs and no GPU is touched.

* The load request: it answers at once, while the load runs; what an
  invalid repository, an unknown name and a model that is already loading
  or serving get.
* The steps of a load and the reason of each failure: the weights, the
  GPU listing, the component configuration, the allow-list, the engine
  that exits, and the engine that is not healthy in time.
* An engine that exits while its model serves.
* The unload, with the marker that records it.
* The shutdown: every engine is signalled before the first wait, and all
  of them have one deadline.
* Names the manager does not track, and names that are not model names.
* The repair of the runtime's directory: its two runs in a load, what a
  refusal and a failure of each give, its one line, and what a manager
  has that is given no repair and no user for the engine.

The harness gives its manager a repair that changes nothing. The cases of
the repair pass one whose answers the test sets, and one case passes the
real repair on the harness's temporary directory. None runs the repair
of a device, which works on that device's own directory.

Runs under ``--noconftest`` and needs pytest, Requests and httpx.

**Validates: Requirements 3.3, 3.4, 3.5, 3.6, 3.10, 5.1, 5.2, 5.3, 5.4,
5.5, 5.8, 5.9, 17.2, 17.10, 19.1, 19.2**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_manager_lifecycle.py \
        -q -p no:cacheprovider --noconftest
"""
import asyncio
import inspect
import json
import logging
import os
import shutil
import signal
import threading
import time

import pytest

from llamacpp_fakes import (
    GPU_UUID,
    ChildScript,
    FakePopen,
    RuntimeHarness,
    bound_ensure_files,
    no_repair,
    repository_document,
    wait_until,
    weights_directory,
    weights_source,
)
from llamacpp_runtime import constants, ownership, weights
from llamacpp_runtime import manager as manager_module
from llamacpp_runtime.constants import ENGINE_GID, ENGINE_UID
from llamacpp_runtime.engine_process import (
    EngineProcess,
    EngineStartCancelled,
)
from llamacpp_runtime.gpu import Gpu, GpuListingError
from llamacpp_runtime.manager import (
    PROGRESS_ENGINE,
    PROGRESS_QUEUED,
    PROGRESS_REPAIR,
    UNKNOWN_STATUS,
    LlamaCppRuntimeManager,
)
from llamacpp_runtime.repository import (
    EngineConfiguration,
    RepositoryFile,
    RepositorySpec,
    parse_document,
)
from vllm_runtime.manager import ModelState, ModelStatus

LOGGER = "llamacpp_runtime.manager"
MODEL = "model-a"
OTHER = "model-b"
MARKER = ".dda_explicit_unload"

#: The one WARNING of a load whose repository carries no sizing values,
#: as the repositories of this file do.
UNVERIFIED = (
    "llama.cpp model model-a: the repository carries no sizing values; the "
    "memory check ran unverified")

#: Made-up GPU UUIDs of the valid shape.
ABSENT_GPU = "GPU-00000000-0000-0000-0000-0000000000aa"
ALSO_ABSENT_GPU = "GPU-00000000-0000-0000-0000-0000000000bb"

#: A three-GPU workstation: two large cards, of which one is in use, and
#: a small one.
THREE_GPUS = [
    Gpu(0, "GPU-00000000-0000-0000-0000-000000000001", "Tesla PG500-216",
        32768, 17188, 15306),
    Gpu(1, "GPU-00000000-0000-0000-0000-000000000002", "Tesla PG500-216",
        32768, 10, 32484),
    Gpu(2, "GPU-00000000-0000-0000-0000-000000000003", "Quadro P4000",
        8192, 365, 7553),
]


class StepClock:
    """A clock that advances ``step`` seconds each time it is read."""

    def __init__(self, step):
        self.step, self.now = step, 1000.0

    def __call__(self):
        self.now += self.step
        return self.now


class EngineDouble:
    """Stands in for an engine process where a test needs a start that
    behaves as no real one does. ``start`` runs ``on_start(double,
    cancel)`` and, when that returns, the engine counts as healthy.
    ``calls`` are the manager's calls, in order."""

    capabilities = base_url = api_key = None

    def __init__(self, spec, on_start):
        self.model_name = spec.model_name
        self.on_start = on_start
        self.calls = []
        self.is_running = False
        #: The engine has exited when its start returns, and cannot say
        #: how.
        self.exits_after_start = False

    def start(self, cancel=None):
        self.calls.append("start")
        self.on_start(self, cancel)
        self.is_running = not self.exits_after_start

    def signal_stop(self):
        self.calls.append("signal_stop")

    def wait_stopped(self, deadline=None):
        self.calls.append("wait_stopped")
        self.is_running = False
        return 0

    def stop(self):
        self.calls.append("stop")
        self.is_running = False
        return 0

    def describe_exit(self):
        raise RuntimeError("the exit cannot be described")


def engine_doubles(runtime, on_start):
    """Let the manager of ``runtime`` create engine doubles. Returns the
    list they are added to."""
    engines = []

    def create(spec, weights_dir, gpu_uuid, on_exit, **options):
        engines.append(EngineDouble(spec, on_start))
        return engines[-1]

    runtime.engine_class = create
    return engines


@pytest.fixture
def runtime(tmp_path):
    runtime = RuntimeHarness(tmp_path)
    yield runtime
    runtime.close()


def never_healthy(runtime):
    """Let the engines of the loads that follow answer their health check
    with 503, so that a load stays in its engine step."""
    runtime.popen = FakePopen(default=ChildScript(health=503))


def loading_in_engine_step(runtime, model_name=MODEL):
    """Wait until the model's load has started its engine."""
    def started():
        try:
            return runtime.engine(model_name) is not None
        except LookupError:
            return False

    assert wait_until(
        lambda: runtime.manager.state(model_name) == ModelStatus(
            ModelState.LOADING, PROGRESS_ENGINE) and started())


def marker_of(runtime, model_name=MODEL):
    return os.path.join(runtime.model_dir, model_name, MARKER)


def messages(caplog, level=None):
    return [record.getMessage() for record in caplog.records
            if record.name == LOGGER
            and (level is None or record.levelno == level)]


def environment_of(child):
    return child.kwargs["env"]


# ---------------------------------------------------------------------------
# The load request
# ---------------------------------------------------------------------------


def test_a_load_request_answers_at_once_while_the_load_runs(runtime):
    never_healthy(runtime)
    runtime.stage(MODEL)

    started = time.monotonic()
    answer = runtime.manager.request_load(MODEL)
    elapsed = time.monotonic() - started

    assert answer == ModelStatus(ModelState.LOADING, PROGRESS_QUEUED)
    assert elapsed < 5.0
    # The load goes on by itself, and says where it is.
    loading_in_engine_step(runtime)
    assert runtime.manager.list_models() == {
        MODEL: ModelStatus(ModelState.LOADING, "starting engine")}
    assert os.path.exists(runtime.processes[0].key_file)

    runtime.engine(MODEL).health = 200

    assert runtime.wait_for_state(MODEL, "READY")
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.READY)
    assert len(runtime.popen.children) == 1


def test_load_is_the_same_request_for_the_control_server(runtime):
    runtime.stage(MODEL)

    first = asyncio.run(runtime.manager.load(MODEL))
    assert first.state is ModelState.LOADING
    assert runtime.wait_for_state(MODEL, "READY")

    assert asyncio.run(runtime.manager.load(MODEL)) == ModelStatus(
        ModelState.READY)
    assert asyncio.run(runtime.manager.load("never-staged")) == UNKNOWN_STATUS
    assert len(runtime.popen.children) == 1


def _other_engine(document):
    document["engine"] = "vllm"


def _other_name(document):
    document["model_name"] = "model-z"


def _no_settings(document):
    del document["engine_configuration"]


def _parent_path(document):
    document["source"]["files"][0]["path"] = "../model-a.gguf"


@pytest.mark.parametrize("damage, field", [
    (None, "model.json"),
    (_other_engine, "engine"),
    (_other_name, "model_name"),
    (_no_settings, "engine_configuration"),
    (_parent_path, "source.files[0].path"),
])
def test_an_invalid_repository_gives_failed_and_queues_nothing(
        runtime, damage, field):
    document = repository_document(MODEL)
    if damage is None:
        document = "{not json"
    else:
        damage(document)
    runtime.stage(MODEL, document=document)
    assert runtime.state(MODEL) == "STAGED"
    workers = [thread for thread in threading.enumerate()
               if thread.name == "llamacpp-load"]

    answer = runtime.manager.request_load(MODEL)

    assert answer.state is ModelState.FAILED
    assert answer.reason.startswith(
        "repository-invalid: {0}: ".format(field))
    assert runtime.manager.state(MODEL) == answer
    assert runtime.manager.list_models() == {MODEL: answer}
    # Nothing was queued: no worker was started for it, and no engine.
    time.sleep(0.05)
    assert [thread for thread in threading.enumerate()
            if thread.name == "llamacpp-load"] == workers
    assert runtime.popen.calls == []
    assert runtime.manager.state(MODEL) == answer
    assert runtime.manager.engine_args(MODEL) == {}


def test_a_failed_model_is_loaded_by_a_later_request(runtime, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    runtime.stage(MODEL, document="{not json")
    assert runtime.manager.request_load(MODEL).state is ModelState.FAILED

    runtime.stage(MODEL)

    assert runtime.manager.request_load(MODEL).state is ModelState.LOADING
    assert runtime.wait_for_state(MODEL, "READY")
    assert any(message.startswith(
        "llama.cpp model model-a: STAGED -> FAILED: repository-invalid: ")
        for message in messages(caplog, logging.ERROR))
    assert "llama.cpp model model-a: FAILED -> LOADING" in messages(caplog)


@pytest.mark.parametrize("serving", [True, False])
def test_a_load_request_leaves_a_ready_or_loading_model_and_reads_nothing(
        runtime, monkeypatch, serving):
    """A ``model.json`` that no longer parses under a model that is
    ``READY``, or ``LOADING``, changes nothing, and neither does a
    repository that is gone: the request answers with the model's state
    and the child goes on. Had the request read the repository, the
    answer would be ``FAILED``, and then ``UNKNOWN``."""
    if not serving:
        never_healthy(runtime)
    runtime.stage(MODEL)
    runtime.manager.request_load(MODEL)
    if serving:
        assert runtime.wait_for_state(MODEL, "READY")
    else:
        loading_in_engine_step(runtime)
    status = runtime.manager.state(MODEL)
    child = runtime.child(MODEL)

    def unexpected_read(directory):
        raise AssertionError("the request read " + directory)

    monkeypatch.setattr(
        manager_module.repository, "parse_repository", unexpected_read)

    runtime.stage(MODEL, document="{not json", weights=False)
    assert runtime.manager.request_load(MODEL) == status
    assert asyncio.run(runtime.manager.load(MODEL)) == status

    shutil.rmtree(os.path.join(runtime.model_dir, MODEL))
    assert runtime.manager.request_load(MODEL) == status

    assert runtime.manager.state(MODEL) == status
    assert status.state is (
        ModelState.READY if serving else ModelState.LOADING)
    assert runtime.popen.children == [child]
    assert child.returncode is None and child.signals == []


def test_an_unknown_name_gives_unknown_and_no_entry(runtime, caplog):
    os.makedirs(os.path.join(runtime.model_dir, "empty-directory"))

    for name in ("never-staged", "empty-directory"):
        assert runtime.manager.request_load(name) == UNKNOWN_STATUS
        assert runtime.manager.state(name) == UNKNOWN_STATUS

    assert runtime.manager.list_models() == {}
    assert runtime.popen.calls == []
    assert any("never-staged" in message and "no repository is staged"
               in message for message in messages(caplog, logging.WARNING))


def test_a_failed_model_whose_repository_is_gone_becomes_unknown(runtime):
    runtime.stage(MODEL, weights=False)
    assert runtime.load(MODEL).state is ModelState.FAILED
    shutil.rmtree(os.path.join(runtime.model_dir, MODEL))
    assert runtime.state(MODEL) == "FAILED"

    assert runtime.manager.request_load(MODEL) == UNKNOWN_STATUS

    assert runtime.manager.state(MODEL) == UNKNOWN_STATUS
    assert runtime.manager.list_models() == {}


def test_loads_run_one_at_a_time_in_the_order_of_their_requests(runtime):
    never_healthy(runtime)
    runtime.stage(MODEL)
    runtime.stage(OTHER)

    runtime.manager.request_load(MODEL)
    runtime.manager.request_load(OTHER)
    loading_in_engine_step(runtime)

    # The second load waits for the worker, and has no engine yet.
    time.sleep(0.05)
    assert runtime.manager.state(OTHER) == ModelStatus(
        ModelState.LOADING, "waiting for the load worker")
    assert len(runtime.popen.children) == 1

    runtime.engine(MODEL).health = 200
    assert runtime.wait_for_state(MODEL, "READY")
    loading_in_engine_step(runtime, OTHER)
    runtime.engine(OTHER).health = 200
    assert runtime.wait_for_state(OTHER, "READY")

    assert [argv[argv.index("--alias") + 1]
            for argv, _ in runtime.popen.calls] == [MODEL, OTHER]
    # Each model has its own engine, port and key.
    first, second = runtime.processes
    assert first.port != second.port
    assert first.api_key != second.api_key


def test_two_requests_at_once_queue_one_load(runtime, monkeypatch, caplog):
    """Both requests find the model staged and validate its repository at
    the same time. One of them queues the load."""
    caplog.set_level(logging.INFO, logger=LOGGER)
    together = threading.Barrier(2)
    parse = manager_module.repository.parse_repository

    def parse_together(directory):
        together.wait(5.0)
        return parse(directory)

    monkeypatch.setattr(
        manager_module.repository, "parse_repository", parse_together)
    runtime.stage(MODEL)
    answers = []
    requests = [threading.Thread(target=lambda: answers.append(
        runtime.manager.request_load(MODEL))) for _ in range(2)]
    for request in requests:
        request.start()
    for request in requests:
        request.join(5.0)

    assert [answer.state for answer in answers] == [ModelState.LOADING] * 2
    assert runtime.wait_for_state(MODEL, "READY")
    assert messages(caplog).count(
        "llama.cpp model model-a: STAGED -> LOADING") == 1
    assert "llama.cpp model model-a: the load was cancelled" not in messages(
        caplog)
    assert len(runtime.popen.children) == 1


def test_a_request_that_meets_the_shutdown_queues_nothing(
        runtime, monkeypatch):
    """The backend shuts down while a request validates its repository."""
    parse = manager_module.repository.parse_repository

    def parse_during_the_shutdown(directory):
        spec = parse(directory)
        runtime.manager.shutdown()
        return spec

    monkeypatch.setattr(manager_module.repository, "parse_repository",
                        parse_during_the_shutdown)
    runtime.stage(MODEL)

    assert runtime.manager.request_load(MODEL) == ModelStatus(
        ModelState.STAGED)

    time.sleep(0.05)
    assert runtime.popen.calls == []
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.STAGED)
    assert not [thread for thread in threading.enumerate()
                if thread.name == "llamacpp-load"]


# ---------------------------------------------------------------------------
# The steps of a load
# ---------------------------------------------------------------------------


def test_the_engine_is_started_on_the_weights_of_the_store_layout(runtime):
    document = runtime.stage(MODEL)

    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)

    directory = os.path.join(
        runtime.weights_dir, "org--model-a", "a" * 40)
    assert directory == weights_directory(runtime.weights_dir, document)
    argv = runtime.child(MODEL).argv
    assert argv[argv.index("-m") + 1] == os.path.join(
        directory, "model-a.gguf")
    assert argv[argv.index("--mmproj") + 1] == os.path.join(
        directory, "mmproj-model-a.gguf")
    assert environment_of(runtime.child(MODEL))[
        "CUDA_VISIBLE_DEVICES"] == GPU_UUID


def test_a_weights_file_that_is_missing_fails_the_load(runtime):
    """The weights step asks its source for the file, and the source of
    the harness answers 404."""
    document = runtime.stage(MODEL, weights=False)

    status = runtime.load(MODEL)

    path = os.path.join(
        weights_directory(runtime.weights_dir, document), "model-a.gguf")
    assert status.state is ModelState.FAILED
    assert status.reason.startswith("weights-unavailable: ")
    assert path in status.reason and "HTTP 404" in status.reason
    assert runtime.popen.calls == []


def test_a_weights_file_of_another_size_fails_the_load(runtime):
    document = runtime.stage(MODEL)
    path = os.path.join(weights_directory(runtime.weights_dir, document),
                        "mmproj-model-a.gguf")
    with open(path, "wb") as handle:
        handle.write(b"\0" * 8)

    status = runtime.load(MODEL)

    # The file of 8 bytes is discarded, and its download fails.
    assert status.state is ModelState.FAILED
    assert status.reason.startswith("weights-unavailable: ")
    assert path in status.reason and "HTTP 404" in status.reason
    assert not os.path.exists(path)
    assert runtime.popen.calls == []

    # With the registered size the next request loads the model.
    with open(path, "wb") as handle:
        handle.write(b"\0" * 7)
    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)


@pytest.mark.parametrize("repo, path, reason", [
    ("org/model-a", "../../outside.gguf",
     "weights-unavailable: the file ../../outside.gguf is not below "),
    ("org/../../..", "outside.gguf",
     "weights-unavailable: the weights of org/../../.. at " + "a" * 40
     + " are not below the weights store "),
])
def test_weights_outside_the_weights_store_fail_the_load(
        runtime, monkeypatch, repo, path, reason):
    """The parser rejects such a repository. Should one reach the load all
    the same, the manager confines the paths it builds itself: the file is
    there, with its registered size, and is not used."""
    spec = RepositorySpec(
        model_name=MODEL, huggingface_repo=repo, revision="a" * 40,
        files=(RepositoryFile("model", path, 11, "0" * 64),),
        engine_configuration=EngineConfiguration(4096, 1024, None, 0, None))
    monkeypatch.setattr(manager_module.repository, "parse_repository",
                        lambda directory: spec)
    runtime.stage(MODEL)
    owner, _, name = repo.partition("/")
    planted = os.path.normpath(os.path.join(
        runtime.weights_dir, owner + "--" + name, "a" * 40, path))
    os.makedirs(os.path.dirname(planted), exist_ok=True)
    with open(planted, "wb") as handle:
        handle.write(b"\0" * 11)

    status = runtime.load(MODEL)

    assert status.state is ModelState.FAILED
    assert status.reason.startswith(reason)
    assert runtime.popen.calls == []
    assert os.path.getsize(planted) == 11


@pytest.mark.parametrize("parts, expected", [
    (("model-a",), "/aws_dda/models/model-a"),
    (("org--model", "a" * 40), "/aws_dda/models/org--model/" + "a" * 40),
    (("q4/model-a.gguf",), "/aws_dda/models/q4/model-a.gguf"),
    (("a/../b",), "/aws_dda/models/b"),
    (("..",), None),
    ((".",), None),
    (("../models",), None),
    # A sibling whose name starts with the base's name.
    (("../models-2/model-a",), None),
    (("model-a/../..",), None),
    (("model-a", "../../../etc/passwd"), None),
    (("/etc/passwd",), None),
])
def test_a_path_is_built_only_below_its_base_directory(parts, expected):
    assert manager_module._path_under("/aws_dda/models", *parts) == expected


def test_a_gpu_listing_that_fails_refuses_the_load(runtime):
    runtime.stage(MODEL)
    runtime.gpus = GpuListingError("nvidia-smi exited with status 9")

    status = runtime.load(MODEL)

    assert status == ModelStatus(
        ModelState.FAILED,
        "preflight-refused: the GPUs could not be listed: nvidia-smi "
        "exited with status 9")
    assert runtime.popen.calls == []


def test_a_device_without_a_gpu_refuses_the_load(runtime):
    """A model is never served from the CPU."""
    runtime.stage(MODEL)
    runtime.gpus = []

    status = runtime.load(MODEL)

    assert status.state is ModelState.FAILED
    assert status.reason.startswith("preflight-refused: ")
    assert status.reason.endswith("no GPU is present")
    assert runtime.popen.calls == []


def test_an_allow_list_with_no_present_uuid_refuses_the_load(runtime):
    runtime.stage(MODEL)
    runtime.config["TextGenerationGpus"] = "{0}, {1}".format(
        ABSENT_GPU, ALSO_ABSENT_GPU)

    status = runtime.load(MODEL)

    assert status.state is ModelState.FAILED
    assert status.reason == (
        "preflight-refused: none of the GPUs listed in TextGenerationGpus "
        "is present: {0}, {1}; present: {2}".format(
            ABSENT_GPU, ALSO_ABSENT_GPU, GPU_UUID))
    # The runtime does not fall back to the GPU that is present.
    assert runtime.popen.calls == []


def test_a_malformed_allow_list_refuses_the_load_and_names_the_entry(runtime):
    runtime.stage(MODEL)
    runtime.config["TextGenerationGpus"] = GPU_UUID + ",card-1"

    status = runtime.load(MODEL)

    assert status.state is ModelState.FAILED
    assert status.reason.startswith(
        "preflight-refused: TextGenerationGpus holds the malformed entry "
        "'card-1'")
    assert runtime.popen.calls == []


@pytest.mark.parametrize("config, cause", [
    (RuntimeError("the IPC call failed"),
     "the configuration read failed: the IPC call failed"),
    ({}, "the configuration read returned an empty configuration"),
    (["StreamShadowName"], "the configuration read returned list"),
    ({"TextGenerationGpus": GPU_UUID},
     "the configuration has no StreamShadowName"),
])
def test_a_configuration_that_cannot_be_read_refuses_the_load(
        runtime, config, cause):
    """A raising reader, an empty mapping, a list and a mapping without
    ``StreamShadowName``: none of them counts as a configuration without an
    allow-list."""
    runtime.stage(MODEL)
    runtime.config = config

    status = runtime.load(MODEL)

    assert status == ModelStatus(
        ModelState.FAILED,
        "preflight-refused: the LocalServer component configuration could "
        "not be read: " + cause)
    assert runtime.popen.calls == []

    # Once the configuration can be read, a later request loads the model.
    runtime.config = {"StreamShadowName": "camera-shadow"}
    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)


def test_the_engine_sees_only_the_gpu_with_the_most_free_memory(runtime):
    runtime.stage(MODEL)
    runtime.gpus = THREE_GPUS

    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)

    assert environment_of(runtime.child(MODEL))[
        "CUDA_VISIBLE_DEVICES"] == THREE_GPUS[1].uuid


def test_the_engine_sees_only_a_gpu_of_the_allow_list(runtime, caplog):
    runtime.stage(MODEL)
    runtime.gpus = THREE_GPUS
    runtime.config["TextGenerationGpus"] = ",".join(
        [ABSENT_GPU, THREE_GPUS[2].uuid, THREE_GPUS[0].uuid])

    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)

    # Not the idle card, which is not listed.
    assert environment_of(runtime.child(MODEL))[
        "CUDA_VISIBLE_DEVICES"] == THREE_GPUS[0].uuid
    # A listed GPU that is not present is logged and skipped.
    assert [message for message in messages(caplog, logging.WARNING)
            if ABSENT_GPU in message] == [
        "llama.cpp model model-a: the GPU {0}, listed in "
        "TextGenerationGpus, is not present and is skipped".format(
            ABSENT_GPU)]


def test_a_child_that_prints_invalid_device_leaves_the_model_failed(runtime):
    """An engine whose GPU is not usable exits instead of serving the
    model from the CPU."""
    runtime.popen = FakePopen(by_model={MODEL: ChildScript(
        output=["load_backend: loaded CUDA backend",
                "error: invalid device: CUDA0"], exit_code=1)})
    runtime.stage(MODEL)

    status = runtime.load(MODEL)

    assert status == ModelStatus(
        ModelState.FAILED,
        "engine-start-failed: the engine exited before it was healthy with "
        "exit code 1; last lines of its log: load_backend: loaded CUDA "
        "backend | error: invalid device: CUDA0")
    argv = runtime.child(MODEL).argv
    assert argv[argv.index("--device") + 1] == "CUDA0"


def test_an_engine_that_is_not_healthy_in_time_is_killed(runtime):
    never_healthy(runtime)
    # The clock gains five minutes at each reading: the start limit of
    # 900 s passes after a few polls.
    runtime.engine_options.update(
        clock=StepClock(300.0), start_timeout_s=900.0)
    runtime.stage(MODEL)

    status = runtime.load(MODEL)

    assert status.state is ModelState.FAILED
    assert status.reason.startswith(
        "engine-start-timeout: the engine was not healthy within 900 s and "
        "was killed")
    assert runtime.child(MODEL).received(signal.SIGKILL)
    assert runtime.child(MODEL).returncode is not None


def test_a_step_that_fails_unexpectedly_fails_its_model_only(runtime):
    runtime.stage(MODEL)
    runtime.stage(OTHER)
    assert runtime.load(OTHER) == ModelStatus(ModelState.READY)
    runtime.gpus = ZeroDivisionError("division by zero")

    status = runtime.load(MODEL)

    assert status == ModelStatus(
        ModelState.FAILED,
        "preflight-refused: the load failed unexpectedly: "
        "ZeroDivisionError: division by zero")
    assert runtime.manager.state(OTHER) == ModelStatus(ModelState.READY)
    assert runtime.child(OTHER).returncode is None

    # The worker goes on with the next load.
    runtime.gpus = THREE_GPUS
    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)


def test_a_failed_load_leaves_every_other_model_as_it_is(runtime):
    runtime.popen = FakePopen(by_model={OTHER: ChildScript(
        output=["error: invalid device: CUDA0"], exit_code=1)})
    for name in (MODEL, OTHER, "model-c"):
        runtime.stage(name)
    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
    child = runtime.child(MODEL)

    assert runtime.load(OTHER).state is ModelState.FAILED

    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.READY)
    assert runtime.manager.state("model-c") == ModelStatus(ModelState.STAGED)
    assert child.returncode is None and child.signals == []
    assert sorted(runtime.manager.list_models()) == [
        MODEL, OTHER, "model-c"]


# ---------------------------------------------------------------------------
# The device reasoning setting before a load
# ---------------------------------------------------------------------------


class SettingDouble:
    """Stands in for the device's reasoning setting. ``ensure_loaded``
    reads the stored level ``low``, unless ``readable`` is false or the
    level has been read, or raises ``error``. Each call is recorded with
    the thread that made it and what ``observe`` returned then."""

    def __init__(self, readable=True, error=None, observe=lambda: None):
        self.readable, self.error, self.observe = readable, error, observe
        self.loaded = False
        self.calls = []

    def ensure_loaded(self):
        self.calls.append((threading.current_thread().name, self.observe()))
        if self.error is not None:
            raise self.error
        self.loaded = self.loaded or self.readable
        return self.loaded

    def current(self):
        return "low" if self.loaded else "high"


def template_arguments_of_a_request(runtime, model_name):
    asyncio.run(runtime.manager.generate(model_name, "What is 2 plus 2?"))
    [request] = runtime.engine(model_name).requests_to("/v1/chat/completions")
    return request.json()["chat_template_kwargs"]


def test_the_load_worker_reads_the_reasoning_setting_before_each_load(
        tmp_path):
    # The stored level could not be read when the backend started.
    setting = SettingDouble(readable=False)
    runtime = RuntimeHarness(tmp_path, reasoning_setting=setting)
    setting.observe = lambda: runtime.manager.list_models()
    try:
        for name in (MODEL, OTHER):
            runtime.stage(name)
        runtime.manager.request_load(MODEL)
        assert runtime.wait_for_state(MODEL, "READY")
        assert template_arguments_of_a_request(runtime, MODEL) == {
            "enable_thinking": True, "reasoning_effort": "high"}

        setting.readable = True
        runtime.manager.request_load(OTHER)
        assert runtime.wait_for_state(OTHER, "READY")
        assert template_arguments_of_a_request(runtime, OTHER) == {
            "enable_thinking": True, "reasoning_effort": "low"}
    finally:
        runtime.close()

    # Once for each load, on the worker's thread and never on the thread
    # that asked for the load, and before the load's first step.
    queued = ModelStatus(ModelState.LOADING, PROGRESS_QUEUED)
    assert setting.calls == [
        ("llamacpp-load", {MODEL: queued, OTHER: ModelStatus(
            ModelState.STAGED)}),
        ("llamacpp-load", {MODEL: ModelStatus(ModelState.READY),
                           OTHER: queued}),
    ]


def test_a_reasoning_setting_that_cannot_be_read_never_fails_a_load(
        tmp_path, caplog):
    setting = SettingDouble(error=OSError("unable to open database file"))
    runtime = RuntimeHarness(tmp_path, reasoning_setting=setting)
    try:
        runtime.stage(MODEL)
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
        assert template_arguments_of_a_request(runtime, MODEL) == {
            "enable_thinking": True, "reasoning_effort": "high"}
    finally:
        runtime.close()

    assert len(setting.calls) == 1
    # The setting's line, and then the one line of the load's preflight.
    assert messages(caplog, logging.WARNING) == [
        "llama.cpp runtime: the device reasoning setting could not be read "
        "before a load", UNVERIFIED]


# ---------------------------------------------------------------------------
# An engine that exits
# ---------------------------------------------------------------------------


def test_an_exit_while_ready_gives_failed_with_the_exit_code_and_the_log(
        runtime):
    runtime.stage(MODEL)
    runtime.stage(OTHER)
    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
    assert runtime.load(OTHER) == ModelStatus(ModelState.READY)
    child = runtime.child(MODEL)
    child.print("srv  update_slots: all slots are idle")
    child.print("CUDA error: out of memory")

    exited = time.monotonic()
    child.exit(-signal.SIGSEGV)

    assert runtime.wait_for_state(MODEL, "FAILED", timeout=5.0)
    assert time.monotonic() - exited < 5.0
    assert runtime.manager.state(MODEL) == ModelStatus(
        ModelState.FAILED,
        "engine-exited: the engine exited with exit code -11 (SIGSEGV); "
        "last lines of its log: srv  update_slots: all slots are idle | "
        "CUDA error: out of memory")
    # Only this model failed.
    assert runtime.manager.state(OTHER) == ModelStatus(ModelState.READY)
    assert runtime.child(OTHER).returncode is None

    # A later request loads it again, with a new engine.
    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
    assert runtime.child(MODEL) is not child


def test_an_exit_report_of_an_engine_the_model_no_longer_has_changes_nothing(
        runtime):
    """A model is unloaded and loaded again, and the report of its first
    engine's exit arrives late."""
    reports = []

    def engine(spec, weights_dir, gpu_uuid, on_exit, **options):
        reports.append(on_exit)
        return EngineProcess(spec, weights_dir, gpu_uuid, on_exit, **options)

    runtime.engine_class = engine
    runtime.stage(MODEL)
    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
    runtime.manager.unload(MODEL)
    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
    first, second = runtime.processes
    assert not first.is_running and second.is_running

    reports[0](first)

    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.READY)
    assert second.is_running


def test_an_engine_that_exits_before_the_model_is_ready_is_not_served(
        runtime, caplog):
    """The engine was healthy and exits before the worker has recorded the
    model as ``READY``: its exit report finds nothing to change then, and
    the model must not stay ``READY`` without an engine."""
    caplog.set_level(logging.INFO, logger=LOGGER)

    class ExitsAfterItsStart(EngineProcess):
        def start(self, cancel=None):
            super().start(cancel)
            runtime.child(MODEL).exit(7)
            assert wait_until(lambda: not self.is_running)
            # The exit was reported while the model was still LOADING.
            assert wait_until(lambda: any(
                "the engine exited with exit code 7" in record.getMessage()
                for record in caplog.records))
            time.sleep(0.02)

    runtime.engine_class = ExitsAfterItsStart
    runtime.stage(MODEL)

    runtime.manager.request_load(MODEL)

    # The worker records the model as READY, then finds that the engine
    # has exited and records that. It logs each of the two after it has
    # set the state, so both the state and its line are waited for.
    assert runtime.wait_for_state(MODEL, "FAILED")
    status = runtime.manager.state(MODEL)
    assert status.state is ModelState.FAILED
    assert status.reason.startswith(
        "engine-exited: the engine exited with exit code 7")
    assert wait_until(lambda: any(
        "READY -> FAILED" in message for message in messages(caplog)))
    transitions = [message for message in messages(caplog)
                   if " -> " in message]
    assert transitions[:2] == [
        "llama.cpp model model-a: STAGED -> LOADING",
        "llama.cpp model model-a: LOADING -> READY"]
    assert transitions[2].startswith(
        "llama.cpp model model-a: READY -> FAILED: engine-exited: ")
    assert len(transitions) == 3


# ---------------------------------------------------------------------------
# The unload
# ---------------------------------------------------------------------------


def test_an_unload_stops_the_engine_and_records_itself(runtime):
    runtime.stage(MODEL)
    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
    child = runtime.child(MODEL)

    assert runtime.manager.unload(MODEL) is True

    # The engine had exited before the unload returned.
    assert child.received(signal.SIGTERM)
    assert child.returncode == -signal.SIGTERM
    assert not runtime.processes[0].is_running
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.UNLOADED)
    assert runtime.manager.list_models() == {
        MODEL: ModelStatus(ModelState.UNLOADED)}
    with open(marker_of(runtime), encoding="utf-8") as handle:
        assert json.load(handle)["marker"] == "explicit unload"
    assert runtime.manager.engine_args(MODEL) == {}

    # Idempotent: the model is not tracked any more.
    assert runtime.manager.unload(MODEL) is False
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.UNLOADED)


def test_a_load_request_removes_the_unload_marker_first(runtime):
    runtime.stage(MODEL)
    assert runtime.manager.unload(MODEL) is False
    assert os.path.exists(marker_of(runtime))
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.UNLOADED)
    never_healthy(runtime)

    assert runtime.manager.request_load(MODEL).state is ModelState.LOADING

    # Gone when the request answers, before the load has finished.
    assert not os.path.exists(marker_of(runtime))
    loading_in_engine_step(runtime)


def test_an_unload_ends_a_load_that_is_under_way(runtime):
    never_healthy(runtime)
    runtime.stage(MODEL)
    runtime.stage(OTHER)
    runtime.manager.request_load(MODEL)
    loading_in_engine_step(runtime)
    child = runtime.child(MODEL)

    assert runtime.manager.unload(MODEL) is True

    assert child.received(signal.SIGTERM) and child.returncode is not None
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.UNLOADED)
    # The load ended without a failure, and the worker is free again.
    time.sleep(0.05)
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.UNLOADED)
    runtime.popen = FakePopen()
    assert runtime.load(OTHER) == ModelStatus(ModelState.READY)


def test_an_unload_waits_for_the_step_of_the_load_and_no_engine_starts(
        runtime):
    """The cancel flag is checked between the steps: a load that was
    listing the GPUs when the unload came starts no engine."""
    entered, release = threading.Event(), threading.Event()

    def listing():
        entered.set()
        release.wait(5.0)
        return THREE_GPUS

    runtime.gpus = listing
    runtime.stage(MODEL)
    runtime.manager.request_load(MODEL)
    assert entered.wait(5.0)
    assert runtime.manager.state(MODEL) == ModelStatus(
        ModelState.LOADING, "choosing a GPU")

    unload = threading.Thread(target=runtime.manager.unload, args=(MODEL,))
    unload.start()
    time.sleep(0.05)
    assert unload.is_alive()
    release.set()
    unload.join(5.0)

    assert not unload.is_alive()
    assert runtime.popen.calls == []
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.UNLOADED)
    time.sleep(0.05)
    assert runtime.popen.calls == []


def test_the_engine_start_waits_with_the_cancel_flag_of_its_model(runtime):
    """The cancel flag is checked inside the wait of a load as well: the
    engine start gets it, and an unload sets it. This engine heeds nothing
    else."""
    started = threading.Event()
    flags = []

    def start(engine, cancel):
        flags.append(cancel)
        started.set()
        assert cancel.wait(5.0)
        raise EngineStartCancelled("cancelled")

    engines = engine_doubles(runtime, start)
    runtime.stage(MODEL)
    runtime.manager.request_load(MODEL)
    assert started.wait(5.0)
    assert not flags[0].is_set()

    assert runtime.manager.unload(MODEL) is True

    assert flags[0].is_set()
    assert engines[0].calls == ["start", "signal_stop", "wait_stopped"]
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.UNLOADED)
    # Each load has a flag of its own.
    started.clear()
    runtime.manager.request_load(MODEL)
    assert started.wait(5.0)
    assert flags[1] is not flags[0] and not flags[1].is_set()


def test_a_load_that_was_cancelled_does_not_start_its_engine(runtime):
    """The unload comes after the last step began and before the engine
    is started."""
    creating, proceed = threading.Event(), threading.Event()
    engines = []

    def create(spec, weights_dir, gpu_uuid, on_exit, **options):
        creating.set()
        assert proceed.wait(5.0)
        engines.append(EngineDouble(spec, lambda engine, cancel: None))
        return engines[-1]

    runtime.engine_class = create
    runtime.stage(MODEL)
    runtime.manager.request_load(MODEL)
    assert creating.wait(5.0)

    unload = threading.Thread(target=runtime.manager.unload, args=(MODEL,))
    unload.start()
    assert runtime.wait_for_state(MODEL, "UNLOADED")
    proceed.set()
    unload.join(5.0)

    assert not unload.is_alive()
    assert engines[0].calls == []
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.UNLOADED)


def test_an_engine_that_became_healthy_for_an_unloaded_model_is_stopped(
        runtime):
    """The start returns as healthy although the model was unloaded
    meanwhile, as a start does that had just seen its last health poll."""
    started, proceed = threading.Event(), threading.Event()

    def start(engine, cancel):
        started.set()
        assert proceed.wait(5.0)

    engines = engine_doubles(runtime, start)
    runtime.stage(MODEL)
    runtime.manager.request_load(MODEL)
    assert started.wait(5.0)

    unload = threading.Thread(target=runtime.manager.unload, args=(MODEL,))
    unload.start()
    assert runtime.wait_for_state(MODEL, "UNLOADED")
    proceed.set()
    unload.join(5.0)

    assert not unload.is_alive()
    assert engines[0].calls == [
        "start", "signal_stop", "stop", "wait_stopped"]
    assert not engines[0].is_running
    # The model did not become READY behind the unload.
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.UNLOADED)


def test_the_worker_outlives_an_error_after_an_engine_start(runtime, caplog):
    def start(engine, cancel):
        engine.exits_after_start = True

    engine_doubles(runtime, start)
    runtime.stage(MODEL)
    runtime.stage(OTHER)
    runtime.manager.request_load(MODEL)
    assert wait_until(lambda: any(
        "the load worker failed" in message
        for message in messages(caplog, logging.ERROR)))

    runtime.engine_class = EngineProcess
    assert runtime.load(OTHER) == ModelStatus(ModelState.READY)


def test_an_unload_writes_no_marker_without_a_staged_repository(
        runtime, caplog):
    """A directory without a ``model.json``, and a model whose repository
    was removed while it served."""
    empty = os.path.join(runtime.model_dir, "empty-directory")
    os.makedirs(empty)
    runtime.stage(MODEL)
    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
    shutil.rmtree(os.path.join(runtime.model_dir, MODEL))

    assert runtime.manager.unload("empty-directory") is False
    assert runtime.manager.unload(MODEL) is True

    assert os.listdir(empty) == []
    assert os.listdir(runtime.model_dir) == ["empty-directory"]
    assert runtime.manager.state(MODEL) == UNKNOWN_STATUS
    assert runtime.child(MODEL).returncode is not None
    # The two unloads warn of nothing. The one line is of the model's
    # load.
    assert messages(caplog, logging.WARNING) == [UNVERIFIED]


def test_an_unload_kills_an_engine_that_ignores_the_signal(runtime, caplog):
    runtime.popen = FakePopen(default=ChildScript(ignore_sigterm=True))
    runtime.engine_options["stop_grace_s"] = 0.2
    runtime.stage(MODEL)
    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
    child = runtime.child(MODEL)

    started = time.monotonic()
    assert runtime.manager.unload(MODEL) is True
    elapsed = time.monotonic() - started

    assert [number for number, _ in child.signals] == [
        signal.SIGTERM, signal.SIGKILL]
    assert child.returncode == -signal.SIGKILL
    assert 0.2 <= elapsed < 2.0
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.UNLOADED)
    assert any("sending SIGKILL" in record.getMessage()
               for record in caplog.records
               if record.levelno == logging.WARNING)


def test_a_load_requested_during_an_unload_loads_the_model_again(
        tmp_path, caplog):
    """The engine ignores ``SIGTERM``, so its unload waits a grace period.
    A load request of that time finds the model ``UNLOADED`` and loads it,
    and the unload that is still under way leaves the new load alone."""
    caplog.set_level(logging.INFO, logger=LOGGER)

    def logged(count):
        """Wait until the log holds ``count`` transitions; True when it
        did in time. The manager logs a transition after it has set the
        state, on the thread that set it: a state is visible before its
        line is in the log, and a step that followed at once could log
        its own line ahead of that one."""
        return wait_until(lambda: sum(
            " -> " in message for message in messages(caplog)) >= count)

    runtime = RuntimeHarness(
        tmp_path, popen=FakePopen(default=ChildScript(ignore_sigterm=True)))
    runtime.engine_options["stop_grace_s"] = 0.3
    try:
        runtime.stage(MODEL)
        assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
        assert logged(2)
        first = runtime.child(MODEL)
        unload = threading.Thread(
            target=runtime.manager.unload, args=(MODEL,))
        unload.start()
        assert runtime.wait_for_state(MODEL, "UNLOADED")
        assert logged(3)
        assert first.returncode is None

        runtime.popen = FakePopen()
        answer = runtime.manager.request_load(MODEL)
        unload.join(5.0)

        assert answer.state is ModelState.LOADING
        assert runtime.wait_for_state(MODEL, "READY")
        assert first.returncode == -signal.SIGKILL
        assert runtime.child(MODEL).returncode is None
        assert runtime.child(MODEL).signals == []
        # The unload wrote no marker over the load that followed it.
        assert not os.path.exists(marker_of(runtime))
        assert logged(5)
        assert [message.split(": ", 2)[1] for message in messages(caplog)
                if " -> " in message] == [
            "STAGED -> LOADING", "LOADING -> READY", "READY -> UNLOADED",
            "UNLOADED -> LOADING", "LOADING -> READY"]
    finally:
        runtime.close()


def test_an_unload_succeeds_when_the_marker_cannot_be_written(
        runtime, caplog):
    runtime.stage(MODEL)
    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
    # A directory where the marker file belongs.
    os.mkdir(marker_of(runtime))

    assert runtime.manager.unload(MODEL) is True

    assert runtime.child(MODEL).returncode is not None
    assert any("the unload marker could not be written" in message
               for message in messages(caplog, logging.WARNING))

    # A marker that cannot be removed does not keep a load from running.
    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
    assert any("the unload marker could not be removed" in message
               for message in messages(caplog, logging.WARNING))


def test_every_state_transition_is_logged_with_the_model_name(
        runtime, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    runtime.stage(MODEL)

    def logged(count):
        """Wait until the log holds ``count`` transitions; True when it
        did in time. The manager logs a transition after it has set the
        state, on the thread that set it: a state is visible before its
        line is in the log, and a step that followed at once could log
        its own line ahead of that one."""
        return wait_until(lambda: sum(
            " -> " in message for message in messages(caplog)) >= count)

    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
    assert logged(2)
    runtime.child(MODEL).exit(1)
    assert runtime.wait_for_state(MODEL, "FAILED")
    assert logged(3)
    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
    assert logged(5)
    runtime.manager.unload(MODEL)
    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
    assert logged(8)

    transitions = [message for message in messages(caplog)
                   if " -> " in message]
    assert [message.split(": ", 2)[1] for message in transitions] == [
        "STAGED -> LOADING", "LOADING -> READY", "READY -> FAILED",
        "FAILED -> LOADING", "LOADING -> READY", "READY -> UNLOADED",
        "UNLOADED -> LOADING", "LOADING -> READY"]
    assert all(message.startswith("llama.cpp model model-a: ")
               for message in transitions)
    assert transitions[2] == (
        "llama.cpp model model-a: READY -> FAILED: engine-exited: the "
        "engine exited with exit code 1; its log is empty")
    # A failure is logged as an error, with its reason.
    assert [record.levelno for record in caplog.records
            if record.name == LOGGER and " -> " in record.getMessage()][2] \
        == logging.ERROR
    # The steps of a load are logged as well.
    for phrase in ("locating weights", "choosing a GPU", "starting engine"):
        assert "llama.cpp model model-a: " + phrase in messages(caplog)


# ---------------------------------------------------------------------------
# The shutdown
# ---------------------------------------------------------------------------


def test_shutdown_signals_every_engine_first_and_kills_at_one_deadline(
        tmp_path):
    """Three engines, of which two ignore ``SIGTERM``. Each has the signal
    before the manager waits for any of them, and the two are killed at the
    same deadline, the grace period after the first signal: the second
    does not get a grace period of its own."""
    grace = 0.5
    runtime = RuntimeHarness(tmp_path, stop_grace_s=grace, popen=FakePopen(
        default=ChildScript(ignore_sigterm=True),
        by_model={"model-c": ChildScript(exit_delay=0.1)}))
    try:
        for name in (MODEL, OTHER, "model-c"):
            runtime.stage(name)
            assert runtime.load(name) == ModelStatus(ModelState.READY)
        children = [runtime.child(name) for name in (MODEL, OTHER, "model-c")]

        started = time.monotonic()
        runtime.manager.shutdown()
        elapsed = time.monotonic() - started

        signalled = [child.signals[0] for child in children]
        assert [number for number, _ in signalled] == [signal.SIGTERM] * 3
        first_signal = min(at for _, at in signalled)
        last_signal = max(at for _, at in signalled)
        # Every engine was signalled before the first wait: sooner than the
        # obedient engine exits, and long before the deadline.
        assert last_signal - first_signal < 0.1
        killed = [child.signals[1] for child in children[:2]]
        assert [number for number, _ in killed] == [signal.SIGKILL] * 2
        for _, at in killed:
            assert grace - 0.05 <= at - first_signal < grace + 0.4
        assert [number for number, _ in children[2].signals] == [
            signal.SIGTERM]
        assert [child.returncode for child in children] == [
            -signal.SIGKILL, -signal.SIGKILL, -signal.SIGTERM]
        assert elapsed < 2 * grace
    finally:
        runtime.close()

    # A shutdown is no unload: the models are loaded again after a start.
    for name in (MODEL, OTHER, "model-c"):
        assert not os.path.exists(marker_of(runtime, name))
        assert runtime.manager.state(name) == ModelStatus(ModelState.STAGED)
    assert not [thread for thread in threading.enumerate()
                if thread.name == "llamacpp-load"]


def test_shutdown_ends_a_load_that_is_under_way(runtime):
    never_healthy(runtime)
    runtime.stage(MODEL)
    runtime.stage(OTHER)
    runtime.manager.request_load(MODEL)
    runtime.manager.request_load(OTHER)
    loading_in_engine_step(runtime)
    child = runtime.child(MODEL)

    runtime.manager.shutdown()

    assert child.received(signal.SIGTERM) and child.returncode is not None
    # The load that waited for the worker started no engine.
    assert len(runtime.popen.children) == 1
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.STAGED)
    assert runtime.manager.state(OTHER) == ModelStatus(ModelState.STAGED)


def test_no_load_is_accepted_after_the_shutdown(runtime, caplog):
    runtime.stage(MODEL)
    runtime.manager.shutdown()

    assert runtime.manager.request_load(MODEL) == ModelStatus(
        ModelState.STAGED)

    time.sleep(0.05)
    assert runtime.popen.calls == []
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.STAGED)
    assert any("the runtime has shut down" in message
               for message in messages(caplog, logging.WARNING))
    # A second shutdown is harmless.
    runtime.manager.shutdown()


# ---------------------------------------------------------------------------
# Names the manager does not track
# ---------------------------------------------------------------------------


def test_an_untracked_name_reports_from_disk(runtime):
    runtime.stage(MODEL)
    runtime.stage(OTHER)
    os.makedirs(os.path.join(runtime.model_dir, "no-model-json"))
    with open(marker_of(runtime, OTHER), "w", encoding="utf-8"):
        pass

    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.STAGED)
    assert runtime.manager.state(OTHER) == ModelStatus(ModelState.UNLOADED)
    assert runtime.manager.state("no-model-json") == UNKNOWN_STATUS
    assert runtime.manager.state("never-staged") == UNKNOWN_STATUS
    assert runtime.manager.list_models() == {
        MODEL: ModelStatus(ModelState.STAGED),
        OTHER: ModelStatus(ModelState.UNLOADED)}
    # Nothing is known about a model that is not tracked.
    assert runtime.manager.engine_args(MODEL) == {}
    assert runtime.manager.image_supported(MODEL) is False


def test_the_model_list_is_empty_without_a_model_directory(tmp_path):
    runtime = RuntimeHarness(tmp_path)
    try:
        shutil.rmtree(runtime.model_dir)

        assert runtime.manager.list_models() == {}
        assert runtime.manager.state(MODEL) == UNKNOWN_STATUS
        assert runtime.manager.request_load(MODEL) == UNKNOWN_STATUS
    finally:
        runtime.close()


@pytest.mark.parametrize("name", [
    # Each of these names a directory that holds a model.json.
    "../outside", ".hidden", "a/b", "./model-a", "model-a/", "model-a/.",
    "model-a/../model-a", "../model_repo/model-a",
    # These name nothing.
    "..", ".", "", "-model", "model a", "/etc", "model-a\n", "m" * 129,
    "mod\x00el", None, 7,
])
def test_a_name_that_is_no_model_name_never_reaches_the_file_system(
        runtime, name):
    """Repositories are staged where such names would find them: outside
    the model directory, in a hidden directory and in a nested one, and
    ``model-a`` itself, which several of the names lead to. A path built
    from one of the names would report the repository as ``STAGED``, load
    it, or mark it as unloaded."""
    runtime.stage(MODEL)
    planted = [os.path.join(os.path.dirname(runtime.model_dir), "outside"),
               os.path.join(runtime.model_dir, ".hidden"),
               os.path.join(runtime.model_dir, "a", "b")]
    for directory in planted:
        os.makedirs(directory)
        with open(os.path.join(directory, "model.json"), "w",
                  encoding="utf-8") as handle:
            json.dump(repository_document(MODEL), handle)

    assert runtime.manager.state(name) == UNKNOWN_STATUS
    assert runtime.manager.request_load(name) == UNKNOWN_STATUS
    assert runtime.manager.unload(name) is False

    assert runtime.manager.state(name) == UNKNOWN_STATUS
    assert runtime.manager.list_models() == {
        MODEL: ModelStatus(ModelState.STAGED)}
    time.sleep(0.02)
    assert runtime.popen.calls == []
    for directory in planted + [os.path.join(runtime.model_dir, MODEL)]:
        assert os.listdir(directory) == ["model.json"]


# ---------------------------------------------------------------------------
# The repair of the runtime's directory
# ---------------------------------------------------------------------------

ENGINE_USER = (ENGINE_UID, ENGINE_GID)
CHANGED_NOTHING = (
    "llama.cpp model model-a: the repair of the runtime's directory changed "
    "nothing")
CHANGED = (
    "llama.cpp model model-a: the repair of the runtime's directory changed "
    "{0} entries: {1}")


class RepairDouble:
    """Stands in for the repair of the runtime's directory. ``answers``
    are what its next runs do, in order: the entries a run returns as
    changed, or an exception it raises. A run beyond them changes
    nothing. ``calls`` holds each run as ``(model name, engine user,
    model_files_only)``. With a ``hold``, a run waits for it."""

    def __init__(self, events, answers=()):
        self.events, self.answers = events, list(answers)
        self.calls = []
        self.entered, self.hold = threading.Event(), None

    def __call__(self, spec, engine_user, model_files_only=False):
        self.calls.append((spec.model_name, engine_user, model_files_only))
        self.events.append(
            "repair of the model's files" if model_files_only else "repair")
        self.entered.set()
        if self.hold is not None:
            assert self.hold.wait(5.0)
        answer = self.answers.pop(0) if self.answers else []
        if isinstance(answer, BaseException):
            raise answer
        return answer


class Steps:
    """A harness whose loads record their steps in ``events``, in order:
    the runs of the repair, the weights step, the GPU listing of the
    preflight, and the making of the engine process."""

    def __init__(self, root, answers=(), **manager_options):
        self.events = []
        self.repair = RepairDouble(self.events, answers)
        weights_step = bound_ensure_files(weights_source())

        def ensure_files(spec, weights_dir, progress, cancel):
            self.events.append("weights")
            return weights_step(spec, weights_dir, progress, cancel)

        def gpus():
            self.events.append("preflight")
            return THREE_GPUS

        def engine(spec, weights_dir, gpu_uuid, on_exit, **options):
            self.events.append("engine")
            return EngineProcess(
                spec, weights_dir, gpu_uuid, on_exit, **options)

        self.runtime = RuntimeHarness(
            root, repair=self.repair, ensure_files=ensure_files,
            **manager_options)
        self.runtime.gpus = gpus
        self.runtime.engine_class = engine


@pytest.fixture
def steps(tmp_path):
    steps = Steps(tmp_path)
    yield steps
    steps.runtime.close()


def test_a_load_repairs_the_directory_first_and_again_before_the_engine(
        steps, caplog):
    """The first run is the load's first step, for everything the load
    uses. The second is the first thing of the engine start, after the
    preflight, for the model's files alone: the weights step can have put
    a file in place since the first."""
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    runtime = steps.runtime
    runtime.stage(MODEL)

    assert runtime.load(MODEL) == ModelStatus(ModelState.READY)

    assert steps.events == [
        "repair", "weights", "preflight", "repair of the model's files",
        "engine"]
    # Both runs are for the model that is loaded, with the engine's user
    # of a device, as which its engine then runs.
    assert steps.repair.calls == [
        (MODEL, ENGINE_USER, False), (MODEL, ENGINE_USER, True)]
    options = runtime.child(MODEL).kwargs
    assert (options["user"], options["group"]) == ENGINE_USER
    # The steps say where the load is, the repair first.
    phrases = ["llama.cpp model model-a: " + phrase for phrase in (
        "preparing the runtime's directory", "locating weights",
        "choosing a GPU", "starting engine")]
    assert [message for message in messages(caplog, logging.INFO)
            if message in phrases] == phrases
    # A run that changed nothing says so at DEBUG and warns of nothing.
    assert messages(caplog, logging.DEBUG).count(CHANGED_NOTHING) == 2
    assert messages(caplog, logging.WARNING) == [UNVERIFIED]


def test_during_the_first_run_the_model_reports_the_repairs_phrase(steps):
    assert PROGRESS_REPAIR == "preparing the runtime's directory"
    runtime = steps.runtime
    steps.repair.hold = threading.Event()
    runtime.stage(MODEL)

    runtime.manager.request_load(MODEL)
    assert steps.repair.entered.wait(5.0)

    status = ModelStatus(ModelState.LOADING, PROGRESS_REPAIR)
    assert runtime.manager.state(MODEL) == status
    assert runtime.manager.list_models() == {MODEL: status}
    assert steps.events == ["repair"]
    steps.repair.hold.set()
    assert runtime.wait_for_state(MODEL, "READY")


def test_an_unload_during_the_first_run_ends_the_load_before_the_weights(
        steps):
    runtime = steps.runtime
    steps.repair.hold = threading.Event()
    runtime.stage(MODEL)
    runtime.manager.request_load(MODEL)
    assert steps.repair.entered.wait(5.0)

    unload = threading.Thread(target=runtime.manager.unload, args=(MODEL,))
    unload.start()
    assert runtime.wait_for_state(MODEL, "UNLOADED")
    steps.repair.hold.set()
    unload.join(5.0)

    assert not unload.is_alive()
    assert steps.events == ["repair"]
    assert runtime.popen.calls == []
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.UNLOADED)


def refused(entry):
    return ownership.RepairRefused(
        entry, ownership.Found(ownership.KIND_LINK, 0, 0, 0o777, 1),
        "the engine's state directory must be a directory, and a symbolic "
        "link is not followed")


def denied(entry):
    return PermissionError(13, "Permission denied", entry)


#: A run of the repair that refuses an entry, and one whose call fails,
#: each with the reason the load then has.
REPAIR_FAILURES = [
    (refused,
     "engine-start-failed: the repair of the runtime's directory refused "
     "an entry: {0} is a symbolic link (owner 0, group 0, mode 0777, 1 "
     "link): the engine's state directory must be a directory, and a "
     "symbolic link is not followed"),
    (denied,
     "engine-start-failed: the repair of the runtime's directory failed: "
     "PermissionError: [Errno 13] Permission denied: '{0}'"),
]


@pytest.mark.parametrize("failure, reason", REPAIR_FAILURES,
                         ids=["refused", "failed"])
def test_a_first_run_that_refuses_or_fails_ends_the_load_before_the_weights(
        tmp_path, failure, reason):
    entry = str(tmp_path / "run")
    steps = Steps(tmp_path, answers=[failure(entry)])
    runtime = steps.runtime
    try:
        runtime.stage(MODEL)
        runtime.stage(OTHER)

        status = runtime.load(MODEL)

        # The reason names the entry and what was found.
        assert status == ModelStatus(ModelState.FAILED, reason.format(entry))
        # Nothing of the load came after the run: no weights step, no
        # preflight and no engine.
        assert steps.events == ["repair"]
        assert runtime.processes == [] and runtime.popen.calls == []
        # Only this model failed, and a later request loads it.
        assert runtime.load(OTHER) == ModelStatus(ModelState.READY)
        assert runtime.manager.state(MODEL) == status
        assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
    finally:
        runtime.close()


@pytest.mark.parametrize("failure, reason", REPAIR_FAILURES,
                         ids=["refused", "failed"])
def test_a_second_run_that_refuses_or_fails_ends_the_load_before_the_engine(
        tmp_path, failure, reason):
    entry = str(tmp_path / "weights" / "org--model-a" / ("a" * 40)
                / "model-a.gguf")
    steps = Steps(tmp_path, answers=[[], failure(entry)])
    runtime = steps.runtime
    try:
        runtime.stage(MODEL)

        status = runtime.load(MODEL)

        assert status == ModelStatus(ModelState.FAILED, reason.format(entry))
        # The run came after the preflight, and no engine process was
        # made, let alone started.
        assert steps.events == [
            "repair", "weights", "preflight", "repair of the model's files"]
        assert steps.repair.calls[-1] == (MODEL, ENGINE_USER, True)
        assert runtime.processes == [] and runtime.popen.calls == []
        assert os.listdir(runtime.state_dir) == []
    finally:
        runtime.close()


@pytest.mark.parametrize("answers, events", [
    ([RuntimeError("the walk broke")], ["repair"]),
    ([[], RuntimeError("the walk broke")],
     ["repair", "weights", "preflight", "repair of the model's files"]),
], ids=["first run", "second run"])
def test_a_run_that_fails_unexpectedly_fails_the_load_as_an_engine_start(
        tmp_path, answers, events):
    """Neither a refusal nor a failed call: the model is not left
    ``LOADING``, and its reason has the category of the repair's step."""
    steps = Steps(tmp_path, answers=answers)
    runtime = steps.runtime
    try:
        runtime.stage(MODEL)

        assert runtime.load(MODEL) == ModelStatus(
            ModelState.FAILED,
            "engine-start-failed: the load failed unexpectedly: "
            "RuntimeError: the walk broke")
        assert steps.events == events
        assert runtime.processes == []
    finally:
        runtime.close()


def test_a_run_that_changed_something_is_logged_with_one_warning(
        tmp_path, caplog):
    """With the model, the number of entries and the entries, each with
    what it had and what it has now. Beyond twenty the line names the
    first twenty."""
    root = str(tmp_path)
    directory = ownership.KIND_DIRECTORY
    first = [
        ownership.Change(
            root, ownership.Found(directory, 2001, 2002, 0o770, 6),
            ownership.Found(directory, 0, 0, 0o755, 6)),
        ownership.Change(
            os.path.join(root, "run"), None,
            ownership.Found(directory, ENGINE_UID, ENGINE_GID, 0o700, 2)),
        ownership.Change(
            os.path.join(root, "run", "link"),
            ownership.Found(ownership.KIND_LINK, 0, 0, 0o777, 1), None),
    ]
    # Whatever a repair returns for an entry is written as its text.
    second = ["entry {0} (had -> has)".format(number)
              for number in range(25)]
    steps = Steps(tmp_path, answers=[first, second])
    runtime = steps.runtime
    try:
        runtime.stage(MODEL)
        with caplog.at_level(logging.DEBUG, logger=LOGGER):
            assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
    finally:
        runtime.close()

    assert messages(caplog, logging.WARNING) == [
        CHANGED.format(3, (
            "{0} (directory, owner 2001, group 2002, mode 0770, 6 links -> "
            "owner 0, group 0, mode 0755); {0}/run (missing -> directory, "
            "owner 71000, group 71000, mode 0700, 2 links); {0}/run/link "
            "(symbolic link, owner 0, group 0, mode 0777, 1 link -> "
            "removed)").format(root)),
        UNVERIFIED,
        CHANGED.format(25, "; ".join(second[:20])),
    ]
    assert CHANGED_NOTHING not in messages(caplog, logging.DEBUG)


@pytest.mark.parametrize("failure", [refused, denied],
                         ids=["refused", "failed"])
def test_a_run_that_fails_is_logged_with_what_it_had_changed_before(
        tmp_path, caplog, failure):
    error = failure(str(tmp_path / "run"))
    error.changes = ("the root (had -> has)", "the store (had -> has)")
    steps = Steps(tmp_path, answers=[error])
    runtime = steps.runtime
    try:
        runtime.stage(MODEL)
        assert runtime.load(MODEL).state is ModelState.FAILED
    finally:
        runtime.close()

    assert messages(caplog, logging.WARNING) == [CHANGED.format(
        2, "the root (had -> has); the store (had -> has)")]


def test_the_repair_gets_the_engine_user_that_the_manager_was_given(
        tmp_path):
    steps = Steps(tmp_path, engine_user=[1000, 1001])
    runtime = steps.runtime
    try:
        runtime.stage(MODEL)
        assert runtime.load(MODEL) == ModelStatus(ModelState.READY)
    finally:
        runtime.close()

    assert steps.repair.calls == [
        (MODEL, (1000, 1001), False), (MODEL, (1000, 1001), True)]


def test_a_manager_that_is_given_no_repair_and_no_engine_user_has_the_devices(
        tmp_path, monkeypatch):
    """``app.py`` passes neither. The manager then repairs the directory
    of the constants, with the user the backend runs as, and its engine
    processes get the user the repair gets: one source for the ids. The
    walk is replaced here, and no load is requested: the repair of a
    device works on that device's own directory."""
    walks = []

    def walk(*arguments, **options):
        walks.append((arguments, options))
        return ["a change"]

    monkeypatch.setattr(ownership, "repair_runtime_directory", walk)
    parameters = inspect.signature(
        LlamaCppRuntimeManager.__init__).parameters
    for name in ("repair", "engine_user"):
        assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
        assert parameters[name].default is None

    manager = LlamaCppRuntimeManager(
        model_dir=str(tmp_path / "model_repo"),
        weights_dir=str(tmp_path / "weights"))
    other = LlamaCppRuntimeManager(
        model_dir=str(tmp_path / "model_repo"),
        weights_dir=str(tmp_path / "weights"), engine_user=(1000, 1001),
        repair=no_repair)
    try:
        assert manager._engine_user == ENGINE_USER == (71000, 71000)
        assert manager._engine_factory.func is EngineProcess
        assert manager._engine_factory.args == ()
        assert manager._engine_factory.keywords == {
            "engine_user": (71000, 71000)}
        assert other._engine_factory.keywords == {
            "engine_user": (1000, 1001)}
        assert other._repair is no_repair
        assert manager._repair == manager._default_repair

        document = repository_document(MODEL)
        spec = parse_document(document, MODEL)
        assert manager._repair(spec, (1000, 1001)) == ["a change"]
        assert manager._repair(
            spec, ENGINE_USER, model_files_only=True) == ["a change"]
    finally:
        manager.shutdown()
        other.shutdown()

    directory = weights_directory(manager.weights_dir, document)
    files = [os.path.join(directory, "model-a.gguf"),
             os.path.join(directory, "mmproj-model-a.gguf")]
    backend = (os.geteuid(), os.getegid())
    directories = (
        constants.LLAMACPP_ROOT_DIR, manager.weights_dir,
        constants.LLAMACPP_STATE_DIR, constants.LLAMACPP_CUDA_CACHE_DIR)
    assert walks == [
        (directories + (files, backend, (1000, 1001), False), {}),
        (directories + (files, backend, ENGINE_USER, True), {})]


def test_with_the_devices_repair_a_file_outside_the_store_is_not_examined(
        tmp_path, monkeypatch):
    """The parser rejects such a repository. Should one reach the load
    all the same, the repair of a device builds the paths of the model's
    files as the weights step does, confined to the store: the load fails
    as it does without a repair, and nothing is walked. The walk is
    replaced here, so that nothing of the host could be."""
    walks = []
    monkeypatch.setattr(
        ownership, "repair_runtime_directory",
        lambda *arguments, **options: walks.append(arguments) or [])
    spec = RepositorySpec(
        model_name=MODEL, huggingface_repo="org/model-a", revision="a" * 40,
        files=(RepositoryFile("model", "../../outside.gguf", 11, "0" * 64),),
        engine_configuration=EngineConfiguration(4096, 1024, None, 0, None))
    monkeypatch.setattr(manager_module.repository, "parse_repository",
                        lambda directory: spec)
    runtime = RuntimeHarness(tmp_path, repair=None)
    try:
        runtime.stage(MODEL)

        status = runtime.load(MODEL)

        assert status.state is ModelState.FAILED
        assert status.reason.startswith(
            "weights-unavailable: the file ../../outside.gguf is not below ")
        assert walks == []
        assert runtime.popen.calls == []
    finally:
        runtime.close()


def test_a_verified_partial_file_with_two_links_is_refused_before_the_engine(
        tmp_path, caplog):
    """The real repair, on the harness's temporary directory, with an
    engine's user other than the test's, and with the two calls recorded
    that no test may make for another user.

    The model's file is not in the store, and a complete partial file is:
    a hard link to a file of mode 0600 that an operator keeps elsewhere.
    The first run of the repair finds no model file to examine. The
    weights step verifies the partial file and, because it has a second
    name, renames it as it is. The second run examines the file that is
    there now and refuses it, with its path, owner, group, mode and link
    count: the engine's user could not read it, and opening it up would
    change the operator's file. No engine is started on it."""
    engine_user = (os.geteuid() + 1, os.getegid() + 1)
    backend = (os.geteuid(), os.getegid())
    root = str(tmp_path / "llamacpp")
    recorded = []

    def fchown(descriptor, owner, group):
        recorded.append(("fchown", os.fstat(descriptor).st_ino, owner, group))

    def fchmod(descriptor, mode):
        recorded.append(("fchmod", os.fstat(descriptor).st_ino, mode))

    def repair(spec, user, model_files_only=False):
        files = [weights.local_path(runtime.weights_dir, spec.huggingface_repo,
                                    spec.revision, entry.path)
                 for entry in spec.files]
        return ownership.repair_runtime_directory(
            root, runtime.weights_dir, runtime.state_dir,
            runtime.cuda_cache_dir, files, backend, user, model_files_only,
            fchown=fchown, fchmod=fchmod)

    runtime = RuntimeHarness(root, repair=repair, engine_user=engine_user)
    try:
        document = runtime.stage(MODEL)
        directory = weights_directory(runtime.weights_dir, document)
        model = os.path.join(directory, "model-a.gguf")
        # The directories of the backend's user have their mode.
        for path in (root, runtime.weights_dir, os.path.dirname(directory),
                     directory):
            os.chmod(path, 0o755)
        original = str(tmp_path / "operator" / "model-a.gguf")
        os.makedirs(os.path.dirname(original))
        os.rename(model, original)
        os.chmod(original, 0o600)
        os.link(original, model + ".part")
        inode = os.stat(original).st_ino

        with caplog.at_level(logging.WARNING, logger=LOGGER):
            status = runtime.load(MODEL)

        assert status == ModelStatus(
            ModelState.FAILED,
            "engine-start-failed: the repair of the runtime's directory "
            "refused an entry: {0} is a regular file (owner {1}, group {2}, "
            "mode 0600, 2 links): the engine's user, uid {3} and gid {4}, "
            "cannot read it, and a file with more than one link is not "
            "changed, because the change would reach the file under its "
            "other names".format(model, backend[0], backend[1],
                                 engine_user[0], engine_user[1]))
        # No engine process was made, let alone started.
        assert runtime.processes == [] and runtime.popen.calls == []
        # The weights step renamed the partial file as it was, without a
        # request, and the file is the operator's still.
        assert runtime.weights_source.requests == []
        assert not os.path.lexists(model + ".part")
        found = os.stat(original)
        assert os.stat(model).st_ino == found.st_ino == inode
        assert (found.st_nlink, found.st_mode & 0o7777) == (2, 0o600)
        # The first run gave the engine's two directories to the engine's
        # user, and no run made a call for the model's file.
        assert recorded == [
            ("fchown", os.stat(runtime.state_dir).st_ino) + engine_user,
            ("fchown", os.stat(runtime.cuda_cache_dir).st_ino) + engine_user]
        handed_over = (
            "{0} (directory, owner {1}, group {2}, mode 0700, {3} -> owner "
            "{4}, group {5}, mode 0700)")
        assert messages(caplog, logging.WARNING) == [
            CHANGED.format(2, "; ".join(
                handed_over.format(
                    path, backend[0], backend[1], links_of(path),
                    engine_user[0], engine_user[1])
                for path in (runtime.state_dir, runtime.cuda_cache_dir))),
            UNVERIFIED]
    finally:
        runtime.close()


def links_of(path):
    """The link count of an entry as a change names it. That of a
    directory differs between file systems."""
    count = os.stat(path).st_nlink
    return "{0} link{1}".format(count, "" if count == 1 else "s")
