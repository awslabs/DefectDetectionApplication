# Bugfix Design: a step of the wall clock during a model call

## Overview

Triton's Python backend measures its time limits for a model's stub process against the wall clock. A forward step of that clock during a model call ends the backend's wait at once. The backend then reports a stub that is working as not healthy, gives the request up, and later takes the stub's late answer for the answer to the next request. From there the two processes work on shared memory that the other has released, and both crash. This is read in the source of the Python backend that the image builds (`r25.11`), and it reproduces in a container of the LocalServer image without a change of any clock.

The fix is a patch of the Python backend, applied where the EdgeML SDK builder image builds Triton:

1. Every time limit of the backend's exchange with a stub runs on the monotonic clock. A step of the wall clock is no timeout any more.
2. Before a stub is reported as not healthy, the backend looks at its health flag once more, 0.7 s later.
3. A stub that is reported as not healthy during a request is ended before the request is given up, and every later request for that model instance is refused with an error that says so, until the model is loaded again. The two processes can no longer fall out of step.

The patch is in `src/edgemlsdk/Dockerfile.jp7`, which builds Triton 2.63.0 for `aws.edgeml.dda.LocalServer.arm64Nvidia` and `aws.edgeml.dda.LocalServer.arm64JP7`. This change builds and checks `arm64Nvidia`. The components with Triton 2.45.0 have a related fault and are not changed here ("Variants").

No file of the LocalServer backend (`src/backend`), no recipe and no Portal code changes.

## Owner Decisions

Given on 2026-12-26, for this change.

- **The device check and what the Reference_Device runs afterwards.** The check runs on the Reference_Device with a build of this branch. Afterwards the device is put back on the LocalServer version it ran before. That version was built from a branch that is not on `main` and has no fix. So the device's time service stays switched off, as the owner left it on 2026-12-25.
- **Which components take the fix.** The patch goes into the build file that `arm64Nvidia` and `arm64JP7` share. Only `arm64Nvidia` is built and checked on a device in this change. `arm64JP7` takes the fix at its next build and is not checked on a JetPack 7 device until then. This is an exception to `.kiro/steering/builds.md` ("test on every arch the change touches"), and the owner agreed to it.
- **The time service.** "If the fix hold, you can restore previous services": once a device runs a build with the fix and the check has passed on it, its time service may be switched on again. The Reference_Device does not end this change on such a build.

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

## The fix

The patch is `src/edgemlsdk/patches/edgeml-triton-python-backend-r25.11.diff`. It changes three files of `python_backend`.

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

Loading the model again (stop and start it on the device, or a restart of the backend) starts a new stub.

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

## Variants

- **`aws.edgeml.dda.LocalServer.arm64Nvidia` and `aws.edgeml.dda.LocalServer.arm64JP7`** build Triton 2.63.0 from `src/edgemlsdk/Dockerfile.jp7`. Both take the patch. `arm64Nvidia` is built and checked on the Reference_Device in this change. `arm64JP7` is not built here. In a JetPack 7 image (`arm64JP7` 1.0.62) the reproduction shows the fault, and with the patched files in place of the image's own it shows none.
- **`arm64JP5`, `arm64JP6`, `amd64`, `amd64Nvidia` and `arm64`** build Triton 2.45.0 with `python_backend` `r24.04`. That code has the same wait and the same report. It then restarts the stub (`src/python_be.cc`, lines 2456 to 2476) and writes the release flags of the requests into the shared memory that the restart has just replaced. In a JetPack 6 image of 2026-12-05 the reproduction ended the hosting process with signal 11 in the scenarios with a forward step, with a stopped stub, with a killed stub and with both processes stopped; with the forward step the stack is `InferRequest::SetReleaseFlags` under `TRITONBACKEND_ModelInstanceExecute`. So these components crash on such a step too, and also when a stub really ends. The patch of this change does not apply to `r24.04`. That fault needs a patch, builds and device checks of its own and is not in this change.

## Alternatives that were not taken

- **Another Triton version.** The newest branch has the same code.
- **A setting.** There is none for this limit.
- **A change in how the LocalServer calls Triton.** The crash happens in native code of two processes, seconds after the report, and nothing in Python can keep the stub's late answer out of the queue.
- **Leaving the time service off on devices.** It is what the Reference_Device has until a fix. A clock is also stepped by hand, by another time service, and when a suspended machine resumes.
- **Waiting without a limit while the stub's process exists.** A stub that does not answer would no longer be reported (3.2).
- **Restarting the stub in place, as `r24.04` does.** That code is what crashes in the Triton 2.45.0 images, and upstream has not brought it back since it reworked the request path. It would be a larger change of code that this repository does not own.
- **A monotonic semaphore wait (`sem_clockwait`).** Boost's semaphore gives no access to its handle, so this needs a patch of Boost as well.

## Limits

- **A stub that was ended stays ended until the model is loaded again.** The LocalServer does not load it again by itself, as it does not today for a stub that has died. Before this change a stub that stalled and came back ended in the crash, Docker started the backend again, and a continuous workflow resumed by itself. Now the backend stays up, the other models keep working, and the runs of that model fail with the error until the model is stopped and started or the backend restarts. Loading such a model again automatically would be a change of the LocalServer backend of its own.
- **A step back** makes a wait for a stub that does not answer longer by the size of the step.
- **A stub that ends while it holds one of the mutexes in shared memory** blocks the backend's thread of that model instance. That is so today.
- **After a request was given up**, releasing Triton when the backend shuts down takes 30 s longer. An image without the fix shows the same after a stub was killed.
- **Other waits.** The emulation reaches the deadlines of the Python backend only. The EdgeML SDK waits for a request without a time limit (`TritonCpuRequest::WaitForRequestToComplete`). What a real step does to the rest of a workflow run is what the device check shows.

## Testing

- **Pull request checks.** `test_triton_python_backend_clock_step_patch.py` (text only) in `test/backend-test/build_save_pkgs`, which the build gate workflow runs by directory. The masked copy of `src/edgemlsdk/Dockerfile.jp7` is captured anew. `test/backend-test/triton_cleanup_wedge/test_exploration_python_backend_patch.py` no longer asks that `Dockerfile.jp7` has no `--no-force-clone`; it asks that the `r24.04` backport is not applied there.
- **The build.** The two `grep` lines of step 14, then the gates that every build runs.
- **The reproduction against the built image:** `run-scenarios.sh <built image> fixed` ends with status 0, and `run-scenarios.sh <image without the fix> unfixed` ends with status 0, which means that the fault is reproduced there.
- **The device.** On the Reference_Device with the built component: a triggered run of a workflow with the detector gives the result it gave before; then the continuous workflow of the first finding (a synthetic RTMP stream, the detector, 2 runs a second) runs with the time service switched on, for at least 40 minutes after the first step of one second or more. It passes when no run fails, the backend container's restart count and start time do not change, the backend's log has none of the fault's lines, and the steps and the runs they fell into are on record. `verification-notes.md` gets the result.

## Rollout

- A device gets the fix with a new build of its LocalServer component. The Portal needs no deploy.
- In the non-production Portal's account the build of this change is the next patch version of `aws.edgeml.dda.LocalServer.arm64Nvidia`. No version floor on `main` names a version above 1.0.0 for this target.
- README 7.7 and the user guide (26.1) describe the fault as one of builds without the fix once the device check has passed, and say how to tell a build with it.
