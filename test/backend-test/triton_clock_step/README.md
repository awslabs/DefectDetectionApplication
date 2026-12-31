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

`reload` is for an image with the fix. It runs five other scenarios, in three to six minutes, and ends with status 0 when the LocalServer backend loaded the model again by itself in each, and stopped doing so at its limit in the last (see "The reload" below).

An image without the fix does not show the fault in one way. After Triton has reported the stub, the two processes work on shared memory that the other has released, and what happens next differs from try to try: the process ends with a signal (6 or 11), or it hangs with the stub process busy, or it keeps failing its runs with `Failed to retrieve the response error` until the model is loaded again. `unfixed` counts each of these as the fault. A scenario that hangs is ended after `LIMIT_S` seconds (150 in `run-scenarios.sh`, times `STRETCH`, below), its container is removed, and its line reads `exit docker-137`.

An image of another architecture than the host runs where Docker can run it through qemu (binfmt_misc). `unfixed` was run that way with x86 images on an arm64 host, with `LIMIT_S=600`: a set took five minutes instead of one, and a run of the model 125 ms instead of 50. The fault showed as it does with the arm64 images of Triton 2.45.0: the process ended with signal 11 in `step-forward`, `stall` and `kill`. In `freeze`, which `unfixed` records and does not judge, every run completed.

`fixed` and `reload` need more time for such an image, and `STRETCH` gives it to them:

```bash
STRETCH=4 test/backend-test/triton_clock_step/run-scenarios.sh <image> fixed
STRETCH=4 test/backend-test/triton_clock_step/run-scenarios.sh <image> reload
```

`STRETCH=<n>` is a whole number from 1 on, and 1 unless it is set. It multiplies five numbers by n, and changes nothing of what a scenario has to show:

- the model's own time, 50 ms, in the scenarios that end a stub: `stall`, `kill` and the five of `reload`;
- the time for which a stub is stopped before it is continued, 2.5 s, in `stall`, `stall-reload` and `ensemble-stall-reload`;
- the runs of each of the four scenarios with one reload, 40, of which the last ten have to complete;
- the distance between the four kills of `ensemble-kill-limit`, 20 runs, from run 4 on, with ten runs behind the fourth kill;
- `LIMIT_S`, 150, unless it is set.

With `STRETCH=4` that is a model of 200 ms, a stub stopped for 10 s, 160 runs, kills in runs 4, 84, 164 and 244 of 254, and a time limit of 600 s. The script's first line then names the factor. `unfixed` takes no `STRETCH`: what an image without the fix shows in `stall` depends on when the stub continues.

Against the built x86 images of `amd64Nvidia` 1.0.20 and `amd64` 1.0.64 on an arm64 host, with `STRETCH=4`: `fixed` ended with status 0 in 4 of 4 passes and `reload` in 4 of 4, for each of the two. A pass of `fixed` took about 7 minutes there and a pass of `reload` about 17. What each of the numbers is for, as the same two images showed without it:

- **The runs and the kills.** Under emulation the model `slow` is `READY` again 9.4 to 14 s after the report and the ensemble 18.5 to 24 s, where they take 2 and 3 s natively. So without `STRETCH`, `reload` ends with status 1: its two scenarios with `slow` pass, and its three ensemble scenarios fail, because the ensemble is `READY` again only after the last of the 40 runs, and in `ensemble-kill-limit` the next kill falls into the load of the reload before it.
- **The time for which a stub is stopped.** The backend looks at a stub's health flag one second after the call began and, when the stub has neither answered nor set the flag, once more 0.7 s later; then it reports the stub. That is 1.7 s natively and took 1.9 to 2.4 s under emulation. A stub that set its flag between the beginning of the call and its stop passes that round and is reported a round later, which was seen after 2.9 to 3.1 s. Stopped for 2.5 s, it has continued by then, and the run completes: without `STRETCH`, `fixed` ended with status 1 that way in one of its first three passes, in `stall`.
- **The model's own time.** The stub is stopped or killed by a signal from a shell that the harness starts as the run begins. Natively the signal comes 13 ms later, into a run of 50 ms. Under emulation the shell takes 170 to 230 ms to start, and a run takes 125 to 240 ms. In 5 of 74 runs of `stall` by itself the signal came after run 4 had completed: the stub was stopped between two runs, the failures began one run later, and the scenario's line would have read `completed 11 failed 5`. With the model at 200 ms the signal came in time in each of 26 such runs. In a container that was held to four CPUs with four busy loops on them, it came in time in 16 of 16 runs with 200 ms and in 4 of 16 with 50 ms.

So with `STRETCH=4` the verdict held in every pass that was made, and it rests on a margin, not on a guarantee: on a host that is slower or busier than that one, a larger factor gives more of it.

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
| `stall-reload` | the stub is stopped for 2.5 s in run 4 of 40, two runs a second | run 4 fails and names the stub, the backend's log has `Triton model slow: the stub process of instance slow_0_0 was ended` and `Triton model slow is READY again ... after its stub was ended`, the last ten runs complete, and the process ends in order |
| `kill-reload` | the stub is killed in run 4 of 40 | as `stall-reload` |
| `ensemble-stall-reload` | the ensemble `model-a` is run, and the stub of its first step, `base_model-a`, is stopped for 2.5 s in run 4 of 40 | as `stall-reload`, and the backend's log names the ensemble as the model and the step's instance as the one whose stub was ended: `Triton model model-a: the stub process of instance base_model-a_0_0 was ended` |
| `ensemble-kill-reload` | the ensemble is run, and the stub of its second step, `marshal_model-a`, is killed in run 4 of 40 | the same, with `marshal_model-a_0_0` |
| `ensemble-kill-limit` | the ensemble is run, and the stub of its first step is killed four times in one process: in runs 4, 24, 44 and 64 of 74 | the backend's log numbers three reloads (`automatic reload 1 of at most 3 in an hour`, then `2` and `3`), each with its `READY again` line, and the run before the fourth kill completes; at the fourth kill the log has `The stub process of Triton model model-a was ended again ... is not loaded again by itself until one of those reloads is an hour old` once, no load follows, every run from run 64 on fails, and the process ends in order |

The run numbers of the table are those without `STRETCH`. How many runs fail in between depends on the Triton of the image. Triton 2.45.0 unloads the model within a second: three runs fail, and the model is `READY` again about two seconds after the report. Triton 2.63.0 does not finish the unload of a model whose stub was ended: the model stays `UNLOADING`. The backend goes on without that after five seconds, the load works all the same, eleven runs fail, and the model is `READY` again about six seconds after the report. The server of such an image then takes 30 s longer to shut down at the end of the scenario.

With the ensemble the backend unloads and loads all three models. Triton 2.45.0 then also unloads the step whose stub is alive, which takes a second more: five runs fail, and the ensemble is `READY` again about three seconds after the report. With Triton 2.63.0 the step whose stub was ended stays `UNLOADING`, the backend goes on without it after the same five seconds, and the numbers are those of `slow`.

`ensemble-kill-limit` is the one scenario in which a process loads a model again more than once. Each of its first three kills costs what one kill costs above, and the eleven runs from the fourth kill on fail with the refusal: 26 of the 74 runs fail with Triton 2.45.0, and 44 or 45 with Triton 2.63.0. The limit is three reloads of a model in an hour, and the scenario takes about a minute, so it does not show a fourth reload once the hour has passed; the unit tests do, with a clock of their own.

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

`PYTHON_BACKEND_DIR=<directory>` runs an image with another `libtriton_python.so` and `triton_python_backend_stub` than its own. `BACKEND_SRC=<directory>` gives a run with `AUTO_RELOAD=1` another LocalServer backend than the image's own. `MODEL=model-a` runs the ensemble instead of `slow`, and `STUB_OF=base_model-a` or `STUB_OF=marshal_model-a` names the step whose stub the run stops, kills or freezes.

## How it works

- `harness.py` hosts Triton in its own process through the EdgeML SDK, as the LocalServer backend does, and runs the model `models/slow`, which waits `SLOW_MS` milliseconds and doubles its input. Before each call it asks for the model's state and counts a model that is not `READY` as a failed run, as the backend's GStreamer element does.
- `models/model-a` is an ensemble in the form of a model component on a device: a first step `base_model-a`, which is the code of `slow`, and a second step `marshal_model-a`, which hands the result on. Each step is a Python backend model with a stub process of its own. An error of a step reaches the backend as `in ensemble 'model-a', ...` with the step's instance in it.
- With `AUTO_RELOAD=1` the harness creates the backend's `TritonEdgeClient` and adds the backend's trace listener, as `app.py` does, and prints the backend's log. The model repository is then a copy in the container, so that the model's lock file has a place beside it.
- `clockstep.c` is compiled in the container and preloaded. While it is armed, the process computes its deadlines from a wall clock that is behind by the size of the step, and `sem_timedwait` compares them with the true clock. That is what a wait sees whose deadline was computed before a forward step. After the first wait that was cut short the process reads the true time again.
- The stub is stopped, killed or continued with signals.

## What it does not show

- The emulation reaches the deadlines that are computed from `gettimeofday()` and waited for with `sem_timedwait()`, which are those of the Python backend. It does not step the clock of the machine, so it says nothing about other waits in the backend.
- It runs no GStreamer pipeline, no camera and no workflow. The check with a workflow under real clock steps is made on a device; the spec's `verification-notes.md` has it.
- Its ensemble has the form of a model component and not its content: two small Python models on the CPU, with no model file and no GPU runtime in a stub. A device shows the reload with a real model.
