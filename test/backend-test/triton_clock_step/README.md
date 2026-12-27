# Reproduction of the clock step crash of Triton's Python backend

A step of a device's wall clock during a model call took the LocalServer backend down: Triton reported the model's stub process as not healthy, the runs that followed failed, and seconds later the stub and the backend process crashed. The spec is [`.kiro/specs/triton-python-stub-clock-step-crash`](../../../.kiro/specs/triton-python-stub-clock-step-crash/bugfix.md).

The files here show the fault, and its absence, in a container of a LocalServer backend image. They need Docker and the image, and nothing else: no device, no GPU, no network, and no change of a clock.

They are not collected by pytest. The tests of the fix's place in the build are `test/backend-test/build_save_pkgs/test_triton_python_backend_clock_step_patch.py` (Triton 2.63.0) and `test_triton_python_backend_r2404_clock_step_patch.py` beside it (Triton 2.45.0). The unit tests of the backend's reload of a model are in `test/backend-test/dda_triton/test_stub_reload.py`.

## Run it

```bash
test/backend-test/triton_clock_step/run-scenarios.sh <image> fixed
test/backend-test/triton_clock_step/run-scenarios.sh <image> unfixed
test/backend-test/triton_clock_step/run-scenarios.sh <image> reload
```

`<image>` is the `flask-app` image of a LocalServer component, as the build tags it or as a registry holds it (`.../dda/flask-app:<variant>-<version>`). With `fixed` or `unfixed` the script runs eight scenarios, one after the other, in about three minutes, prints one line for each and ends with status 0 when the image shows what is expected of that kind:

- `fixed`: no scenario ends the process, and every run that should complete does.
- `unfixed`: the fault is reproduced. Use it to see that the reproduction works on an image without the fix.

`reload` is for an image with the fix. It runs two other scenarios, in one to two minutes, and ends with status 0 when the LocalServer backend loaded the model again by itself in both (see "The reload" below).

An image without the fix does not show the fault in one way. After Triton has reported the stub, the two processes work on shared memory that the other has released, and what happens next differs from try to try: the process ends with a signal (6 or 11), or it hangs with the stub process busy, or it keeps failing its runs with `Failed to retrieve the response error` until the model is loaded again. `unfixed` counts each of these as the fault. A scenario that hangs is ended after `LIMIT_S` seconds (150 in `run-scenarios.sh`), its container is removed, and its line reads `exit docker-137`.

| Scenario | What happens to a run | Image with the fix | Image without it (Triton 2.63.0) |
|---|---|---|---|
| `plain` | nothing | every run completes | every run completes |
| `step-forward` | the wall clock is set forward by 1.5 s during the model call | every run completes | the run fails with `Stub process '...' is not healthy`, the runs after it fail, and the process ends with a signal or hangs |
| `step-back` | the wall clock is set back by 1.5 s | every run completes | every run completes |
| `step-900ms` | the wall clock is set forward by 0.9 s, less than the backend's time limit of one second | every run completes | every run completes |
| `stall` | the stub is stopped for 2.5 s and continued: alive, no answer | the run fails after 1.7 s and names the stub, the stub is ended, later runs fail at once and say so, and the runs complete after the model is loaded again | the run fails; once the stub continues, the runs after it fail with `Failed to retrieve the response error`, and the process ends with a signal, hangs, or goes on failing until the model is loaded again, which leaves the old stub process behind |
| `kill` | the stub is killed | as `stall` | the run and every later run fail after one second each, until the model is loaded again |
| `freeze`, `freeze-stub-first` | the stub and the process that hosts Triton are stopped together for 2.5 s | every run completes | when the hosting process continues first: as `step-forward` |

The column without the fix is that of Triton 2.63.0 (the JetPack 7 and arm64 NVIDIA components). An image with Triton 2.45.0 (the JetPack 5, JetPack 6, amd64, amd64 NVIDIA and arm64 components) without its fix shows the fault at once and in more scenarios: its process ends with signal 11 in `step-forward`, `stall`, `kill` and `freeze`, in the run in which the stub is reported. `unfixed` takes that for the fault as well. With its fix such an image shows the column "Image with the fix". The error of a failed run is then worded `Failed to process the request(s) for model instance '...', message: Stub process '...' is not healthy.`

## The reload

With the fix a stub that is reported is ended, and Triton refuses every later request for that model. The LocalServer backend then unloads the model and loads it again by itself (`src/backend/dda_triton/stub_reload.py`). `reload` shows that with the backend's own code: the harness runs the model through the backend's `TritonEdgeClient` and with the backend's trace listener, and never loads the model again itself.

| Scenario | What happens to a run | What passes |
|---|---|---|
| `stall-reload` | the stub is stopped for 2.5 s in run 4 of 40, two runs a second | run 4 fails and names the stub, the backend's log has `Triton model slow is READY again ... after its stub was ended`, the last ten runs complete, and the process ends in order |
| `kill-reload` | the stub is killed in run 4 of 40 | as `stall-reload` |

How many runs fail in between depends on the Triton of the image. Triton 2.45.0 unloads the model within a second: three runs fail, and the model is `READY` again about two seconds after the report. Triton 2.63.0 does not finish the unload of a model whose stub was ended: the model stays `UNLOADING`. The backend goes on without that after five seconds, the load works all the same, eleven runs fail, and the model is `READY` again about six seconds after the report. The server of such an image then takes 30 s longer to shut down at the end of the scenario.

The backend is the image's own. `BACKEND_SRC=<directory>` takes it from a source tree instead, `src/backend` of a checkout, which is mounted read-only. An image whose own backend has no reload fails this kind without it.

## One scenario

```bash
test/backend-test/triton_clock_step/run-scenario.sh <image> <output file> RUNS=20 GAP_S=0.3 STEP_AT=5,10,15 STEP_MS=1500
```

The pairs after the output file are the variables of `harness.py`; its first lines list them. The output file ends with `exit=<status of the harness>`: 0 when the process ended in order, 134 or 139 when Triton ended it with a signal, and `docker-137` when the time limit ended a run that hung (`LIMIT_S` seconds, 300 unless set).

To compare run times, give the model no work and many runs:

```bash
test/backend-test/triton_clock_step/run-scenario.sh <image> <output file> RUNS=3000 GAP_S=0 SLOW_MS=0 QUIET=1
```

`PYTHON_BACKEND_DIR=<directory>` runs an image with another `libtriton_python.so` and `triton_python_backend_stub` than its own. `BACKEND_SRC=<directory>` gives a run with `AUTO_RELOAD=1` another LocalServer backend than the image's own.

## How it works

- `harness.py` hosts Triton in its own process through the EdgeML SDK, as the LocalServer backend does, and runs the model `models/slow`, which waits `SLOW_MS` milliseconds and doubles its input. Before each call it asks for the model's state and counts a model that is not `READY` as a failed run, as the backend's GStreamer element does.
- With `AUTO_RELOAD=1` the harness creates the backend's `TritonEdgeClient` and adds the backend's trace listener, as `app.py` does, and prints the backend's log. The model repository is then a copy in the container, so that the model's lock file has a place beside it.
- `clockstep.c` is compiled in the container and preloaded. While it is armed, the process computes its deadlines from a wall clock that is behind by the size of the step, and `sem_timedwait` compares them with the true clock. That is what a wait sees whose deadline was computed before a forward step. After the first wait that was cut short the process reads the true time again.
- The stub is stopped, killed or continued with signals.

## What it does not show

- The emulation reaches the deadlines that are computed from `gettimeofday()` and waited for with `sem_timedwait()`, which are those of the Python backend. It does not step the clock of the machine, so it says nothing about other waits in the backend.
- It runs no GStreamer pipeline, no camera and no workflow. The check with a workflow under real clock steps is made on a device; the spec's `verification-notes.md` has it.
- Its model is no ensemble. A model component on a device is an ensemble with two Python steps, each with a stub of its own, and the reload unloads and loads all three. The unit tests cover that with the error text of a device's log; a device shows it.
