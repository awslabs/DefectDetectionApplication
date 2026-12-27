# Verification Notes: a step of the wall clock during a model call

Results of tasks 4 to 6 of `tasks.md`: the build of `aws.edgeml.dda.LocalServer.arm64Nvidia` with the patch, the reproduction against the built image, and the check on the Reference_Device. All times are UTC.

## Reference_Device

The Reference_Device of `arm64-nvidia-support`: an ASUS ProArt P14 (NVIDIA RTX Spark), Ubuntu 24.04 under WSL2. Commands ran as root through AWS Systems Manager Run Command. DDA on the device was changed through a non-production Portal and through the LocalServer API. How the device is reached is in the operator's record, outside the repository.

The run's files are in `.agents/tasks/triton-python-stub-clock-step-crash/`: `verification-log.md` is the running log, `device-check.md` has every row of the device check with its evidence file, and `logs/` holds the outputs.

## Outcome

- **Built.** `aws.edgeml.dda.LocalServer.arm64Nvidia` 1.0.2 in the non-production Portal's account, from commit `ce2e2086a47d7bf2afba7105197ddc2da2f23997` of `fix/triton-python-stub-clock-step-crash`, in 33 minutes.
- **In a container of the built image** the reproduction shows no fault in any scenario, and in a container of the image before it (1.0.1) it shows the fault.
- **On the Reference_Device** the continuous workflow ran for 45 minutes while the wall clock took 78 forward steps of 1000 ms or more. 5448 runs completed and none failed. 21 steps fell into a model call, and each of those runs completed. The backend container did not restart.
- **The device at the end** runs LocalServer 1.0.1 again, the build it ran before, which has no fix (the owner's decision of 2026-12-26). Its time service is off and disabled.
- **Not verified:** a JetPack 7 device, the components with Triton 2.45.0, and the points under "Not verified" below.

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

## Not verified

- **A JetPack 7 device.** `aws.edgeml.dda.LocalServer.arm64JP7` builds from the same file and takes the patch at its next build. It was not built and not run on a device here (owner's decision of 2026-12-26, `design.md`, "Owner Decisions"). In a container of a JetPack 7 image (1.0.62) the reproduction shows the fault, and with the patched files in place of the image's own it shows none.
- **The components with Triton 2.45.0** (`arm64JP5`, `arm64JP6`, `amd64`, `amd64Nvidia`, `arm64`). They do not take this patch and have a related fault (`design.md`, "Variants").
- **A stub that stalls or ends, on a device.** Shown in a container of the built image only (`stall`, `kill`).
- **A step back, on a device.** The device's clock took none. Shown in a container only (`step-back`).
- **Triggered runs under clock steps.** The triggered runs of 6.1 ran with the time service off. A triggered run makes the same model call.
- **The clock after the laptop sleeps or the distribution restarts.**
- **A device that keeps the build with the fix and has its time service on for good.** The Reference_Device ran the fix for about an hour and a half, 71 minutes of it with the time service on.
- **3.3.** That Docker starts the backend again after it ends for another reason, and that a continuous workflow resumes by itself, is not touched by the change and was not tested.
