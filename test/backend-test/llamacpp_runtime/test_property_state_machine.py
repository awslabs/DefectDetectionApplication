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
"""Property test for the state machine of the llama.cpp runtime manager.

**Feature: llamacpp-engine-support, Property 4: State machine and failure isolation**

**Validates: Requirements 3.3, 3.4, 3.5, 3.6, 19.2**

The state-machine half of the property: for any sequence of load requests,
unload requests, step outcomes, child exits and changes of ``model.json``
over several models, each model's state follows the transition table, a
load request for a ``LOADING`` or ``READY`` model leaves its state and its
child as they are whatever ``model.json`` holds, a failure changes only its
own model's state, and a ``FAILED`` reason starts with exactly one category
token. The reload half of the property comes with the reload.

The test runs the real manager with its real load worker over three models.
Each engine is a fake child (``llamacpp_fakes.FakePopen``) with an injected
health probe, so no engine runs and nothing listens. ``Reference`` below is
the transition table, with the one worker that runs the loads in the order
of their requests. After every event the manager must settle in the states
the reference gives, for all three models at once.

The manager's repair of the runtime's directory is one that changes
nothing (``llamacpp_fakes.no_repair``), the test makes the state directory
that an engine start writes its key file into, and the owner of that file
is set by a function of the test, which records the ids. So the test
touches no directory of the host and needs no root.

The step outcomes are those of the real steps. The weights step runs on
what the sequence put into the weights store, a file that is verified,
missing, short, corrupt or partly downloaded, and on an in-process source
that has no file, serves it, serves it after two busy answers, or cannot
be reached. The preflight runs on a GPU listing, a component configuration
and a host memory reading that the sequence chose, for repositories with
and without sizing values. No request leaves the test's process.

Runs under ``--noconftest`` and needs pytest, Hypothesis, Requests and
httpx.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_property_state_machine.py \
        -q -p no:cacheprovider --noconftest
"""
import contextlib
import json
import logging
import os
import re
import shutil
import tempfile
import threading

from hypothesis import given, settings
from hypothesis import strategies as st

from llamacpp_fakes import (
    DEFAULT_PROPS,
    GPU_UUID,
    SERVER_BIN,
    ChildScript,
    FakePopen,
    bound_ensure_files,
    free_port_range,
    no_repair,
    repository_document,
    root_owned_directory,
    stage_repository,
    wait_until,
    weights_directory,
    weights_sha256,
    weights_source,
    write_weights,
)
from llamacpp_runtime.constants import ENGINE_GID, ENGINE_UID
from llamacpp_runtime.engine_process import (
    ENGINE_EXITED,
    ENGINE_START_FAILED,
    ENGINE_START_TIMEOUT,
    EngineProcess,
)
from llamacpp_runtime.gpu import Gpu, GpuListingError
from llamacpp_runtime.manager import (
    FAILURE_CATEGORIES,
    PREFLIGHT_REFUSED,
    PROGRESS_ENGINE,
    PROGRESS_QUEUED,
    REPOSITORY_INVALID,
    WEIGHTS_UNAVAILABLE,
    LlamaCppRuntimeManager,
)
from vllm_runtime import memory_budget as host_memory
from vllm_runtime.manager import ModelState

NAMES = ("m0", "m1", "m2")

#: The engine ports of this module's starts. No fake child of this module
#: listens, so every start takes the first.
PORT_RANGE = free_port_range(2)

GPU = Gpu(index=0, uuid=GPU_UUID, name="Tesla PG500-216",
          memory_total_mib=32768, memory_used_mib=10, memory_free_mib=32484)
#: The same card with less free memory than any model with sizing values
#: needs: the runtime's overhead alone is 1,536 MiB.
BUSY_GPU = Gpu(index=0, uuid=GPU_UUID, name="Tesla PG500-216",
               memory_total_mib=32768, memory_used_mib=31470,
               memory_free_mib=1024)
ABSENT_UUID = "GPU-00000000-0000-0000-0000-0000000000ff"

#: What the staged ``model.json`` of a model holds: a valid document
#: without or with sizing values, or one of three that the parser rejects.
DOCUMENTS = ("valid", "sized", "not-json", "other-engine", "other-name")
#: The documents the parser accepts.
VALID = ("valid", "sized")
#: How the engine of a load behaves: healthy at once, healthy when the
#: sequence releases it, gone before it is healthy, or never healthy.
PLANS = ("ready", "hold", "exit", "timeout")
#: What the preflight finds when a load reaches it. The last three matter
#: to a model with sizing values only: a GPU and a host with too little
#: free memory for it, and a host whose memory cannot be read.
PREFLIGHTS = ("ok", "gpus-unlistable", "config-raises", "config-empty",
              "config-list", "config-no-shadow", "malformed-allow-list",
              "none-present", "gpu-short", "host-short", "host-unreadable")
#: The outcomes that refuse a model with sizing values and no other.
MEMORY_SHORT = ("gpu-short", "host-short")
#: The outcomes that refuse no model.
NO_REFUSAL = ("ok", "host-unreadable")
#: The weights of a model in the weights store: its file with the
#: registered bytes, that file with a marker of another modification time,
#: no file, a file of 3 bytes, a file of the registered size with other
#: bytes, and the first 4 bytes of a download.
WEIGHTS = ("present", "stale-marker", "missing", "short", "corrupt",
           "partial")
#: The weights the weights step verifies without a request.
VERIFIABLE = ("present", "stale-marker")
#: The source the weights step asks for a file it does not have: one
#: without the file (404), one that serves it, one that answers 429 twice
#: and serves it then, and one that cannot be reached.
SOURCES = ("absent", "serving", "busy", "unreachable")
#: The sources that bring a file into the store.
SERVING = ("serving", "busy")

#: The bytes of each model's one file, as ``write_weights`` writes them.
CONTENT = b"\0" * 11

GIB = 1024 ** 3


#: A transition as the manager logs it: the model, the two states and,
#: for ``FAILED``, the reason.
TRANSITION = re.compile(
    r"llama\.cpp model (\S+): ([A-Z]+) -> ([A-Z]+)(?:: (.*))?", re.DOTALL)

#: The rows of the transition table as ``(from, to)``, each with the
#: category tokens a ``FAILED`` reason starts with on that row. An unload
#: leaves a name that reports from disk: ``UNLOADED``, or ``UNKNOWN`` once
#: its repository is gone. A load request leaves a failed model whose
#: repository is gone ``UNKNOWN`` as well.
TABLE = {
    ("STAGED", "LOADING"): (),
    ("UNLOADED", "LOADING"): (),
    ("FAILED", "LOADING"): (),
    ("STAGED", "FAILED"): (REPOSITORY_INVALID,),
    ("UNLOADED", "FAILED"): (REPOSITORY_INVALID,),
    ("FAILED", "FAILED"): (REPOSITORY_INVALID,),
    ("LOADING", "READY"): (),
    ("LOADING", "FAILED"): (
        WEIGHTS_UNAVAILABLE, PREFLIGHT_REFUSED, ENGINE_START_FAILED,
        ENGINE_START_TIMEOUT),
    ("READY", "FAILED"): (ENGINE_EXITED,),
    ("STAGED", "UNLOADED"): (),
    ("LOADING", "UNLOADED"): (),
    ("READY", "UNLOADED"): (),
    ("FAILED", "UNLOADED"): (),
    ("LOADING", "UNKNOWN"): (),
    ("READY", "UNKNOWN"): (),
    ("FAILED", "UNKNOWN"): (),
}


class StepClock:
    """A clock that advances ``step`` seconds each time it is read."""

    def __init__(self, step):
        self.step, self.now = step, 1000.0

    def __call__(self):
        self.now += self.step
        return self.now


class _Transitions(logging.Handler):
    """Collects the transitions the manager logs."""

    def __init__(self):
        super().__init__()
        self.seen = []

    def emit(self, record):
        match = TRANSITION.fullmatch(record.getMessage())
        if match is not None:
            self.seen.append(match.groups())


@contextlib.contextmanager
def logged_transitions():
    """The ``(model, from, to, reason)`` of every transition the manager
    logs inside the block."""
    logger = logging.getLogger("llamacpp_runtime.manager")
    handler, level = _Transitions(), logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield handler.seen
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)


def model_of(child):
    """The model a fake child serves: the ``--alias`` of its command."""
    return child.argv[child.argv.index("--alias") + 1]


def document_of(name, kind):
    """The content of a ``model.json`` of this kind for the model."""
    document = repository_document(name, projector=False)
    if kind == "not-json":
        return "{not json"
    if kind == "other-engine":
        document["engine"] = "vllm"
    elif kind == "other-name":
        document["model_name"] = name + "-renamed"
    elif kind == "sized":
        # About 1,536 MiB on the GPU and 4 GiB on the host.
        document["sizing"] = {
            "gpu_weights_bytes": 11, "kv_bytes_per_token": 1,
            "host_resident_small_bytes": 0}
    return document


def meminfo(available_bytes):
    """The two lines of ``/proc/meminfo`` the preflight reads."""
    return "MemTotal:       {0} kB\nMemAvailable:   {1} kB\n".format(
        128 * GIB // 1024, available_bytes // 1024)


# ---------------------------------------------------------------------------
# The transition table
# ---------------------------------------------------------------------------


class Reference:
    """The states the transition table gives after a sequence of events.

    A model's entry is ``(state, detail)``: the category token of a
    ``FAILED`` model, the progress phrase of a ``LOADING`` one. One worker
    runs the queued loads in order. It stops at a load whose engine is not
    healthy yet (``held``), and goes on when that engine becomes healthy,
    exits or is unloaded.
    """

    def __init__(self, staged):
        self.staged = dict(staged)          # name -> a document kind, or None
        self.marker = {name: False for name in NAMES}
        self.weights = {name: "present" for name in NAMES}
        self.source = "absent"
        self.preflight = "ok"
        self.tracked = {}
        self.queue = []
        self.held = None
        self.plans = {}
        #: Whether the repository a load was requested for carries sizing
        #: values: a load keeps the ``model.json`` of its request.
        self.sized = {}

    def expected(self, name):
        if name in self.tracked:
            return self.tracked[name]
        if self.staged[name] is None:
            return ("UNKNOWN", None)
        return ("UNLOADED", None) if self.marker[name] else ("STAGED", None)

    def state(self, name):
        return self.expected(name)[0]

    def running(self):
        """The models whose engine process is alive."""
        return sorted(name for name, (state, _) in self.tracked.items()
                      if state == "READY" or name == self.held)

    def load(self, name, plan):
        """A load request; returns the state it answers with."""
        if self.state(name) in ("LOADING", "READY"):
            return self.state(name)
        if self.staged[name] is None:
            self.tracked.pop(name, None)
            return "UNKNOWN"
        if self.staged[name] not in VALID:
            self.tracked[name] = ("FAILED", REPOSITORY_INVALID)
            return "FAILED"
        self.marker[name] = False
        self.tracked[name] = ("LOADING", PROGRESS_QUEUED)
        self.plans[name] = plan
        self.sized[name] = self.staged[name] == "sized"
        self.queue.append(name)
        self._work()
        return "LOADING"

    def _weights_arrive(self, name):
        """The weights step of a load: the file is verified in the store,
        or the source brings it there, where it stays."""
        if self.weights[name] in VERIFIABLE:
            return True
        if self.source in SERVING:
            self.weights[name] = "present"
            return True
        return False

    def _refused(self, name):
        """The preflight of a load. The memory is compared only for a
        repository with sizing values."""
        if self.preflight in MEMORY_SHORT:
            return self.sized[name]
        return self.preflight not in NO_REFUSAL

    def _work(self):
        while self.held is None and self.queue:
            name = self.queue.pop(0)
            plan = self.plans[name]
            if not self._weights_arrive(name):
                self.tracked[name] = ("FAILED", WEIGHTS_UNAVAILABLE)
            elif self._refused(name):
                self.tracked[name] = ("FAILED", PREFLIGHT_REFUSED)
            elif plan == "ready":
                self.tracked[name] = ("READY", None)
            elif plan == "hold":
                self.held = name
                self.tracked[name] = ("LOADING", PROGRESS_ENGINE)
            elif plan == "exit":
                self.tracked[name] = ("FAILED", ENGINE_START_FAILED)
            else:
                self.tracked[name] = ("FAILED", ENGINE_START_TIMEOUT)

    def release(self, name):
        """The engine of a load becomes healthy; False when no engine of
        this model is waiting for that."""
        if self.held != name:
            return False
        self.held = None
        self.tracked[name] = ("READY", None)
        self._work()
        return True

    def exit(self, name):
        """The model's engine process exits; False when it has none."""
        if self.held == name:
            self.held = None
            self.tracked[name] = ("FAILED", ENGINE_START_FAILED)
            self._work()
            return True
        if self.state(name) == "READY":
            self.tracked[name] = ("FAILED", ENGINE_EXITED)
            return True
        return False

    def unload(self, name):
        """An unload request; returns whether the model was tracked."""
        tracked = self.tracked.pop(name, None) is not None
        if name in self.queue:
            self.queue.remove(name)
        if self.held == name:
            self.held = None
        if self.staged[name] is not None:
            self.marker[name] = True
        self._work()
        return tracked

    def stage(self, name, kind):
        self.staged[name] = kind

    def unstage(self, name):
        self.staged[name] = None
        self.marker[name] = False


# ---------------------------------------------------------------------------
# The manager under test
# ---------------------------------------------------------------------------


class Device:
    """The real manager over a temporary directory, with a fake child per
    load and the step outcomes the sequence chose."""

    def __init__(self, root, staged):
        self.root = root
        self.model_dir = os.path.join(root, "model_repo")
        self.weights_dir = os.path.join(root, "weights")
        self.state_dir = os.path.join(root, "run")
        os.makedirs(self.model_dir)
        # An engine start makes no directory: on a device the repair of
        # the load has made the one the key file goes into.
        os.makedirs(self.state_dir)
        #: The owners the engine processes set: ``(uid, gid)`` of each
        #: call. No test can give a file to another user.
        self.fchown_calls = []
        self.preflight = "ok"
        self.source = "absent"
        self.busy = 0
        #: The source without a file, which records what it is asked for.
        self.weights_source = weights_source()
        self.plans = {}
        self.releases = {}
        self.popens = []
        for name in NAMES:
            write_weights(self.weights_dir, document_of(name, "valid"))
            if staged[name] is not None:
                self.stage(name, staged[name])
        # The host memory the preflight reads is this device's.
        self._meminfo_reader = host_memory._default_proc_meminfo_reader
        host_memory._default_proc_meminfo_reader = self._read_meminfo
        self.manager = LlamaCppRuntimeManager(
            model_dir=self.model_dir, weights_dir=self.weights_dir,
            list_gpus=self._list_gpus, config_reader=self._read_config,
            engine_factory=self._engine,
            ensure_files=bound_ensure_files(self._source), repair=no_repair,
            stop_grace_s=2.0)

    # --------------------------------------------- the manager's injections

    def _source(self, url, headers):
        """The in-process source of the weights step. Every request is for
        the one file of one of the three models."""
        assert url in [
            "https://huggingface.co/org/{0}/resolve/{1}/{0}.gguf".format(
                name, "a" * 40) for name in NAMES], url
        if self.source == "absent":
            return self.weights_source(url, headers)
        if self.source == "unreachable":
            raise ConnectionError("the network is unreachable")
        if self.source == "busy" and self.busy:
            self.busy -= 1
            return 429, {}, iter(())
        first = 0
        if "Range" in headers:
            first = int(re.fullmatch(
                "bytes=([0-9]+)-", headers["Range"]).group(1))
            return 206, {"Content-Range": "bytes {0}-{1}/{2}".format(
                first, len(CONTENT) - 1, len(CONTENT))}, iter(
                    [CONTENT[first:]])
        return 200, {}, iter([CONTENT])

    def _read_meminfo(self):
        if self.preflight == "host-unreadable":
            raise OSError("/proc/meminfo cannot be read")
        return meminfo(
            1 * GIB if self.preflight == "host-short" else 64 * GIB)

    def _list_gpus(self):
        if self.preflight == "gpus-unlistable":
            raise GpuListingError(
                "nvidia-smi could not be run: [Errno 2] No such file or "
                "directory: 'nvidia-smi'")
        return [BUSY_GPU if self.preflight == "gpu-short" else GPU]

    def _read_config(self):
        if self.preflight == "config-raises":
            raise RuntimeError("the IPC call failed")
        if self.preflight == "config-empty":
            return {}
        if self.preflight == "config-list":
            return ["StreamShadowName"]
        if self.preflight == "config-no-shadow":
            return {"TextGenerationGpus": ""}
        allow_list = {"malformed-allow-list": GPU_UUID + ",card-1",
                      "none-present": ABSENT_UUID}.get(self.preflight, "")
        return {"StreamShadowName": "camera-shadow",
                "TextGenerationGpus": allow_list}

    def _engine(self, spec, weights_dir, gpu_uuid, on_exit):
        name = spec.model_name
        plan = self.plans[name]
        released = self.releases[name]
        script, options = ChildScript(engine=False), {}
        if plan == "exit":
            script = ChildScript(
                engine=False, exit_code=3,
                output=["main: error: unable to load model"])
        elif plan == "timeout":
            # The clock gains five minutes at each reading: the start limit
            # of 900 s passes after a few polls.
            options = dict(clock=StepClock(300.0), start_timeout_s=900.0)

        def healthy(port):
            return plan == "ready" or (plan == "hold" and released.is_set())

        popen = FakePopen(default=script)
        self.popens.append(popen)
        return EngineProcess(
            spec, weights_dir, gpu_uuid, on_exit, popen=popen,
            health_probe=healthy,
            props_reader=lambda port, key: DEFAULT_PROPS,
            fchown=lambda descriptor, uid, gid: self.fchown_calls.append(
                (uid, gid)),
            lstat=root_owned_directory, environ={"PATH": "/usr/bin"},
            server_bin=SERVER_BIN, state_dir=self.state_dir,
            cuda_cache_dir=os.path.join(self.root, "cuda_cache"),
            port_range=PORT_RANGE, poll_interval_s=0.001, stop_grace_s=2.0,
            **options)

    # ------------------------------------------------------------- events

    def stage(self, name, kind):
        stage_repository(self.model_dir, self.weights_dir, name,
                         document=document_of(name, kind), weights=False)

    def unstage(self, name):
        shutil.rmtree(os.path.join(self.model_dir, name), ignore_errors=True)

    def set_weights(self, name, kind):
        """Put the model's file into the weights store as ``kind`` says,
        in place of whatever the store holds for it."""
        document = document_of(name, "valid")
        path = os.path.join(weights_directory(self.weights_dir, document),
                            name + ".gguf")
        marker, part = path + ".dda-verified.json", path + ".part"
        for leftover in (path, marker, part):
            if os.path.lexists(leftover):
                os.unlink(leftover)
        content = {"present": CONTENT, "stale-marker": CONTENT,
                   "short": CONTENT[:3],
                   "corrupt": b"\1" * len(CONTENT)}.get(kind)
        if content is not None:
            with open(path, "wb") as handle:
                handle.write(content)
        if kind == "partial":
            with open(part, "wb") as handle:
                handle.write(CONTENT[:4])
        if kind == "stale-marker":
            with open(marker, "w", encoding="utf-8") as handle:
                json.dump({"sha256": weights_sha256(len(CONTENT)),
                           "size": len(CONTENT),
                           "mtime_ns": os.stat(path).st_mtime_ns - 1},
                          handle)

    def set_source(self, kind):
        self.source = kind
        self.busy = 2 if kind == "busy" else 0

    def load(self, name, plan, queues):
        if queues:
            # The plan of the load this request queues. A request that
            # queues none must not change the plan of a load under way.
            self.plans[name] = plan
            self.releases[name] = threading.Event()
        return self.manager.request_load(name).state.value

    def children(self):
        """Every child that was started, in order."""
        return [child for popen in self.popens for child in popen.children]

    def child(self, name):
        """The child that was started last for the model."""
        return [child for child in self.children()
                if model_of(child) == name][-1]

    # ------------------------------------------------------- observations

    def observed(self):
        """Each model's state with its detail: the category token of a
        ``FAILED`` reason when it starts with exactly one, the progress
        phrase of a ``LOADING`` model."""
        result = {}
        for name in NAMES:
            status = self.manager.state(name)
            detail = status.reason
            if status.state is ModelState.FAILED:
                tokens = [token for token in FAILURE_CATEGORIES
                          if detail.startswith(token + " ")]
                rest = detail[len(tokens[0]) + 1:] if tokens else detail
                if len(tokens) == 1 and not rest.startswith(
                        FAILURE_CATEGORIES):
                    detail = tokens[0]
            result[name] = (status.state.value, detail)
        return result

    def running(self):
        """The models with a child that is alive, one entry per child."""
        return sorted(model_of(child) for child in self.children()
                      if child.returncode is None)

    def close(self):
        try:
            self.manager.shutdown()
            for popen in self.popens:
                popen.close()
        finally:
            host_memory._default_proc_meminfo_reader = self._meminfo_reader


# ---------------------------------------------------------------------------
# The property
# ---------------------------------------------------------------------------

plans = st.sampled_from(("ready", "hold") + PLANS)
documents = st.sampled_from(VALID + DOCUMENTS)
initially_staged = st.fixed_dictionaries({
    name: st.sampled_from(("valid", "valid", "sized", "not-json", None))
    for name in NAMES})


def events_after(reference):
    """The events that can follow the sequence so far: a load request, an
    unload request or a change for any model, and the release and the exit
    of the engines that run. The events that meet a model with a load
    under way or an engine come more often than chance brings them."""
    names = st.sampled_from(NAMES)
    choices = [
        st.tuples(st.just("load"), names, plans),
        st.tuples(st.just("load"), names, plans),
        st.tuples(st.just("load"), names, plans),
        st.tuples(st.just("unload"), names),
        st.tuples(st.just("stage"), names, documents),
        st.tuples(st.just("unstage"), names),
        st.tuples(st.just("weights"), names, st.sampled_from(
            ("present", "present") + WEIGHTS)),
        st.tuples(st.just("source"), st.sampled_from(
            ("absent",) + SOURCES)),
        st.tuples(st.just("preflight"), st.sampled_from(
            ("ok", "ok", "ok") + PREFLIGHTS)),
    ]
    if reference.held is not None:
        choices += [st.just(("release", reference.held))] * 3
    busy = reference.running() + reference.queue
    if busy:
        models = st.sampled_from(busy)
        choices += [
            st.tuples(st.just("load"), models, plans),
            st.tuples(st.just("load"), models, plans),
            st.tuples(st.just("stage"), models, documents),
            st.tuples(st.just("unload"), models),
        ]
    if reference.running():
        choices += [st.tuples(st.just("exit"), st.sampled_from(
            reference.running()))] * 2
    return st.one_of(choices)


def apply(event, device, reference):
    """Let ``event`` happen to the manager and to the reference. A load
    request must answer as the table says, and must leave a ``LOADING`` or
    ``READY`` model and every child as they are."""
    kind, name = event[0], event[1]
    manager = device.manager
    if kind == "load":
        untouched = reference.state(name) in ("LOADING", "READY")
        status, children = manager.state(name), device.children()
        queues = not untouched and reference.staged[name] in VALID
        answer = device.load(name, event[2], queues)
        assert answer == reference.load(name, event[2]), event
        if untouched:
            assert manager.state(name) == status
            assert device.children() == children
    elif kind == "unload":
        assert manager.unload(name) == reference.unload(name), event
    elif kind == "release":
        if reference.release(name):
            device.releases[name].set()
    elif kind == "exit":
        if reference.exit(name):
            device.child(name).exit(-11)
    elif kind == "stage":
        device.stage(name, event[2])
        reference.stage(name, event[2])
    elif kind == "unstage":
        device.unstage(name)
        reference.unstage(name)
    elif kind == "weights":
        device.set_weights(name, event[2])
        reference.weights[name] = event[2]
    elif kind == "source":
        device.set_source(name)
        reference.source = name
    else:
        device.preflight = reference.preflight = name


@settings(deadline=None)
@given(staged=initially_staged, data=st.data())
def test_every_model_follows_the_transition_table(staged, data):
    """**Feature: llamacpp-engine-support, Property 4: State machine and failure isolation**

    **Validates: Requirements 3.3, 3.4, 3.5, 3.6, 19.2**

    For any sequence of load requests, unload requests, step outcomes,
    child exits and changes of ``model.json`` over three models, with the
    outcomes of the weights step and of the preflight among them: after
    every event each model is in the state the transition table gives, so
    a failure changes only its own model's state; a load request answers
    with the state the table gives, and for a ``LOADING`` or ``READY``
    model it leaves the state and the child as they are whatever
    ``model.json`` holds; exactly the models that are ``READY`` or
    starting have a child that is alive; a ``FAILED`` reason starts with
    exactly one category token; the model list reports the same states;
    and every transition the manager logs is a row of the table, with a
    category token of that row. After the shutdown no child is alive, no
    unload is recorded, and every name reports from disk again. Every
    child was started as the engine's own user, with no supplementary
    group.
    """
    reference = Reference(staged)
    with tempfile.TemporaryDirectory() as root, \
            logged_transitions() as transitions:
        device = Device(root, staged)
        manager = device.manager
        try:
            for _ in range(data.draw(st.integers(0, 12), label="events")):
                event = data.draw(events_after(reference), label="event")
                apply(event, device, reference)

                expected = {name: reference.expected(name) for name in NAMES}
                wait_until(lambda: device.observed() == expected
                           and device.running() == reference.running())
                assert device.observed() == expected, event
                assert device.running() == reference.running(), event
                assert manager.list_models() == {
                    name: manager.state(name) for name in NAMES
                    if expected[name][0] != "UNKNOWN"}
                for name in reference.running():
                    assert device.child(name).signals == []
        finally:
            device.close()

        assert all(child.returncode is not None
                   for child in device.children())
        # Every engine ran as the engine's own user, which got the key
        # file of that start.
        for child in device.children():
            assert (child.kwargs["user"], child.kwargs["group"],
                    child.kwargs["extra_groups"]) == (
                        ENGINE_UID, ENGINE_GID, [])
        assert len(device.fchown_calls) >= len(device.children())
        assert set(device.fchown_calls) <= {(ENGINE_UID, ENGINE_GID)}
        for name in NAMES:
            reference.tracked.pop(name, None)
            assert (manager.state(name).state.value
                    == reference.expected(name)[0])

    for name, old, new, reason in transitions:
        assert name in NAMES and (old, new) in TABLE, (name, old, new)
        tokens = TABLE[(old, new)]
        assert (reason is None) == (not tokens), (name, old, new, reason)
        if tokens:
            assert reason.startswith(tuple(
                token + " " for token in tokens)), (name, old, new, reason)
