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
"""Reproduction of the clock step crash of Triton's Python backend
(.kiro/specs/triton-python-stub-clock-step-crash). README.md says how to run
it; run-scenario.sh starts it in a container of a LocalServer backend image.

    python3 harness.py <model repository>

It hosts Triton in this process through the EdgeML SDK, as the LocalServer
backend does, loads the Python backend model `slow` and runs it RUNS times,
with GAP_S seconds between two runs. MODEL names another model of the
repository: `model-a`, an ensemble of the two Python backend models
`base_model-a` and `marshal_model-a`, as a model component on a device is.
STUB_OF then names the step whose stub process the run is about; without it
the first stub process is taken.

What it does to a run, by environment variable (each a comma-separated list
of run numbers):

  STEP_AT    the run is made while the deadlines that this process computes
             are too early by STEP_MS milliseconds (clockstep.c, preloaded;
             CLOCKSTEP_SO names the library). That is a step of the wall
             clock by STEP_MS during the model call: forward for a positive
             value, back for a negative one. No clock is changed.
  STALL_AT   the model's stub process is stopped (SIGSTOP) DELAY_MS after the
             run starts and continued (SIGCONT) HOLD_S seconds later: a stub
             that is alive and does not answer.
  KILL_AT    the stub process is killed (SIGKILL) DELAY_MS after the run
             starts: a stub that has ended.
  FREEZE_AT  the stub process and this process are both stopped DELAY_MS
             after the run starts and both continued HOLD_S seconds later,
             this process first unless FREEZE_STUB_FIRST=1: the machine was
             held up, and the stub is as healthy as before.
  RELOAD_AT  the model is unloaded and loaded again before the run.

AUTO_RELOAD=1 runs the model as the LocalServer backend does: through the
backend's own TritonEdgeClient, with the backend's trace listener. The backend
then loads the model again by itself after its stub was ended
(dda_triton/stub_reload.py), and its log lines are printed. The backend is
taken from BACKEND_DIR, the image's own in / unless set.

It prints one line per run. QUIET=1 leaves the lines of completed runs out.
At the end it prints the times of the completed runs. The SDK prints its
error lines, which carry Triton's error text. Numbers only: the model
doubles its input.

Exit status: 0 when the process ends in order, whatever the runs did. A
crash of Triton ends the process with a signal."""
import ctypes
import os
import subprocess
import sys
import time

import numpy as np
from panorama import mlops
from panorama import trace

MODEL = os.environ.get("MODEL", "slow")
STUB_OF = os.environ.get("STUB_OF", "")
STUB = "triton_python_backend_stub"


def log(msg):
    print("%10.3f %s" % (time.monotonic(), msg), flush=True)


def numbers(name):
    return set(int(x) for x in os.environ.get(name, "").split(",") if x)


def stub_pids(of=""):
    """The stub processes, or those of the model `of`: the command line of a
    stub holds the path of its model.py."""
    found = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % entry, "rb") as fh:
                argv = fh.read().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        # The stub comes first, or after an emulator when the image is of
        # another architecture than the host (binfmt_misc).
        if not any(os.path.basename(arg) == STUB for arg in argv[:3]):
            continue
        if of and not any("/%s/" % of in arg for arg in argv):
            continue
        found.append(int(entry))
    return sorted(found)


# The SDK's own console listener prints its trace lines. A listener written
# in Python would be called while the interpreter shuts down; with the
# backend's listener of AUTO_RELOAD the process therefore ends without that
# (the last lines of this file).
trace.add_console_trace_listener()
trace.set_trace_level(trace.TraceLevel.Warning)

shim = None
if os.environ.get("CLOCKSTEP_SO"):
    shim = ctypes.CDLL(os.environ["CLOCKSTEP_SO"])
    shim.clockstep_arm.argtypes = [ctypes.c_long]
    shim.clockstep_timeouts.restype = ctypes.c_long

backend_listener = None
if os.environ.get("AUTO_RELOAD", "0") == "1":
    # As app.py does: the process's one TritonEdgeClient, and the backend's
    # trace listener, which hands the error of a model call to the reloader.
    import logging
    import shutil
    import tempfile
    sys.path.insert(0, os.environ.get("BACKEND_DIR", "/"))
    logging.basicConfig(stream=sys.stdout, level=logging.INFO,
                        format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
    from dda_triton.triton_edge_client import TritonEdgeClient
    from utils.edgemlsdk_trace_listener import EdgeMLSdkLoggingTraceListener
    # The backend keeps a model's lock beside the model repository
    # (dda_triton/model_locks.py). The repository of the command line may be
    # mounted read-only, so the server gets a copy that can have a neighbour.
    repository = shutil.copytree(sys.argv[1], os.path.join(
        tempfile.mkdtemp(prefix="triton-clock-step-"), "triton_model_repo"))
    server = TritonEdgeClient(repository, "/opt/tritonserver").triton_instance
    backend_listener = EdgeMLSdkLoggingTraceListener()
    trace.add_trace_listener(backend_listener)
else:
    server = mlops.create_triton_inference_server(sys.argv[1], "/opt/tritonserver")


def wait_ready(seconds=60):
    status = None
    for _ in range(int(seconds * 4)):
        status = server.get_model_status(MODEL)
        if status == "READY":
            break
        time.sleep(0.25)
    return status


def one(i):
    started = time.monotonic()
    try:
        # What the backend's emltriton element does before every call: a
        # model that is not READY takes no request. The SDK reads the model's
        # inputs when it creates a request, and ends the process when the
        # model is unloaded or still loading.
        if server.get_model_status(MODEL) != "READY":
            return False, (time.monotonic() - started) * 1000.0
        request = mlops.create_triton_request(server, MODEL)
        tensor = request.get_input(request.get_input_tensor_index("INPUT0"))
        data = tensor.array()
        data[0, :] = float(i)
        t0 = time.monotonic()
        server.process_request(request)
        out = request.get_output(request.get_output_tensor_index("OUTPUT0")).array()
        return bool(np.all(out == 2.0 * i)), (time.monotonic() - t0) * 1000.0
    except Exception:  # noqa: BLE001 - every failure of a run is reported
        return False, (time.monotonic() - started) * 1000.0


def later(command):
    subprocess.Popen(["bash", "-c", command], stdin=subprocess.DEVNULL)


server.load_model(MODEL)
log("model %s, stub process %s" % (wait_ready(), stub_pids()))

total = int(os.environ.get("RUNS", "30"))
gap = float(os.environ.get("GAP_S", "0.2"))
quiet = os.environ.get("QUIET", "0") == "1"
step_at, stall_at, kill_at, freeze_at, reload_at = (
    numbers(n) for n in ("STEP_AT", "STALL_AT", "KILL_AT", "FREEZE_AT", "RELOAD_AT"))
step_ms = int(os.environ.get("STEP_MS", "1500"))
hold_s = float(os.environ.get("HOLD_S", "2.5"))
delay_s = float(os.environ.get("DELAY_MS", "10")) / 1000.0
stub_first = os.environ.get("FREEZE_STUB_FIRST", "0") == "1"
completed = failed = 0
last_failed = None
times = []
for i in range(1, total + 1):
    notes = []
    if i in reload_at:
        server.unload_model(MODEL)
        time.sleep(3)
        server.load_model(MODEL)
        log("model unloaded and loaded again: %s, stub process %s" % (wait_ready(), stub_pids()))
    pids = stub_pids(STUB_OF)
    whose = (" of " + STUB_OF) if STUB_OF else ""
    armed = shim is not None and i in step_at
    cut_short = shim.clockstep_timeouts() if armed else 0
    if i in stall_at and pids:
        notes.append("stub %d%s stopped for %.1f s" % (pids[0], whose, hold_s))
        later("sleep %f; kill -STOP %d; sleep %f; kill -CONT %d" % (delay_s, pids[0], hold_s, pids[0]))
    if i in kill_at and pids:
        notes.append("stub %d%s killed" % (pids[0], whose))
        later("sleep %f; kill -KILL %d" % (delay_s, pids[0]))
    if i in freeze_at and pids:
        me = os.getpid()
        order = (pids[0], me) if stub_first else (me, pids[0])
        notes.append("stub %d%s and this process stopped for %.1f s, %s continued first" % (
            pids[0], whose, hold_s, "the stub" if stub_first else "this process"))
        later("sleep %f; kill -STOP %d %d; sleep %f; kill -CONT %d; kill -CONT %d" % (
            delay_s, pids[0], me, hold_s, order[0], order[1]))
    if armed:
        shim.clockstep_arm(step_ms * 1000)
    ok, dt = one(i)
    if armed:
        shim.clockstep_arm(0)
        notes.append("wall clock step of %d ms, %d wait cut short" % (step_ms, shim.clockstep_timeouts() - cut_short))
    note = (" [" + "; ".join(notes) + "]") if notes else ""
    if ok:
        completed += 1
        times.append(dt)
        if not quiet or notes:
            log("run %d completed in %.0f ms%s" % (i, dt, note))
    else:
        failed += 1
        last_failed = i
        log("run %d FAILED after %.0f ms%s" % (i, dt, note))
    time.sleep(gap)
log("done: %d completed, %d failed of %d, last failed run: %s; stub process %s" % (
    completed, failed, total, last_failed if last_failed is not None else "none", stub_pids()))
if len(times) > 1:
    ordered = sorted(times[1:])  # the first run loads the model's code
    log("time of a completed run in ms: median %.3f, 95th percentile %.3f, maximum %.3f (%d runs)" % (
        ordered[len(ordered) // 2], ordered[int(len(ordered) * 0.95)], ordered[-1], len(ordered)))
# Unload the model and release the server while the interpreter is whole, so
# that the exit status says what the shutdown did.
server.unload_model(MODEL)
time.sleep(4)
log("model unloaded, stub process %s" % stub_pids())
if backend_listener is not None:
    TritonEdgeClient.get_instance().triton_instance = None
del server
mlops.release_triton_inference_servers()
log("server released")
if backend_listener is not None:
    # The SDK keeps the backend's listener, a Python object, and the SDK of a
    # Triton 2.63.0 image ends the process when the listener is removed. What
    # the exit status reports has run by now, so the process ends here,
    # before the interpreter is taken down under the listener.
    sys.stdout.flush()
    os._exit(0)
