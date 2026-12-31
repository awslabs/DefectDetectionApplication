# Bugfix Requirements Document

## Introduction

A step of the device's wall clock during a model call takes the LocalServer backend down. Triton reports the model's Python backend stub as not healthy although the stub is working, every run from then on fails, and seconds later the stub and the backend process both crash. Docker starts the backend container again.

The fault was found on 2026-12-24 on the Reference_Device of `arm64-nvidia-support` (an ASUS ProArt P14, Ubuntu 24.04 under WSL2) with `aws.edgeml.dda.LocalServer.arm64Nvidia` 1.0.0, during the device run for the stream camera feature floor (task 17 of that spec). That device's wall clock was stepped forward by about a second every 33 seconds while its time service ran, and a continuous workflow at 2 runs a second crashed the backend twice in 11 minutes. The fault is not specific to that architecture's feature: every workflow with a model makes the same call.

The owner decided on 2026-12-25 to keep the `arm64_nvidia` entry of the stream camera feature floor and to have this crash tracked separately. This document is where it is tracked. It records the defect and what a fix has to hold. The cause and the fix are in `design.md`, and the work is in `tasks.md` (2026-12-26).

The device record is `.kiro/specs/arm64-nvidia-support/verification-notes.md`, "Task 17", section "The limit". Its evidence folder is `.agents/tasks/spark-p14-builtin-camera/`, where `verification-log.md` is the running log and `logs/gdb/` holds the call stacks.

## Evidence (Reference_Device, LocalServer.arm64Nvidia 1.0.0, 2026-12-24 and 2026-12-25)

All times are UTC. The model is `model-resnet18-cam-detector-arm64-cuda`, an ONNX detector that Triton 2.63.0 serves through its Python backend.

- **Two crashes under a continuous workflow.** The workflow read a synthetic RTMP stream and ran the model twice a second.
  - First: 210 runs completed in 1 minute 58 seconds. At 21:57:10.03 the backend logged `Error in triton server: (TRITONSERVER_ERROR_NOT_FOUND) in ensemble 'model-resnet18-cam-detector-arm64-cuda', Stub process 'base_model-resnet18-cam-detector-arm64-cuda_0' is not healthy.` Every run from then on failed, 18 in all, the later ones with `Failed to retrieve the response error.` At 21:57:18 the model's stub process (`triton_python_backend_stub`) ended with signal 6 (`terminate called after throwing an instance of 'std::length_error'`) and the backend's main process, which hosts Triton, with signal 11. The container exited with code 139 and Docker started it again at 21:57:54.
  - Second: 693 more runs completed in 6 minutes, then the same sequence: `is not healthy` at 22:06:05.89, six failed runs, both processes crashed at 22:06:08, the container started again at 22:06:27.
- **Both crashes began at a clock step.** The distribution's journal has a `systemd-resolved` line `Clock change detected` for each step of the wall clock.

  | Event | Its time (backend log) | The nearest step (journal) |
  |---|---|---|
  | First crash: `Stub process ... is not healthy` | 21:57:10.030 | 21:57:10.028 |
  | Second crash: the same error | 22:06:05.893 | 22:06:05.893 |

  In the two runs that were in flight, the log's time stamps (wall clock) put 1415 and 1232 ms between the request to Triton and the error. The node durations of the same runs (monotonic clock) are 181 and 37 ms. So Triton did not wait a second for the stub: it gave up after at most 0.18 s of real time.
- **The steps.** A probe over 200 s with a reading every 5 ms saw six steps forward of 1261 to 1506 ms, 32.2 s apart. `systemd-timesyncd` set the clock to NTP time at each poll, while something outside the distribution steered it to a time 0.76 s behind NTP time. While the workflow ran, the clock was stepped 4 times before the first crash and 11 times before the second. The fourth and the eleventh step hit.
- **Where the processes died.** WSL wrote a crash dump of each process. Both crashes have the same two stacks. The stub: `std::length_error` in `triton::backend::python::CorrelationId::LoadFromSharedMemory`, under `InferRequest::LoadFromSharedMemory` and `Stub::ProcessRequests`. The backend process, in a Triton backend thread: `boost::interprocess::rbtree_best_fit` allocation under `triton::backend::python::PbTensor::SaveToSharedMemory` (`libtriton_python.so`). The stub read a request out of the shared memory pool that held garbage, and the backend died allocating room for the next request in the same pool.
- **The library.** `libtriton_python.so` of the image holds the messages `is not healthy`, `Failed to obtain the health mutex` and `Failed to retrieve the response error`, and no message about restarting an unhealthy stub.
- **Without clock steps the same workflow runs.** With `systemd-timesyncd` stopped (2026-12-25, 01:12 to 01:48) the clock took no step and the workflow completed 2,784 runs in 26 minutes with no failed run and no restart. On 2026-12-25 at 06:40:50 the owner had the service switched off for good on the device. With it off, the workflow was run again that day from 14:46:57 to 15:09:55: 2,401 runs completed in the 20 minutes that were sampled, with no failed run, no restart and no step of the clock ("Task 17", "The owner's decision and the repeat of the continuous check").
- **Triggered runs.** 600 triggered runs of a workflow with the same model, one every 0.5 s, completed with the time service running. Nine steps fell into the test, none of them into a model call, so the test neither showed the crash nor ruled it out for triggered runs.
- **The cost of one crash.** The runs after the step fail. From the crash until the new container was healthy the API did not answer: 41 s the first time and 25 s the second. A continuous workflow was running again by itself within 3 minutes. Under WSL2 each crash also wrote two crash dumps, about 4.6 GB together, into the Windows user's `AppData\Local\Temp\wsl-crashes`.

What is interpretation: that Triton's Python backend waits for a stub's answer against a wall clock deadline, and that the two sides then fall out of step in the shared memory pool, is the reading that fits the logs, the stacks and the timing. It was not read in Triton's source. [2026-12-26: it has been read since. `design.md`, "The cause, read in the source", confirms both parts.]

## Bug Analysis

### Current Behavior (Defect)

1.1 WHEN the device's wall clock is set forward by about a second or more (1.2 to 1.5 s observed) while a model call of a workflow run is in flight THEN the system reports `Stub process '<model>_0' is not healthy` for a stub that is working, and the run fails

1.2 WHEN the stub has been reported as not healthy in this way THEN the system fails every following run of the model (`Failed to retrieve the response error`), and within seconds (3 s and 8 s observed) the model's stub process ends with signal 6 and the backend process that hosts Triton ends with signal 11

1.3 WHEN the backend process has ended in this way THEN the backend container exits with code 139 and is started again by Docker, the LocalServer API does not answer in between, and under WSL2 the host writes a crash dump of each of the two processes

### Expected Behavior (Correct)

2.1 WHEN the device's wall clock is stepped, forward or back, while a model call of a workflow run is in flight THEN the system SHALL keep the stub process and the backend process running, and the backend container SHALL NOT restart

2.2 WHEN the wall clock is stepped while a model call is in flight THEN the system SHALL either complete that run with the model's result or fail that one run with an error that names the cause, and the runs that follow SHALL complete

2.3 WHEN a stub has been reported as not healthy although its process is alive THEN the system SHALL NOT read from or write to the shared memory pool of that stub in a way that crashes either process

2.4 WHEN a model's stub process has been ended because it was reported as not healthy THEN the system SHALL load that model again by itself, without a restart of the backend, and the runs that follow SHALL complete [owner's decision of 2026-12-27]

2.5 WHEN the stub of one model is ended again and again THEN the system SHALL load that model again at most three times in an hour, and SHALL log each reload and the point at which it stops

### Unchanged Behavior (Regression Prevention)

3.1 WHEN the wall clock is not stepped THEN the system SHALL CONTINUE TO return the same model results in the same time as today

3.2 WHEN a stub process has really ended or does not answer THEN the system SHALL CONTINUE TO report it and fail the run

3.3 WHEN the backend process ends for another reason THEN the system SHALL CONTINUE TO be started again by Docker, and a continuous workflow SHALL CONTINUE TO resume by itself

3.4 WHEN no stub has been reported as not healthy THEN the system SHALL NOT unload or load a model for this reason, and starting and stopping a model through the LocalServer SHALL CONTINUE TO work as today

3.5 WHEN a model load stalls THEN the load watchdog and self-heal SHALL CONTINUE TO decide by their own rules

## Not known

- The cause in Triton's code. The reading above was not checked against the source of the Python backend.
- How large a step has to be, and whether a step back does the same. The two crashes happened with steps forward of about 1.4 s.
- Whether the LocalServer variants with another Triton version are affected. The fault was seen on `aws.edgeml.dda.LocalServer.arm64Nvidia` 1.0.0 with Triton 2.63.0 only, and no other device was tried.
- Whether a triggered run can be hit. The exposure is the time Triton waits for the stub, about 40 ms per run with the test picture.

[2026-12-26: `design.md` answers the first, the second and the fourth point, and has what is known of the third under "Variants".]

[2026-12-27: the components with Triton 2.45.0 are affected, and more widely: the process that hosts Triton ends at every report of a stub, also of a stub that really stalled or ended. `design.md`, "Triton 2.45.0: the cause, read in the source".]

## What is in place until a fix

[2026-12-27: fixed for `aws.edgeml.dda.LocalServer.arm64Nvidia` in builds from this change on; `verification-notes.md` has the check. The Reference_Device was put back on the build it ran before, which has no fix, so its time service stays off.]

[2026-12-27, the work that follows: the patch for the components with Triton 2.45.0 and the LocalServer's reload of a model after its stub was ended are in the repository (`design.md`). No component is built with them yet, and no device has them: tasks 12 to 15 of `tasks.md`.]

- On the Reference_Device the time service is switched off (`systemctl disable --now systemd-timesyncd`), so its clock takes no step. The clock after the laptop sleeps or the distribution restarts has not been observed with the service off.
- README 7.7 and the user guide (26.1) tell an owner of such a device how to see the steps in the journal and how the Reference_Device was set.
- Docker starts the backend again after a crash, and a continuous workflow resumes by itself.

[2026-12-28: the Reference_Device runs a build of `main` with the fix (`aws.edgeml.dda.LocalServer.arm64Nvidia` 1.0.3), and its time service is enabled and on again: `verification-notes.md`, "Task 8.4". The first bullet above describes the device until then.]

[2026-12-31: built with the patch for Triton 2.45.0 and the reload: `aws.edgeml.dda.LocalServer.amd64Nvidia` 1.0.20, `arm64JP6` 1.0.104, `arm64JP5` 1.0.69 and `amd64` 1.0.64; and with the reload, `arm64JP7` 1.0.69. No device runs one of these builds: the two devices that were checked went back to the version they ran before, by the owner's word. So on a device with Triton 2.45.0 the fault is as it was until its component is deployed from a build of this change on. `verification-notes.md`, "Tasks 13 and 14".]

## What a fix needs

[2026-12-27: done for `arm64Nvidia`: `design.md`, `tasks.md`, `verification-notes.md`.]

[2026-12-27, the work that follows, worded anew on 2026-12-29: in a container the fault is shown for all five components with Triton 2.45.0. Its absence with the patch, and the reload, are shown for `arm64JP6` and `arm64`, with the patched files of one compile in place of their images' own. For `arm64JP5`, `amd64` and `amd64Nvidia` both wait for a build, because no patched file exists that loads in their images (`design.md`, "Variants"). The reload is also shown with Triton 2.63.0. The builds and the checks on devices are tasks 13 and 14 of `tasks.md`.]

[2026-12-31: built and checked. The absence of the fault and the reload are shown in a container of the built image for `amd64Nvidia`, `arm64JP6`, `arm64JP5`, `amd64` and `arm64JP7`. On a device, under 504 set clock steps in 42 minutes and with the stub of the workflow's model stopped and killed: `amd64Nvidia` on a Dell workstation with NVIDIA GPUs and `arm64JP6` on a Jetson AGX Orin, and both passed. Open: `arm64JP7` on a JetPack 7 device, `arm64JP5` and `amd64` on a device, and `arm64`, which was not built. `verification-notes.md`, "Tasks 13 and 14" and "Not verified".]

- A change in the LocalServer image, in Triton's Python backend or in how the backend calls it, and a build of the component. Nothing was built for the device run that found the fault.
- A way to reproduce the fault on demand. None was tried. On the Reference_Device the fault came with the time service running (`systemctl enable --now systemd-timesyncd` starts it again) under a continuous workflow at 2 runs a second, after 2 and after 6 minutes.
- A check on a device, as `.kiro/steering/builds.md` asks for every change that runs on the edge device: the workflow under clock steps for a sustained time, with the backend container's restart count unchanged.
