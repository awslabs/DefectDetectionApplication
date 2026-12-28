# Implementation Plan

## Overview

The fix is a patch of Triton's Python backend in the build of the two components that hold Triton 2.63.0 (`design.md`). Tasks 1 to 3 are the change in the repository. Tasks 4 to 6 build `aws.edgeml.dda.LocalServer.arm64Nvidia` and check it, first in a container of the built image and then on the Reference_Device of `arm64-nvidia-support`. Task 7 is the record. Task 8 lists what stays open after this change.

The Build Fleet builds from GitHub, so the commit of tasks 1 to 3 is pushed before the device check. Nothing is merged before task 6 has passed. The evidence of tasks 4 to 6 goes to `verification-notes.md`; the run's files are in `.agents/tasks/triton-python-stub-clock-step-crash/`.

## Tasks

- [x] 1. The patch of Triton's Python backend
  - Add `src/edgemlsdk/patches/edgeml-triton-python-backend-r25.11.diff` (design, "The fix"):
    - `src/message_queue.h`: `SteadyDeadline`, `RunUntilSteadyDeadline`, `TimedLockOnSteadyClock`; the timed `Push` and `Pop` use them for the semaphore wait and for the queue's mutex.
    - `src/stub_launcher.cc`: the locks of the health mutex in `ReceiveMessageFromStub` on the monotonic clock; one more look at the health flag after `kStubHealthGraceMs` before a stub is reported; `KillStubProcess` does nothing for a stub that has been ended; `UpdateHealth` does not ask such a stub.
    - `src/python_be.cc`: `IsStubProcessAlive` and `SendMessageToStub` on the monotonic clock; `ProcessRequests` and `SendMessageAndReceiveResponse` end a stub that is reported as not healthy; `ProcessRequests` refuses a request for a stub that has been ended.
  - The patch applies to `python_backend` `r25.11` at `b3ff519983bc5a74b467704d262e720b0cc0c266` (`git apply --check`), and the patched source compiles with the CMake arguments that `build.py` generates.
  - _Requirements: 2.1, 2.2, 2.3, 3.1, 3.2_

- [x] 2. The patch in the build of `arm64Nvidia` and `arm64JP7`
  - `src/edgemlsdk/Dockerfile.jp7`, step 14: copy the patch, clone `python_backend` at `r25.11` into `build/python`, apply the patch, check `RunUntilSteadyDeadline` in the source, pass `--no-force-clone` to `build.py`, check `It was ended when it stopped answering` in the built `libtriton_python.so`.
  - Capture `test/backend-test/security/baselines/docker_baseline_edgemlsdk_Dockerfile.jp7_masked.txt` anew, in the same commit.
  - `test/backend-test/triton_cleanup_wedge/test_exploration_python_backend_patch.py`: `Dockerfile.jp7` now passes `--no-force-clone` for a patch of its own; the test keeps asking that the `r24.04` backport is not applied there.
  - _Requirements: 2.1, 2.2, 2.3_

- [x] 3. Tests in the repository
  - `test/backend-test/build_save_pkgs/test_triton_python_backend_clock_step_patch.py`: the files the patch touches, the one read of the wall clock that is left, the stub that is ended, and the order of the steps in `Dockerfile.jp7`. Text only; the build gate workflow runs the directory.
  - `test/backend-test/triton_clock_step/`: the reproduction (`README.md`, `harness.py`, `clockstep.c`, the model `models/slow`, `run-scenario.sh`, `run-scenarios.sh`).
  - Run the build script suites, the security preservation suite, the two guard suites of `builds.md`, and by hand `test/backend-test/triton_cleanup_wedge/test_exploration_python_backend_patch.py`, `test/backend-test/edgemlsdk_cmake`, `test/backend-test/edgemlsdk_pythondev` and `test/backend-test/backend_jammy_pkgs`.
  - _Requirements: 2.1, 2.2, 2.3, 3.1, 3.2_

- [x] 4. Build `aws.edgeml.dda.LocalServer.arm64Nvidia` from the pushed branch
  - Through the Build Fleet of a non-production Portal, by `.kiro/steering/builds.md`: the guard suites first, one build at a time, the build server stopped afterwards.
  - The build's log shows the commit of the `python_backend` clone and both sentinel checks of step 14 passing, and the gates that every build runs.
  - _Requirements: 2.1, 2.2, 2.3_

- [x] 5. The reproduction against the built image
  - `test/backend-test/triton_clock_step/run-scenarios.sh <built image> fixed` ends with status 0.
  - `test/backend-test/triton_clock_step/run-scenarios.sh <image without the fix> unfixed` ends with status 0: the fault is reproduced there.
  - The time of a run with and without the fix, for a model that answers at once and for a model of 40 ms.
  - _Requirements: 2.1, 2.2, 2.3, 3.1, 3.2_

- [x] 6. The check on the Reference_Device
  - [x] 6.1 Deploy the built component through the Portal. The backend container is healthy, its `libtriton_python.so` holds the fix, and a triggered run of the static image workflow of task 16 of `arm64-nvidia-support` gives the detections it gave on LocalServer 1.0.0.
    - _Requirements: 3.1_
  - [x] 6.2 The continuous workflow of task 17 (a synthetic RTMP stream, the detector, 2 runs a second) with the time service off: its 60 s window passes as it did on LocalServer 1.0.0.
    - _Requirements: 3.1_
  - [x] 6.3 The same workflow with the time service switched on, with a watchdog that switches it off again whatever happens: from the first step of one second or more, at least 40 minutes. No run fails, the backend container's restart count and start time do not change, and the backend's log has no `is not healthy`, no `Failed to retrieve the response error` and no `terminate called`. On record: every step with its size, and every run into whose model call a step fell, with its status.
    - _Requirements: 2.1, 2.2_
  - [x] 6.4 Afterwards: the time service off and disabled, the verification workflow retired, the stream's files removed from the device, and the device back on the LocalServer version it ran before (owner's decision of 2026-12-26).

- [x] 7. The record
  - `verification-notes.md`: the build, the reproduction against the built image, the device check with its numbers, what was not verified.
  - `bugfix.md`: dated notes where the document says that the cause is not read in the source, what is not known, and that no fix exists.
  - README 7.7, the user guide (26.1) and the changelog: the fault is one of builds without the fix, how to tell a build with it, what was checked and what was not.
  - _Requirements: 2.1, 2.2, 2.3, 3.1, 3.2_

- [ ] 8. Open after this change
  - [ ] 8.1 `aws.edgeml.dda.LocalServer.arm64JP7`: at its next build, run `run-scenarios.sh <built image> fixed` and the continuous workflow on a JetPack 7 device. Until then the fix is in its build file and is not checked on such a device (owner's decision of 2026-12-26).
  - [ ] 8.2 The components with Triton 2.45.0 (`arm64JP5`, `arm64JP6`, `amd64`, `amd64Nvidia`, `arm64`): the related fault of design, "Variants". It needs a spec, a patch for `r24.04`, builds and device checks of its own.
  - [ ] 8.3 Whether the LocalServer loads a model again by itself after its stub was ended (design, "Limits"): the owner's decision.
  - [x] 8.4 The Reference_Device gets a build with the fix once the branch it runs is on `main`; then its time service may be switched on again (owner's word of 2026-12-26). [2026-12-28: done. The Reference_Device runs `aws.edgeml.dda.LocalServer.arm64Nvidia` 1.0.3, built from `main` at `c0eacd50`, and its time service is enabled and on again; `verification-notes.md`, "Task 8.4".]
