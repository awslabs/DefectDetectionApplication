# Implementation Plan

## Overview

The fix is a patch of Triton's Python backend in the build of the two components that hold Triton 2.63.0 (`design.md`). Tasks 1 to 3 are the change in the repository. Tasks 4 to 6 build `aws.edgeml.dda.LocalServer.arm64Nvidia` and check it, first in a container of the built image and then on the Reference_Device of `arm64-nvidia-support`. Task 7 is the record. Task 8 lists what stays open after this change.

The Build Fleet builds from GitHub, so the commit of tasks 1 to 3 is pushed before the device check. Nothing is merged before task 6 has passed. The evidence of tasks 4 to 6 goes to `verification-notes.md`; the run's files are in `.agents/tasks/triton-python-stub-clock-step-crash/`.

Tasks 9 to 15 (2026-12-27) take up tasks 8.1 to 8.3, by the owner's decisions of that day: a patch for the components with Triton 2.45.0, the LocalServer's reload of a model after its stub was ended, and the check of `arm64JP7` on a JetPack 7 device. Tasks 9 to 11 are the change in the repository and what a container shows. Task 12 is the owner's word for the builds and the devices, and nothing is built and nothing is changed on a device before it. Tasks 13 and 14 are the builds and the device checks that the word covers, and task 15 is the record. The run's files are in `.agents/tasks/triton-clock-step-variants-and-reload/`. [2026-12-31: tasks 12, 13 and 15 are done. Of task 14, two devices are checked and the JetPack 7 device is open.]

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
  - [ ] 8.1 `aws.edgeml.dda.LocalServer.arm64JP7`: at its next build, run `run-scenarios.sh <built image> fixed` and the continuous workflow on a JetPack 7 device. Until then the fix is in its build file and is not checked on such a device (owner's decision of 2026-12-26). [2026-12-27: taken up by tasks 9 to 15.] [2026-12-31: `arm64JP7` 1.0.69 is built from this change, with the reload, and `run-scenarios.sh <built image> fixed` and `reload` end with status 0 (task 13). The continuous workflow on a JetPack 7 device was not run: the lab's device of that kind cannot start a model component as it is set up, and by the owner's decision nothing was installed on it (task 14.3). Open for its device part.]
  - [ ] 8.2 The components with Triton 2.45.0 (`arm64JP5`, `arm64JP6`, `amd64`, `amd64Nvidia`, `arm64`): the related fault of design, "Variants". It needs a spec, a patch for `r24.04`, builds and device checks of its own. [2026-12-27: taken up by tasks 9 to 15.] [2026-12-31: the patch is in the repository (task 9). `amd64Nvidia` and `arm64JP6` are built and checked on a device; `arm64JP5` and `amd64` are built and run in a container (tasks 13 and 14). Open: a device check of `arm64JP5` and of `amd64`, for which the owner's word names no device, and the build of `arm64`, for which no Portal has a build target.]
  - [x] 8.3 Whether the LocalServer loads a model again by itself after its stub was ended (design, "Limits"): the owner's decision. [2026-12-27: the owner decided that it does. Taken up by tasks 9 to 15.] [2026-12-31: done. It does (task 10): in a container of each of the five built images (task 13), and on two devices with Triton 2.45.0, with the stub stopped and with the stub killed (tasks 14.1 and 14.2). On a device with Triton 2.63.0 the reload has not run: 8.6.]
  - [x] 8.4 The Reference_Device gets a build with the fix once the branch it runs is on `main`; then its time service may be switched on again (owner's word of 2026-12-26). [2026-12-27: such a build also brings the reload of task 10, which is not checked on that device.] [2026-12-28: done. The Reference_Device runs `aws.edgeml.dda.LocalServer.arm64Nvidia` 1.0.3, built from `main` at `c0eacd50`, and its time service is enabled and on again; `verification-notes.md`, "Task 8.4".] [2026-12-29: version 1.0.3 does not hold the reload of task 10: `main` at `c0eacd50` is without it. The note of 2026-12-27 holds for a build from this change on, and the reload on that device stays open.]
  - [ ] 8.5 [2026-12-27] Triton 2.63.0 does not finish the unload of a model whose stub was ended, and keeps that model instance in the process (design, "Limits"; found in a container with the image of `arm64Nvidia` 1.0.2). The reload of task 10 works without it, and makes it recur without anyone acting: each reload after an ended stub leaves one such instance behind, at most three in an hour for a model. Whether the `r25.11` patch is changed so that the instance is released, with builds and checks of `arm64Nvidia` and `arm64JP7`: the owner's decision, put to the owner together with a build of `arm64JP7` from this change (task 12). [2026-12-31: put to the owner with that build. The owner had `arm64JP7` built from this change and left this task open; the pull request names it.]
  - [ ] 8.6 [2026-12-31] The reload on a device with Triton 2.63.0. No build of `arm64Nvidia` has the reload (8.4), and `arm64JP7` 1.0.69, which has it, ran in a container only (8.1). With it comes what 8.5 describes, which no device has shown.
  - [ ] 8.7 [2026-12-31] A device check with a workflow that the Portal deployed, so that the runs take the workflow engine's path under clock steps and through a reload. On both checked devices the check workflow was made through the LocalServer API on the device (`design.md`, "Owner Decisions"; `verification-notes.md`, "Not verified"). [2026-12-31, after the review of that day: the check runs a continuous workflow through a reload as well. Both device checks ran triggered runs, and a triggered run that arrives during a reload is refused. A continuous workflow waits at its model gate instead, and the gate asks for a load of the model itself 15 s after it first sees the model `UNAVAILABLE` (`src/backend/workflow_engine/model_gate.py`). No continuous workflow has run through a reload, on a device or in a container, and what the reloader does when another request has loaded the model meanwhile has run in one unit test alone (`test_a_load_that_another_request_made_meanwhile_is_not_made_again` in `test/backend-test/dda_triton/test_stub_reload.py`).]
  - [ ] 8.8 [2026-12-31, after the review of that day] The readiness gate during a reload: whether its text or its wait changes for a model that the LocalServer is loading again. The owner's decision, not made here. Today a triggered run that arrives after the unload is refused with HTTP 503 and `state UNAVAILABLE. The model failed to load; redeploy or restart its model component.` No load has failed then, and the model is `READY` again seconds later. Before the reload that state followed a failed load or a stop by hand; the reload now produces it by itself. On the two checked devices 23 runs got that answer: 8 and 5 on the Dell, 5 and 5 on the Orin (`verification-notes.md`, "Seen during the checks, and not part of this change"). The gate is `src/backend/dda_triton/model_readiness.py`, which this change does not edit (`design.md`, "What an operator sees" and "Alternatives that were not taken").

- [x] 9. The patch for `r24.04`, for the components with Triton 2.45.0
  - [x] 9.1 Add `src/edgemlsdk/patches/edgeml-triton-python-backend-r24.04-clock-step.diff` (design, "The fix for `r24.04`"): the three rules of the `r25.11` patch in the places that `r24.04` has for them, the refusal of a request for an ended stub before anything is written for it, and no restart of the stub in place. The patch applies to `python_backend` `r24.04` at `c848884d24e71b20a1636e7e63435ca8daba097b` after `edgeml-triton-python-backend.diff` and not without it, and the patched source compiles in the SDK builder image of a JetPack 6 build.
    - _Requirements: 2.1, 2.2, 2.3, 3.1, 3.2_
  - [x] 9.2 `src/edgemlsdk/Dockerfile`, `Dockerfile.jp5` and `Dockerfile.jp6`: copy the patch, print the clone's commit, apply the patch after the backport, check `RunUntilSteadyDeadline` in the source and `It was ended when it stopped answering` in the built `libtriton_python.so`. Move the nine baselines of the three files in the same commit.
    - _Requirements: 2.1, 2.2, 2.3_
  - [x] 9.3 `test/backend-test/build_save_pkgs/test_triton_python_backend_r2404_clock_step_patch.py`: what the patch holds, and the order of the two patches and of their checks in the three files. `test/backend-test/triton_cleanup_wedge/test_exploration_python_backend_patch.py` asks that the backport is applied first and once.
    - _Requirements: 2.1, 2.2, 2.3, 3.2_

- [x] 10. Loading a model again
  - [x] 10.1 `src/backend/dda_triton/stub_reload.py` (design, "Loading a model again"), and its call for an Error trace in `src/backend/utils/edgemlsdk_trace_listener.py`.
    - _Requirements: 2.4, 2.5, 3.4, 3.5_
  - [x] 10.2 `test/backend-test/dda_triton/test_stub_reload.py`, which the build gate workflow runs with the `dda_triton` suites.
    - _Requirements: 2.4, 2.5, 3.4, 3.5_
  - [x] 10.3 After the review of 2026-12-27: only the texts of the two patched backends start a reload, and a model's own error with the words `is not healthy` does not; a report that names no instance starts none, and the refusal of the next request does; the unload is requested inside `TRITON_NATIVE_LOCK`, which both pipeline starts hold.
    - _Requirements: 2.4, 3.4_

- [x] 11. The reproduction
  - [x] 11.1 Triton 2.45.0 in a container: `run-scenarios.sh <JetPack 6 image> unfixed` with the image's own files, `fixed` with the patched files in their place, and the time of a run with and without the patch. `unfixed` also against the images of `arm64JP5` 1.0.56 and `arm64` 1.1.0, and under emulation against those of `amd64` 1.0.52 and `amd64Nvidia` 1.0.2; `fixed` with the same patched files also in the image of `arm64` 1.1.0 (design, "Variants").
    - _Requirements: 2.1, 2.2, 2.3, 3.1, 3.2_
  - [x] 11.2 The reload in a container: the kind `reload` of `run-scenarios.sh`, with Triton 2.45.0 (the same image with the patched files) and with Triton 2.63.0 (the image of `arm64Nvidia` 1.0.2), each with this change's backend in place of the image's own, for the model `slow` and for the ensemble `model-a` of two Python steps.
    - _Requirements: 2.4, 3.2_
  - [x] 11.3 [2026-12-29, after the second review] A stub ended four times in one process: the scenario `ensemble-kill-limit` of the kind `reload`, with Triton 2.45.0 and with Triton 2.63.0. The backend loads the model again after each of the first three kills, logs the limit once at the fourth, and loads it no more (design, "What was measured").
    - _Requirements: 2.4, 2.5_

- [x] 12. The owner's word for the builds and the devices
  - Before the first build, and before anything is changed on a device: for each component the build, the device by its kind, what it runs now, what is deployed to it for the check, how the clock steps and the ended stub are produced on it and undone, and what it runs afterwards. `design.md`, "Owner Decisions", gets the word.
  - For a device with Triton 2.45.0: that it stays on the new build only if the reload brought its model back on it with the stub stopped and with the stub killed, and what it goes back to otherwise (design, "Rollout").
  - Task 8.5, together with a build of `arm64JP7` from this change.
  - [2026-12-31: given on 2026-12-29, with three more answers on 2026-12-30 and 2026-12-31 to questions that came up during the work: `design.md`, "Owner Decisions". Every device goes back to the version it ran before, whatever its check shows. `arm64JP7` is built from this change, and task 8.5 stays open.]

- [x] 13. The builds, and the reproduction against each built image
  - Each component that the word covers, one build at a time, from the pushed branch, by `.kiro/steering/builds.md`. The build's log shows the commit of the `python_backend` clone, both patches applied, the checks of the Triton step passing, and the gates that every build runs.
  - For each built image that runs on the host of the reproduction: `run-scenarios.sh <built image> fixed` and `run-scenarios.sh <built image> reload` end with status 0.
  - [2026-12-31: done. `amd64Nvidia` 1.0.20, `arm64JP6` 1.0.104, `arm64JP5` 1.0.69, `amd64` 1.0.64 and `arm64JP7` 1.0.69, each from commit `5bb7ca09`; `arm64` was not built. `fixed` and `reload` end with status 0 against the three arm64 images. The two x86 images run on that host through qemu, and there the line above does not hold as it is written: for both, `reload` ends with status 0 only with more runs than the script asks for, because the ensemble is `READY` again only about 19 s after the report there; and for `amd64`, `fixed` ended with status 1 on the first pass, in the scenario `stall`, and with status 0 on the second. `verification-notes.md`, "Tasks 13 and 14"; the reproduction's `README.md` says what an x86 image needs.] [2026-12-31, after the review of that day: `run-scenarios.sh` now takes a factor, `STRETCH`, for an image that runs slower than the host's own, and with it the script itself gives the verdict for the two x86 images. With `STRETCH=4`, `fixed` ended with status 0 in 4 of 4 passes and `reload` in 4 of 4, against each of the two. Without `STRETCH` the script asks what it asked: `fixed` and `reload` ended with status 0 again against the three arm64 images, and `unfixed` showed the fault again against `arm64JP5` 1.0.68 and `arm64JP6` 1.0.103. `verification-notes.md`, "The reproduction against each built image".]
  - _Requirements: 2.1, 2.2, 2.3, 2.4, 3.1, 3.2_

- [ ] 14. The check on each device that the word covers
  - One sub-task for each device, by its kind, written when the word is given. A JetPack 7 device for `arm64JP7` is among them if the word covers it (task 8.1).
  - On each: the built component deployed through its Portal; a triggered run gives the result it gave before; runs at two a second under clock steps of a second or more for at least 40 minutes, with no failed run and no restart of the backend container; the stub of the workflow's model stopped and, in a second pass, killed, and the model loaded again by the LocalServer; at the end the device's time keeping as it was found.
  - A device with Triton 2.45.0 stays on the new build only if the model was loaded again in both passes. Otherwise it goes back to what the owner's word of task 12 names (design, "Rollout"). [2026-12-31: the model was loaded again in both passes on both devices. By the owner's word each device went back to the version it ran before all the same.]
  - The check ends the stub of one model twice, which is two of the three reloads of an hour for that model, and no pass is repeated within the hour. So it shows a second reload in one LocalServer process and does not reach the limit: 2.5 is covered by tasks 10.2 and 11.3, not on a device.
  - [x] 14.1 [2026-12-30] A Dell workstation with NVIDIA GPUs (Ubuntu 20.04): `aws.edgeml.dda.LocalServer.amd64Nvidia` 1.0.20. Passed. 252 clock steps forward and 252 back in 42 minutes, 5280 of 5280 runs completed, the backend container unchanged; the model `READY` again 5.0 s after its stub was stopped and 5.0 s after it was killed. The check workflow was made through the LocalServer API on the device. The device went back to 1.0.5, with its time keeping as found.
  - [x] 14.2 [2026-12-31] A Jetson AGX Orin (JetPack 6): `aws.edgeml.dda.LocalServer.arm64JP6` 1.0.104. Passed. 252 clock steps forward and 252 back in 42 minutes, 5280 of 5280 runs completed, the backend container unchanged; the model `READY` again 4.0 s after its stub was stopped and 4.0 s after it was killed. The check workflow was made through the LocalServer API on the device. The device went back to 1.0.101. Its time service is active and enabled as found; after the service was started again the device's clock was up to 86 ms from NTP for about 50 minutes (`verification-notes.md`). [2026-12-31, later: one more read of the clock, 13.5 hours after the service was started again (18:18 to 18:23, on the owner's word, by a login that changed nothing): 22, 15 and 2 ms behind NTP at three reads, inside the check's bound of 50 ms, with the time service active, enabled and synchronized. Three of the service's own figures were not at the values found: its frequency estimate -3.2 ppm against -28.5 ppm, its offset at its latest measurement 65.5 ms against 8.2 ms, and its jitter figure 73.0 ms against 31.3 ms. By the kernel's rule for such a measurement, the estimate was one measurement of 65.5 ms away from about -19 ppm, where it stood before the check; the size of the offsets that the service measures is not accounted for. The reservation of `verification-notes.md`, "The check on the Jetson Orin AGX", stays: the clock was outside the bound at one read of the check.] [2027-01-01: or from about -27 ppm, about the value found: the kernel's rule has a second term, which acts at some measurements at this poll interval, and which case it was is not on record. A restart of the time service was considered and, on the owner's decision of 2026-12-31, not made. `verification-notes.md`, "The check on the Jetson Orin AGX", has both.]
  - [ ] 14.3 A Jetson AGX Thor (JetPack 7): `aws.edgeml.dda.LocalServer.arm64JP7` 1.0.69. [2026-12-31: not done. The model for the check did not start on the device: the system `python3` of its host lacks `google.protobuf`, which `station_install/setup_station.sh` installs since 2026-12-24, after this device was set up. By the owner's decision nothing was installed on it and it got no second visit. The build was not deployed to it, no clock was set on it, and it runs what it ran before (task 8.1).]
  - _Requirements: 2.1, 2.2, 2.4, 3.1, 3.2, 3.4_

- [x] 15. The record
  - `verification-notes.md`: the builds, the reproduction against the built images, each device check with its numbers, and what was not verified. `design.md`: "Owner Decisions" and "Variants" as done. `bugfix.md`: its two status notes. README 7.7 and the changelog.
  - [2026-12-31: written. What stays open is under "Not verified" of `verification-notes.md` and in tasks 8.1, 8.2, 8.5, 8.6, 8.7 and 14.3.] [2026-12-31, after the review of that day: and in task 8.8.]
  - _Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 3.1, 3.2, 3.4, 3.5_
