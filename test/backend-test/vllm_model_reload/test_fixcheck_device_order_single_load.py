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
"""Fix-check: the order a device runs at a LocalServer restart ends with
ONE engine construction and the model READY.

**The order.** Every model component depends on the LocalServer
component, so Greengrass restarts every model component whenever
LocalServer restarts or is updated. For a deployed vLLM model that is:

1. the new backend starts: an empty ``VllmRuntimeManager``, the runtime
   server, then the reconciler, over the repository the model component
   staged before the restart;
2. the model component's Shutdown (``vllm_model_prep.py --cleanup``): an
   unload request, then the staged directory is removed;
3. the model component's Startup (``vllm_model_prep.py``): the model is
   staged again and a load is requested.

With a reconciler that loaded the staged model as soon as the backend was
up, a device ran load, unload, load: the engine was built in step 1,
unloaded in step 2 and asked for again in step 3. What the second load
met depended on what an unload gives back:

- ``jp6-like``: the engine lives in the backend process and its memory is
  still held when the next load is measured. The device memory preflight
  refused the second load, the Startup exited 0 on the refusal, and the
  model stayed FAILED with nothing to retry it.
- ``jp7-like``: the engine's memory is back when the unload returns (the
  engine core is a child process that exits). The model ended READY after
  two engine constructions.

``test_fixcheck_fresh_deploy_single_load.py`` could not see either: it
races two load requests and has no unload between them.

**Asserted, for both cases:** both scripts exit 0, the model is READY,
the new backend constructed exactly one engine, and the reconciler sent
no load request.

Real pieces: ``VllmRuntimeManager``; ``VllmRuntimeServer`` on a loopback
port; ``VllmReconciler`` built as ``app.py`` builds it, with its default
wait, plus three test seams (the port, a fast backoff, and a
``request_fn`` that records each URL and delegates to ``requests.post``);
and the model component's script through its two entry points,
``vllm_model_prep.cleanup()`` and ``vllm_model_prep.prepare()``, with
only its repository root and its port pointed at the test.

Stand-ins:

- The engine: a synchronous factory that takes a fraction of a second,
  as the real construction is synchronous and holds the runtime server's
  event loop. A request that arrives meanwhile waits behind it.
- The device's memory, through the manager's ``memory_reader`` seam, with
  the figures of a JetPack 6 device with 30 GiB of unified memory and
  three vision models loaded: 29.96 GiB total, 20.13 GiB available
  without the engine, 17.4 GiB taken by the engine while its memory is
  held. Each backend life has a stand-in of its own: a new process holds
  none of the old one's memory.
- The weights: a sparse 6.45 GiB Hugging Face cache tree under
  ``HF_HOME``, so the preflight computes this model's 10.87 GiB
  requirement (weights 6.45 + non-torch 2.00 + activation 2.42).
- Time in the reconciler: the module's ``time`` binding is swapped for
  :class:`_HeldClock`, whose ``sleep`` records the request and blocks
  until the test releases it. No real time passes, and the test decides
  what happens while the reconciler waits. Before the Shutdown runs, the
  test waits until the reconciler is in that sleep or its load is inside
  the engine factory, whichever comes first.

Honesty guard: GPU-free and host-runnable. No real engine, GPU memory,
container or Greengrass lifecycle is involved; the memory figures are
inputs, not measurements. The real version of this check is a LocalServer
restart on a device with a vLLM model READY.

Run host-side (from the repo root); it passes with and without
``test/backend-test/conftest.py``:
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/vllm_model_reload/test_fixcheck_device_order_single_load.py \
        -q -p no:cacheprovider --noconftest
"""
import argparse
import threading
import time
from pathlib import Path
from typing import Any, List, Mapping

import pytest
import requests

import vllm_runtime.reconciler as reconciler_module
from jp6_vllm_kv_cache_oom.fakes import GIB, hf_cache_tree, meminfo_text
from vllm_runtime.manager import ModelState, VllmRuntimeManager
from vllm_runtime.server import VllmRuntimeServer
from vllm_model_reload.fakes import (
    FAST_TEST_BACKOFF,
    POLL_INTERVAL_SECONDS,
    build_staged_repo,
    free_port,
)

MODEL_NAME = "qwen2-5-vl-7b-instruct-awq"

#: The Greengrass component that owns the staged repository. The script
#: records it at the stage and checks it at the cleanup.
COMPONENT_NAME = "model-vllm-qwen2-5-vl-7b-instruct-awq"

#: The staged engine arguments of the model.
ENGINE_ARGS = {
    "model": "Qwen/Qwen2.5-VL-7B-Instruct-AWQ",
    "gpu_memory_utilization": 0.55,
    "max_model_len": 4096,
    "limit_mm_per_prompt": {"image": 1, "video": 0},
}

#: The device's memory (see the module docstring).
DEVICE_TOTAL_BYTES = int(29.96 * GIB)
AVAILABLE_WITHOUT_ENGINE_BYTES = int(20.13 * GIB)
ENGINE_HELD_BYTES = int(17.4 * GIB)
WEIGHTS_BYTES = int(6.45 * GIB)

#: How long the stand-in engine construction holds the runtime server's
#: event loop.
CONSTRUCTION_SECONDS = 0.5

#: Budget for each polled step. A passing run spends a few poll intervals.
STEP_BUDGET_SECONDS = 10.0

#: Ceiling of one held sleep, so that a test bug can never leave the
#: reconciler's thread blocked for good.
HELD_SLEEP_CEILING_SECONDS = 60.0


class _DeviceMemory:
    """One backend process's engine factory and its view of the device's
    memory. ``release_on_unload`` is the variable between the two cases:
    whether an unload returns the engine's memory before the next load is
    measured."""

    def __init__(self, release_on_unload: bool):
        self.release_on_unload = release_on_unload
        self.constructions = 0
        #: Set when a load is inside the engine factory.
        self.entered = threading.Event()
        self._held_bytes = 0
        self._lock = threading.Lock()

    def meminfo(self) -> str:
        """The ``/proc/meminfo`` text the preflight reads."""
        with self._lock:
            available = AVAILABLE_WITHOUT_ENGINE_BYTES - self._held_bytes
        return meminfo_text(DEVICE_TOTAL_BYTES, max(available, 0))

    def engine_factory(self, engine_args: Mapping[str, Any]) -> "_Engine":
        self.entered.set()
        time.sleep(CONSTRUCTION_SECONDS)  # synchronous: holds the event loop
        with self._lock:
            self._held_bytes += ENGINE_HELD_BYTES
            self.constructions += 1
        return _Engine(self)

    def engine_shut_down(self) -> None:
        if self.release_on_unload:
            with self._lock:
                self._held_bytes -= ENGINE_HELD_BYTES


class _Engine:
    """The one method the manager calls on an engine at an unload."""

    def __init__(self, device: _DeviceMemory):
        self._device = device

    def shutdown_background_loop(self) -> None:
        self._device.engine_shut_down()


class _HeldClock:
    """Stand-in for the reconciler module's ``time`` binding (the module
    calls only ``time.sleep``): each sleep is recorded and blocks until
    the test sets :attr:`release`."""

    def __init__(self):
        self.sleeps: List[float] = []
        #: Set when the reconciler is inside a sleep.
        self.sleeping = threading.Event()
        self.release = threading.Event()

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.sleeping.set()
        self.release.wait(HELD_SLEEP_CEILING_SECONDS)


class _RecordingPost:
    """The reconciler's ``request_fn``: records each URL, then delegates
    to the real ``requests.post``."""

    def __init__(self):
        self.urls: List[str] = []

    @property
    def load_posts(self) -> List[str]:
        return [url for url in self.urls if url.endswith("/load")]

    def __call__(self, url, **kwargs):
        self.urls.append(url)
        return requests.post(url, **kwargs)


class _BackendLife:
    """One life of the backend process: a fresh manager (empty model
    table) over the repository root, its own memory stand-in, and the
    real runtime server on a loopback port that the model component's
    script is pointed at."""

    def __init__(self, model_repo_dir: Path, release_on_unload: bool,
                 monkeypatch):
        self.device = _DeviceMemory(release_on_unload)
        self.manager = VllmRuntimeManager(
            model_dir=model_repo_dir,
            engine_factory=self.device.engine_factory,
            sampling_params_factory=dict,
            memory_reader=self.device.meminfo,
        )
        self.port = free_port()
        self.server = VllmRuntimeServer(self.manager, port=self.port)
        # The script reads its port from the environment at each request.
        monkeypatch.setenv("VLLM_RUNTIME_PORT", str(self.port))


@pytest.fixture
def prep(monkeypatch, tmp_path):
    """The model component's script with its file system under
    ``tmp_path``: the REAL ``stage_repository`` stages there, and
    ``VLLM_MODEL_DIR``, from which the owner marker, the stage lock and
    ``cleanup`` derive their paths, points at the same root.

    Imported here and not at module scope: the module configures logging
    at import."""
    import dda_triton.vllm_model_prep as prep_module

    repo_root = tmp_path / "vllm_model_repo"
    real_stage = prep_module.stage_repository

    def staged_into_tmp(model_dir_src, model_name, rewritten_engine_args=None,
                        model_repo_dir=None):
        # ``model_repo_dir`` is accepted and ignored: the root is the test's.
        return real_stage(model_dir_src, model_name, rewritten_engine_args,
                          model_repo_dir=str(repo_root))

    monkeypatch.setattr(prep_module, "stage_repository", staged_into_tmp)
    monkeypatch.setattr(prep_module, "VLLM_MODEL_DIR", str(repo_root))
    return prep_module


def _startup_args(artifact_root: Path) -> argparse.Namespace:
    """The arguments of the component's Startup."""
    return argparse.Namespace(
        model_name=MODEL_NAME,
        component_name=COMPONENT_NAME,
        unarchived_repo_path=str(artifact_root),
        weights_path=None,
        cleanup=False,
    )


def _shutdown_args() -> argparse.Namespace:
    """The arguments of the component's Shutdown (``--cleanup``)."""
    return argparse.Namespace(
        model_name=MODEL_NAME,
        component_name=COMPONENT_NAME,
        unarchived_repo_path=None,
        weights_path=None,
        cleanup=True,
    )


def _wait_for_either(first: threading.Event, second: threading.Event) -> bool:
    """Poll until one of the two events is set or the step budget ends."""
    deadline = time.monotonic() + STEP_BUDGET_SECONDS
    while time.monotonic() < deadline:
        if first.is_set() or second.is_set():
            return True
        time.sleep(POLL_INTERVAL_SECONDS)
    return first.is_set() or second.is_set()


@pytest.mark.parametrize(
    "release_on_unload", [False, True], ids=["jp6-like", "jp7-like"]
)
def test_localserver_restart_loads_the_staged_model_once(
    release_on_unload, prep, tmp_path, monkeypatch
):
    """A LocalServer restart with a vLLM model deployed, in the order a
    device runs it: the new backend with its reconciler, the model
    component's Shutdown, the model component's Startup. The model ends
    READY after exactly one engine construction in the new backend, and
    the reconciler sends no load request."""
    model_repo_dir = Path(prep.VLLM_MODEL_DIR)
    artifact = tmp_path / "artifact"
    build_staged_repo(artifact, MODEL_NAME, ENGINE_ARGS)
    hf_cache_tree(tmp_path / "hf" / "hub", ENGINE_ARGS["model"], WEIGHTS_BYTES)
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    monkeypatch.delenv("HF_HUB_CACHE", raising=False)

    # ------------------------------------------------------------------
    # Before the restart: the component's Startup stages and loads the
    # model in the first backend. Then that backend ends, and only the
    # staged repository survives.
    # ------------------------------------------------------------------
    first = _BackendLife(model_repo_dir, release_on_unload, monkeypatch)
    first.server.start()
    try:
        first_startup_code = prep.prepare(_startup_args(artifact))
        first_status = first.manager.state(MODEL_NAME)
    finally:
        first.server.stop()
    assert first_startup_code == 0 and first_status.state is ModelState.READY, (
        "harness precondition failed: the Startup before the restart exited "
        "{} with the model {} ({})".format(
            first_startup_code, first_status.state.value, first_status.reason)
    )
    assert first.device.constructions == 1
    assert (model_repo_dir / MODEL_NAME / "config.pbtxt").is_file(), (
        "harness precondition failed: nothing is staged for the new backend"
    )

    # ------------------------------------------------------------------
    # The restart: the new backend starts as app.py starts it, the
    # manager, the runtime server, then the reconciler.
    # ------------------------------------------------------------------
    clock = _HeldClock()
    monkeypatch.setattr(reconciler_module, "time", clock)
    backend = _BackendLife(model_repo_dir, release_on_unload, monkeypatch)
    recording_post = _RecordingPost()
    reconciler_thread = None
    backend.server.start()
    try:
        reconciler_thread = reconciler_module.VllmReconciler(
            backend.manager,
            port=backend.port,
            backoff=FAST_TEST_BACKOFF,
            request_fn=recording_post,
        ).start()
        assert _wait_for_either(clock.sleeping, backend.device.entered), (
            "harness precondition failed: within {}s the reconciler neither "
            "waited nor drove a load into the engine factory".format(
                STEP_BUDGET_SECONDS)
        )

        # The model component's Shutdown, then its Startup. When the
        # reconciler's load is inside the engine factory, the Shutdown's
        # unload waits behind it, as on the device.
        shutdown_code = prep.cleanup(_shutdown_args())
        startup_code = prep.prepare(_startup_args(artifact))

        # The reconciler's pass ends.
        clock.release.set()
        reconciler_thread.join(STEP_BUDGET_SECONDS)
        assert not reconciler_thread.is_alive(), (
            "the reconciler's pass did not end within {}s".format(
                STEP_BUDGET_SECONDS)
        )

        status = backend.manager.state(MODEL_NAME)
        observed = (
            "state {} (reason: {}); engine constructions in the new backend: "
            "{}; load requests by the reconciler: {}; Shutdown exit code {}; "
            "Startup exit code {}".format(
                status.state.value, status.reason,
                backend.device.constructions, len(recording_post.load_posts),
                shutdown_code, startup_code)
        )
        assert (shutdown_code, startup_code) == (0, 0), (
            "the model component's scripts must both exit 0: " + observed
        )
        assert status.state is ModelState.READY, (
            "after a LocalServer restart the model is not READY: " + observed
        )
        assert backend.device.constructions == 1, (
            "a LocalServer restart must construct the engine exactly once: "
            + observed
        )
        assert recording_post.load_posts == [], (
            "the reconciler must leave the load to the model component's "
            "Startup: " + observed
        )
    finally:
        clock.release.set()
        if reconciler_thread is not None:
            reconciler_thread.join(STEP_BUDGET_SECONDS)
        backend.server.stop()
