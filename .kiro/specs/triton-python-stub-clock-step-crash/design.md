# Bugfix Design: a step of the wall clock during a model call

## Overview

Triton's Python backend measures its time limits for a model's stub process against the wall clock. A forward step of that clock during a model call ends the backend's wait at once. The backend then reports a stub that is working as not healthy, gives the request up, and later takes the stub's late answer for the answer to the next request. From there the two processes work on shared memory that the other has released, and both crash. This is read in the source of the Python backend that the image builds (`r25.11`), and it reproduces in a container of the LocalServer image without a change of any clock.

The fix is a patch of the Python backend, applied where the EdgeML SDK builder image builds Triton:

1. Every time limit of the backend's exchange with a stub runs on the monotonic clock. A step of the wall clock is no timeout any more.
2. Before a stub is reported as not healthy, the backend looks at its health flag once more, 0.7 s later.
3. A stub that is reported as not healthy during a request is ended before the request is given up, and every later request for that model instance is refused with an error that says so, until the model is loaded again. The two processes can no longer fall out of step.

The patch is in `src/edgemlsdk/Dockerfile.jp7`, which builds Triton 2.63.0 for `aws.edgeml.dda.LocalServer.arm64Nvidia` and `aws.edgeml.dda.LocalServer.arm64JP7`. The first change (pull request 287, merged on 2026-12-27) built and checked `arm64Nvidia`. It changed no file of the LocalServer backend (`src/backend`), no recipe and no Portal code.

Two things follow that change, by the owner's decisions of 2026-12-27:

- **The components with Triton 2.45.0** (`arm64JP5`, `arm64JP6`, `amd64`, `amd64Nvidia` and `arm64`) get a patch of their own, `src/edgemlsdk/patches/edgeml-triton-python-backend-r24.04-clock-step.diff`. Their Python backend (`r24.04`) has the same wait and the same report. What it does after a report is different: it starts the stub again in place, and that ends the process that hosts Triton at once, at every report ("Triton 2.45.0: the cause, read in the source"). The patch holds the three rules above and takes that restart out ("The fix for `r24.04`").
- **The LocalServer backend loads a model again by itself** after its stub was ended ("Loading a model again"). That is a change of `src/backend`, so every component gets it with its next build, the two with Triton 2.63.0 included.

No recipe and no Portal code changes.

## Owner Decisions

Given on 2026-12-26, for this change.

- **The device check and what the Reference_Device runs afterwards.** The check runs on the Reference_Device with a build of this branch. Afterwards the device is put back on the LocalServer version it ran before. That version was built from a branch that is not on `main` and has no fix. So the device's time service stays switched off, as the owner left it on 2026-12-25.
- **Which components take the fix.** The patch goes into the build file that `arm64Nvidia` and `arm64JP7` share. Only `arm64Nvidia` is built and checked on a device in this change. `arm64JP7` takes the fix at its next build and is not checked on a JetPack 7 device until then. This is an exception to `.kiro/steering/builds.md` ("test on every arch the change touches"), and the owner agreed to it.
- **The time service.** "If the fix hold, you can restore previous services": once a device runs a build with the fix and the check has passed on it, its time service may be switched on again. The Reference_Device does not end this change on such a build.

Given on 2026-12-27, for the work that follows the first change.

- **The components with Triton 2.45.0** get their own patch, builds and device checks, and the check of `arm64JP7` on a JetPack 7 device is part of that work (tasks 8.1 and 8.2).
- **The reload.** The LocalServer loads a model again by itself after its stub was ended (task 8.3).
- **Builds and devices.** Which component is built where, which device stands for it, what is deployed to it, how the clock steps and the ended stub are produced on it and undone, and what it runs afterwards is put to the owner before the first build and before anything is changed on a device (task 12). The owner's word is added here when it is given.

Given on 2026-12-29, 2026-12-30 and 2026-12-31, for the builds and the devices of that work (task 12). The owner was shown, for each component, the build, the device by its kind, what it ran, what would be deployed to it, how the clock steps and the ended stub would be produced on it and undone, and what it would run afterwards, and took every option that was recommended. Three more questions came up during the work and were put to the owner before anything was done; they are marked with their date.

- **The sign-in to the lab's Portal.** A temporary Portal user around each build and each device visit, with the least role that the Portal lets do it, deleted right after, with a timer that deletes it if the run stops.
- **`amd64Nvidia`:** built, and checked on the lab's Dell workstation with NVIDIA GPUs. First in the order: the other builds followed only because this check passed.
- **`arm64JP6`:** built, and checked on the lab's Jetson AGX Orin (JetPack 6).
- **`arm64JP7`:** built from this branch, so that the build has the reload, and to be checked on the lab's Jetson AGX Thor (JetPack 7). Task 8.5 stays open and is named in the pull request.
- **`arm64JP5`:** built, and run in a container. No device: the lab's JetPack 5 unit has not reported since 2026-11-16.
- **`amd64`:** built, and run in a container. No device: the Dell runs `amd64Nvidia`, and switching it to `amd64` with other models for a check was not taken.
- **`arm64`:** not built. No Portal has a build target for it.
- **What a device runs afterwards.** Each device goes back to the LocalServer version it ran when its check began, with its models and workflows as they were and its time keeping as it was found, whatever the check's result. So no device stays on a build of this change, and the rule of "Rollout" for a device with Triton 2.45.0 was not needed.
- **The clock steps and the ended stub** as "Testing" has them: root on the device's host sets the wall clock forward and back in pairs that sum to zero, with the time service stopped for that time and a guard on the device that puts everything back; the stub of the check workflow's model gets `SIGSTOP` for 2.5 s and, in a second pass, `SIGKILL`.
- **The check workflow.** One workflow of this change's own: the static image camera with a pinned picture and one model the device has. The owner's workflows on a device are not started, changed or removed.
- **On the Dell (2026-12-30)** the check workflow was made and deleted through the LocalServer API on the device, with the Dell's own model: the Portal cannot package a workflow with that model for the Dell's architecture, because its registry has the model for no x86-64 target with CUDA. The built LocalServer and the return went through the Portal.
- **The Thor (2026-12-30 and 2026-12-31).** The model for its check did not start on it: a model component's Startup script needs `google.protobuf` in the system `python3` of the device's host, and the Thor, set up before `station_install/setup_station.sh` installed that package on such a host, lacks it. The owner decided that nothing is installed on the Thor in this work and that it gets no second visit: **the check of `arm64JP7` on a JetPack 7 device stays open** (tasks 8.1 and 14.3). The Thor was put back as found.
- **On the Orin (2026-12-31)** the check workflow was made and deleted through the LocalServer API as well. A workflow that the Portal deploys is staged by its component into a folder on the device that nothing removes when the component is removed, so such a workflow would have stayed registered on the Orin. So no device check of this work takes the workflow engine's path under clock steps (task 8.7); the model call into Triton and the reload are the same on both paths.
- **Not part of the word:** the merge of the pull request, a Portal deploy, anything on the Reference_Device, and a device left on a build of this change.

## The cause, read in the source

Sources: `python_backend` at `r25.11`, commit `b3ff519983bc5a74b467704d262e720b0cc0c266` of 2025-11-12, which is what `build.py` of server `v2.63.0` clones for `--backend python` (its container version is 25.11); Boost.Interprocess 1.80.0, the version that the Python backend's `CMakeLists.txt` downloads. Line numbers are those of that commit.

1. **The wait takes a wall clock deadline.** `MessageQueue::Pop(duration, success)` (`src/message_queue.h`, line 216) computes `boost::get_system_time() + duration` and hands it to `interprocess_semaphore::timed_wait`. On Linux, Boost 1.80 makes that a `sem_timedwait` (`sync/posix/semaphore_wrapper.hpp`), which takes an absolute time of the wall clock. `Push(message, duration, success)` (line 139) is built the same way, and so are the timed locks of the queue's mutex and of the health mutex, which end in `pthread_mutex_timedlock`.
2. **The health check.** `StubLauncher::ReceiveMessageFromStub` (`src/stub_launcher.cc`, line 834) clears the flag `stub_health` in shared memory, calls `Pop` with a limit of 1000 ms, and reads the flag. The stub sets the flag every 300 ms (`src/pb_stub.cc`, lines 2061 to 2063). No message and a flag that is still cleared give `Stub process '<name>' is not healthy.`
3. **The step.** When the wall clock is set forward past the deadline, `sem_timedwait` ends at once. The deadline is one second ahead when the wait starts. So a forward step of one second or more always ends the wait, and a smaller step ends it when the wait has already lasted for the rest of the second. The flag was cleared when the wait started, a few milliseconds before, so the stub has usually not set it again: the stub is reported although it is working. A step back only makes a wait longer.
4. **What follows.** `ModelInstanceState::ProcessRequests` (`src/python_be.cc`, line 1332) returns the error (line 1382). On its way out it pushes the message that lets the stub release its objects (line 1373) and releases the request's blocks in the shared memory pool. The stub is alive. It finishes the request and pushes its answer. The next request takes that answer for its own. From then on each process works on blocks that the other has released: `Failed to retrieve the response error.` (`src/infer_response.cc`, line 165), then a `std::length_error` under `CorrelationId::LoadFromSharedMemory` in the stub and a broken free-block tree under `PbTensor::SaveToSharedMemory` in the process that hosts Triton. Those are the two stacks of the crash dumps.
5. **Nothing recovers.** `TRITONBACKEND_ModelInstanceExecute` (line 2321) answers the request with the error and does nothing else. The restart of an unhealthy stub that `r24.04` had is gone; a comment is left (line 2333).
6. **Upstream.** `ReceiveMessageFromStub` and the timed `Pop` are the same in `r26.12` (`965130d`, 2026-12-11) and on `main`. The backend has no setting for this limit: `stub-timeout-seconds` is the time allowed for the connection to a stub that starts.

This agrees with the measurements of `bugfix.md`: steps of 1415 and 1232 ms hit waits that had lasted at most 181 and 37 ms.

What it settles of "Not known" in `bugfix.md`:

- **How large a step has to be.** One second, less the time the wait has already lasted. In the reproduction a model call of 50 ms survived a step of 0.9 s and did not survive a step of 1.0 s.
- **A step back** does not cause the fault.
- **A triggered run** makes the same call and can be hit in the same way.
- **The other LocalServer variants:** see "Variants".

## The reproduction

`test/backend-test/triton_clock_step/` reproduces the fault in a container of a LocalServer backend image. It needs Docker and the image. It needs no device and no GPU, and it changes no clock.

- `harness.py` hosts Triton in its own process through the EdgeML SDK, as the LocalServer backend does, and runs a Python backend model that waits 50 ms and doubles its input.
- `clockstep.c` is preloaded. While it is armed, the process computes its deadlines from a wall clock that is behind by the size of the step, and `sem_timedwait` compares them with the true clock. That is the deadline of a wait during which the clock is set forward. After the first wait that was cut short, the process reads the true time again.
- `run-scenarios.sh <image> fixed|unfixed` runs eight scenarios and compares each with what an image with or without the fix shows.

What an image without the fix shows (the `flask-app` image of `aws.edgeml.dda.LocalServer.arm64Nvidia` 1.0.1 of the non-production Portal's account; its `libtriton_python.so` and `triton_python_backend_stub` have the checksums of the files in the backend container of the Reference_Device, read on 2026-12-26):

| Scenario | Result |
|---|---|
| No step | every run completes |
| Forward step of 1.5 s during a run | the run fails with `Stub process 'slow_0_0' is not healthy.`, the next three runs fail with `Failed to retrieve the response error.`, and the process ends with signal 6 (`boost::interprocess::lock_exception`) |
| Forward step of 1.0 s | the run fails with the same report, the next run fails, the stub ends with a `std::length_error` and the process with signal 11 |
| Forward step of 0.9 s, step back of 1.5 s | every run completes |
| The stub stopped for 2.5 s and continued | the run and the next two fail, then the stub ends with a `std::length_error` and the process with signal 11 |
| The stub killed | the run and every later run fail after one second each, until the model is loaded again |
| The stub and the hosting process stopped together for 2.5 s, the hosting process continued first | as with the forward step of 1.5 s |

The report, the error of the runs that follow, the `std::length_error` of the stub and signal 11 of the hosting process are what the Reference_Device logged at its two crashes.

What follows the report differs from try to try, because from then on each process reads memory that the other has released. On 2026-12-26 the same image was run again, first with the reproduction's scripts as they were first committed and then with the corrected ones:

- **The forward step of 1.5 s, 12 tries.** The run with the step failed in each. The process then ended with signal 6 six times and with signal 11 five times, after one to four failed runs. Once it did not end: the hosting process hung and the stub process ran at full load until the run was ended by hand. The time limit of the script as first committed did not end it.
- **The stopped stub, 11 tries.** The process ended with signal 11 ten times. Once neither process ended: the runs failed with `Failed to retrieve the response error.` until the model was loaded again, and the old stub process stayed behind beside the new one.

`run-scenarios.sh <image> unfixed` counts each of these outcomes as the fault, and its time limit ends a scenario that hangs. The built image showed one outcome in every try (`verification-notes.md`).

Since 2026-12-27 the scripts have a third kind, `run-scenarios.sh <image> reload`, for the backend's reload of a model ("Loading a model again"), and `harness.py` asks for the model's state before each call, as the backend's GStreamer element does. Three of the five scenarios of `reload` run an ensemble of two Python backend models, `models/model-a`, which is the form of a model component on a device. What `fixed` and `unfixed` ask of the eight scenarios did not change.

## The fix

The patch for Triton 2.63.0 is `src/edgemlsdk/patches/edgeml-triton-python-backend-r25.11.diff`. It changes three files of `python_backend`. The patch for Triton 2.45.0 holds the same three rules ("The fix for `r24.04`").

### 1. Time limits on the monotonic clock

`src/message_queue.h` gets three helpers:

- `SteadyDeadline(duration_ms)`: the point of `std::chrono::steady_clock` that lies that far ahead.
- `RunUntilSteadyDeadline(deadline, timed_op)`: runs a timed wait or a timed lock of Boost until it succeeds or the monotonic clock reaches the deadline. Each attempt gets the wall clock time "now plus what is left". An attempt that ends before the deadline is repeated.
- `TimedLockOnSteadyClock(lock, duration_ms)`: the same for a `scoped_lock` of an `interprocess_mutex`.

They replace every deadline that was "wall clock now plus limit": the semaphore wait and the mutex lock of the timed `Push` and `Pop`, both locks of the health mutex in `StubLauncher::ReceiveMessageFromStub`, and those of `ModelInstanceState::IsStubProcessAlive` and `ModelInstanceState::SendMessageToStub`. After the patch the helper holds the only read of the wall clock that the three files make for a deadline. The stub is built from the same header, so its own timed `Push` and `Pop` change with it.

A forward step now costs one attempt that ends early and is repeated. A step back makes the attempt that is waiting last longer by the size of the step, as it does today; it only matters for a stub that does not answer.

### 2. One more look before a stub is reported

`ReceiveMessageFromStub` reads the health flag a second time, `kStubHealthGraceMs` (700 ms) after the first, before it returns `is not healthy`. When the process that hosts Triton was held up together with the stub (the machine stalled, both were stopped), the time limit has passed for both at once, and the stub has not had the time yet to set its flag. Without this look a healthy stub was reported in that case, in 3 of 5 tries when the hosting process continued first. With rule 3 it would then be ended.

The cost: a stub that has ended, or that does not run, is reported 0.7 s later than before, after 1.7 s instead of 1 s for a request.

### 3. A stub that is reported as not healthy is ended

- `ModelInstanceState::ProcessRequests` calls `Stub()->KillStubProcess()` when `ReceiveMessageFromStub` returns an error, before it returns and releases the request's shared memory. `SendMessageAndReceiveResponse` does the same.
- `ProcessRequests` refuses a request up front when the stub has been ended (`!Stub()->StubActive()`), before it writes anything for the stub: `Stub process '<name>' is not healthy. It was ended when it stopped answering; the model has to be loaded again.`
- `StubLauncher::KillStubProcess` does nothing when the stub has been ended already. At the model's unload it is called a second time, and `kill(0, ...)` would signal the process group of the server itself.
- `StubLauncher::UpdateHealth` does not ask an ended stub for its health again.

Loading the model again starts a new stub. The LocalServer backend does that by itself ("Loading a model again"); stopping and starting the model on the device, or a restart of the backend, does it as well.

### What holds which requirement

| Requirement | Held by |
|---|---|
| 2.1 Both processes keep running on a clock step, no restart | Rule 1: a step no longer ends a wait, so no stub is reported |
| 2.2 The run completes, or fails alone with the cause named, and the next runs complete | Rule 1: the run completes with the model's result |
| 2.3 No use of a reported stub's shared memory that crashes a process | Rule 3: the stub is ended before the request is given up and no later request reaches it. Rule 2 keeps a healthy stub from being reported |
| 3.1 Same results in the same time without a step | The waits are the same calls with the same limits. Measured: see below |
| 3.2 A stub that has ended or does not answer is reported and the run fails | The report and its text are unchanged. It comes 0.7 s later. Later runs fail at once and say that the model has to be loaded again |
| 3.3 Docker restarts a backend that ends, and a continuous workflow resumes | Not touched |

### What was measured with the patched library

The patched `libtriton_python.so` and `triton_python_backend_stub` were built in a container of the image named above, with the CMake arguments that `build.py` generates, and run in that image in place of its own files. The outputs are in `.agents/tasks/triton-python-stub-clock-step-crash/repro-out/`.

| Scenario | Result with the patch |
|---|---|
| Forward step of 1.5 s, in 3 of 20 runs | 20 runs complete; in each of the three, one wait was cut short and repeated |
| Forward steps of 1.0 s and of 0.9 s, step back of 1.5 s | every run completes |
| 3000 runs of a 5 ms model, every seventh with a forward step of 1.5 s (428 steps) | 3000 complete, none fails |
| A model call of 2.5 s with a forward step | completes |
| The stub stopped for 2.5 s | the run fails after 1.7 s with the unchanged report, the stub is ended, the runs after it fail at once with the new text, and after the model is loaded again every run completes |
| The stub killed | the same |
| The stub and the hosting process stopped together, in either order of continuing, four times each | every run completes |
| Time of a run, model that answers at once, 3000 runs, twice | median 0.344 and 0.338 ms; without the patch 0.343 and 0.349 ms |
| Time of a run, 40 ms model, 400 runs | median 40.426 ms; without the patch 40.424 ms |

## Triton 2.45.0: the cause, read in the source

Sources: `python_backend` at `r24.04`, commit `c848884d24e71b20a1636e7e63435ca8daba097b` of 2024-04-16, with `src/edgemlsdk/patches/edgeml-triton-python-backend.diff` applied, which is what `src/edgemlsdk/Dockerfile`, `Dockerfile.jp5` and `Dockerfile.jp6` build for server `v2.45.0`; Boost.Interprocess 1.79.0, the version that this branch's `CMakeLists.txt` downloads (line 116). Line numbers are those of that tree. The SDK builder image of a JetPack 6 build of 2026-12-05 holds this tree with its build directory, and the backend image of the same build holds the two files that it built.

1. **The same wait.** `MessageQueue::Pop(duration, success)` (`src/message_queue.h`, line 181) computes `boost::get_system_time() + duration` (lines 184 and 185), and Boost 1.79 hands it to `sem_timedwait` (`sync/posix/semaphore_wrapper.hpp`, line 227). The timed `Push` (line 119) and the timed locks of the queue's mutex (lines 138 to 140 and 201 to 203; `pthread_mutex_timedlock` in `sync/posix/mutex.hpp`, line 151) are built the same way. The three source files that the patch changes hold eight reads of the wall clock for a deadline, as in `r25.11`.
2. **The same health check.** `StubLauncher::ReceiveMessageFromStub` (`src/stub_launcher.cc`, line 763) clears `stub_health` (line 778), calls `Pop` with 1000 ms for a request (line 787), reads the flag (line 796) and reports `Stub process '<name>' is not healthy.` (lines 804 to 809). The stub sets the flag every 300 ms (`src/pb_stub.cc`, lines 2107 to 2109). So a forward step of a second or more ends the wait at once and a working stub is reported, as in `r25.11`.
3. **Every report asks for a restart.** `ModelInstanceState::SendMessageAndReceiveResponse` (`src/python_be.cc`, line 157) answers the requests with the error and sets `restart = true` (lines 165 and 175) for any error of `SendMessageToStub` or `ReceiveMessageFromStub`. The loop of `ProcessRequests` that waits while a model calls other models does the same (lines 1505 to 1510). So the false report of a clock step, a stub that is stopped and a stub that has ended take one path.
4. **The restart replaces the shared memory pool under the requests of the call.** `TRITONBACKEND_ModelInstanceExecute` (line 2436) owns the `InferRequest` objects of the call (`infer_requests`, line 2451), whose data lies in the shared memory pool of the model instance. On `restart` it ends the stub (line 2461) and calls `Stub()->Setup()` (line 2462) and `Stub()->Launch()` (line 2467). `Setup()` destroys the pool and creates a new one (`src/stub_launcher.cc`, lines 132 to 138), and with the old `SharedMemoryManager` go all mappings of the old region (`src/shm_manager.h`, lines 197 and 198). Then lines 2473 to 2475 call `SetReleaseFlags` on each request, which writes into the old pool through a raw pointer (`src/infer_request.cc`, lines 185 to 190). That address is no longer mapped: signal 11.
5. **Past that write it would not hold either.** Lines 2524 to 2526 read the flags through the same pointers, and when the requests are destroyed, the deleter of each block calls into the manager that is gone (`src/shm_manager.h`, lines 208 to 233).
6. **A decoupled model** takes another path, `ProcessRequestsDecoupled` (line 1309). It pushes the request and waits on a condition variable without a time limit (lines 1355 to 1359), so it has no health check and a clock step does not reach it. The model configurations that the LocalServer writes are not decoupled.

So a Triton 2.45.0 image ends the process that hosts Triton at every report: in the run in which the stub is reported, where `r25.11` took seconds, and also when a stub really stalls or ends. Docker starts the container again. Such an image does not report a stub that has ended and fail the run (3.2 of `bugfix.md`): it ends.

What a container shows (the `flask-app` image of a JetPack 6 build of 2026-12-05; its `libtriton_python.so` and `triton_python_backend_stub` are the files of that build's SDK builder image), on 2026-12-26 and again on 2026-12-27:

| Scenario | Result |
|---|---|
| No step, forward step of 0.9 s, step back of 1.5 s | every run completes |
| Forward step of 1.5 s during a run | the process ends with signal 11 in that run; the stack, read on 2026-12-26, is `InferRequest::SetReleaseFlags` under `TRITONBACKEND_ModelInstanceExecute` |
| The stub stopped for 2.5 s and continued | the process ends with signal 11 in that run |
| The stub killed | the same |
| The stub and the hosting process stopped together, the hosting process continued first | the same |
| The same, the stub continued first | every run completes |

Four more images without the patch were on the host of the reproduction. `run-scenarios.sh <image> unfixed` ended with status 0 against each of them on 2026-12-27, which means that the fault is reproduced there:

| Image | Where it ran | `step-forward`, `stall` and `kill` | `freeze` |
|---|---|---|---|
| The `flask-app` image of `arm64JP5` 1.0.56 (2026-10-16) | on the arm64 host, twice | the process ends with signal 11 in the run in which the stub is reported | the same |
| The `flask-app` image of `arm64` 1.1.0 (2026-09-25, built before the backport) | on the arm64 host, twice | the same | the same |
| The `flask-app` image of `amd64Nvidia` 1.0.2 (2026-10-18) | under emulation on the arm64 host (qemu through binfmt_misc), twice | the same | every run completes |
| The `flask-app` image of `amd64` 1.0.52 (2026-10-16) | under emulation, once | the same | every run completes |

In each of the four, `plain`, `step-back`, `step-900ms` and `freeze-stub-first` completed every run. Under emulation a set took five minutes instead of one, and a run of the model about 125 ms instead of 50. `freeze` is recorded and not judged for an image without the fix: what it shows depends on which of the two processes gets ahead after both were stopped, and under emulation the stub was not reported there.

## The fix for `r24.04`

The patch is `src/edgemlsdk/patches/edgeml-triton-python-backend-r24.04-clock-step.diff`. It changes `src/message_queue.h`, `src/python_be.cc` and `src/stub_launcher.cc`, and it is written on top of the backport that these builds already apply (`edgeml-triton-python-backend.diff`, spec `triton-model-cleanup-wedge`): without the backport it does not apply.

- **Rule 1, as in `r25.11`.** `SteadyDeadline`, `RunUntilSteadyDeadline` and `TimedLockOnSteadyClock` in `message_queue.h`, with the same text. The timed `Push` and `Pop`, both locks of the health mutex in `ReceiveMessageFromStub`, `IsStubProcessAlive` and `SendMessageToStub` use them. Eight reads of the wall clock for a deadline go, and the helper's one is left.
- **Rule 2, as in `r25.11`.** `kStubHealthGraceMs` (700 ms) and the second look at the health flag in `ReceiveMessageFromStub`. The backport made the time limit of that function a parameter, so the second look also applies to the wait for a stub's first message and for the answer to its initialization: a stub that never starts is reported after 10.7 s instead of 10 s, and a stub that stops answering while it initializes its model is reported 0.7 s later as well.
- **Rule 3, in the places `r24.04` has for it.** `SendMessageAndReceiveResponse` (twice) and the loop of `ProcessRequests` that waits while a model calls other models call `Stub()->KillStubProcess()` where they set `restart`, before the error is answered and the request's shared memory is released. `KillStubProcess` does nothing for a stub that has been ended: with the restart gone, `TRITONBACKEND_ModelInstanceExecute` and the model's unload call it with `stub_pid_ == 0`, and `kill(0, ...)` would signal the process group of the server itself. `UpdateHealth` does not take the health mutex of an ended stub.
- **The refusal.** `ProcessRequests` refuses a request for an ended stub before `SaveRequestsToSharedMemory`, so before anything is written for the stub, with the text of the `r25.11` patch. The check that `r24.04` had further down, with the text `The stub process has exited unexpectedly.`, goes. `r24.04` wraps every such error, so a run reads `Failed to process the request(s) for model instance '<name>', message: Stub process '<name>' is not healthy. It was ended when it stopped answering; the model has to be loaded again.`
- **No restart in place.** In `TRITONBACKEND_ModelInstanceExecute` the block for `restart` keeps `KillStubProcess()`, which does nothing by then, and the reset of the release flags, which is safe now because the pool stays. `TerminateMonitor()`, `Setup()`, `StartMonitor()` and `Launch()` go. The thread that reads the stub's messages stays until the instance is finalized, as in `r25.11`. A new stub comes with the next load of the model.

| Requirement | Held by, in a Triton 2.45.0 image |
|---|---|
| 2.1 Both processes keep running on a clock step, no restart | Rule 1: a step no longer ends a wait, so no stub is reported |
| 2.2 The run completes, or fails alone with the cause named, and the next runs complete | Rule 1: the run completes with the model's result |
| 2.3 No use of a reported stub's shared memory that crashes a process | Rule 3 and the restart that is taken out: the stub is ended, the pool is not replaced, and no later request reaches the stub. Rule 2 keeps a healthy stub from being reported |
| 3.1 Same results in the same time without a step | The waits are the same calls with the same limits. Measured: see below |
| 3.2 A stub that has ended or does not answer is reported and the run fails | It is now: the run fails 1.7 s after the stub stopped answering and names the stub, and later runs fail at once with the refusal. Before, the process ended |
| 3.3 Docker restarts a backend that ends, and a continuous workflow resumes | Not touched |

### What was measured with the patched library

The patched `libtriton_python.so` and `triton_python_backend_stub` were built on 2026-12-27 in a container of the SDK builder image named above, from its own build directory, without network access, in under half a minute and without a compiler warning. They were run in the backend image of the same build in place of its own files. The built library holds `It was ended when it stopped answering` once, and neither `it will be restarted` nor `The stub process has exited unexpectedly`. No component was built and no image was made. The outputs are in `.agents/tasks/triton-clock-step-variants-and-reload/logs/repro/`.

| Scenario | The image's own files | With the patched files |
|---|---|---|
| `plain` | 6 runs complete | 6 complete |
| `step-forward`: 1.5 s forward in 3 of 20 runs | 4 complete, then signal 11 | 20 complete; in each of the three, one wait was cut short and repeated |
| `step-back`, `step-900ms` | 12 complete | 12 complete |
| `stall`: the stub stopped for 2.5 s in run 4 | 3 complete, then signal 11 | run 4 fails after 1.7 s with the report, runs 5 to 9 fail at once with the refusal, runs 10 to 16 complete after the model is loaded again |
| `kill`: the stub killed in run 4 | 3 complete, then signal 11 | run 4 fails after 1.7 s, runs 5 to 8 fail at once, runs 9 to 14 complete after the model is loaded again |
| `freeze`: both processes stopped together four times, the hosting process continued first | 2 complete, then signal 11 | 14 complete |
| `freeze-stub-first` | 14 complete | 14 complete |
| Time of a run, model that answers at once, 3000 runs, twice | median 0.340 and 0.342 ms | 0.343 and 0.350 ms |
| Time of a run, 40 ms model, 400 runs | median 40.419 ms | 40.416 ms |

`run-scenarios.sh <image> fixed` with the patched files ended with status 0 in each of six passes, with the same line for every scenario, and `run-scenarios.sh <image> unfixed` with the image's own files ended with status 0, which means that the fault is reproduced.

The same two files were run in the image of `arm64` 1.1.0 in place of its own, which were built before the backport: `run-scenarios.sh <image> fixed` ended with status 0 in two passes, with the lines of the JetPack 6 image. They do not load in the image of `arm64JP5` 1.0.56: they are linked against a C library of 2.34, and that image has 2.31. No patched files exist for x86. So for `arm64JP5`, `amd64` and `amd64Nvidia` the fix is not shown before a build. For all five components a build shows what `Dockerfile.jp5`, `Dockerfile.jp6` and `Dockerfile` make of the patched source with their own compilers: the patched files of every run so far were compiled once, in the SDK builder image of the JetPack 6 build.

The patch was also applied to a new clone of `r24.04` from GitHub, which was at `c848884` on 2026-12-27: it fails `git apply --check` on the clone as it is, and applies after the backport.

## Where the fix is in the build

`src/edgemlsdk/Dockerfile.jp7`, step 14, follows the pattern that `Dockerfile.jp6` has for its own backport:

1. `COPY patches/edgeml-triton-python-backend-r25.11.diff` to an absolute path.
2. Clone `python_backend` at `r25.11` into `build/python`, the directory and the branch that `build.py` would take, and print the commit.
3. `git -C build/python apply` the patch, and stop the build unless `RunUntilSteadyDeadline` is in `src/message_queue.h`.
4. `build.py --no-force-clone`, so that `build.py` keeps the clone. Its generated script clones a backend only `if [[ ! -e python ]]`.
5. Stop the build unless the built `libtriton_python.so` holds `It was ended when it stopped answering`.

The patch is written for `r25.11`. A new server tag needs the branch of that tag and a patch for it. `test/backend-test/build_save_pkgs/test_triton_python_backend_clock_step_patch.py` pins the tag, the branch, the order of the steps and what the patch holds, and runs with the build script suites of the pull request checks.

An edit of this file reruns the builder image from step 14 on: Triton, the EdgeML SDK and the packaging. The backend image keeps its layers up to the copy of the SDK's files.

Whether an image has the fix: `grep -a -c "It was ended when it stopped answering" /opt/tritonserver/backends/python/libtriton_python.so` in the backend container prints 1 with the fix and 0 without.

### The builds with Triton 2.45.0

`src/edgemlsdk/Dockerfile.jp5` and `Dockerfile.jp6` (step 14 of each) and `src/edgemlsdk/Dockerfile`, which builds `amd64`, `amd64Nvidia` and `arm64`, already cloned `python_backend` at `r24.04` for the backport. Each now applies two patches before `build.py` runs:

1. `COPY` both patches to absolute paths.
2. Clone `python_backend` at `r24.04` into `build/python`, and print the commit.
3. `git -C build/python apply` the backport, and stop the build unless `initialization_timeout_ms = 10000` is in `src/stub_launcher.cc`.
4. `git -C build/python apply` the clock step patch, and stop the build unless `RunUntilSteadyDeadline` is in `src/message_queue.h`.
5. `build.py --no-force-clone`.
6. Stop the build unless the built `libtriton_python.so` holds `Waiting for the stub health monitoring thread to start` (the backport) and `It was ended when it stopped answering` (the clock step patch).

`test/backend-test/build_save_pkgs/test_triton_python_backend_r2404_clock_step_patch.py` pins what the patch holds, the order of the two patches and the place of the checks in the three files, and that both clock step patches refuse a request with the same text. The nine baselines that hold these three files moved with them: each masked copy gained the lines that its Dockerfile gained, and each recorded sha256 is the file's new one.

An edit of one of these files reruns its builder image from the Triton step on. The check of a built image is the same `grep` as above, for every component.

## Loading a model again

With rule 3 a stub that is reported is ended, and Triton refuses every later request for that model instance. Triton keeps the model `READY` meanwhile, and nothing in Triton starts a new stub. The LocalServer backend does what the refusal's text asks for: it unloads the model and loads it again, by itself. The code is `src/backend/dda_triton/stub_reload.py`, and its one call site is the SDK trace listener (`src/backend/utils/edgemlsdk_trace_listener.py`).

### What does it, and when

- **The signal.** A model call that fails reaches Python only through the EdgeML SDK's trace: `src/edgemlsdk/src/src/mlops/triton/triton_cpu_request.cpp` (line 400) traces `Error in triton server: (<code>) <Triton's text>` at level Error for the error of an inference response, and the backend's listener gets every trace. The run's own error is GStreamer's and names neither the model nor the stub. `stub_report` takes a trace whose file is `triton_cpu_request.cpp` and whose text holds `Stub process '<instance>' is not healthy`, `Stub process is not healthy` or `Failed to obtain the health mutex`. These are the texts of the report and of the refusal in both patched Python backends, and nothing wider is taken: the error of a model's own code is traced from the same line, and the words `is not healthy` in it start no reload (3.4 of `bugfix.md`). A load that fails with the words of a report is traced from `triton_server.cpp` and is not taken.
- **The model.** `in ensemble '<name>'` names the model that the workflow asked for, which is the model component. Without it, the name in `model instance '<name>'` or `Stub process '<name>'` is an instance name: the longest model name of Triton's index that it begins with, followed by `_<digits>` once or twice, is the model of the stub, and one leading `base_` or `marshal_` is removed from it. A report that names no model of the index is dropped with a line at DEBUG. So is a report that names no instance, also when it names an ensemble. `r25.11` answers a request with `Failed to obtain the health mutex.` and no instance when a stub stopped while it held that mutex. The stub is ended all the same and Triton keeps the model `READY`, so the next request is refused with the instance named, and that refusal starts the reload. With the ensemble's name alone the reloader would not know which step Triton 2.63.0 keeps `UNLOADING` ("The wait for the unload"), and would wait for it until it gives up.
- **The hand-over.** The SDK's tracer holds its lock while it calls a listener (`src/edgemlsdk/src/src/core/trace/tracer.cpp`, lines 18 to 28). `note_trace` therefore only reads the text, puts the report into a queue, makes sure that the thread exists, and returns. It calls nothing of the SDK and never raises.
- **The thread** `triton-stub-reload`, a daemon, is started at the first report. `StubReloader.tick()` does one pass, once a second while there is work, with one read of Triton's index: for a new report it checks the conditions below and unloads the model; for a model that is unloading it waits for the unload and then requests the load; for a model that is loading it waits for `READY`.
- **The calls** are the client's own: `TritonEdgeClient.stop_triton_model`, which unloads the model and the two steps of its ensemble, and `start_triton_model`, the one load path, with its load tracker and the model's lock.
- **The stop is made inside `TRITON_NATIVE_LOCK`** (`src/backend/dda_triton/native_calls.py`). Both pipeline starts (`workflow_engine/python_bridge.py` and `gstreamer/gst_pipeline.py`) hold that lock while the SDK's GStreamer element reads the model's state and creates its request, and an unload between the two ends the process ("Limits"). The reload asks for its unload just after a run has failed, which is when a workflow starts its next run. The native unload does not wait for the model, so the lock is held for the time of that call. The load is requested outside it.

### The conditions before the unload

1. `utils.run_activity.state()` is `IDLE`. While self-heal quiesces, the report waits. When self-heal has committed a restart, the report is dropped: after the restart every model is loaded anew.
2. The model has been loaded again fewer than three times in the last hour (`MAX_RELOADS_PER_WINDOW`, `RELOAD_WINDOW_S`). Otherwise the backend logs one ERROR and does nothing for that model until one of the three reloads is an hour old. Every reload costs the model's load time, and a stub that is ended more often has a cause that a reload does not remove.
3. Triton's index has the model `READY`. A model in another state is on its way already, or is not serving.
4. The model's lock (`dda_triton.model_locks`) can be taken shared at once. If a component's Shutdown or a publish holds it, the report is dropped with one line at INFO: the component's Startup loads the model. If the lock cannot be opened, the reload goes on without it, as the load path does. The lock is held until the load is requested, so the model's repository entries cannot be removed in between.

A report for a model whose reload is under way is dropped.

### The wait for the unload

The load is requested when the model and its `base_` and `marshal_` steps have left `READY` and `UNLOADING` in Triton's index. Two cases go on earlier:

- **The model whose stub was ended** is waited for no longer than five seconds (`ENDED_STUB_UNLOAD_GRACE_S`). Triton 2.45.0 shows it `UNAVAILABLE` within a second. Triton 2.63.0 does not finish its unload, shows it `UNLOADING` from then on, and loads it again all the same ("Limits"). Its stub process is gone by then, so nothing of it is left to wait for. A step with a stub that is alive is waited for in both versions; such an unload took 1.5 s in a container.
- **Another request loads the model first.** The SDK's GStreamer element asks for a load of its model at every pipeline start, and the continuous workflow's model gate asks for a load of a model that it sees `UNAVAILABLE`. When the index shows the model `LOADING` or `READY` again after it had left `READY`, the reloader requests no second load and waits for `READY`.

### What an operator sees

- **The log** of the backend. WARNING at the start: the model, the instance, Triton's text, and `automatic reload <n> of at most 3 in an hour`. INFO when the load is requested, and INFO at the end: `Triton model <name> is READY again <t>s after its stub was ended`. ERROR when the limit is reached, when the unload does not end within 120 s, when the unload or the load request raises, and when the load fails, each with the model and with what to do. WARNING when the load has not ended after 600 s.
- **The model's state**, where the LocalServer shows it today: `READY`, `UNLOADING`, `UNAVAILABLE`, `LOADING`, `READY`.
- **The runs.** The run in which the stub was reported fails, as with the fix alone. During the unload a triggered run fails at the readiness gate with the model's state, and a continuous workflow waits at its model gate. Once that state reads `UNAVAILABLE`, which an ensemble's does within a second of the unload, the gate answers with its sentence for a failed load (`src/backend/dda_triton/model_readiness.py`, `_message`): `Model '<name>' (Triton model '<name>') is not ready for inference: state UNAVAILABLE. The model failed to load; redeploy or restart its model component.` No load has failed then, and nothing has to be redeployed or restarted: the LocalServer requests the load itself seconds later, and the backend's log says so. The gate's text is not part of this change ("Alternatives that were not taken"). From the load request on, runs wait for the model and then complete.
- No new field, no new route, no setting.

### When it does not help

- **The stub is ended again after the reload:** the next report loads the model again, up to the limit.
- **The load fails:** the model is `UNAVAILABLE` with Triton's reason, as after any failed load. The continuous workflow's gate asks for a load again on its own schedule, and a triggered run names the reason.
- **The load does not end:** after 600 s the reloader stops waiting. The load watchdog reports a stalled load after 15 minutes, and self-heal decides by its rules.
- **The unload does not end:** ERROR after 120 s. The model stays as it is until the backend restarts.
- On Triton 2.45.0, a stub that cannot start is started again by Triton's core inside the load (`.kiro/specs/triton-python-stub-relaunch-loop`). That ends at the watchdog as it does today.

### How it fits the load watchdog and self-heal

The reloader restarts nothing and writes no record. Its load is a load like any other: tracked, locked and watched. It holds back while self-heal acts. Self-heal's switch, its limits and its record are not read and not changed, and `load_watchdog.py`, `model_readiness.py` and `app.py` are not edited.

### What was measured

In containers on an arm64 host without a GPU, on 2026-12-27, with the backend of this change mounted in place of the image's own: `run-scenarios.sh <image> reload`, three passes for each of the first and the third image and two for the second, with the same result in each. The four scenarios that it had then run the model `slow`, with the stub stopped and with the stub killed, and the ensemble `model-a` of two Python steps, with the stub of its first step stopped and with the stub of its second step killed.

| Image | Runs that failed, of 40 at two a second | The model `READY` again, after the report |
|---|---|---|
| Triton 2.45.0: the JetPack 6 image of 2026-12-05 with the patched Python backend files | `slow`: 3 (runs 4 to 6). The ensemble: 5 (runs 4 to 8) | `slow`: 2.0 s. The ensemble: 3.0 s |
| Triton 2.45.0: the image of `arm64` 1.1.0 with the same patched files | the same | the same |
| Triton 2.63.0: the `flask-app` image of `aws.edgeml.dda.LocalServer.arm64Nvidia` 1.0.2, which has the fix of the first change | 11 (runs 4 to 14), `slow` and the ensemble | 6.0 s |

In each the run in which the stub was ended failed after 1.7 s, the last runs completed, and the process ended in order. For the ensemble the error names the ensemble and the instance of the step, in the form of the device's log, and the reload's first line names the ensemble as the model and that instance as the one whose stub was ended. With Triton 2.45.0 the ensemble's load is requested a second later than that of `slow`: the step whose stub is alive is the last to unload. With Triton 2.63.0 the step whose stub was ended stayed `UNLOADING`, and the load was requested without it after the five seconds. The image of 1.0.2 with its own backend, which has no reload, fails the same scenarios: every run from the fourth on fails.

Before the texts that start a reload were narrowed and the unload was put inside the lock, the two scenarios with `slow` had passed five times for each of the first and the third image, with the same numbers.

Each of those scenarios ends one stub once, in a process of its own. A fifth scenario of `reload`, `ensemble-kill-limit`, was added after the second review and run on 2026-12-29 with the first and the third image, three times each with the same result, once by itself and twice within the kind `reload`: the stub of the ensemble's first step is killed four times in one process, in runs 4, 24, 44 and 64 of 74. The backend loaded the model again after each of the first three kills, numbered `automatic reload 1`, `2` and `3 of at most 3 in an hour`, with `READY again` after 3.0 s each time with Triton 2.45.0 and after 6.0 s with Triton 2.63.0, and the runs up to the next kill completed. At the fourth kill it logged the limit's ERROR once and requested no load, and the eleven runs that were left failed with the refusal. 26 of the 74 runs failed with Triton 2.45.0 and 44 with Triton 2.63.0. So a second and a third reload in one process, and the stop at the limit (2.5 of `bugfix.md`), have run against a real Triton of each version. That a reload is possible again once one of the three is an hour old has run with the unit tests' clock alone.

A device has not shown the reload yet. [2026-12-31: two devices with Triton 2.45.0 have. On a Dell workstation with `amd64Nvidia` 1.0.20 and on a Jetson AGX Orin with `arm64JP6` 1.0.104 the model was `READY` again 5.0 s and 4.0 s after its stub was stopped, and the same after its stub was killed, as the first and the second reload of an hour. The model there is a model component of the device: an ensemble of two steps, each with a stub process of its own, under a workflow's runs. `verification-notes.md`, "Tasks 13 and 14". A device with Triton 2.63.0 has not shown it (task 8.6).]

## Variants

Seven LocalServer components, two Tritons. The reload is in `src/backend` and is the same code for all seven.

| Component | Triton, and the patch of its Python backend | Built from | State on 2026-12-27, before the builds of this work |
|---|---|---|---|
| `arm64Nvidia` | 2.63.0, `edgeml-triton-python-backend-r25.11.diff` | `src/edgemlsdk/Dockerfile.jp7` | Version 1.0.2 has the patch and was checked on the Reference_Device under clock steps (`verification-notes.md`). No build has the reload. In a container of the 1.0.2 image with this change's backend, the reload brings the model back |
| `arm64JP7` | 2.63.0, the same patch | `src/edgemlsdk/Dockerfile.jp7` | Not checked on a JetPack 7 device (task 8.1). In a JetPack 7 image (1.0.62) the reproduction shows the fault, and with the patched files in place of the image's own it shows none |
| `arm64JP6` | 2.45.0, the backport and `edgeml-triton-python-backend-r24.04-clock-step.diff` | `src/edgemlsdk/Dockerfile.jp6` | Not built with the patch. In a container of a JetPack 6 image of 2026-12-05 the reproduction shows the fault, with the patched files none, and with them and this change's backend the reload brings the model back |
| `arm64JP5` | 2.45.0, the same two patches | `src/edgemlsdk/Dockerfile.jp5` | Not built with the patch. In a container of the image of 1.0.56 (2026-10-16) the reproduction shows the fault. The patched files that were compiled for the JetPack 6 image do not load in it, so neither the fix nor the reload is shown for this component before a build |
| `amd64`, `amd64Nvidia` | 2.45.0, the same two patches | `src/edgemlsdk/Dockerfile` | Not built with the patch. The images of `amd64` 1.0.52 and of `amd64Nvidia` 1.0.2 show the fault under emulation on the arm64 host of the reproduction. No patched files exist for x86, so neither the fix nor the reload is shown for these two before a build |
| `arm64` | 2.45.0, the same two patches | `src/edgemlsdk/Dockerfile` | Not built with the patch. The Portal has no build target for it. In a container of the image of 1.1.0 (2026-09-25) the reproduction shows the fault, with the patched files of the JetPack 6 compile in place of its own none, and with them and this change's backend the reload brings the model back |

Which of them is built, and which is checked on which kind of device, is the owner's word (task 12). `verification-notes.md` gets what was built and checked.

As built and checked, on 2026-12-31 (`verification-notes.md`, "Tasks 13 and 14"):

| Component | Built from this change | In a container of the built image | On a device |
|---|---|---|---|
| `arm64Nvidia` | no. Version 1.0.3, built from `main`, has the patch and not the reload | | the Reference_Device runs 1.0.3 with its time service on (task 8.4); the reload has not run on it (task 8.6) |
| `arm64JP7` | 1.0.69 | `fixed` and `reload` pass | not checked: the lab's JetPack 7 device cannot start a model component as it is set up (task 14.3) |
| `arm64JP6` | 1.0.104 | `fixed` and `reload` pass; the version before shows the fault | a Jetson AGX Orin: passed, under clock steps and with the reload (task 14.2) |
| `arm64JP5` | 1.0.69 | `fixed` and `reload` pass; the version before shows the fault | not checked: the owner's word names no device |
| `amd64` | 1.0.64 | through qemu: `fixed` passes on the second pass, `reload` with more runs. [Later that day, with the script's `STRETCH=4`: both pass, in every pass made] | not checked: the owner's word names no device |
| `amd64Nvidia` | 1.0.20 | through qemu: `fixed` passes, `reload` with more runs. [Later that day, with the script's `STRETCH=4`: both pass, in every pass made] | a Dell workstation with NVIDIA GPUs: passed, under clock steps and with the reload (task 14.1) |
| `arm64` | not built: no Portal has a build target for it | | |

No device stays on one of these builds: by the owner's word each checked device went back to the version it ran before.

## Alternatives that were not taken

- **Another Triton version.** The newest branch has the same code.
- **A setting.** There is none for this limit.
- **A change in how the LocalServer calls Triton.** The crash happens in native code of two processes, seconds after the report, and nothing in Python can keep the stub's late answer out of the queue.
- **Leaving the time service off on devices.** It is what the Reference_Device has until a fix. A clock is also stepped by hand, by another time service, and when a suspended machine resumes.
- **Waiting without a limit while the stub's process exists.** A stub that does not answer would no longer be reported (3.2).
- **Restarting the stub in place, as `r24.04` does,** in the Triton 2.63.0 images. That code is what crashes in the Triton 2.45.0 images, and upstream has not brought it back since it reworked the request path. It would be a larger change of code that this repository does not own.
- **A monotonic semaphore wait (`sem_clockwait`).** Boost's semaphore gives no access to its handle, so this needs a patch of Boost as well.
- **Repairing the restart in place of `r24.04`** instead of taking it out. It keeps the request thread of the model for a whole stub start and model initialization, it replaces the shared memory pool under everything that still points into it, and upstream dropped it. With one refusal text in both backends, one reload in the LocalServer serves all seven components.
- **A reload that the load watchdog decides in its 30 s round.** The watchdog looks at loads, and a model with an ended stub is `READY` in Triton's index: only the error of a request tells. The report reaches the reloader in the same second.
- **A switch for the reload.** The owner decided for the reload. The limit of three an hour bounds what it can do, and the backend's restart remains.
- **A new field for the model in `/feature-configurations`.** The model's state already shows the unload and the load, and the log has the reason.
- **Letting a triggered run wait at the readiness gate during a reload.** The gate fails a run fast for a model that is unloading, by its own rule, and this change does not touch the gate. From the load request on the run waits.

## Limits

- **A stub that was ended is replaced by a reload of its model, not in place.** The run in which the stub is reported fails, and so do the runs that come before the model is `READY` again: its load time, and five seconds more with Triton 2.63.0. Before the fix a stub that stalled and came back ended in the crash, and Docker started the backend again with every model. The reload is tried at most three times in an hour for a model. After that the runs of that model fail with the refusal until the model is stopped and started in the LocalServer, the backend restarts, or one of the three reloads is an hour old and a new report comes.
- **A report that names no instance** starts no reload (`Failed to obtain the health mutex.` with Triton 2.63.0, when a stub stopped while it held that mutex). The reload starts with the refusal of the next request, so one more run fails first, and a model that gets no request stays `READY` with an ended stub until one comes. This case is read in the source of `r25.11` and in its patch, and a unit test of the reloader covers it. It was not produced in a container.
- **Triton 2.63.0 does not finish the unload of a model whose stub was ended.** Its index went on showing that model `UNLOADING`: in a container for 280 s, until the watch was ended. A load of the model works all the same and starts a new stub. The old instance is not released: in a container, one shared memory region in `/dev/shm` and 35 threads stayed for each stub that was ended, until the process ended, and releasing Triton at the end took 30 s longer. Without the reload that took someone who stopped and started the model. The reload makes it recur without anyone acting: each reload after an ended stub leaves one such instance behind, so at most three in an hour for a model, for as long as its stub keeps being ended and until the backend restarts. Triton 2.45.0 with its patch shows the model `UNAVAILABLE` within a second and keeps nothing of it. The cause was not established further. In `r25.11` every request gets a response factory (`src/python_be.cc`, line 311), which is released where an answer of the stub arrives (lines 1400 to 1409 and 1480 to 1489) or when the stub asks for it; a request that is given up at the report keeps its factory, and a factory probably holds its model. `r24.04` creates one for a decoupled model only (lines 411 to 413). The reload does not depend on it ("The wait for the unload"). Releasing the factory at the report would be a change of the `r25.11` patch, with builds and checks of `arm64Nvidia` and `arm64JP7` (task 8.5).
- **Stopping and starting such a model by hand** works for a model component, which is an ensemble: the ensemble itself shows `UNAVAILABLE` at once after the stop, and the LocalServer starts a model in that state. A Python model that is no ensemble stays `UNLOADING` with Triton 2.63.0, and by its rule the LocalServer starts no model in that state.
- **A stub's first message** is reported 0.7 s later with Triton 2.45.0 as well: after 10.7 s instead of 10 s.
- **A step back** makes a wait for a stub that does not answer longer by the size of the step.
- **A stub that ends while it holds one of the mutexes in shared memory** blocks the backend's thread of that model instance, or the unload of the model. That is so today. An unload that does not end is reported after 120 s.
- **The SDK ends the process when a request is created for a model that is not loaded.** `TritonCpuRequest::Initialize` reads the model's inputs from the metadata it has (`triton_cpu_request.cpp`, line 242), and for a model that is unloading or loading that is an uncaught exception. The SDK's GStreamer element asks for the model's state directly before it creates a request, at a pipeline's start (`src/edgemlsdk/src/src/gst/plugins/emltriton.cpp`, lines 31 and 32), and an unload that falls between the two ends the backend process. The reload's unload cannot fall there: the reloader requests it inside `TRITON_NATIVE_LOCK`, which both pipeline starts hold while the element initializes. That is read in the two call sites and pinned by a unit test of the reloader; no pipeline has run against it. A model that is stopped by hand during a run keeps the window of some microseconds that it has today, because that stop is made outside the lock. The reproduction's harness asks for the state before every call for this reason; it does not take the lock.
- **A decoupled model** with Triton 2.45.0 has no time limit and no health check in the Python backend. Neither the fault nor the patch reaches it.
- **Other waits.** The emulation reaches the deadlines of the Python backend only. The EdgeML SDK waits for a request without a time limit (`TritonCpuRequest::WaitForRequestToComplete`). What a real step does to the rest of a workflow run is what the device check shows.

## Testing

- **Pull request checks.** Text only, in `test/backend-test/build_save_pkgs`, which the build gate workflow runs by directory: `test_triton_python_backend_clock_step_patch.py` (the patch for `r25.11` and its place in `Dockerfile.jp7`) and `test_triton_python_backend_r2404_clock_step_patch.py` (the patch for `r24.04` and its place in the three other files). `test/backend-test/dda_triton/test_stub_reload.py`, which the workflow runs with the `dda_triton` suites: the texts that are taken, a model's own errors with the same words that are not, the model that is named, every condition and every end of a reload, and that the unload is requested inside `TRITON_NATIVE_LOCK`, with a fake client, a fake clock and real lock files; that the listener hands over an Error trace and no other; and that both patches and the SDK still have the texts that the reload reads.
- **Baselines.** The masked copy of `src/edgemlsdk/Dockerfile.jp7` was captured anew with the first change. The nine baselines of `Dockerfile`, `Dockerfile.jp5` and `Dockerfile.jp6` moved with the second. `test/backend-test/triton_cleanup_wedge/test_exploration_python_backend_patch.py` asks that the backport is applied first and once in those three files, and that it is not applied in `Dockerfile.jp7`.
- **The build.** The `grep` lines of the Triton step, then the gates that every build runs.
- **The reproduction against a built image:** `run-scenarios.sh <built image> fixed` and `run-scenarios.sh <built image> reload` end with status 0, and `run-scenarios.sh <image without the fix> unfixed` ends with status 0, which means that the fault is reproduced there. `reload` runs the model `slow` and the ensemble `model-a`, and in its last scenario it ends a stub four times in one process, up to the limit of three reloads in an hour. On the arm64 host of the reproduction an x86 image runs under emulation, about five times slower. `unfixed` has run that way; `fixed` and `reload` have not, because no x86 image has the fix yet. [2026-12-31: they have, against the built images of `amd64Nvidia` 1.0.20 and `amd64` 1.0.64. `fixed` passes there; once in seven passes its scenario `stall` did not show a failed run, because under emulation the health check gives up on a stub after 1.9 s and the stub is stopped for 2.5 s. `reload` as it is fails its three ensemble scenarios there, because the ensemble loads in about 19 s; with 120 and 290 runs they pass. The reproduction's `README.md` has both.] [2026-12-31, after the review of that day: `run-scenarios.sh` takes a factor for such an image, `STRETCH`, and with `STRETCH=4` the script itself gave the verdict for both x86 images: `fixed` with status 0 in 4 of 4 passes and `reload` in 4 of 4, for each (`verification-notes.md`, "The reproduction against each built image").]
- **The device, under clock steps.** With the built component: a triggered run of a workflow with a model gives the result it gave before; then runs at two a second while the wall clock is stepped by a second or more, for at least 40 minutes after the first step. It passes when no run fails, the backend container's restart count and start time do not change, the backend's log has none of the fault's lines, and the steps and the runs they fell into are on record. On the Reference_Device the device's own time service made the steps. For a device whose clock does not step by itself the plan is to set them, forward and back in pairs, with a guard on the device that puts its time keeping back whatever happens to the run; that needs the owner's word for each device (task 12). [2026-12-31: done so on two devices. On one of them, starting the time service again after 43 minutes cost about 50 minutes of worse time keeping: the service's first measurement moved its frequency estimate far off, and the clock was up to 86 ms from NTP before the service had settled (`verification-notes.md`, "The check on the Jetson Orin AGX"). A next check of this kind reads the clock for an hour after the restore, and puts to the owner beforehand what may be done about it.]
- **The device, with an ended stub.** The stub of the workflow's model is stopped for 2.5 s during runs, and in a second pass killed. It passes when the run in flight fails, the log has the reload's WARNING and its `READY again` line, a new stub process exists, the runs after it complete, and the restart count is unchanged.
- `verification-notes.md` gets the results.

## Rollout

- A device gets the fix and the reload with a new build of its LocalServer component: the patch is in the image's Triton, and the reload in the image's backend. The Portal needs no deploy.
- Each build is the next patch version of its component in the account that builds it. No version floor is touched: the floors gate workflow features, and this change adds none.
- A component with Triton 2.45.0 gets the patch and the reload in one build, not the patch alone. With the patch alone, a model whose stub really ended would stay down until someone loads it again, where today the crash and Docker's restart bring it back.
- So on a device with Triton 2.45.0 the reload is what brings a model back after its stub really died, and it has run in containers only: through the backend's client, listener and module, with no workflow, no GStreamer pipeline and no model component. Such a device stays on a build of this change only if the reload brought its model back on that device, with the stub stopped and with the stub killed (the device check with an ended stub, "Testing"). What it goes back to otherwise is part of the owner's word for that device (task 12). [2026-12-31: on two devices with Triton 2.45.0 the reload brought the model back, with the stub stopped and with the stub killed, under a workflow's runs with a GStreamer pipeline and a model component. By the owner's word both devices went back to the version they ran before all the same, so no device runs a build of this change.]
- README 7.7 and the user guide (26.1) describe the fault as one of builds without the fix, and say how to tell a build with it. They are brought in line with what was built and checked once the device checks have passed. [2026-12-31: README 7.7 and the changelog say what was built and checked. The user guide's text (26.1) holds as it is.]
