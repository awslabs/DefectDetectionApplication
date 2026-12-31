# Verification Notes: a step of the wall clock during a model call

Results of tasks 4 to 6 of `tasks.md`: the build of `aws.edgeml.dda.LocalServer.arm64Nvidia` with the patch, the reproduction against the built image, and the check on the Reference_Device. All times are UTC. [2026-12-31: the builds and the device checks of the work that followed, tasks 13 and 14, have a section of their own below, "Tasks 13 and 14", with its own outcome.]

## Reference_Device

The Reference_Device of `arm64-nvidia-support`: an ASUS ProArt P14 (NVIDIA RTX Spark), Ubuntu 24.04 under WSL2. Commands ran as root through AWS Systems Manager Run Command. DDA on the device was changed through a non-production Portal and through the LocalServer API. How the device is reached is in the operator's record, outside the repository.

The run's files are in `.agents/tasks/triton-python-stub-clock-step-crash/`: `verification-log.md` is the running log, `device-check.md` has every row of the device check with its evidence file, and `logs/` holds the outputs.

## Outcome

- **Built.** `aws.edgeml.dda.LocalServer.arm64Nvidia` 1.0.2 in the non-production Portal's account, from commit `ce2e2086a47d7bf2afba7105197ddc2da2f23997` of `fix/triton-python-stub-clock-step-crash`, in 33 minutes.
- **In a container of the built image** the reproduction shows no fault in any scenario, and in a container of the image before it (1.0.1) it shows the fault.
- **On the Reference_Device** the continuous workflow ran for 45 minutes while the wall clock took 78 forward steps of 1000 ms or more. 5448 runs completed and none failed. 21 steps fell into a model call, and each of those runs completed. The backend container did not restart.
- **The device at the end** runs LocalServer 1.0.1 again, the build it ran before, which has no fix (the owner's decision of 2026-12-26). Its time service is off and disabled. [2026-12-28: since task 8.4 it runs a build of `main` with the fix, and its time service is on; "Task 8.4" below.]
- **Not verified:** a JetPack 7 device, the components with Triton 2.45.0, and the points under "Not verified" below. [2026-12-31: four of the five components with Triton 2.45.0 have been built since, and two of them checked on a device. A JetPack 7 device is still not verified. "Tasks 13 and 14" below.]

| Requirement | Shown by |
|---|---|
| 2.1 The stub and the backend process keep running, the container does not restart | Device: restart count 0 and the same start time at all 47 samples, no crash dump. Container: `step-forward`, `step-back`, `freeze` |
| 2.2 The run completes or fails with the cause named, and the runs that follow complete | Device: all 21 runs with a step in the model call completed, and `failed` did not change. Container: `step-forward` 20 of 20 |
| 2.3 A stub that is reported although it is alive does not crash either process | Container: `stall`. The stub is ended, the runs fail with the cause named, and they complete after the model is loaded again |
| 3.1 Without a step, the same results in the same time | Device: the same 41 detections, median 150 ms against 145 ms over 20 runs. Container: the median time of a run within 2.3 % in 3000 runs, and within 0.03 % for a model of 40 ms |
| 3.2 A stub that has ended or does not answer is reported and the run fails | Container: `stall` and `kill` |
| 3.3 The backend is started again after it ends for another reason | Not touched by the change, and not tested |

## Task 4: the build (2026-12-26)

Through the Build Fleet of the non-production Portal, by `.kiro/steering/builds.md`.

- **Before the build.** The two guard suites on a clean clone of the commit: 4 passed, 3 skipped. No other build job was active, and the build server was stopped.
- **The job.** Target `ARM64_NVIDIA`, dedicated mode, source `ce2e2086a47d7bf2afba7105197ddc2da2f23997`. Started 22:50:36, succeeded 23:23:41: 33 minutes 5 seconds. It published version 1.0.2. The build server ran for 37 minutes and was stopped at 23:24:53.
- **Which steps ran again.** The server still held the layers of the build of 2026-12-25. The SDK builder image kept its layers up to step 22 of 32 and ran again from step 23, the `COPY` of `patches/edgeml-triton-python-backend-r25.11.diff`. The backend image ran again from its copy of the application files (step 76 of 101). A full build of this target took 3 hours 3 minutes (`arm64-nvidia-support`, task 16.1).
- **The patch in the build.** Step 24 of the builder image, which is step 14 of `src/edgemlsdk/Dockerfile.jp7`, logged `Cloning into 'build/python'...`, then `b3ff519 fix: Fix SEGFAULT in BLS Model Loading (#420) (#421)` for the clone's commit, then `backend "python" at tag/branch "r25.11"`. It took 5 minutes 53 seconds. The step ends with an error when `git apply` or one of its two `grep` checks fails, and it went on.
- **The gates.** `Backend unit tests passed.` at 23:05:27, after the gates that every build runs. `Component published successfully (ECR + S3): aws.edgeml.dda.LocalServer.arm64Nvidia v1.0.2` at 23:23:38.
- **After the build.** The component that was checked is the build of `ce2e2086`. The branch then took `main` in (merge commit `1acba7b0`, `main` at `4301d2d5`): pull requests 254, 280, 281 and 282. They change `src/backend/dda_triton/load_watchdog.py`, three build and publish scripts, `.github/dependabot.yml`, tests and documents, and nothing under `src/edgemlsdk/`. The commit after the merge (`4ff7955a`) changes the reproduction's scripts only. So the Triton build of the image and the patch are the same at the branch's head as in the component that was checked. A component from the branch's head was not built.
- **The image.** `/opt/tritonserver/TRITON_VERSION` is 2.63.0. `grep -a -c "It was ended when it stopped answering" /opt/tritonserver/backends/python/libtriton_python.so` prints 1, and 0 in the image of 1.0.1. `libtriton_python.so` has 1253264 bytes (sha256 `a1e0e706...`) and `triton_python_backend_stub` 1463312 bytes (sha256 `d8e28fdc...`).

## Task 5: the reproduction against the built image (2026-12-26)

`test/backend-test/triton_clock_step/run-scenarios.sh`, in containers on an arm64 host without a GPU, against the `flask-app` image of 1.0.2 (`fixed`) and against that of 1.0.1, which has no fix (`unfixed`). With the scripts as they are now, both ended with status 0. The numbers are completed and failed runs.

| Scenario | Built image, 1.0.2 | Image without the fix, 1.0.1 |
|---|---|---|
| `plain` | 6 and 0 | 6 and 0 |
| `step-forward`: 1.5 s forward during a model call | 20 and 0, with three steps | 4 and 2, then the process ended with signal 11 |
| `step-back`: 1.5 s back | 12 and 0 | 12 and 0 |
| `step-900ms` | 12 and 0 | 12 and 0 |
| `stall`: the stub stopped for 2.5 s | 10 and 6. Runs 4 to 9 fail and name the cause, runs 10 to 16 complete after the model is loaded again | 3 and 3, then the process ended with signal 11 |
| `kill`: the stub killed | 9 and 5. Runs 4 to 8 fail and name the cause, runs 9 to 14 complete after the model is loaded again | 9 and 5 |
| `freeze`: the stub and the hosting process stopped together, the hosting process continued first | 14 and 0 | 5 and 8, then the process ended with signal 11 |
| `freeze-stub-first` | 14 and 0 | 12 and 2 |

- **The built image, again.** The scenario set a second time: the same line for every scenario. `step-forward` and `stall` three more times each: 20 of 20 completed each time, and 10 completed and 6 failed each time, with the text of the fix in five lines of the output.
- **The image without the fix, again.** `design.md`, "The reproduction", has the count: 12 tries of `step-forward` and 11 of `stall`. What follows Triton's report differs from try to try.
- **The reproduction was corrected after its first run against the built image.** With the scripts as first committed, `run-scenarios.sh <image of 1.0.1> unfixed` ended with status 1 once, because its `stall` scenario asked for a process that ends with a signal and in that run neither process ended. One try of `step-forward` hung, and the script's time limit did not end it. The commit `4ff7955a` of this change counts each outcome of an image without the fix as the fault and ends a run that hangs. What `fixed` asks for did not change.
- **Run times.** 3000 runs of a model that answers at once, twice: median 0.340 and 0.339 ms in the built image against 0.348 and 0.342 ms without the fix. 400 runs of a model of 40 ms: 40.427 against 40.413 ms. No run failed.

## Task 6: the check on the Reference_Device (2026-12-26 and 2026-12-27)

From 2026-12-26 23:26 to 2026-12-27 01:18. Every check passed. The workflows are those of `arm64-nvidia-support`: the static image workflow of task 16, and the continuous workflow of task 17, which reads a synthetic RTMP stream of the webcam bridge and runs the detector twice a second. The webcam was not used.

### 6.1 The built component on the device

- **Before.** LocalServer 1.0.1, backend healthy, restart count 0. Time service off and disabled, no clock step since 2026-12-25. 20 triggered runs of the static image workflow, one every 0.5 s: 20 completed, each with 41 detections (Egyptian cat 27, tabby 11, tiger cat 3), median 145 ms.
- **The deployment.** Sent through the Portal at 23:34:52. The device reported it as succeeded at 23:36:04.
- **After.** LocalServer 1.0.2 RUNNING, the other components unchanged. Backend healthy, restart count 0, started 23:35:17. In the backend container the `grep` of task 4 prints 1, and the two files of the Python backend have the checksums of the built image. The detector is `READY` on the GPU.
- **Triggered runs.** 20 of 20 completed, each with the same 41 detections, median 150 ms. The first run after the restart took 3.7 s.

### 6.2 The continuous workflow with the time service off

The bridge ran with its clip-only configuration and a time limit, and listened on `127.0.0.1` only. Version 1 of the continuous workflow was deployed at 23:44:06 and registered for `arm64_nvidia`. From 23:45:04 to 23:46:04: `running` at all 7 samples, 120 runs completed, none failed, the stream `streaming` with H.264 at 1280x720, decoded by `nvh264dec`. No clock step in that minute.

### 6.3 The same workflow under clock steps

- **The time service.** `systemctl start systemd-timesyncd` at 23:48:21, with a watchdog that would have stopped it after 9000 s. The unit stayed disabled. The service was stopped at 01:01:58, and the watchdog had not acted.
- **The steps.** A monitor on the device read the clocks throughout. While the service was on, the wall clock took 131 forward steps and none back, 133.5 s in sum, about 33 s apart. The first 44 were of 548 to 953 ms. The first of 1000 ms or more came at 00:13:41.942 (+1271 ms), 25 minutes after the service was switched on. `.agents/tasks/triton-python-stub-clock-step-crash/logs/device-files/clock-monitor.out` has each step with its size.
- **The window.** From that step to 01:01:00, with one sample a minute, paced by the monotonic clock: 47 samples, 45 minutes.

  | What | Result |
  |---|---|
  | Forward steps of 1000 ms or more | 78: smallest 1005 ms, median 1168 ms, largest 1271 ms. 8 more of 818 to 999 ms |
  | State of the workflow | `running` at every sample |
  | Runs completed | 5448 (9987 to 15435), 119 to 121 in every minute |
  | Runs failed | 0. The counter read 27 at the first and at the last sample; it carries the failed runs of 2026-12-24 and 2026-12-25 |
  | Backend container | restart count 0, start time 2026-12-26T23:35:17Z and `healthy` at every sample |
  | Crash dumps | none. The folder held the same two files as before the check |
  | Backend log, 23:48:00 to 01:01:21, 150127 lines | no line with `is not healthy`, `Failed to retrieve the response error`, `terminate called`, `length_error`, `Error in triton server` or `It was ended when it stopped answering`. No line of level error or critical |

- **Runs with a step in the model call.** A sampler on the device read the journal's `Clock change detected` lines and, after each, the logs of the newest runs. It kept every run whose log has a gap of 900 ms or more between two lines. The log's stamps are wall clock times, so a step shows as a gap. 21 runs have the gap directly after `Running pipeline main loop`, which is where the run waits for Triton. All 21 completed. Their node times, measured on the monotonic clock, are 35 to 52 ms.

  | Step at | Size of the step | Gap in the run's log | Node time |
  |---|---|---|---|
  | 00:26:27 | 1010 ms | 1044 ms | 52 ms |
  | 00:33:07 | 1066 ms | 1086 ms | 35 ms |
  | 00:35:20 | 1048 ms | 1066 ms | 35 ms |
  | 00:36:27 | 1091 ms | 1117 ms | 40 ms |
  | 00:37:34 | 1198 ms | 1226 ms | 43 ms |
  | 00:38:40 | 1085 ms | 1113 ms | 50 ms |
  | 00:39:47 | 1093 ms | 1121 ms | 41 ms |
  | 00:40:54 | 1103 ms | 1133 ms | 46 ms |
  | 00:42:01 | 1205 ms | 1231 ms | 42 ms |
  | 00:45:22 | 1171 ms | 1198 ms | 39 ms |
  | 00:46:29 | 1135 ms | 1165 ms | 45 ms |
  | 00:47:35 | 1169 ms | 1195 ms | 39 ms |
  | 00:48:42 | 1173 ms | 1201 ms | 41 ms |
  | 00:49:49 | 1174 ms | 1200 ms | 40 ms |
  | 00:50:56 | 1170 ms | 1195 ms | 40 ms |
  | 00:53:10 | 1131 ms | 1153 ms | 35 ms |
  | 00:56:30 | 1191 ms | 1220 ms | 47 ms |
  | 00:57:37 | 1196 ms | 1230 ms | 52 ms |
  | 00:58:44 | 1204 ms | 1230 ms | 42 ms |
  | 00:59:51 | 1225 ms | 1251 ms | 40 ms |
  | 01:00:58 | 1185 ms | 1213 ms | 42 ms |

  On LocalServer 1.0.0 the two runs with a step at this place were the two crashes (`bugfix.md`, "Evidence"). 21 more runs of the window have a gap at a later place of their log, after the model call, and they completed too.

- **How the steps came to fall into model calls.** As the check found the device, they did not. The LocalServer starts a run every 0.5 s by the monotonic clock, and the time service stepped the wall clock every 32.24 s by that clock. So the steps fell at two places of the 0.5 s cycle, about 0.25 s apart, and those places move only slowly. One lay between two runs and the other at the end of a run, after the model call, which takes about 30 ms of the cycle. The first 67 steps of the service all missed the model call, and the 68th, at 00:26:27, fell into one. To move the cycle, the continuous workflow was paused and resumed through the LocalServer API (`POST .../continuous/pause`, `.../continuous/resume`) at the moment that puts the model call on the place of the next step: twice at 00:31:51 and twice at 00:34:53, each pause 0.42 to 0.47 s long. No clock was set. Of the 51 steps from 00:33:07 on, 20 fell into a model call. So 20 of the 21 runs above were brought about by the pauses, and without them the window would have had one. The pauses are inside the window: a pause was shorter than one cycle, and the runs completed in every minute stayed at 119 to 121.
- **The size of the steps.** They were smaller than the 1261 to 1506 ms that a probe measured when the fault was found (`bugfix.md`, "Evidence"). They were above the one second that the backend waits (`design.md`, "The cause, read in the source"), and in a container an image without the fix shows the fault at a step of 1.0 s and not at 0.9 s.
- **Two gaps in the records.** The sampler of the window was stopped by mistake one sample short of 40 minutes and started again 25 s later, so its record has two parts; the counters fit across the 25 s. The sampler of the runs was down for 35 s (00:55:15 to 00:55:50), and one step fell into that time: a run with a gap at that step is not counted. The monitor, the window's samples and the backend's log cover that time.

### 6.4 Afterwards

- **The time service.** Off at 01:01:58: inactive and disabled. The monitor recorded no step in the two and a half minutes after that.
- **The continuous workflow.** Retired with its version 2, deployed at 01:06:59: version 2 `registered`, version 1 `removed`, and no run failed at the retirement. The bridge was stopped at 01:08:20, and its folder has the files it had before the check.
- **LocalServer 1.0.1 again.** Deployed at 01:11:03, succeeded at 01:12:15. Backend healthy, restart count 0, the `grep` of task 4 prints 0, the detector `READY`. The demo workflow `builtin-webcam-detect` was deployed again with its webcam binding. One triggered run of the static image workflow completed in 142 ms with the 41 detections.
- **The end state.** The time service inactive and disabled, the last clock step in the journal at 01:01:31. The registrations and the components are those from before the check. No crash dump was written.
- **Left on the device.** 44 more run folders of the static image workflow and 50 more of the continuous workflow, and the journal's lines of the 131 steps.

## Task 8.4: the Reference_Device on a build of `main` with the fix, and its time service on again (2026-12-27 and 2026-12-28)

From 2026-12-27 20:31 to 2026-12-28 01:57. Every check passed. `main` holds the fix and the Nibbler Inference node since pull request 256 was merged on 2026-12-27. So `aws.edgeml.dda.LocalServer.arm64Nvidia` was built from `main` and deployed to the Reference_Device, the check of task 6 was made again on that build, and then the device's time service was enabled and left on (owner's word of 2026-12-26). The workflows are those of task 6 and the demo workflow `nibbler-inference-demo`. The webcam was not used.

The run's files are in `.agents/tasks/laptop-localserver-fix-and-clock/`: `build.md` has the build, `device-check.md` has every row of the device check with its evidence file, and `logs/` holds the outputs.

### The build

Through the Build Fleet of the non-production Portal, by `.kiro/steering/builds.md`. No file of the repository was changed for it.

- **Before the build.** The two guard suites on a clean clone of the commit: 4 passed, 3 skipped. No other build job was active, and the build server was stopped.
- **The job.** Target `ARM64_NVIDIA`, dedicated mode, source `c0eacd508b9b14846c052c1204bcdfc1df7f773a`, the head of `main`. The commit of task 4 and the commit that 1.0.1 was built from are both among its ancestors. Started 20:46:49, succeeded 21:06:57: 20 minutes 8 seconds. It published version 1.0.3 in the non-production Portal's account, the next patch version, with no version override. The build server ran for 28 minutes and was stopped at 21:08:12.
- **Which steps ran again.** The server still held the layers of the build of task 4, and `src/edgemlsdk` is the same at this commit as at that one. So no step of the SDK builder image ran again: steps 2 to 32 of 32 read `CACHED`. The frontend image came from the cache too. The backend image ran again from step 65 of 101, the copy of the first application folder whose files differ from the commit of task 4.
- **The patch in the build.** The log has step 24 of the builder image with its command, which holds the `git apply` of the patch and the two `grep` checks, and then `CACHED`. The checks did not run in this job, and the log has no line with the clone's commit. The layer is the one that the build of task 4 made, where the step ran and both checks passed. Three things in the two logs show it: the step's command is the same character for character, the builder image that this job exported has the manifest digest and the config digest of the one that build exported, and the Triton packages that were taken out of it have that build's time and sizes. No check of this job read the library inside the published image. The library check on the device, below, is that check.
- **The gates.** `Backend unit tests passed.` at 20:48:54, after the gates that every build runs. `Component published successfully (ECR + S3): aws.edgeml.dda.LocalServer.arm64Nvidia v1.0.3` at 21:06:55.

### The built component on the device

- **Before.** LocalServer 1.0.1, backend healthy, restart count 0, and the `grep` of task 4 prints 0. Time service inactive and disabled. 20 triggered runs of the static image workflow, one every 0.5 s: 20 completed, each with 41 detections (Egyptian cat 27, tabby 11, tiger cat 3), median 158 ms.
- **The deployment.** Sent through the Portal at 22:42:31, with the components of the device's latest deployment and the version of the LocalServer alone changed. The device's own execution of it read as succeeded at 22:44:17.
- **After.** LocalServer 1.0.3 RUNNING. The 14 other components on the device have the versions and the states they had. Backend healthy, restart count 0, started 22:43:02, and its image is the `flask-app` image that the build pushed, by its digest. In the backend container the `grep` of task 4 prints 1, and `/opt/tritonserver/TRITON_VERSION` is 2.63.0. The two files of the Python backend have the sizes and the checksums of task 4 (`a1e0e706...`, `d8e28fdc...`): they are the files that the build of task 4 compiled, which is what a cached step gives. The detector is `READY` on the GPU. The eight workflow registrations and the two keys of the camera bindings shadow are those from before. The time service was still inactive and disabled.
- **Triggered runs.** 20 of 20 completed, each with the same 41 detections, median 148 ms.
- **The Nibbler demo workflow.** `nibbler-inference-demo` sends a static picture to a Nibbler server on the same machine through the Nibbler Inference node. The server is the owner's. It was found with Qwen4-35B-A3B loaded, and it was not started, stopped or reconfigured. Ten triggered runs: three before the deployment, three after it, three with the time service on, and one at the end of the watch. Each completed in 1.1 to 1.4 s, with the node `success` and an answer of 51 to 100 characters, and the backend container kept its start time and restart count through each.
- **The webcam demo workflow was not run.** `builtin-webcam-detect` is registered with its webcam binding as before, and its stream session waits for the stream as before. A run of it switches the laptop's webcam on, and the owner had not been asked for that.

### The check under clock steps

- **The continuous workflow with the time service off.** As in 6.2. The bridge ran with its clip-only configuration and a time limit, and listened on `127.0.0.1` only. Version 1 of the continuous workflow was deployed at 23:18:03. From 23:19:07 to 23:20:07: `running` at all 7 samples, 120 runs completed, none failed, the stream `streaming` with H.264 at 1280x720, decoded by `nvh264dec`. No clock step in that minute.
- **The time service, under a watchdog.** `systemctl start systemd-timesyncd` at 23:21:17, after a watchdog had been started that would have stopped the service 10800 s later. The unit stayed disabled, so a restart of the distribution would have left the service off.
- **The steps.** From then until the service was enabled, at 00:49:32, the wall clock took 153 forward steps and none back, 149.9 s in sum, about 33 s apart: 85 of 1000 ms or more (1002 to 1206 ms) and 68 of 520 to 998 ms. The first of 1000 ms or more came at 23:43:12.205 (+1114 ms), 22 minutes after the service was switched on.
- **The window.** From that step to 00:37:48, with one sample a minute, paced by the monotonic clock: 53 samples, 52 minutes.

  | What | Result |
  |---|---|
  | Forward steps of 1000 ms or more | 64: smallest 1002 ms, median 1079 ms, largest 1185 ms. 35 more of 770 to 998 ms |
  | State of the workflow | `running` at every sample |
  | Runs completed | 6237 (19189 to 25426), 118 to 121 in every minute |
  | Runs failed | 0. The counter read 27 at the first and at the last sample |
  | Backend container | restart count 0, start time 2026-12-27T22:43:02Z and `healthy` at every sample |
  | Crash dumps | none. The folder held the same three files as before the check |
  | Backend log, 23:21:00 to 00:38:35, 159162 lines | no line with `is not healthy`, `Failed to retrieve the response error`, `terminate called`, `length_error`, `Error in triton server` or `It was ended when it stopped answering`. No line of level error or critical |

- **Runs with a step in the model call.** 19 runs have a gap of 900 ms or more in their log at the model call, of 979 to 1186 ms, with node times of 33 to 69 ms. All 19 completed. 18 have the gap directly after `Running pipeline main loop`, and one directly before that line. 21 more runs of the window have a gap at another place of their log, and they completed too. As in 6.3, the steps were put on the model calls: the continuous workflow was paused and resumed through the LocalServer API at 23:54:55 and at 00:00:45, four pauses of 0.42 to 0.46 s, and no clock was set. Before the second of the two the window had 32 steps and none fell into a model call, so all 19 runs were brought about by the pauses.
- **The continuous workflow's whole time with the service on.** Between the readings of 23:21:42 and 00:40:10, 78 minutes, it completed 9153 runs and none failed, under 136 clock steps, 68 of them of 1000 ms or more.
- **The continuous workflow retired.** With its version 2, deployed at 00:40:51: version 2 `registered`, version 1 `removed`. Two runs failed at the retirement, as five did at the retirement of 2026-12-25 and none at that of 6.4. Both started at 00:41:10, the second in which version 2 was registered, and could not load the compiled pipeline of version 1, whose folder the deployment had removed. They did not reach the model. Before the retirement no run of the workflow failed. The bridge was stopped at 00:42:14, and its folder has the files it had before the check. `builtin-webcam-detect` was deployed again with its webcam binding.
- **Triggered runs with the time service on.** At 00:45, 20 of 20 runs of the static image workflow completed, each with the 41 detections, median 146 ms. One clock step (+1104 ms) fell into the seconds of the warm-up run before them, and none into the 20 runs. No step is known to have fallen into the model call of a triggered run.

### The time service enabled and left on

- **The enabling.** `systemctl enable --now systemd-timesyncd` at 00:49:32 on 2026-12-28, which undoes the switch-off of 2026-12-25. It put the unit's start at boot and its D-Bus alias back and started nothing, because the service ran already. A read right before it showed the service active, the watchdog running and not having acted, the backend container with the start time and the restart count of the deployment, and the `grep` of task 4 at 1. The watchdog was ended once the unit read active and enabled. It had not acted. Nothing else of the distribution's time keeping was changed.
- **The watch.** Six readings ten minutes apart and one at 01:51:07, which is 61 minutes 35 seconds after the enabling and 2 hours 30 minutes after the service was switched on. At each: the service active and enabled, the backend container `healthy` with restart count 0 and the start time 2026-12-27T22:43:02Z, the LocalServer answering as 1.0.3, and the crash dump folder with the three files it had. In those 61 minutes the wall clock took 111 forward steps and none back: 109 of 1000 ms or more (1031 to 1259 ms, median 1096 ms) and two of 969 and 994 ms. At 01:50 one more triggered run of the static image workflow completed with the 41 detections, and one more of the Nibbler demo.
- **What the steps are.** With the service on, the device's clock does what it did before 2026-12-25: a forward step of about a second every 33 s. While the service runs, the kernel's tick value reads below 10000 at most samples (10000 with the service off), and the monotonic clock runs 3.0 % slow against the raw clock in the mean. At each poll, every 32 s, the service steps the wall clock forward by about that loss. So the wall clock is right after each step and up to 1.2 s behind NTP time before the next. What changes the tick value was not found out.
- **The end state**, read from 01:53 to 01:57. LocalServer 1.0.3 RUNNING, with the 14 other components, the eight registrations and the two keys of the bindings shadow as before the deployment. The time service active and enabled. The backend container `healthy` with restart count 0, and the `grep` of task 4 at 1. The bridge stopped, and its folder as before. The webcam was not used at any time: the bridge ran with its clip-only configuration. The build server stopped.
- **Left on the device.** The time service enabled and running; `systemctl disable --now systemd-timesyncd` undoes it. LocalServer 1.0.3 in place of 1.0.1, whose images are no longer on the device: Greengrass removed them at a later deployment, and a deployment back to 1.0.1 would pull them again. The run folders of 69 more runs of the static image workflow, of 10 more of the Nibbler demo and of 2 more of the continuous workflow, and 481 more files (32 MiB) under `/aws_dda/captures`, which are the pinned test picture and frames of the synthetic clip. In the device's `/dev/shm`, which the backend container mounts, staged run folders of the retired continuous workflow (24 MiB) and two shared memory files of the model runtime (14 MiB). They stay when the container is replaced and go when the WSL distribution restarts. At the owner's Nibbler server, the requests of the ten runs and of this run's reads of its state. The journal's lines of the clock steps, which go on.
- **A crash of the Systems Manager agent, not of DDA.** At 22:49:38 on 2026-12-27 the agent's document worker ended with signal 11 as it started a read-only command of this run, and WSL wrote a crash dump of it (10 MB). The command returned no output, and the same read succeeded four minutes later. The backend container kept its start time and restart count 0. The crash dump folder holds three such dumps of the agent since then; the other two are of 2026-12-23 and 2026-12-24. None was removed. No dump of a DDA process was written during this task.
- **Clock steps with the time service off.** The journal has four `Clock change detected` lines of 2026-12-27 between 05:40 and 15:34, after the service had been switched off at 01:01:58 (6.4). Between the reads of 2026-12-26 23:26 and 2026-12-27 22:35 the wall clock gained 9 h 55 min on the device's uptime counter, and the 131 steps of task 6 account for 133.5 s of that. If the journal has every step, these four add up to about 9 h 53 min: steps of hours, of the kind a laptop shows when it wakes. Which step was how large was not measured. The backend of LocalServer 1.0.1, which has no fix, kept its start time and restart count 0 through them. By the runs on record no workflow ran in those hours, so no model call was open. This is a first observation of the clock after the laptop sleeps, and not a test of it.
- **Not shown by this task.** A step back: the clock took none. A stub that stalls or ends, on the device. A clock step inside the model call of a triggered run. The webcam demo workflow on this build. The clock after the laptop sleeps or the distribution restarts with the service enabled. And the two `grep` checks of the Triton step did not run in the job that built 1.0.3: they ran in the build of task 4, whose layer this build took.

## Tasks 13 and 14: the builds of the Triton 2.45.0 components and of `arm64JP7`, and the checks on devices (2026-12-29 to 2026-12-31)

After the owner's word (`design.md`, "Owner Decisions"). Five components were built through the Build Fleet of the lab's Portal, one job at a time, each from the pushed head of the branch, by `.kiro/steering/builds.md`. The reproduction of task 11 ran against each built image. Two devices were checked: a Dell workstation with NVIDIA GPUs (`amd64Nvidia`) and a Jetson AGX Orin (`arm64JP6`). A third, a Jetson AGX Thor (`arm64JP7`), was visited and could not be checked. All times are UTC.

The run's files are in `.agents/tasks/triton-clock-step-variants-and-reload/`: `verification-log.md` has every build and every row of each device check with its evidence file, `logs/` holds the outputs, `device/` the scripts that ran on a device. How a device is reached is in the operator's record, outside the repository.

### Outcome

- **Built:** `amd64Nvidia` 1.0.20, `arm64JP6` 1.0.104, `arm64JP5` 1.0.69, `amd64` 1.0.64 and `arm64JP7` 1.0.69, each from commit `5bb7ca09`. In a container of each built image the reproduction shows no fault, and the LocalServer loads the model again after its stub was ended.
- **Checked on a device, and passed:** `amd64Nvidia` 1.0.20 on the Dell and `arm64JP6` 1.0.104 on the Orin. On each: 252 clock steps of 1.5 s forward and 252 back in 42 minutes, 5280 of 5280 runs completed, and no restart of the backend container; and with the stub of the workflow's model stopped and then killed, the LocalServer loaded the model again by itself both times.
- **Not checked on a device:** `arm64JP7`, because the lab's JetPack 7 device cannot start a model component as it is set up; `arm64JP5` and `amd64`, for which the owner's word names no device. `arm64` was not built.
- **No device runs a build of this change.** By the owner's word each device was put back on the version it ran before.
- **One side effect on a checked device.** After the Orin's time service was started again, the device's clock was up to 86 ms from NTP for about 50 minutes, until the service had settled; as found it was within a millisecond. One read in that time, 34 minutes after the restore, was outside the check's own bound of 50 ms ("The check on the Jetson Orin AGX").
- **Not shown on a device:** the workflow engine's path under clock steps. On both devices the check workflow was made through the LocalServer API on the device and not deployed through the Portal ("Not verified").
- **In the account that built them, none of the five versions is the newest of its component.** Another change's builds followed on 2026-12-30 and 2026-12-31, from a commit that holds neither the patch for `r24.04` nor the reload. A device that is given the newest version does not get this change until it is on `main` and built from there.
- **The builds are of commit `5bb7ca09`.** The branch took `main` in again after them, on 2026-12-31. `main` had gained among other things the model-control listener (pull request 300), through which a model component's own scripts ask the backend to load and unload its model. The reload does not use it. No build holds both, and the two have run together in the repository's test suites only.

| Requirement | Shown by |
|---|---|
| 2.1 The stub and the backend process keep running, the container does not restart | Two devices: the same backend container at every poll through 504 clock steps each, restart count 0, no crash dump. Container, each of the five built images: `step-forward`, `step-back`, `freeze` |
| 2.2 The run completes or fails with the cause named, and the runs that follow complete | Two devices: 5280 of 5280 runs each, and all 50 and all 146 runs with a step inside the model call completed. Container: `step-forward` 20 of 20 |
| 2.3 A stub that is reported although it is alive does not crash either process | Two devices: the stub stopped for 2.5 s and continued; the backend container unchanged, no crash dump. Container: `stall` |
| 2.4 The model is loaded again by itself, without a restart of the backend, and the runs that follow complete | Two devices: after the stopped stub and after the killed stub the model was `READY` again after 5.0 s (the Dell) and 4.0 s (the Orin), and every run after the refused ones completed. Container, each of the five built images: `reload` |
| 2.5 At most three reloads in an hour, each logged, and the point at which it stops | Two devices: the two reloads are logged as 1 and 2 of at most 3; the limit was not reached on a device. Container, each of the five built images: `ensemble-kill-limit`. The unit tests of task 10.2 |
| 3.1 Without a step, the same results in the same time | Two devices: 20 triggered runs give the result they gave on the version before, median 143 ms against 146 ms (the Dell) and 232 ms against 231 ms (the Orin) |
| 3.2 A stub that has ended or does not answer is reported and the run fails | Two devices: in each of the four passes the run in flight failed, and the log names the stub. Container: `stall`, `kill` |
| 3.3 The backend is started again after it ends for another reason | Not touched by the change, and not tested |
| 3.4 No unload or load without a report; starting and stopping a model works as today | Two devices: no line of the reload in the log of the 42 minutes under clock steps, and the stub processes of the other models untouched by the two reloads. Starting and stopping a model through the LocalServer was not tried on a device |
| 3.5 The load watchdog and self-heal decide by their own rules | Not tried on a device: no model load stalled during a check |

### The builds

| Component | Target | Version | Commit | Job, from start to end | What its log shows |
|---|---|---|---|---|---|
| `aws.edgeml.dda.LocalServer.amd64Nvidia` | `AMD64_NVIDIA` | 1.0.20 | `5bb7ca09` | 2026-12-29 23:04:04 to 23:22:41, 18.6 min | the Triton step ran; clone at `c848884` |
| `aws.edgeml.dda.LocalServer.arm64JP6` | `JP6` | 1.0.104 | `5bb7ca09` | 2026-12-30 04:23:04 to 05:08:33, 45.5 min | the Triton step ran; clone at `c848884` |
| `aws.edgeml.dda.LocalServer.arm64JP5` | `JP5` | 1.0.69 | `5bb7ca09` | 2026-12-30 05:15:32 to 05:40:52, 25.3 min | the Triton step ran; clone at `c848884` |
| `aws.edgeml.dda.LocalServer.amd64` | `AMD64` | 1.0.64 | `5bb7ca09` | 2026-12-30 05:46:33 to 05:52:03, 5.5 min | the Triton step came from the cache: the layers of the `AMD64_NVIDIA` job |
| `aws.edgeml.dda.LocalServer.arm64JP7` | `JP7` | 1.0.69 | `5bb7ca09` | 2026-12-30 06:23:34 to 09:38:32, 195.0 min | the Triton step ran; clone at `b3ff519` |

- **What each log of the four Triton 2.45.0 jobs has.** `Source synced to 5bb7ca09`. The Triton step with its command in this order: the apply of `edgeml-triton-python-backend.diff`, the check of its source text, the apply of `edgeml-triton-python-backend-r24.04-clock-step.diff`, the check for `RunUntilSteadyDeadline`, the build with `--no-force-clone`, and the two checks of the built `libtriton_python.so`. No line of a failed patch and no failed step. The two checks of the installed packages, the seven gates, `Backend unit tests passed.` and `Component published successfully`.
- **`amd64`.** Its job took the Triton step and the two library checks from the server's cache, so they did not run in that job. The layers are those of the `AMD64_NVIDIA` job, on the same server and from the same commit: the three commands are the same in both logs, character for character, and the two images hold the same two files of the Python backend, by checksum.
- **`arm64JP7`.** The Triton step of `Dockerfile.jp7` ran: the clone of `python_backend` at `r25.11`, the apply of `edgeml-triton-python-backend-r25.11.diff`, the check for `RunUntilSteadyDeadline`, the build with `--no-force-clone`, and the check of the built library. The same package checks, gates and unit tests as the others. The job took 195 minutes because the server held none of the backend image's layers past its fifth step, so the backend image was built again, the compile of vLLM among it. This is the first build of `arm64JP7` with the reload.
- **Before each job** the two guard suites passed on a clean clone of the commit (4 passed, 3 skipped), no other job was active on the fleet, and no build ran on the machine that submitted it. [2026-12-31, after the review of that day: two seconds after the `JP5` job was submitted, on the fleet's JetPack 6 server, other work submitted an `AMD64_NVIDIA` job on the fleet's x86_64 server, and the two ran side by side for nine minutes, until 05:24:32, where `.kiro/steering/builds.md` asks for one build at a time; they shared no server and no component, nothing was changed, and the published version is the expected 1.0.69.]

### The reproduction against each built image

| Image | How it ran | `fixed` | `reload` | The version before, `unfixed` |
|---|---|---|---|---|
| `amd64Nvidia` 1.0.20 | through qemu | status 0 | status 0 with more runs | not run |
| `arm64JP6` 1.0.104 | natively, its layers merged into one | status 0 | status 0 | 1.0.103: status 0, the fault shows |
| `arm64JP5` 1.0.69 | natively | status 0 | status 0 | 1.0.68: status 0, the fault shows |
| `amd64` 1.0.64 | through qemu | status 0 on the second pass | status 0 with more runs | not run |
| `arm64JP7` 1.0.69 | natively | status 0 | status 0 | not run |

- **In a container of each image:** `/opt/tritonserver/TRITON_VERSION` is 2.45.0, or 2.63.0 for `arm64JP7`; `libtriton_python.so` holds the text of the fix once; and `/dda_triton/stub_reload.py` is the file of the branch, by checksum.
- **`fixed`:** `plain` 6 runs; `step-forward` 20 of 20 with three waits cut short; `step-back` and `step-900ms` 12 of 12; `stall` 10 completed and 6 failed; `kill` 9 and 5; `freeze` and `freeze-stub-first` 14 of 14. The same lines for each image.
- **`reload`, natively, Triton 2.45.0:** `stall-reload` and `kill-reload` 37 completed and 3 failed, `READY again 2.0s`; the two ensemble scenarios 35 and 5, `READY again 3.0s`; `ensemble-kill-limit` 48 and 26, with reloads 1, 2 and 3 and the limit's line once.
- **`reload`, natively, Triton 2.63.0 (`arm64JP7`):** the four single reloads 29 completed and 11 failed each, `READY again 6.0s`; `ensemble-kill-limit` 30 and 44, with reloads 1, 2 and 3 and the limit's line once. These are the numbers that `design.md`, "What was measured", has for Triton 2.63.0.
- **`unfixed`, the version before:** `step-forward` and `stall` end the server process with signal 11.
- **Through qemu** a model loads in about 19 s where an arm64 host takes 3 s. `run-scenarios.sh <image> reload` as it is asks for the ensemble's runs to complete within 40 and 74 runs, so its three ensemble scenarios fail there. They pass with 120 and 290 runs: `READY again` after 18.5 to 19.9 s, reloads 1, 2 and 3, the limit's line once. And once in seven passes the scenario `stall` of `fixed` did not show a failed run: the stub, stopped for 2.5 s, continued before the backend's health check had given up on it, and the run completed. The check gives up after 1.7 s on an arm64 host and after 1.9 s through qemu. The reproduction's `README.md` has both.
- **The JetPack 6 images** have 129 layers since 1.0.100, and the Docker of the reproduction's host takes 125. They ran there with their layers merged into one, file for file: the merge was tried on an image that Docker does pull, where the pulled image and the merged one have the same 100,671 paths with the same contents.

### The check on the Dell workstation: `amd64Nvidia` 1.0.20 (2026-12-30, 02:52 to 04:19)

Every row passed. A Dell Precision 7920 with NVIDIA GPUs, Ubuntu 20.04, Triton 2.45.0.

- **As found.** `amd64Nvidia` 1.0.5, backend restart count 0, the text of the fix 0 times in `libtriton_python.so`. Four vision models `READY`, no workflow. `systemd-timesyncd` active and enabled, the clock within a millisecond of NTP.
- **The check workflow** was made on the device through the LocalServer API, because the Portal cannot deploy a workflow with a model to this device: its registry has `yolo_test` for no x86-64 target with CUDA. A test picture pinned on the static image camera, one image source, one workflow with the device's own `model-yolo-test-x86-64-cuda`. On 1.0.5: 20 of 20 triggered runs completed, median 146 ms, one result for all 20.
- **The deployment.** Through the Portal, with the nine components of the device's latest deployment and the version of the LocalServer alone changed. The device reported it as succeeded after 2 min 53 s; DDA gave no answer for 15 s. Afterwards: 1.0.20 RUNNING, the backend healthy with restart count 0, the text of the fix once, `stub_reload.py` the file of the branch, the four models `READY`. The effective configuration of the twelve components differed from the one found in the LocalServer's version and in nothing else.
- **Triggered runs on 1.0.20.** 20 of 20 completed with the result of before, median 143 ms. Then 120 of 120 at two a second without a clock step, median 141 ms.
- **Under clock steps.** The time service was stopped, with a guard on the device that would have put it back after 58 minutes whatever happened. For 42 minutes root set the wall clock 1.5 s forward and, five seconds later, 1.5 s back, one such pair in every ten seconds: **252 forward steps and 252 back**. Runs of the workflow at two a second through all of it: **5280 runs, 5280 completed, none failed**, median 142 ms, the longest 293 ms. **The backend container was the same at each of 42 polls and 43 minute samples: restart count 0, the same start time, healthy.** By the backend's log, **25 runs had a forward step inside the model call and 25 a back step; all 50 completed.** In the 241,995 lines of the log of that time: no line of the fault (`is not healthy`, `Failed to retrieve the response error`, `terminate called`, `length_error`, `Error in triton server`), no line of level error, no reload. No crash dump.
- **The clock put back.** The stepper ended with the clock 7 microseconds from where it began. The time service was started again, active and enabled as found. The guard was cancelled and had not acted. The clock was within about a millisecond of NTP at the two reads after it, seconds and eighteen minutes later.
- **The stub stopped.** During runs at two a second, `SIGSTOP` to the stub of the workflow's model and `SIGCONT` 2.5 s later. The run in flight failed (HTTP 400). The log: `Stub process ... is not healthy.` 2.2 s after the stop, the WARNING `Loading the model again: automatic reload 1 of at most 3 in an hour`, and **`is READY again 5.0s after its stub was ended`**. Eleven runs in between were refused by the readiness gate (HTTP 503: three with `state UNLOADING`, eight with `state UNAVAILABLE. The model failed to load; redeploy or restart its model component.`, although no load had failed). The 195 runs after them completed. New stub processes; the backend container unchanged; the three other models `READY` throughout, their stub processes untouched.
- **The stub killed.** The same with `SIGKILL`: the run in flight failed, the WARNING with `automatic reload 2 of at most 3 in an hour`, **`READY again` after 5.0 s**, six runs refused, the 196 after them completed. The backend container unchanged, restart count 0. This is what the Triton 2.45.0 components did not do before: with the fix and without the reload, the model would have stayed down.
- **At the end.** The workflow, its 6049 results, the image source and the pin deleted through the LocalServer API; the result files that the API's delete leaves (24,196 files, 1.1 GB) removed by root. The device back on 1.0.5 through the Portal (the owner's word): the four models `READY`, **the effective configuration equal to the one found**, the time service active and enabled as found. Left on the device: the two images of 1.0.20 and log lines.

### The check on the Jetson Orin AGX: `arm64JP6` 1.0.104 (2026-12-31, 03:53 to 05:42)

Every row passed. One reservation: the device's time keeping needed about 50 minutes to settle after the check, and one read of the clock in that time was outside the bound of 50 ms ("An after-effect on the device's time keeping" below). An NVIDIA Jetson AGX Orin Developer Kit, Ubuntu 22.04, JetPack 6, Triton 2.45.0.

- **As found.** `arm64JP6` 1.0.101, backend restart count 0, the text of the fix 0 times in `libtriton_python.so`. Three vision models `READY`. Three workflows of the device's owner, one of them a continuous demo workflow that was paused, with 192 clips. `systemd-timesyncd` active and enabled, the clock within a millisecond of NTP.
- **The check workflow** was made on the device through the LocalServer API, as on the Dell: one image source for the static image camera, whose pinned picture was the owner's and was used as it was, and one workflow with the device's own `model-yolo-test-jetson-xavier-jp6`. On 1.0.101: 20 of 20 triggered runs completed, median 231 ms, one result for all 20.
- **The deployment.** Through the Portal, with the components of the device's latest deployment and the version of the LocalServer alone changed. The Portal added one component by itself, a plugin that one of the owner's workflows depends on, at the version the device had. The device reported the deployment as succeeded after 7 min 23 s, the image's pull among it; DDA gave no answer for 13 s. Afterwards: 1.0.104 RUNNING, the backend healthy with restart count 0, the text of the fix once, `stub_reload.py` the file of the branch, the three models `READY`. The effective configuration of the fifteen components differed from the one found in the LocalServer's version and in nothing else.
- **Triggered runs on 1.0.104.** 20 of 20 completed with the result of before, median 232 ms. Then 120 of 120 at two a second without a clock step, median 233 ms.
- **Under clock steps.** The time service was stopped, with a guard on the device that would have put it back after 58 minutes. For 42 minutes root set the wall clock 1.5 s forward and, five seconds later, 1.5 s back, one such pair in every ten seconds: **252 forward steps and 252 back**, each seen by a monitor on the device. Runs of the workflow at two a second through all of it: **5280 runs, 5280 completed, none failed**, median 233 ms, the longest 391 ms. **The backend container was the same at each of 43 polls and 43 minute samples: restart count 0, the same start time, healthy.** By the backend's log, **74 runs had a forward step inside the model call and 72 a back step; all 146 completed.** In the 243,630 lines of the log of that time: no line of the fault and no reload. The only lines of level error were the device's own, there before the window too: one of the owner's workflows is registered as invalid and the LocalServer says so every five seconds. No crash dump.
- **The clock put back.** The stepper ended with the clock 14 microseconds from where it began. The time service was started again, active and enabled as found; the guard was cancelled and had not acted. Six seconds after the start the clock was within a millisecond of NTP.
- **An after-effect on the device's time keeping.** The service's first measurement came after 43 minutes without one and found the clock 19 ms off; that moved its frequency estimate from -28.5 ppm to -168.7 ppm. The service needed six more measurements and 50 minutes to come back, and the clock moved against NTP meanwhile: 26 ms behind after 3 minutes, 34 ms after 18, **86 ms behind after 34 minutes, the largest offset read**, 12 ms behind after 40, and 38 ms ahead at the last read, after 51 minutes, when the frequency estimate (-29.5 ppm) and the poll interval were back at the values found. The clock was slewed and never set. As found it had been within a millisecond, with a jitter figure of the service of 31 ms. The check's own criterion for this point, the clock within 50 ms of the offset found, did not hold at the read after 34 minutes. Nothing was done about it: a restart of the service or a set clock was not in the owner's word. On the Dell the same mechanism moved the estimate by 5 ppm, because its clock was 0.7 ms off when the service started again.
- **The stub stopped.** During runs at two a second, `SIGSTOP` to the stub of the workflow's model and `SIGCONT` 2.5 s later. The run in flight failed (HTTP 400). The log: `Stub process ... is not healthy.` 2.1 s after the stop, the WARNING `Loading the model again: automatic reload 1 of at most 3 in an hour`, and **`is READY again 4.0s after its stub was ended`**. Six runs in between were refused by the readiness gate (HTTP 503). The 317 runs after them completed. New stub processes; the backend container unchanged; the two other models `READY` throughout.
- **The stub killed.** The same with `SIGKILL`: the run in flight failed, the WARNING with `automatic reload 2 of at most 3 in an hour`, **`READY again` after 4.0 s**, six runs refused, the 317 after them completed. The backend container unchanged, restart count 0; the two other models' stub processes untouched.
- **At the end.** The workflow, its 6136 results and the image source deleted through the LocalServer API; the result files that the API's delete leaves (24,544 files, 4.9 GB) removed by root. The device back on 1.0.101 through the Portal (the owner's word): the three models `READY`, **the effective configuration equal to the one found**, and what the owner has on it equal to the start: the registrations, the demo workflow paused with the same counters and no run started, the clips, the image sources and workflows, the pin. Left on the device: the two images of 1.0.104 and log lines. In the account its latest deployment names the plugin, at the version the device has, where the one found did not.

### The Jetson Thor: `arm64JP7` 1.0.69 was not checked on a device (2026-12-30 and 2026-12-31)

- **What stopped it.** The Thor (an NVIDIA Jetson AGX Thor Developer Kit, Ubuntu 24.04, JetPack 7) ran `arm64JP7` 1.0.62 with no model and no workflow. The model for the check, `model-yolo-test-jetson-xavier-jp7` 8.0.0, was deployed through the Portal and did not start: its Startup script, `python3 /aws_dda/model_convertor.py`, runs on the device's host with the system's `python3` and ended with `ModuleNotFoundError: No module named 'google'`. The device rolled the deployment back by itself, and the LocalServer was not touched.
- **The cause is the device's setup.** On Ubuntu 24.04 `pip` may not install into the system `python3`. `station_install/setup_station.sh` installs `python3-protobuf` from the distribution on such a host since 2026-12-24 (commit `a702ba80`). The Thor had been set up two days before, and no vision model had been deployed to it until this check. As it is, no model component starts on it, on any LocalServer version.
- **The owner's decision** (2026-12-31): nothing is installed on the Thor in this work, and it gets no second visit. The device check of `arm64JP7` stays open (tasks 8.1 and 14.3).
- **No clock was set on the Thor, no stub was signalled, and 1.0.69 was not deployed to it.** It was put back as found: a pinned test picture and a scratch directory of the check removed, and one more deployment through the Portal, so that its latest deployment is one that succeeded and names what it had. The account's patch schedule rebooted it once in between.
- **What stands for `arm64JP7`:** the build 1.0.69 from this change, and the reproduction against its image: `fixed` and `reload` with status 0. That is the first build of this component with the reload, and the first time the reproduction ran against a built image of it.

### Seen during the checks, and not part of this change

- **The readiness gate's sentence during a reload** is as `design.md` describes it under "What an operator sees". While the LocalServer loads a model again, a triggered run that arrives is refused with HTTP 503: with `state UNLOADING` during the unload, and after it with `state UNAVAILABLE. The model failed to load; redeploy or restart its model component.`, although no load failed and the model comes back by itself. That second text met 8 and 5 runs on the Dell and 5 and 5 on the Orin, at two runs a second. The runs that came after them waited for the load and completed.
- **A workflow that the Portal deployed cannot be taken off a device through the Portal.** Its component copies the workflow into a folder on the device, and nothing removes that folder when the component is removed from the device's deployment, so the workflow stays registered. That is why the Orin's check workflow was made through the LocalServer API. Found by reading the Portal's packager and the component's recipe. The Orin's own state fits: it holds a registered workflow whose component is not in its deployment.

## Not verified

- **A JetPack 7 device.** `aws.edgeml.dda.LocalServer.arm64JP7` builds from the same file and takes the patch at its next build. It was not built and not run on a device here (owner's decision of 2026-12-26, `design.md`, "Owner Decisions"). In a container of a JetPack 7 image (1.0.62) the reproduction shows the fault, and with the patched files in place of the image's own it shows none. [2026-12-31: built since, as 1.0.69, with the reload; in a container of the built image `fixed` and `reload` pass. Still not run on a JetPack 7 device: "The Jetson Thor" above.]
- **The components with Triton 2.45.0** (`arm64JP5`, `arm64JP6`, `amd64`, `amd64Nvidia`, `arm64`). They do not take this patch and have a related fault (`design.md`, "Variants"). [2026-12-31: they have a patch of their own and the reload. `amd64Nvidia` and `arm64JP6` were built and checked on a device; `arm64JP5` and `amd64` were built and run in a container, not on a device; `arm64` was not built. "Tasks 13 and 14" above.]
- **A stub that stalls or ends, on a device.** Shown in a container of the built image only (`stall`, `kill`). [2026-12-31: shown on two devices with Triton 2.45.0, each time followed by the reload. Not shown on a device with Triton 2.63.0.]
- **A step back, on a device.** The device's clock took none. Shown in a container only (`step-back`). [2026-12-31: 252 steps back on each of two devices with Triton 2.45.0, set by the check. Not on a device with Triton 2.63.0.]
- **Triggered runs under clock steps.** The triggered runs of 6.1 ran with the time service off. A triggered run makes the same model call. [2026-12-28: 20 triggered runs of the static image workflow completed with the time service on, with one clock step in that time; see "Task 8.4". No step is known to have fallen into the model call of a triggered run.]
- **The clock after the laptop sleeps or the distribution restarts.**
- **A device that keeps the build with the fix and has its time service on for good.** The Reference_Device ran the fix for about an hour and a half, 71 minutes of it with the time service on. [2026-12-28: the Reference_Device keeps 1.0.3 with its time service enabled; "Task 8.4" has its first three hours on that build, two and a half of them with the time service on.]
- **3.3.** That Docker starts the backend again after it ends for another reason, and that a continuous workflow resumes by itself, is not touched by the change and was not tested.
- **[2026-12-31] The workflow engine's path under clock steps, with the reload.** On the Dell and the Orin the check workflow was made through the LocalServer API on the device, so its runs took the path of a workflow made on the device. A workflow that the Portal deploys is run by the workflow engine. The model call into Triton and the reload are the same code on both paths. The Reference_Device's checks of 2026-12-26 to 2026-12-28 took the engine's path, with Triton 2.63.0 and without the reload.
- **[2026-12-31, after the review of that day] A continuous workflow through a reload.** Both device checks ran triggered runs, and the Orin's continuous demo workflow stayed paused. A triggered run that arrives during a reload is refused. A continuous workflow waits at its model gate instead, and the gate asks for a load of the model itself 15 s after it first sees the model `UNAVAILABLE`. No continuous workflow has run through a reload, on a device or in a container, and what the reloader does when another request has loaded the model meanwhile has run in one unit test alone. The check of task 8.7 runs one through a reload.
- **[2026-12-31] The reload on a device with Triton 2.63.0.** No build of `arm64Nvidia` has the reload, and `arm64JP7` 1.0.69 ran in a container only. So the unload that Triton 2.63.0 does not finish (task 8.5) has not been seen on a device.
- **[2026-12-31] The limit of three reloads in an hour, on a device.** Each device check ended a stub twice. The limit is covered by the unit tests and by the scenario `ensemble-kill-limit` in a container.
- **[2026-12-31] A device that keeps a build with the reload.** Each checked device ran its build for about an hour and went back.
- **[2026-12-31] `arm64JP5` and `amd64` on a device, and `arm64` at all.**
- **[2026-12-31] A build of the branch as it is pushed.** The five builds and both device checks are of commit `5bb7ca09`. The branch holds `main` of 2026-12-31 since, with the model-control listener among it ("Tasks 13 and 14", "Outcome").
