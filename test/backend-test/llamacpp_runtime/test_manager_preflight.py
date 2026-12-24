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
"""The weights step and the memory preflight of a load in the runtime
manager (llamacpp-engine-support).

The real manager and its load worker on ``llamacpp_fakes.RuntimeHarness``,
with the real weights step on an in-process source and the real sizing on
a scripted GPU listing and a scripted host memory reading. No engine runs,
no GPU is touched, ``/proc/meminfo`` is not read and no request leaves the
test's process.

* The memory preflight of a repository with sizing values: a context that
  no GPU can hold is refused with the arithmetic; the safety margin; the
  candidates of several GPUs and of the allow-list; a host with too little
  available memory; a host reading that cannot be taken.
* A repository without sizing values, or with some of them, loads, and
  one WARNING per load says that the memory check ran unverified.
* What refuses a load before any memory is compared: a GPU listing that
  fails, a configuration that cannot be read, in its four shapes, a
  malformed ``TextGenerationGpus`` and a list of which no UUID is present.
* The weights step: what the manager hands it and takes from it, its
  failure as the load's reason, the progress phrase with both byte
  counts, and an unload during a download and during a wait.
* The harness: its loads ask its in-process source and nothing else.

Runs under ``--noconftest`` and needs pytest, Requests and httpx.

**Validates: Requirements 3.4, 5.5, 5.8, 5.9, 6.7, 7.1, 7.2, 7.3, 7.4,
19.2**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_manager_preflight.py \
        -q -p no:cacheprovider --noconftest
"""
import functools
import inspect
import logging
import os
import re
import threading
import time

import pytest

from llamacpp_fakes import (
    GPU_UUID,
    RuntimeHarness,
    repository_document,
    weights_directory,
)
from llamacpp_runtime import weights
from llamacpp_runtime.gpu import Gpu, GpuListingError
from llamacpp_runtime.manager import LlamaCppRuntimeManager
from vllm_runtime import memory_budget as host_memory
from vllm_runtime.manager import ModelState, ModelStatus

LOGGER = "llamacpp_runtime.manager"
MODEL = "model-a"
OTHER = "model-b"
READY = ModelStatus(ModelState.READY)

MIB = 1024 ** 2
GIB = 1024 ** 3

#: The one WARNING of a load whose repository carries no sizing values.
UNVERIFIED = (
    "llama.cpp model {0}: the repository carries no sizing values; the "
    "memory check ran unverified")

#: The sizing values of the first model: 22,783 MiB on the GPU at a
#: context of 32,768 tokens, and 6.5 GiB on the host with a prompt cache of
#: 2,048 MiB.
SIZING = {
    "architecture": "qwen4exp", "trained_context": 1048576,
    "gpu_weights_bytes": 20826250281, "host_resident_bytes": 12060595323,
    "host_resident_small_bytes": 540341699, "mmproj_bytes": 614194208,
    "kv_bytes_per_token": 25600, "kv_source": "measured",
}
GPU_REQUIRED = 23889918025
HOST_REQUIRED = 6982792643
#: The terms of the two requirements, as a refusal states them.
GPU_TERMS = (
    "the GPU requirement of 23889918025 bytes is 20826250281 of weights on "
    "the GPU + 614194208 of the projector + 838860800 of context (32768 "
    "tokens x 25600 bytes per token) + 1610612736 of runtime overhead")
HOST_TERMS = (
    "the host requirement of 6982792643 bytes is 2147483648 of baseline + "
    "2147483648 for context checkpoints + 2147483648 of prompt cache "
    "(cache_ram_mib 2048) + 540341699 of tensors that stay in host memory")

#: The GPU of a harness, as a refusal names it.
HARNESS_GPU = "GPU 0 ({0}, Tesla PG500-216)".format(GPU_UUID)

#: Made-up GPU UUIDs of the valid shape.
UUID_1 = "GPU-00000000-0000-0000-0000-000000000001"
UUID_2 = "GPU-00000000-0000-0000-0000-000000000002"
UUID_3 = "GPU-00000000-0000-0000-0000-000000000003"
ABSENT_GPU = "GPU-00000000-0000-0000-0000-0000000000aa"
ALSO_ABSENT_GPU = "GPU-00000000-0000-0000-0000-0000000000bb"


def sized_document(model_name=MODEL, sizing=SIZING, **settings):
    """A ``model.json`` with sizing values: the first model's, unless
    ``sizing`` gives others, and its context and prompt cache, with
    ``settings`` over them."""
    configuration = dict(ctx_size=32768, cache_ram_mib=2048)
    configuration.update(settings)
    document = repository_document(model_name, **configuration)
    document["sizing"] = dict(sizing)
    return document


def gpu(index, uuid, free_mib, name="Tesla PG500-216"):
    return Gpu(index=index, uuid=uuid, name=name, memory_total_mib=32768,
               memory_used_mib=32768 - 274 - free_mib,
               memory_free_mib=free_mib)


def messages(caplog, level=None):
    return [record.getMessage() for record in caplog.records
            if record.name == LOGGER
            and (level is None or record.levelno == level)]


class Host:
    """The host memory the preflight reads, in place of ``/proc/meminfo``:
    64 GiB available, unless a test sets another value, a text or an
    error. ``reads`` counts the readings."""

    def __init__(self):
        self.available_kb = 64 * GIB // 1024
        self.text = None
        self.error = None
        self.reads = 0

    def read(self):
        self.reads += 1
        if self.error is not None:
            raise self.error
        if self.text is not None:
            return self.text
        return ("MemTotal:       134217728 kB\nMemFree:         1048576 kB\n"
                "MemAvailable:   {0} kB\n".format(self.available_kb))


@pytest.fixture(autouse=True)
def host(monkeypatch):
    host = Host()
    monkeypatch.setattr(
        host_memory, "_default_proc_meminfo_reader", host.read)
    return host


@pytest.fixture(autouse=True)
def no_request_leaves_the_process(monkeypatch):
    """The source of a device is never asked: a load that reached it would
    fail on this, and its test with it."""
    def http_source(url, headers):
        raise AssertionError("a test asked huggingface.co for " + url)

    monkeypatch.setattr(weights, "http_source", http_source)


@pytest.fixture
def runtime(tmp_path):
    runtime = RuntimeHarness(tmp_path)
    yield runtime
    runtime.close()


# ---------------------------------------------------------------------------
# The memory preflight of a repository with sizing values
# ---------------------------------------------------------------------------


def test_a_model_with_sizing_values_that_fits_loads_without_a_warning(
        runtime, host, caplog):
    runtime.stage(MODEL, document=sized_document())

    assert runtime.load(MODEL) == READY

    assert runtime.child(MODEL).kwargs["env"][
        "CUDA_VISIBLE_DEVICES"] == GPU_UUID
    assert messages(caplog, logging.WARNING) == []
    # The host's memory was read once, after the GPU was chosen.
    assert host.reads == 1


def test_a_context_of_600000_tokens_is_refused_with_the_arithmetic(
        runtime, host, caplog):
    """The KV cache of the context alone takes 14,648 MiB, where the
    32,768 tokens the model is registered with take 800."""
    runtime.stage(MODEL, document=sized_document(ctx_size=600000))

    status = runtime.load(MODEL)

    assert status == ModelStatus(
        ModelState.FAILED,
        "preflight-refused: no GPU can hold the model, which needs 36632 "
        "MiB free and a margin of 512 MiB: " + HARNESS_GPU + " has 32484 "
        "MiB free; the GPU requirement of 38411057225 bytes is 20826250281 "
        "of weights on the GPU + 614194208 of the projector + 15360000000 "
        "of context (600000 tokens x 25600 bytes per token) + 1610612736 "
        "of runtime overhead")
    assert runtime.popen.calls == []
    # No GPU was chosen, so the host's memory was not read.
    assert host.reads == 0
    assert messages(caplog, logging.WARNING) == []

    # The same model at its registered context loads on the same card.
    runtime.stage(MODEL, document=sized_document())
    assert runtime.load(MODEL) == READY


@pytest.mark.parametrize("free_mib, loads", [
    (23296, True),      # the requirement and the margin, in whole MiB
    (23295, False),     # 0.2 MiB short of them
    (22784, False),     # the requirement alone
])
def test_the_safety_margin_is_taken_off_the_free_memory_of_a_gpu(
        runtime, free_mib, loads):
    """The model needs 22,783.2 MiB. A card must have that and 512 MiB
    more free."""
    assert (23295 - 512) * MIB < GPU_REQUIRED <= (23296 - 512) * MIB
    assert GPU_REQUIRED <= 22784 * MIB
    runtime.gpus = [gpu(0, UUID_1, free_mib)]
    runtime.stage(MODEL, document=sized_document())

    status = runtime.load(MODEL)

    if loads:
        assert status == READY
        return
    assert status == ModelStatus(
        ModelState.FAILED,
        "preflight-refused: no GPU can hold the model, which needs 22784 "
        "MiB free and a margin of 512 MiB: " + HARNESS_GPU + " has "
        + str(free_mib) + " MiB free; " + GPU_TERMS)
    assert runtime.popen.calls == []


def test_the_gpu_is_chosen_among_the_candidates_that_hold_the_model(
        runtime):
    """The card with the most free memory of those that hold the model:
    one that is in use and a small one do not."""
    runtime.gpus = [gpu(0, UUID_1, 23295), gpu(1, UUID_2, 23296),
                    gpu(2, UUID_3, 7553, "Quadro P4000")]
    runtime.stage(MODEL, document=sized_document())

    assert runtime.load(MODEL) == READY

    assert runtime.child(MODEL).kwargs["env"][
        "CUDA_VISIBLE_DEVICES"] == UUID_2


def test_a_refusal_names_each_candidate_of_the_allow_list(runtime, caplog):
    """The card that could hold the model is not listed. The refusal names
    the two that are, each with its free memory, and not the third."""
    runtime.gpus = [gpu(0, UUID_1, 15306), gpu(1, UUID_2, 32484),
                    gpu(2, UUID_3, 7553, "Quadro P4000")]
    runtime.config["TextGenerationGpus"] = ",".join(
        [UUID_3, ABSENT_GPU, UUID_1])
    runtime.stage(MODEL, document=sized_document())

    status = runtime.load(MODEL)

    assert status == ModelStatus(
        ModelState.FAILED,
        "preflight-refused: no GPU can hold the model, which needs 22784 "
        "MiB free and a margin of 512 MiB: GPU 0 ({0}, Tesla PG500-216) "
        "has 15306 MiB free; GPU 2 ({1}, Quadro P4000) has 7553 MiB free; "
        "{2}".format(UUID_1, UUID_3, GPU_TERMS))
    assert runtime.popen.calls == []
    assert messages(caplog, logging.WARNING) == [
        "llama.cpp model model-a: the GPU {0}, listed in "
        "TextGenerationGpus, is not present and is skipped".format(
            ABSENT_GPU)]


def test_a_device_without_a_gpu_refuses_a_model_with_its_requirement(
        runtime):
    runtime.gpus = []
    runtime.stage(MODEL, document=sized_document())

    status = runtime.load(MODEL)

    assert status == ModelStatus(
        ModelState.FAILED,
        "preflight-refused: no GPU can hold the model, which needs 22784 "
        "MiB free and a margin of 512 MiB: no GPU is present; " + GPU_TERMS)


def test_a_host_with_too_little_available_memory_is_refused(
        runtime, host, caplog):
    host.available_kb = 6 * GIB // 1024
    runtime.stage(MODEL, document=sized_document())

    status = runtime.load(MODEL)

    assert status == ModelStatus(
        ModelState.FAILED,
        "preflight-refused: the host cannot hold the model: the host has "
        "6442450944 bytes of memory available, and " + HOST_TERMS + "; the "
        "GPU has 34061942784 bytes free, of which 33525071872 count after "
        "the safety margin of 536870912, and " + GPU_TERMS + "; the GPU is "
        + HARNESS_GPU)
    assert runtime.popen.calls == []
    assert host.reads == 1
    assert messages(caplog, logging.WARNING) == []

    # With memory enough, a later request loads the model.
    host.available_kb = 8 * GIB // 1024
    assert runtime.load(MODEL) == READY


@pytest.mark.parametrize("available_kb, loads", [
    (6819134, True),        # the first whole kB that covers 6,982,792,643
    (6819133, False),
])
def test_the_host_requirement_is_compared_with_memavailable(
        runtime, host, available_kb, loads):
    assert 6819133 * 1024 < HOST_REQUIRED <= 6819134 * 1024
    host.available_kb = available_kb
    runtime.stage(MODEL, document=sized_document())

    status = runtime.load(MODEL)

    if loads:
        assert status == READY
        return
    assert status.state is ModelState.FAILED
    assert status.reason.startswith(
        "preflight-refused: the host cannot hold the model: the host has "
        "{0} bytes of memory available, and ".format(available_kb * 1024))
    assert runtime.popen.calls == []


def test_the_prompt_cache_is_a_term_of_the_host_requirement(runtime, host):
    """8 GiB are available. The model loads with its prompt cache of
    2,048 MiB, and with one of 4,096 MiB it needs 8.5 GiB."""
    host.available_kb = 8 * GIB // 1024
    runtime.stage(MODEL, document=sized_document())
    runtime.stage(OTHER, document=sized_document(OTHER, cache_ram_mib=4096))

    assert runtime.load(MODEL) == READY
    status = runtime.load(OTHER)

    assert status.state is ModelState.FAILED
    assert (
        "the host requirement of 9130276291 bytes is 2147483648 of "
        "baseline + 2147483648 for context checkpoints + 4294967296 of "
        "prompt cache (cache_ram_mib 4096) + 540341699 of tensors that "
        "stay in host memory") in status.reason
    # The first model serves on.
    assert runtime.manager.state(MODEL) == READY
    assert runtime.child(MODEL).returncode is None


@pytest.mark.parametrize("unreadable", [
    "raises", "empty", "no-memavailable", "no-unit", "not-text"])
def test_a_host_reading_that_cannot_be_taken_refuses_nothing(
        runtime, host, caplog, unreadable):
    if unreadable == "raises":
        host.error = OSError("/proc/meminfo cannot be read")
    else:
        host.text = {
            "empty": "",
            "no-memavailable": "MemTotal:       134217728 kB\n",
            "no-unit": "MemTotal: 134217728\nMemAvailable: 1\n",
            "not-text": b"MemAvailable: 1 kB",
        }[unreadable]
    runtime.stage(MODEL, document=sized_document())

    assert runtime.load(MODEL) == READY

    assert host.reads == 1
    assert messages(caplog, logging.WARNING) == [
        "llama.cpp model model-a: the host's available memory could not be "
        "read; the host memory check was skipped"]


def test_a_gpu_refusal_comes_before_the_host_is_read(runtime, host):
    host.error = AssertionError("the host's memory was read")
    runtime.gpus = [gpu(0, UUID_1, 8192)]
    runtime.stage(MODEL, document=sized_document())

    status = runtime.load(MODEL)

    assert status.state is ModelState.FAILED
    assert status.reason.startswith(
        "preflight-refused: no GPU can hold the model, ")
    assert host.reads == 0


# ---------------------------------------------------------------------------
# A repository without sizing values
# ---------------------------------------------------------------------------


def test_a_repository_without_sizing_loads_and_logs_the_unverified_check(
        runtime, host, caplog):
    """Every candidate is kept, whatever memory it has free, and the host
    is not compared."""
    host.error = AssertionError("the host's memory was read")
    runtime.gpus = [gpu(0, UUID_1, 0), gpu(1, UUID_2, 1)]
    runtime.stage(MODEL)
    runtime.stage(OTHER, projector=False)

    assert runtime.load(MODEL) == READY
    assert runtime.load(OTHER) == READY

    # The candidate with the most free memory, as before.
    assert runtime.child(MODEL).kwargs["env"][
        "CUDA_VISIBLE_DEVICES"] == UUID_2
    assert host.reads == 0
    # One line for each load, which names its model.
    assert messages(caplog, logging.WARNING) == [
        UNVERIFIED.format(MODEL), UNVERIFIED.format(OTHER)]

    # And one for each further load of the same model.
    runtime.manager.unload(MODEL)
    assert runtime.load(MODEL) == READY
    assert messages(caplog, logging.WARNING).count(
        UNVERIFIED.format(MODEL)) == 2


@pytest.mark.parametrize("missing", [
    "gpu_weights_bytes", "kv_bytes_per_token", "host_resident_small_bytes",
    "mmproj_bytes"])
def test_sizing_values_that_are_there_in_part_are_no_sizing_values(
        runtime, host, caplog, missing):
    """A term of a requirement is unknown, so nothing is compared: neither
    a card with 1 MiB free nor a host with 1 MiB available refuses."""
    host.available_kb = 1024
    runtime.gpus = [gpu(0, UUID_1, 1)]
    sizing = {key: value for key, value in SIZING.items() if key != missing}
    runtime.stage(MODEL, document=sized_document(sizing=sizing))

    assert runtime.load(MODEL) == READY

    assert host.reads == 0
    assert messages(caplog, logging.WARNING) == [UNVERIFIED.format(MODEL)]


def test_a_model_without_a_projector_needs_no_projector_bytes(
        runtime, host, caplog):
    """Its sizing values are complete without them, and its requirement
    has no such term."""
    sizing = {key: value for key, value in SIZING.items()
              if key != "mmproj_bytes"}
    document = repository_document(
        MODEL, projector=False, ctx_size=600000, cache_ram_mib=2048)
    document["sizing"] = sizing
    runtime.stage(MODEL, document=document)

    status = runtime.load(MODEL)

    assert status.state is ModelState.FAILED
    assert status.reason.endswith(
        "the GPU requirement of 37796863017 bytes is 20826250281 of "
        "weights on the GPU + 0 of the projector + 15360000000 of context "
        "(600000 tokens x 25600 bytes per token) + 1610612736 of runtime "
        "overhead")
    assert messages(caplog, logging.WARNING) == []


# ---------------------------------------------------------------------------
# What refuses a load before any memory is compared
# ---------------------------------------------------------------------------


def unlistable(runtime):
    runtime.gpus = GpuListingError("nvidia-smi exited with status 9")


def reader_raises(runtime):
    runtime.config = RuntimeError("the IPC call failed")


def empty_configuration(runtime):
    runtime.config = {}


def configuration_is_a_list(runtime):
    runtime.config = ["StreamShadowName"]


def no_stream_shadow_name(runtime):
    runtime.config = {"TextGenerationGpus": GPU_UUID}


def malformed_allow_list(runtime):
    runtime.config["TextGenerationGpus"] = GPU_UUID + ",card-1"


def no_listed_gpu_is_present(runtime):
    runtime.config["TextGenerationGpus"] = "{0}, {1}".format(
        ABSENT_GPU, ALSO_ABSENT_GPU)


UNREADABLE = ("preflight-refused: the LocalServer component configuration "
              "could not be read: ")


@pytest.mark.parametrize("sized", [True, False], ids=["sized", "unsized"])
@pytest.mark.parametrize("cause, reason, warnings", [
    (unlistable,
     "preflight-refused: the GPUs could not be listed: nvidia-smi exited "
     "with status 9", []),
    (reader_raises,
     UNREADABLE + "the configuration read failed: the IPC call failed", []),
    (empty_configuration,
     UNREADABLE + "the configuration read returned an empty configuration",
     []),
    (configuration_is_a_list,
     UNREADABLE + "the configuration read returned list", []),
    (no_stream_shadow_name,
     UNREADABLE + "the configuration has no StreamShadowName", []),
    (malformed_allow_list,
     "preflight-refused: TextGenerationGpus holds the malformed entry "
     "'card-1'; an entry is a GPU UUID as `nvidia-smi -L` prints it", []),
    (no_listed_gpu_is_present,
     "preflight-refused: none of the GPUs listed in TextGenerationGpus is "
     "present: {0}, {1}; present: {2}".format(
         ABSENT_GPU, ALSO_ABSENT_GPU, GPU_UUID),
     ["llama.cpp model model-a: the GPU {0}, listed in TextGenerationGpus, "
      "is not present and is skipped".format(uuid)
      for uuid in (ABSENT_GPU, ALSO_ABSENT_GPU)]),
])
def test_a_refusal_before_the_memory_check_gives_its_cause_alone(
        runtime, host, caplog, sized, cause, reason, warnings):
    """A GPU listing that fails; a configuration that cannot be read, in
    its four shapes; a malformed ``TextGenerationGpus``; and a list of
    which no UUID is present. The reason is the cause. No memory was
    compared, so the reason holds no requirement, the host was not read,
    and a repository without sizing values gets no line that its memory
    check ran unverified."""
    runtime.stage(
        MODEL, document=sized_document() if sized else None)
    gpus, config = runtime.gpus, dict(runtime.config)
    cause(runtime)

    status = runtime.load(MODEL)

    assert status == ModelStatus(ModelState.FAILED, reason)
    assert runtime.popen.calls == []
    assert host.reads == 0
    assert messages(caplog, logging.WARNING) == warnings

    # Once the cause is gone, a later request loads the model, and its
    # memory is checked then.
    runtime.gpus, runtime.config = gpus, config
    assert runtime.load(MODEL) == READY
    assert host.reads == (1 if sized else 0)
    assert messages(caplog, logging.WARNING) == warnings + (
        [] if sized else [UNVERIFIED.format(MODEL)])


# ---------------------------------------------------------------------------
# The weights step
# ---------------------------------------------------------------------------


def test_a_manager_that_is_given_no_weights_step_has_the_devices(tmp_path):
    """``app.py`` passes none. This test requests no load: that step asks
    ``huggingface.co``."""
    parameter = inspect.signature(
        LlamaCppRuntimeManager.__init__).parameters["ensure_files"]
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is None
    runtime = RuntimeHarness(tmp_path, ensure_files=None)
    try:
        assert runtime.manager._ensure_files is weights.ensure_files
    finally:
        runtime.close()
    # The helper of the first runtime is gone.
    assert not hasattr(LlamaCppRuntimeManager, "_locate_weights")


class WeightsStep:
    """Stands in for the weights step where a test needs one that behaves
    as it says. ``calls`` are the arguments of each call."""

    def __init__(self, outcome=None, reports=(), hold=None):
        self.outcome, self.reports, self.hold = outcome, reports, hold
        self.calls = []
        self.reported = threading.Event()

    def __call__(self, spec, weights_dir, progress, cancel):
        self.calls.append((spec, weights_dir, progress, cancel))
        for downloaded, total in self.reports:
            progress(downloaded, total)
        self.reported.set()
        if self.hold is not None:
            assert self.hold.wait(5.0)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def test_the_weights_step_gets_the_store_and_the_cancel_flag_of_the_load(
        tmp_path):
    """And the engine is started on the directory the step returns."""
    elsewhere = str(tmp_path / "elsewhere")
    step = WeightsStep(outcome=elsewhere)
    runtime = RuntimeHarness(tmp_path / "runtime", ensure_files=step)
    try:
        runtime.stage(MODEL, weights=False)

        assert runtime.load(MODEL) == READY

        [(spec, weights_dir, progress, cancel)] = step.calls
        assert spec.model_name == MODEL
        assert spec.huggingface_repo == "org/model-a"
        assert weights_dir == runtime.manager.weights_dir == os.path.abspath(
            runtime.weights_dir)
        assert callable(progress)
        assert isinstance(cancel, threading.Event) and not cancel.is_set()
        argv = runtime.child(MODEL).argv
        assert argv[argv.index("-m") + 1] == os.path.join(
            elsewhere, "model-a.gguf")

        # The flag is the one an unload sets.
        runtime.manager.unload(MODEL)
        assert cancel.is_set()
    finally:
        runtime.close()


@pytest.mark.parametrize("error, reason", [
    (weights.WeightsUnavailable("the file model-a.gguf has no source"),
     "weights-unavailable: the file model-a.gguf has no source"),
    (RuntimeError("the store is on fire"),
     "weights-unavailable: the load failed unexpectedly: RuntimeError: the "
     "store is on fire"),
])
def test_a_weights_step_that_fails_gives_the_reason_of_the_load(
        tmp_path, error, reason):
    runtime = RuntimeHarness(tmp_path, ensure_files=WeightsStep(error))
    try:
        runtime.stage(MODEL)
        runtime.stage(OTHER)

        assert runtime.load(MODEL) == ModelStatus(ModelState.FAILED, reason)

        assert runtime.popen.calls == []
        # Only this model failed.
        assert runtime.manager.state(OTHER) == ModelStatus(ModelState.STAGED)
    finally:
        runtime.close()


def test_the_progress_phrase_carries_both_byte_counts(tmp_path, caplog):
    """12.4 of 33.5 GiB: the bytes of the model's files that the store
    holds, and the bytes of all of them."""
    caplog.set_level(logging.INFO, logger=LOGGER)
    release = threading.Event()
    step = WeightsStep(
        outcome=str(tmp_path / "weights"),
        reports=[(0, 35970351104), (13314398618, 35970351104)],
        hold=release)
    runtime = RuntimeHarness(tmp_path / "runtime", ensure_files=step)
    try:
        runtime.stage(MODEL)
        runtime.manager.request_load(MODEL)
        assert step.reported.wait(5.0)

        loading = ModelStatus(
            ModelState.LOADING, "downloading weights 12.4 of 33.5 GiB")
        assert runtime.manager.state(MODEL) == loading
        assert runtime.manager.list_models() == {MODEL: loading}

        [(_, _, progress, _)] = step.calls
        for downloaded, phrase in [
                (0, "downloading weights 0.0 of 33.5 GiB"),
                (107374183, "downloading weights 0.1 of 33.5 GiB"),
                (35970351103, "downloading weights 33.5 of 33.5 GiB"),
                (35970351104, "downloading weights 33.5 of 33.5 GiB")]:
            progress(downloaded, 35970351104)
            assert runtime.manager.state(MODEL).reason == phrase

        release.set()
        assert runtime.wait_for_state(MODEL, "READY")
        # The step began with its first phrase, and no report was logged.
        assert "llama.cpp model model-a: locating weights" in messages(caplog)
        assert not [message for message in messages(caplog)
                    if "downloading weights" in message]

        # A report that comes late changes nothing.
        progress(1, 2)
        assert runtime.manager.state(MODEL) == READY
    finally:
        release.set()
        runtime.close()


# ---------------------------------------------------------------------------
# The weights step of the harness, on a source that serves
# ---------------------------------------------------------------------------

URL = "https://huggingface.co/org/{0}/resolve/" + "a" * 40 + "/{1}"


def projector_of(runtime, document):
    return os.path.join(weights_directory(runtime.weights_dir, document),
                        "mmproj-model-a.gguf")


class ServingSource:
    """An in-process source with the files of the staged models: the bytes
    ``write_weights`` writes, from the byte a request asks for, in a block
    of four bytes and blocks of two after it. With a ``gate`` each body
    waits for it after its first block. ``requests`` are the URL and the
    headers of each request."""

    def __init__(self, gate=None):
        self.gate = gate
        self.requests = []
        self.holding = threading.Event()

    def __call__(self, url, headers):
        self.requests.append((url, dict(headers)))
        size = 7 if url.rsplit("/", 1)[1].startswith("mmproj-") else 11
        first = 0
        if "Range" in headers:
            first = int(re.fullmatch(
                "bytes=([0-9]+)-", headers["Range"]).group(1))
        status = 206 if first else 200
        return status, {"Content-Range": "bytes {0}-{1}/{2}".format(
            first, size - 1, size)}, self._body(b"\0" * (size - first))

    def _body(self, content):
        yield content[:4]
        if self.gate is not None:
            self.holding.set()
            assert self.gate.wait(5.0)
        for start in range(4, len(content), 2):
            yield content[start:start + 2]


def test_a_model_reports_loading_with_the_byte_counts_while_it_downloads(
        runtime):
    """The projector is not in the store. While its download is held, the
    model reports the 15 of its 18 bytes that the store holds."""
    document = runtime.stage(MODEL)
    os.unlink(projector_of(runtime, document))
    gate = threading.Event()
    runtime.weights_source = source = ServingSource(gate)

    try:
        runtime.manager.request_load(MODEL)
        assert source.holding.wait(5.0)

        assert runtime.manager.state(MODEL) == ModelStatus(
            ModelState.LOADING, "downloading weights 0.0 of 0.0 GiB")
        assert runtime.popen.calls == []
    finally:
        gate.set()

    assert runtime.wait_for_state(MODEL, "READY")
    # One request, for the file that was missing, from its first byte.
    assert source.requests == [
        (URL.format(MODEL, "mmproj-model-a.gguf"), {})]
    with open(projector_of(runtime, document), "rb") as handle:
        assert handle.read() == b"\0" * 7


def test_an_unload_during_a_download_ends_the_load(runtime, caplog):
    """The download has brought four of the projector's seven bytes, and
    waits for the next block, when the unload comes. The load ends at that
    block, without a failure and without an engine, and a later load goes
    on from the bytes the store holds."""
    caplog.set_level(logging.INFO, logger=LOGGER)
    document = runtime.stage(MODEL)
    projector = projector_of(runtime, document)
    os.unlink(projector)
    gate = threading.Event()
    runtime.weights_source = source = ServingSource(gate)
    runtime.manager.request_load(MODEL)
    assert source.holding.wait(5.0)

    unload = threading.Thread(target=runtime.manager.unload, args=(MODEL,))
    unload.start()
    try:
        # The name reports the unload while its download is still held.
        assert runtime.wait_for_state(MODEL, "UNLOADED")
        assert unload.is_alive()
    finally:
        gate.set()
    unload.join(5.0)

    assert not unload.is_alive()
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.UNLOADED)
    assert runtime.popen.calls == []
    # The block the step was waiting for is kept, and no block after it
    # was asked for.
    with open(projector + ".part", "rb") as handle:
        assert handle.read() == b"\0" * 6
    assert not os.path.exists(projector)
    assert "llama.cpp model model-a: the load was cancelled" in messages(
        caplog)
    assert [message.split(": ", 2)[1] for message in messages(caplog)
            if " -> " in message] == [
        "STAGED -> LOADING", "LOADING -> UNLOADED"]

    # A later load asks for the one byte that is missing.
    runtime.weights_source = later = ServingSource()
    assert runtime.load(MODEL) == READY
    assert later.requests == [
        (URL.format(MODEL, "mmproj-model-a.gguf"), {"Range": "bytes=6-"})]


def test_an_unload_during_the_wait_between_two_attempts_ends_the_load(
        tmp_path):
    """The source is busy, and the weights step waits for its second
    attempt, as it does on a device, until the cancel flag ends the
    wait."""
    requests, waits, waiting = [], [], threading.Event()

    def busy(url, headers):
        requests.append(url)
        return 503, {}, iter(())

    def wait(seconds, cancel):
        waits.append(seconds)
        waiting.set()
        # A device waits `seconds`. The test would fail on this one.
        assert cancel.wait(5.0)

    runtime = RuntimeHarness(tmp_path, ensure_files=functools.partial(
        weights.ensure_files, source=busy, wait=wait,
        free_space=lambda path: 2 ** 40))
    try:
        runtime.stage(MODEL, projector=False, weights=False)
        runtime.manager.request_load(MODEL)
        assert waiting.wait(5.0)
        assert runtime.manager.state(MODEL) == ModelStatus(
            ModelState.LOADING, "downloading weights 0.0 of 0.0 GiB")

        started = time.monotonic()
        assert runtime.manager.unload(MODEL) is True
        elapsed = time.monotonic() - started

        assert elapsed < 2.0
        assert runtime.manager.state(MODEL) == ModelStatus(
            ModelState.UNLOADED)
        # One attempt, one wait, and no attempt after it.
        time.sleep(0.05)
        assert requests == [URL.format(MODEL, "model-a.gguf")]
        assert waits == [30]
        assert runtime.popen.calls == []
        # The worker is free for the next load.
        runtime.stage(OTHER)
        assert runtime.load(OTHER) == READY
    finally:
        runtime.close()


def test_a_shutdown_during_a_download_ends_the_load(runtime):
    document = runtime.stage(MODEL)
    os.unlink(projector_of(runtime, document))
    gate = threading.Event()
    runtime.weights_source = source = ServingSource(gate)
    runtime.manager.request_load(MODEL)
    assert source.holding.wait(5.0)

    shutdown = threading.Thread(target=runtime.manager.shutdown)
    shutdown.start()
    try:
        # The manager has dropped the model while its download is held.
        assert runtime.wait_for_state(MODEL, "STAGED")
    finally:
        gate.set()
    shutdown.join(5.0)

    assert not shutdown.is_alive()
    assert runtime.popen.calls == []
    # A shutdown is no unload: the model is loaded again after a start.
    assert runtime.manager.state(MODEL) == ModelStatus(ModelState.STAGED)
    assert not [thread for thread in threading.enumerate()
                if thread.name == "llamacpp-load"]


# ---------------------------------------------------------------------------
# The harness
# ---------------------------------------------------------------------------


def test_the_loads_of_the_harness_ask_its_in_process_source_and_no_other(
        runtime):
    """A staged model loads without a request. A model that is staged
    without a file fails with the 404 of the harness's source, which has
    recorded the one request for that file: the load ends at the first
    file that it cannot get."""
    source = runtime.weights_source
    runtime.stage(MODEL)
    runtime.stage(OTHER, projector=False, weights=False)
    runtime.stage("model-c", weights=False)
    document = runtime.stage("model-d")
    os.unlink(os.path.join(
        weights_directory(runtime.weights_dir, document),
        "mmproj-model-d.gguf"))

    assert runtime.load(MODEL) == READY
    assert source.requests == []

    # One file, which is missing.
    status = runtime.load(OTHER)
    assert status.state is ModelState.FAILED
    assert status.reason.startswith("weights-unavailable: ")
    assert status.reason.endswith(
        "could not be downloaded from " + URL.format(OTHER, "model-b.gguf")
        + ": the source answered HTTP 404")
    assert source.requests == [(URL.format(OTHER, "model-b.gguf"), {})]

    # Two files, both missing: the load ends at the first.
    del source.requests[:]
    assert runtime.load("model-c").state is ModelState.FAILED
    assert source.requests == [(URL.format("model-c", "model-c.gguf"), {})]

    # Two files, of which the projector is missing.
    del source.requests[:]
    status = runtime.load("model-d")
    assert status.state is ModelState.FAILED
    assert source.requests == [
        (URL.format("model-d", "mmproj-model-d.gguf"), {})]

    # A second load of the staged model reads its markers, and asks
    # nothing.
    del source.requests[:]
    runtime.manager.unload(MODEL)
    assert runtime.load(MODEL) == READY
    assert source.requests == []
    assert runtime.popen.calls and len(runtime.popen.children) == 2
