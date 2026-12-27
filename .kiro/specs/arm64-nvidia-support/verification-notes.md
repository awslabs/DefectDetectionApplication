# Verification Notes: ARM64 NVIDIA Support

Results of the spike (task 1), the device validation (task 16) and the stream camera run (task 17) on the Reference_Device.

## Reference_Device

ASUS ProArt P14 (NVIDIA RTX Spark), Ubuntu 24.04.5 LTS under WSL2, reached through AWS Systems Manager Run Command (hybrid node `<managed-node-id>`, us-west-2). Commands run as root.

## Task 1.1: the host under WSL2 (2026-12-22, read-only)

Script: `.agents/tasks/arm64-nvidia-spike/check-host.sh`; output: `check-host.out` beside it.

| Item | Observed |
|---|---|
| Kernel | `6.18.58.1-microsoft-standard-WSL2`, aarch64 |
| WSL | 3.0.5.0, networking mode `mirrored` (the distribution has the laptop's LAN address) |
| `/etc/wsl.conf` | `[boot] systemd=true`, default user set; automount and interop not configured (both on) |
| CPU, memory, disk | 20 cores (Cortex-X925 and Cortex-A725); 25 GB memory visible to WSL; 935 GB free in the distribution's disk |
| systemd | `degraded`: one failed unit, `kirocrew.service`, the owner's own service, unrelated |
| GPU | `NVIDIA RTX Spark N1X (6144-core Blackwell RTX GPU)`, compute capability 12.1, 76800 MiB, driver 617.74, CUDA user-mode driver 13.4 |
| `nvidia-smi` | `/usr/lib/wsl/lib/nvidia-smi`, not on root's PATH (assumption A6 holds; the kernel release contains `microsoft`) |
| GPU libraries | `/usr/lib/wsl/lib` (overlay) and `/usr/lib/wsl/drivers` (9p), mounted separately from the `C:` drive at `/mnt/c` |
| L4T | No `/etc/nv_tegra_release`, no `nvidia-l4t-core` |
| Docker, NVIDIA Container Toolkit | Not installed |
| Other | CUDA 13.5 toolkit packages installed on the host; Python 3.12.3; no pip, Java or AWS CLI |
| Network | S3, SSM, `nvcr.io`, `download.docker.com` and `nvidia.github.io` reachable |

Assumption A1 (GPU visible in WSL2, driver supports CUDA 13.0): holds. A2 to A5: not tested yet.

## Finding: the JP7 image's GPU builds target sm_110 only

Read from `main` at `d35d7952`. Not yet tested on the device.

- `install_onnxruntime_gpu.sh` builds ONNX Runtime for JetPack 7 with `CUDA_ARCHITECTURES` defaulting to `110` (Thor).
- `install_vllm_gpu.sh` builds vLLM with `TORCH_CUDA_ARCH_LIST` defaulting to `11.0`, and `Dockerfile.jp7` gates on `sm_110a`.
- The Reference_Device's GPU is compute capability 12.1.

Whether ONNX Runtime's CUDA kernels run on 12.1 depends on whether the build embedded PTX that the driver can compile for 12.1. Code built for an arch-specific target such as `sm_110a` does not run on another compute capability.

### Inspection of the published JP7 image (2026-12-22, on the arm64 build host, no GPU)

Image `dda/flask-app:arm64JP7-1.0.62` (ECR, us-east-1), 27.2 GB unpacked. `cuobjdump --list-elf` and `--list-ptx` from the image's CUDA 13.0 toolkit:

| Library | GPU code (SASS) | PTX | Runs on compute capability 12.1 |
|---|---|---|---|
| ONNX Runtime 1.23.2, `libonnxruntime_providers_cuda.so` | sm_110 only | none | No |
| cuBLASLt 13.1 | includes sm_120 and sm_121 | sm_120 | Yes |
| cuDNN 9.14, precompiled engines | includes sm_120 and sm_121 | sm_121 | Yes |
| TensorRT 10.14.1, `libnvinfer.so` | includes sm_120 and sm_121 | sm_75 to sm_86 | Yes |
| PyTorch 2.9.0+cu130, `libtorch_cuda.so` | includes sm_120 | sm_120 | Yes (sm_120 code runs on 12.1) |

The image's ONNX Runtime exposes the TensorRT and CUDA execution providers, but its own CUDA kernels exist for Thor only, and there is no PTX for the driver to compile. The CUDA, cuDNN, TensorRT and PyTorch libraries of the base and of the pinned packages do support 12.1.

Consequence for the design (pending the run on the device): D1 holds for the Dockerfile and the pinned GPU libraries, but the ARM64 NVIDIA target needs its own ONNX Runtime build with CUDA architecture 121, and therefore its own wheel in `onnxruntime-wheels.manifest`. vLLM, built for `sm_110a`, stays off for this target.

Note of 2026-12-23, as built: the target's wheel is listed in a manifest of its own, `scripts/onnxruntime-wheels-arm64nvidia.manifest`, and not in `onnxruntime-wheels.manifest` (design, component 1). vLLM ships for the target, built for compute capability 12.1 (task 1.5, below).

A scan of all 34 libraries in the image that carry GPU code (`fatbin-scan.out`) found 23 with code for compute capability 12.x. Of the 11 others, the ones DDA's model inference uses are ONNX Runtime's CUDA provider only. vLLM's `_C` and `_moe_C` carry sm_110 code plus PTX for sm_89 and sm_90, which the driver could compile for 12.1; not tested.

## Task 1.1, continued: GPU access from containers (2026-12-22)

Script: `install-docker-gpu.sh`; output: `install-docker-gpu.out`.

- Installed Docker CE 29.10.2 with Compose v5.8.1 from Docker's repository (the packages `setup_station.sh` installs), and NVIDIA Container Toolkit 1.20.3 from NVIDIA's repository; `nvidia-ctk runtime configure --runtime=docker`. Docker uses the containerd image store. The iptables `raw` table is available.
- `docker run --gpus all nvcr.io/nvidia/cuda:13.0.2-base-ubuntu24.04 nvidia-smi` sees the GPU (12.1, 76800 MiB). The toolkit mounts `/dev/dxg`, `nvidia-smi` and `libcuda.so.1` / `libnvidia-ml.so.1` from `/usr/lib/wsl/drivers/...` into the container. Without a GPU request the container has neither.

Assumption A2: holds.

## Task 1.2: the JP7 backend image on the GPU (2026-12-22)

Image `dda/flask-app:arm64JP7-1.0.62`, copied with `crane` from ECR to an OCI archive in a temporary S3 bucket and loaded on the device (14.8 GiB download). Run with the settings of the `backend_generic_nvidia` service: `--gpus all`, `--network host`, `--privileged`, `NVIDIA_VISIBLE_DEVICES=all`, `NVIDIA_DRIVER_CAPABILITIES=all`, `CUDA_HOME=/usr/local/cuda/`, `LD_LIBRARY_PATH=:/usr/local/cuda/lib64`, `PYTHONPATH=/opt/tritonserver/backends/python:/`, no Jetson mounts. Test: `gpu_test.py` with the models of `make_models.py`; output: `gpu-test.out`.

ONNX Runtime 1.23.2, sessions created as DDA's `inference_runtimes.py` creates them:

| Model | Exercises | CUDA, CPU (DDA's default) | TensorRT, CUDA, CPU (`device: tensorrt`) |
|---|---|---|---|
| `sigmoid` | ONNX Runtime's own CUDA kernel | Session reports CUDA active; run fails: `CUDA error cudaErrorSymbolNotFound: named symbol not found` | OK, max difference from CPU 1.2e-07 |
| `matmul` | cuBLAS | OK, max difference 2.7e-02 | OK, 2.7e-02 |
| `conv` | cuDNN | OK, 0 | OK, 9.8e-03 |
| `classifier` | Conv, Relu, GlobalAveragePool, Flatten, Gemm, Softmax | Session reports CUDA active; run fails at the Relu node with the same error | OK, 4.8e-07; session creation 19.5 s (engine build) |

PyTorch 2.9.0+cu130: CUDA available, device capability (12, 1). It warns that it supports capability 8.0 to 12.0, and runs a matmul, a cuDNN convolution and a sigmoid on the GPU correctly (sm_120 code).

Findings:
1. Assumption A3 holds: the JP7 image finds the GPU and loads cuDNN, cuBLAS, TensorRT and PyTorch under the `backend_generic_nvidia` settings, without the host's CUDA or the Jetson mounts. The full application (`app.py` under Greengrass, the healthcheck) was not started.
2. Assumption A4 fails for ONNX Runtime's CUDA execution provider, as the inspection predicted. Any model with an operator that ONNX Runtime implements with its own CUDA kernel (in practice every real model) fails at its first inference.
3. DDA's GPU-fallback visibility does not report this case: the session lists the CUDA provider as active, so DDA records the GPU as active, and inference then fails instead of falling back to the CPU.
4. The TensorRT execution provider runs all four models. A model whose whole graph TensorRT supports would run with `device: tensorrt` even on this image; a node left to the CUDA provider would fail as above.

Decision (task 1.4): go, with an amended D1. The target builds from `Dockerfile.jp7` with its pinned base and GPU libraries, and with its own ONNX Runtime build for compute capability 12.1.

### The amended D1, tried (2026-12-22)

- **Build.** `install_onnxruntime_gpu.sh` from `main`, run in the JP7 image on the arm64 build host (48 cores, no GPU) with `JETPACK_MAJOR=7 CUDA_ARCHITECTURES=121 ORT_BUILD_JOBS=24`: ONNX Runtime v1.23.2 at commit `a83fc4d5`, the JP7 row's version and commit. It built in 1067 s with no change to the script. Wheel `onnxruntime_gpu-1.23.2-cp311-cp311-linux_aarch64.whl`, sha256 `a1def2c2352a74c02f5c321e248875d1bbf6f8a0b5cda0ad71a25cbd24b1a153`. Its `libonnxruntime_providers_cuda.so` (131 MB) contains sm_121 code and no PTX.
- **Device test.** The same container settings and `gpu_test.py`, with that wheel installed over the image's (`pip install --no-deps --force-reinstall`); output `gpu-test-121.out`. All four models run under both provider lists:

| Model | CUDA, CPU (DDA's default) | TensorRT, CUDA, CPU |
|---|---|---|
| `sigmoid` | OK, max difference from CPU 1.2e-07 | OK, 1.2e-07 |
| `matmul` | OK, 2.7e-02 | OK, 2.7e-02 |
| `conv` | OK, 0 | OK, 9.8e-03 |
| `classifier` | OK, 1.4e-06; first run 8.9 s, then 0.9 ms | OK, 1.9e-04; session creation 19.0 s |

The amended D1 works on the Reference_Device. Whether the new wheel also runs on a Thor was not tested, so the design keeps the two wheels apart (design, "Decisions").

## WSL lifecycle (2026-12-22)

- The device lost its SSM connection twice. First at 20:18 UTC: the journal shows that boot ending at 20:24 UTC and the next one starting at 20:50 UTC, when the owner woke the laptop. Second at 21:40 UTC: the same boot continued afterwards, so the distribution was suspended, not stopped, and the download resumed after it.
- The cause of the first stop is not known. The owner then set Windows not to sleep while plugged in.
- The owner observes that the distribution stops when no terminal window is open. Microsoft's `.wslconfig` reference (learn.microsoft.com/windows/wsl/wsl-config, read 2026-12-22) documents `[general] instanceIdleTimeout`: "The number of milliseconds that a distro is idle, before it is shut down. Set to -1 to disable auto shutdown", default 15000. It also documents `[wsl2] vmIdleTimeout` (default 60000, the VM) and `[wsl2] memory` (default 50% of Windows memory; the distribution sees 25 GB). Not yet tested with `instanceIdleTimeout=-1`.
- 22:35 UTC: the owner set `instanceIdleTimeout=-1` and restarted WSL. A logger on the device (`start-idle-log.sh`) records the attached terminals every 30 seconds. Up to 00:26 UTC one login session (`/bin/login -f` on `pts/1`, opened at the restart) stayed attached, so the distribution was never without a terminal and the test has not run yet.
- 00:33 UTC: the owner closed every terminal window on Windows (Ubuntu, PowerShell, Command Prompt), but the session stayed: `login` and an idle `-bash`, unused since 16:35:52 local, environment without `TERM`, no child processes. At 00:35:13 UTC I ended it with `loginctl terminate-session`. WSL's `/init` (PID 2) still held the terminal's master side afterwards.
- From 00:35 to 00:46 UTC, with no process on any terminal, the distribution kept running: the logger kept writing and the SSM agent kept checking in. Before the setting the owner saw the distribution stop when the windows closed.
- Not settled: because `/init` still held the old terminal, it is possible that Windows still counted a connection. A Windows restart after which the distribution starts without a terminal would settle it, and would also answer how a device starts the distribution after a restart.
- 2026-12-23: the README (7.7) documents a scheduled task that starts the distribution when the Windows account that owns it logs on, and a check of that task that needs no Windows restart (`wsl --shutdown`, start the task, wait 90 seconds, `wsl -l -v`). The owner asked for these steps. They have not been run on the device, and no Windows restart has been tested.

## Task 1.5: vLLM for the device's GPU (2026-12-23)

The owner decided on 2026-12-23 to ship vLLM and PyTorch on this target.

Assumption A7 holds: vLLM v0.11.2 built for compute capability 12.1 runs on the Reference_Device and generates the same text as a CPU reference. The image's existing vLLM, built for Thor, does not: it generates wrong text without reporting an error. This replaces the note of 2026-12-22 that vLLM stays off for this target, and it answers what that day's scan left untested: the PTX in vLLM's `_C` and `_moe_C` does not make the Thor build run on a 12.1 GPU.

Before the build:

- PyTorch 2.9.0+cu130 in the JP7 image runs on the device's GPU with its sm_120 code (task 1.2).
- Triton, the JIT compiler that torch and vLLM use, asks the assembler for `sm_121a` on a 12.1 GPU (`triton/backends/nvidia/compiler.py`, `sm_arch_from_capability`). The image's assembler at `/opt/dda/cuda-bin/ptxas`, copied from the base image's CUDA 13.0, accepts `sm_110a`, `sm_120`, `sm_120a`, `sm_121` and `sm_121a`. Checked in the JP7 image on the build host.

### Build

- `src/backend/edge_ml1_p_camera_management/install_vllm_gpu.sh` from the branch, unchanged, run in the published JP7 image `dda/flask-app:arm64JP7-1.0.62` on the arm64 build host (48 cores, no GPU) with `CUDA_ARCHITECTURES=12.1 VLLM_BUILD_JOBS=24`. The script passes the value on as `TORCH_CUDA_ARCH_LIST`.
- It built in 2242 s. Its own post-install checks passed (import, classic engine symbols, torch unchanged at 2.9.0+cu130).
- Wheel: `vllm-0.11.3.dev0+g275de3417.d20261223.cu130-cp311-cp311-linux_aarch64.whl`, 504,886,950 bytes, sha256 `7738b25902b88032a12256611b3bf694cdf181285ecda5f807af181235f87663`. `vllm.__version__` is `0.11.3.dev0+g275de3417.d20261223`; the image's own build reports `...d20261213`, the same commit.

### GPU code in the compiled extensions

`cuobjdump --list-elf` (SASS) and `--list-ptx` from the image's CUDA 13.0 toolkit.

| Extension | Image's build (Thor, `11.0`) | Build for `12.1` |
|---|---|---|
| `vllm/_C.abi3.so` | SASS sm_110, sm_89, sm_90; PTX sm_89, sm_90 | SASS sm_120, sm_120a, sm_89, sm_90; PTX sm_89, sm_90 |
| `vllm/_moe_C.abi3.so` | SASS sm_110, sm_90; PTX sm_90 | SASS sm_120, sm_90; PTX sm_90 |
| `vllm/vllm_flash_attn/_vllm_fa2_C.abi3.so` | SASS sm_80; PTX sm_80 | the same |
| `vllm/vllm_flash_attn/_vllm_fa3_C.abi3.so` | SASS sm_75; PTX sm_75 | the same |
| `vllm/cumem_allocator.abi3.so` | no GPU code | no GPU code |

Two things follow.

- **A build for 12.1 yields `sm_120`, not `sm_121`.** vLLM's build picked the nearest architecture it supports at or below the requested one (seen in the result; its CMake was not read). Code for sm_120 runs on a 12.1 GPU (below). `sm_120a` code is an architecture-specific variant with no guarantee to run on 12.1, so it does not count.
- **Only `_C` and `_moe_C` follow the requested architecture.** The flash-attention extensions are built for a fixed architecture with PTX, which the driver compiles for the device at run time. That works on the device (below).

The raw line format, for a gate that greps it: `ELF file    1: _C.abi3.1.sm_120.cubin`.

### On the Reference_Device

Container settings of the `backend_generic_nvidia` service, as in task 1.2. Each test ran twice: with the image as it is, and with the 12.1 wheel installed over the image's vLLM (`pip install --no-deps --force-reinstall`).

| Check | Image's build (Thor) | Build for 12.1 |
|---|---|---|
| `permute_cols`, a CUDA kernel of `_C`, result compared with torch | Fails: `CUDA error: no kernel image is available for execution on the device` | OK |
| `topk_softmax`, a CUDA kernel of `_moe_C`, result compared with torch | Fails, same error | OK |
| Text generation, `facebook/opt-125m`, classic engine surface (`AsyncEngineArgs`, `AsyncLLMEngine.from_engine_args`, `generate`), greedy, 32 tokens | Runs, `errored` is False, no error in the log. The tokens differ from the CPU reference from the first one (`" you can't you can't ..."`), the same in both calls | All 32 tokens equal the CPU reference |
| Seeded sampling (temperature 0.7, seeds 1 and 2) | Incoherent text, the same in two engine starts | Coherent text, the same in two engine starts |

- CPU reference: the same model and prompt ("The three primary colors are") with `transformers` on the CPU, fp32, greedy.
- Engine with the 12.1 wheel: attention backend FLASH_ATTN, model loaded in 11.5 s, engine constructed in 83 s (30 s of it capturing CUDA graphs), first call 16.5 s, second call 64 tokens in 0.29 s. `nvidia-smi` showed 1,646 MiB used before and 18,428 MiB with the model loaded.
- Why the Thor build is wrong without an error (read from the code, not traced at run time): the kernel that writes the KV cache, `reshape_and_cache_flash`, is part of `_C`, and the FLASH_ATTN backend calls it for every model (`vllm/v1/attention/backends/flash_attn.py:620`). In the Thor build it exists for sm_110 only. Its launch fails and nothing checks the launch, so attention reads a cache that was never written.

### Settled for task 2.4

- **Form of `VLLM_CUDA_ARCHITECTURES`:** the compute capability as torch writes it, `12.1`. `install_vllm_gpu.sh` takes it as `CUDA_ARCHITECTURES` with no change to the script.
- **Gate for vLLM's extensions (Requirement 2.6):** for each Supported_Compute_Capability `M.m`, each of `vllm/_C.abi3.so` and `vllm/_moe_C.abi3.so` in the installed package must list, under `cuobjdump --list-elf`, code for an architecture `sm_M<n>` with `n` not above `m` and no letter suffix. For 12.1 that is `sm_120` or `sm_121`.
  - It must not require `sm_121`: the correct build has none.
  - It must not count PTX or code of another major version: the Thor build has both and fails on the device.
  - It must not be applied to the flash-attention extensions: they carry sm_80 or sm_75 code only and work.
- The same rule fits ONNX Runtime's CUDA provider, which lists `sm_121` when built with `CUDA_ARCHITECTURES=121` (task 1.2 follow-up). `Dockerfile.jp7` applies the one rule in both of its GPU code gates.

### Findings beyond the build

1. **Returned text is not proof.** A vLLM built for another GPU generation loads the model on the GPU and returns text. Requirement 12.8 and task 16.6 as written ("load the model on the GPU and return generated text") would pass it. The validation in task 16.6 will compare a greedy generation with a CPU reference.
2. **vLLM's memory check uses the RAM of the WSL distribution.** vLLM treats capability (12, 1) as a device whose GPU shares system memory (`vllm/utils/mem_utils.py:86`, the list `((8, 7), (11, 0), (12, 1))  # Orin, Thor, Spark`) and takes free memory from the system. In the distribution that is 25.14 GiB in total and about 23 GiB available, while CUDA reports 109.73 GiB in total and 99.23 GiB free, and `nvidia-smi` 76,800 MiB. At start vLLM compares `gpu_memory_utilization` times 109.73 GiB with those 23 GiB:
   - 0.3, the smoke-test value of the README and of `test/on-hardware/jp7_vllm_validation.md`, stops with `Free memory on device (22.56/109.73 GiB) on startup is less than desired GPU memory utilization (0.3, 32.92 GiB)`.
   - 0.15 starts, and the memory it then takes is GPU memory (the `nvidia-smi` figures above).
   - So with WSL's default memory (50% of Windows memory), `gpu_memory_utilization` has to stay below about 0.2 on this device. Raising `[wsl2] memory` in `.wslconfig` should raise that bound. Not tested.
   - How `src/backend/vllm_runtime/memory_budget.py` behaves with these figures was not tested. Task 16.6 will show it.
3. Each engine start waits 10 s on a host name lookup (`[c10d] The hostname of the client socket cannot be retrieved`), and vLLM logs `Using 'pin_memory=False' as WSL is detected`.

### Evidence

In `.agents/tasks/arm64-nvidia-spike/vllm121/`: `inspect.out` (the wheel's extensions; its last block lists the unpacked wheel again, not the image's build, whose figures are in `../fatbin-scan.out`), `vllm-test.out` (kernels; generation stopped at the memory check), `generate-log-1.out` (that log), `vllm-test-2.out` (memory figures; generation at 0.15), `vllm-test-3.out` (CPU reference, greedy and seeded generation for both builds), and the scripts that produced them. The wheel is in `wheel/` there and in the spike's temporary S3 bucket. Full logs are on the device under `/var/tmp/dda-spike/vllm121/logs/`.

## Task 16: build and validation on the Reference_Device (2026-12-23 and 2026-12-24)

All times are UTC. The Portal was a test portal in us-west-2, deployed from this branch with `deploy-portal.sh single-account`. Portal steps were the API calls of the Portal's pages, made as a PortalAdmin. Device steps ran as root through Systems Manager Run Command. Evidence: `.agents/tasks/arm64-nvidia-validation/`, where `validation-log.md` is the running log and `logs/` holds the outputs it names.

### Outcome

| Check | Requirements | Outcome |
|---|---|---|
| 16.1 Build `ARM64_NVIDIA` from the Portal | 4.5, 4.6, 2.5, 2.6 | Passed with the second build: `aws.edgeml.dda.LocalServer.arm64Nvidia` 1.0.0. The first build was stopped by the Portal, for a reason in `Dockerfile.jp7` that is fixed (`ca3a6408`) |
| 16.2 Quick setup | 12.1, 5.6, 6.1 to 6.8 | Passed: the Portal records `arm64_nvidia`. Two fixes came out of it (`a702ba80`, `bbb107ba`) and ran on the device in the third setup |
| 16.3 Deploy the component | 3.6, 12.2 | Passed: RUNNING after the backend's health check, with no step by hand |
| 16.4 ONNX model published for `arm64-cuda` | 12.3 | Passed with an object detector: GPU execution provider active, no CPU fallback in the model status, and the result of a CPU reference. A new device needs one LocalServer restart before its first model loads (finding 1, every target) |
| 16.5 Workflow packaged for `arm64_nvidia`, static image source | 12.4 | Passed: two runs to a result |
| 16.6 vLLM model component | 12.8 | Passed: the model loads on the GPU, and two greedy generations equal a CPU reference token for token |
| 16.7 Cameras and the UI | 12.5 | Recorded: static image and folder sources verified, the others not tried; the UI answers on `localhost` from Windows |

Component version validated: `aws.edgeml.dda.LocalServer.arm64Nvidia` 1.0.0, built from `ca3a6408`. The commits after it change station setup, documents and tests, and no image input.

### 16.1 Build

- **Portal.** Deployed from `4193a079` on an arm64 build box in 1432 s, 12 stacks. The plugin build image was pushed with `./build-and-push.sh arm64_nvidia` (4.4 GB). A dedicated build server was launched from the Fleet page's API: arm64, Ubuntu 24.04, m6g.4xlarge, 200 GB. Maximum runtime was raised from 4 to 10 hours.
- **Build 1** (ref `4193a079`, no staged ONNX Runtime wheel). The log has the lines of the target: `Starting portal-build.sh aarch64 nvidia (target ARM64_NVIDIA ...)`, `Recipe file: recipe-arm64-nvidia.yaml`, `Ubuntu version: 24.04`, `arm64 NVIDIA: 1`, `arm64 NVIDIA compute capabilities: 12.1 (onnxruntime CUDA architectures: 121, vLLM CUDA architectures: 12.1)`. The SDK image took 39 minutes. The Portal marked the job failed 3 minutes 46 seconds into the ONNX Runtime step, with `SERIALIZATION_VIOLATION`: "Two or more build processes were detected running concurrently". There was one build. The Portal's watchdog counts `pgrep -cf "build-custom.sh"` on the server, and that step of `src/backend/Dockerfile.jp7` had the script's name in an error message, so the step's own `/bin/sh -c <text>` was counted too. A JetPack 7 build that compiles ONNX Runtime would stop the same way. Fix `ca3a6408`: the message no longer names the script, and `test/backend-test/build_save_pkgs/test_image_build_watchdog_patterns.py` fails when a RUN text of an image's Dockerfile matches a pattern the watchdog counts.
  - The stop left the image build running on the server. It finished the ONNX Runtime step: v1.23.2 compiled for CUDA architectures 121 with 6 jobs in 2947 s, then `GPU code gate: .../onnxruntime/capi/libonnxruntime_providers_cuda.so carries sm_121, which runs on compute capability 12.1`. It was then stopped by hand. That the Portal's stop leaves the image build running is older than this change and is not fixed here.
- **Build 2** (ref `ca3a6408`, with the spike's wheel staged in the component bucket under `onnxruntime-wheels/arm64nvidia/`, its sha256 equal to the manifest row). Succeeded in 10989 s, 3 hours 3 minutes:

  | Stage | Time |
  |---|---|
  | SDK image (its early layers from build 1's cache) | 24 min |
  | `Installing the staged onnxruntime-gpu wheel (no source build)`, then the gate: `carries sm_121` | under 1 min |
  | vLLM from source, `ninja -j 6` | 7088 s (1 h 58 min) |
  | vLLM gate: `vllm/_C.abi3.so carries sm_120, which runs on compute capability 12.1`, and the same for `vllm/_moe_C.abi3.so` | 1 s |
  | Image export | 6 min |
  | In the image: backend unit tests (139 passed), the stream camera gate, seven security audit gates | 1.5 min |
  | `docker save`: `flask-app.tar` 15,848,929,792 bytes, `react-webapp.tar` 31,257,088 bytes, both `tar structure OK` | 5 min |
  | Archive `aws.edgeml.dda.LocalServer.arm64Nvidia-aarch64.zip`, 15G: `docker-compose.yaml`, the two tars, `dio.py`, the host scripts | 11 min |
  | Publish: the archive is above 2 GB, so the images go to ECR (`dda/flask-app:arm64Nvidia-1.0.0`, `dda/react-webapp:arm64Nvidia-1.0.0`) and a 27K scripts archive to S3 | 2.5 min |

  The Portal shows the job `succeeded` with `published_version 1.0.0` and both image references. The published recipe has platform `linux` / `aarch64` and no `variant`, the two `docker:` artifacts and the scripts archive, `docker compose --profile generic_nvidia ... up -d --no-build --force-recreate --wait --wait-timeout 600` followed by `compose_lifecycle.sh verify-fresh`, and hard dependencies on Nucleus, ShadowManager, TokenExchangeService and DockerApplicationManager.
- By these figures a build on a new server that also compiles ONNX Runtime takes about 4 hours 15 minutes (39 + 13 minutes before ONNX Runtime, 49 for it, 118 for vLLM, 33 after). That sum was not run as one build. The default maximum runtime of 4 hours is below it.
- **Disk (finding 3).** The server's Docker was 29.10.0 with the containerd image store, which keeps an image's layers twice, as snapshots and as content. Build 2 started with 103 GB used, 34 GB of it build 1's cache; the pre-build prune reclaimed nothing and its threshold of 60 GB free was met. During the vLLM compile 139 GB were used, with the export, `docker save`, the archive and its copy still to come, so the volume was grown to 400 GB while the build ran. After `docker save` 184 GB were used, and the archive and its copy added about 30 GB. The 200 GB volume (193 GB usable) would have run full in the packaging step.

### 16.2 Quick setup (three runs)

- **Run A** (bundle from `4193a079`): exit 0 in 150 s. Installation log: `systemd is running`; `[RUN] docker run --rm --gpus all nvcr.io/nvidia/cuda:13.0.2-base-ubuntu24.04 nvidia-smi`; `A container with all GPUs requested runs nvidia-smi`; the WSL2 lines with the three settings; `Nucleus platform variant override: arm64_nvidia`; `Detected device architecture: arm64_nvidia`. The Portal recorded `arm64_nvidia`, HEALTHY. Greengrass 2.12.0 ran as `greengrass.service`, enabled and active. This is the first half of spike task 1.3; the second half, active after the distribution restarts, was not tested.
  - One warning mattered: `Failed to install protobuf for system python3`. Ubuntu 24.04 marks the system Python as externally managed (PEP 668), `pip` refuses, and the host scripts of model components import `google.protobuf`. Fix `a702ba80` (Requirement 6.8): on such a host the setup installs `python3-protobuf` and `python3-requests` with apt before the unchanged pip steps.
- **Run B** (the device deleted in the Portal with its thing and registered again; the setup command run with `DETECT_ARCH_WSL_NVIDIA_SMI=/nonexistent`, which hides the GPU from the detection): `Detected device architecture: arm64_cpu`, `Nucleus platform variant override: arm64_cpu`, `effectiveConfig.yaml` variant `"arm64_cpu"`, Portal record `arm64_cpu`, and no `docker run` in the prerequisite block. So a second quick setup rewrites the device's variant and the record. Editing the architecture on the device's page changes the record only (review finding R1-4; README 7.7 now says so).
- **Run C** (bundle from `bbb107ba`, after a second Portal deploy, 556 s): exit 0 in 70 s. The device went from `arm64_cpu` back to `arm64_nvidia`, in the variant and in the record: Requirement 5.6's case of a host recorded as `arm64_cpu` that has a 12.1 GPU.
  - `Installing python3-protobuf for system python3 ...`, `[RUN] apt-get install -y python3-protobuf` (apt installed 3.21.12-8.2ubuntu0.4), then the unchanged block's `system python3 protobuf already supports the model-conversion script` and `system python3 already has requests`. System python3 afterwards: protobuf 4.21.12, requests 2.31.0. The model conversions of 16.4 ran with it.
  - `[RUN] docker run --rm --gpus all nvcr.io/nvidia/cuda:13.0.2-base-ubuntu24.04@sha256:2ab6381d970b211fb93853796dc6707eb8a72575a375c422b17cf4d8b2641701 nvidia-smi`, then `A container with all GPUs requested runs nvidia-smi`: the default image pinned by digest (`bbb107ba`, review finding R1-2). The digest is the one run A pulled and the one the registry lists for the tag's manifest list (linux/arm64 and linux/amd64).
  - Two warnings remain, from steps this change does not touch: `python3.11 -m pip install --upgrade pip` and `--force-reinstall requests==2.34.2` fail on Ubuntu 24.04.
- What the setup added to the host in run A: 235 packages, the users `dda_admin_user`, `dda_system_user` and `ggc_user`, the owner's user in `dda_admin_group`, AWS CLI v2, `/aws_dda`, `greengrass.service`.

### 16.3 Component

- Deployed from the Portal (`POST /deployments`, the component at 1.0.0). The Portal added LogManager, ShadowManager and the running Nucleus version.
- The device pulled `dda/flask-app:arm64Nvidia-1.0.0` from ECR, 15.8 GB, in about 16 minutes at 9 to 25 MB/s. From there: containers created 04:17:04, frontend `Healthy` 04:17:15, backend `Healthy` 04:17:22.112, `Startup script exited. {exitCode=0 ...}` 04:17:22.526, then RUNNING. The component reported RUNNING after the health check passed (Requirement 3.6, first half; the failure half was not provoked). No step by hand lay between quick setup and RUNNING (12.2).
- Backend container: privileged, host network, device request `{"Driver":"nvidia","Count":-1,"Capabilities":[["gpu"]]}`. In it: `nvidia-smi` reports the GPU with compute capability 12.1 and driver 617.74; onnxruntime 1.23.2 lists `TensorrtExecutionProvider`, `CUDAExecutionProvider`, `CPUExecutionProvider`; torch 2.9.0+cu130 with CUDA available; vllm 0.11.3.dev0.
- `GET /health` ok; `/system-health` reports `localServerVersion 1.0.0`; `/dda-component-status` HEALTHY; the frontend answers on port 3000. The Portal shows the device HEALTHY with the component installed.

### 16.4 ONNX model

- **Test model.** A detector in the YOLOv8 output layout built from torchvision's pretrained ResNet-18 (`models/export_resnet18_cam_detector.py` in the evidence folder): the network up to its last block, the classifier's weights as a 1x1 convolution, softmax per cell, 16 chosen classes; input `[1, 3, 320, 320]`, output `[1, 20, 100]`. Imported with Smart Import's calls as `object_detection` (`detection_arch yolo`), packaged, and published as `model-resnet18-cam-detector-arm64-cuda` 1.0.0, which depends on the new LocalServer.
- **Loads on the GPU, no CPU fallback (12.3).** Loaded in 10 s. `GET /feature-configurations`: `READY`, `executionProviderInfo` with `activeProviders [CUDAExecutionProvider, CPUExecutionProvider]`, `gpuRequested true`, `gpuActive true`, `gpuFallback false`. The sidecar `dda_active_providers.json` says the same for the stage `yolo_object_detection`. `GET /feature-configurations/gpu-status`: `gpuDegraded false`, `gpuActiveModels 1`. The Portal's data for the device page, from the `dda-model-status` shadow: `gpuDegraded false`, the model `READY` with `gpuActive true`.
- **The GPU computes what the CPU computes.**
  - The deployed model file, run by ONNX Runtime in the backend container with the build box's input tensor: the CPU provider gives the build box's CPU output exactly. The CUDA provider differs by at most 0.0032 on the scores, with the same best class in all 100 cells; with `use_tf32` off the difference is 4.2e-06. So the 0.0032 is TF32, ONNX Runtime's default for the CUDA provider. 3.5 ms per run on the GPU, 17.9 ms on the CPU.
  - Through the product's path (the workflow of 16.5, test image `chelsea.png`, 451x300): 41 detections, the 41 of a CPU reference that resizes as the device does (`cv2.resize`, `INTER_AREA`), with the same boxes and labels and scores within 0.0014. Highest score 0.9602 against 0.9603, Egyptian cat.

### 16.5 Workflow

- The test image was pinned on the device's static image camera through the Portal (upload URL, PUT, pin): `applied` in 6 s, and the camera registry lists `static-image-camera`.
- Workflow: `aravis_camera_source` with `camera_id static-image-camera`, `model_inference` with the detector, `capture`. Validated without a finding and packaged for `arm64_nvidia`. The Portal refuses a deployment without a camera binding for the camera node (`CAMERA_NODE_UNBOUND`); with the binding to `static-image-camera` it completed in 42 s.
- On the device the registration is `registered` with arch `arm64_nvidia`. Two triggered runs completed, each with an output image and an overlay. The run's log: `Aravis frame feed planned for node source: camera 'static-image-camera' (451x300)`, `Resolved workflow model 'resnet18-cam-detector' to deployed Triton model 'model-resnet18-cam-detector-arm64-cuda'`, the pipeline `appsrc ! videoconvert ! capsfilter ! emltriton ... ! jpegenc ! emlcapture ...`, `Triton confidence score: 0.960217`. The second run took 35 ms per node.

### 16.6 vLLM

- `facebook/opt-125m`, registered in the Portal with `gpu_memory_utilization 0.15` and `max_model_len 2048`, published as `model-vllm-opt-125m-arm64-cuda` 1.0.0 (`supported_architectures [arm64_nvidia]`). The Portal's fit check answered `unverified`.
- Deployed beside the detector. `Model 'opt-125m' loaded successfully!` 73 s after the load request, weights downloaded in 5.7 s. Engine log: `Using FLASH_ATTN backend`, `Available KV cache memory: 15.49 GiB`, `vLLM model 'opt-125m' is READY`. `GET /text-generation/models` lists it `ready`. 0.15 passed vLLM's memory check (task 1.5, finding 2) with the detector loaded.
- Greedy generations through `POST /text-generation/opt-125m/generate` (`temperature 0`), against transformers on the build box's CPU:
  - "The three primary colors are", 32 tokens: `[35, 1437 x 31]` on both, the reference of task 1.5.
  - "Paris is the capital of", 16 tokens: `[5, 1515, 3497, 4, 50118, 100, 437, 45, 686, 114, 47, 214, 145, 39580, 50, 45]` on both: " the French Republic.\nI'm not sure if you're being sarcastic or not".
- The first call took 53.5 s (prefill 21 s, decode 30 s), the second 0.19 s. PyTorch warns, as in the spike, that capability 12.1 is above the 8.0 to 12.0 its build names.

### 16.7 Cameras and the UI

- **Verified:** the static image camera (16.5) and the folder source. A second workflow with `folder_source` (`/aws_dda/batch-input/`, `*.jpg`) needed no camera binding and ran to a result: `Resolved workflow frame source '/aws_dda/batch-input/' to '/aws_dda/batch-input/chelsea.jpg'`, 39 detections, highest 0.9575. The file left the folder after the run.
- **Not tried:** USB (V4L2), GigE Vision with a real camera, RTSP, RTMP, the static video camera. Camera discovery lists Aravis' fake camera; no workflow used it. CSI cameras are not supported on this target.
- **The UI from Windows.** The distribution runs with `networkingMode=mirrored`. The frontend listens on ports 3000 and 3443 and the API on 5000, all on every address. From Windows, with Windows' `curl.exe`: `http://localhost:3000/` answers 200 with the page "Automated Inspection", `https://localhost:3443/` 200 with its self-signed certificate, `http://localhost:5000/health` 200. The machine's own LAN address does not connect from Windows itself. Not tested: a browser session, and access from another machine on the network.

### Findings

Fixed in this change, each found by a step above: the Dockerfile text that the Portal's watchdog counted (`ca3a6408`), the system Python's packages on PEP 668 hosts (`a702ba80`), the GPU check image named by tag (`bbb107ba`).

Not from this change, and not fixed in it:

1. **Triton is not available after a device's first LocalServer start.** `src/backend/app.py` creates the Triton client when the backend starts. On a device that never had a model, `/aws_dda/dda_triton/triton_model_repo` does not exist yet, Triton answers `(TRITONSERVER_ERROR_NOT_FOUND) failed to stat file`, the client keeps no server, and nothing creates one later. `GET /feature-configurations`, `.../gpu-status` and the model's start request then answer HTTP 500, and the model component's Startup records `not_ready` and exits 0. After one restart of the application (`POST /restart-dda` on the device, which is what **Restart application** in the device web UI calls) `Triton server created` is logged and models load. The code is the same on every target and has been since the first commit; a device that has had a model is not affected. The owner decided on a separate pull request. Until it is merged, README 7.7 names the restart.
2. **An imported "classification" model has no decoder on the device.** Smart Import offers the type and writes it as the stage type. The device knows the Lookout for Vision types, `yolo_object_detection`, RF-DETR and RF-DETR-Seg, and the model's load fails with `Model name classification is not defined in MODEL_NAME_MAP`, again about once a second (927 times in 35 minutes). While it loops, Triton's one load thread is busy, so another model stays `LOADING`, and removing the component leaves its repository entries (`skipped deleting the repository entries: a load of the model is still in flight after 300s`). A restart and `convert_model_cleanup.py` cleared it. Each attempt did create its ONNX Runtime session on the GPU. The first test model of 16.4 was such a classifier.
3. **200 GB is not enough disk for this build** on a server whose Docker uses the containerd image store, see 16.1. The same holds for a JetPack 7 build there. README 4.5 now gives the figures.
4. The Portal's stop of a build leaves `docker-compose` and `docker-buildx bake` running on the server (16.1).
5. The Portal's model upload URL names the bucket's global endpoint. For the use case's bucket in us-west-2, minutes old at the first try and 6.5 hours old at the last, S3 answered the PUT with a redirect to the regional endpoint (HTTP 307). A client that follows it gets `SignatureDoesNotMatch`, because the signature covers the host name. S3 answers like this for a new bucket until its name has spread through DNS. The S3 URI source of Smart Import works, and so did the static image upload, which goes to an older bucket.
6. The security preservation test `test_synth_iam_statements_match_fixed_baseline[EdgeCVPortalComputeStack]` fails on `main` wherever the CDK is installed, on one `sqs:SendMessage` grant. The pull request's runner skips it.

### Not tested

- Greengrass active again after the WSL distribution restarts (spike task 1.3, second half), a Windows restart, and the scheduled task of README 7.7.
- A deployment whose backend does not become healthy (Requirement 3.6, second half) and a backend that cannot start for lack of a host library (12.6).
- A bare-metal host, and a host with a GPU of another compute capability.
- A build that compiles ONNX Runtime and runs to the end on a new server, and an ephemeral build.
- A multi-account setup, a plugin build for `arm64_nvidia`, a compiled ONNX export (`onnx-arm64-cuda`).
- Raising `[wsl2] memory` for a larger `gpu_memory_utilization`.

## Task 17: stream cameras and scene analytics on the Reference_Device (2026-12-24 and 2026-12-25)

All times are UTC. The Portal was the test portal of task 16 in us-west-2, deployed from `b71f447e`, the commit of this change that enters the `arm64_nvidia` entry of the stream camera feature floor (`deploy-portal.sh single-account`, 2026-12-24 19:32 to 19:47, 879 s). Portal steps were the API calls of the Portal's pages, made as a PortalAdmin. Device steps ran as root through Systems Manager Run Command and called the LocalServer API on the device. The device run lasted from 2026-12-24 21:44 to 2026-12-25 01:59. Evidence: `.agents/tasks/spark-p14-builtin-camera/`, where `verification-log.md` is the running log and `logs/` holds the outputs it names. No camera frame was copied off the device or printed: the evidence is numbers and metadata.

The floor turns on three node families for the architecture: RTSP sources, RTMP sources and the scene analytics nodes (detection counter, object association, event gate). The checks cover each. The row names below (C1, S1 to S6, W1 to W9, D1 to D6) are those of the run's plan (`plan.md` in the evidence folder, Appendix E).

**The limit of this record.** The source checks ran with the device as it is. The continuous workflow did not: with the device as it is, the LocalServer backend crashed twice under it on 2026-12-24, each time at a step of the device's wall clock, and that check failed. The fault is in the model runtime and is not fixed. The checks of deployed workflows were then run on 2026-12-25 with the device's time service stopped, which removes the steps, and passed. See "The limit" below.

**After the run.** "The device as it is" in this section means the device as the run found it, with its time service `systemd-timesyncd` active. On 2026-12-25 at 06:40:50, after the run, the owner had that service switched off for good, and the four crash dumps of the two crashes were removed. The same day the owner decided that the floor entry stays, and the continuous check (W1, W2 and W9) was run again with the service switched off and passed. The other rows were not run again. See "After the run" and "The owner's decision and the repeat of the continuous check" below. Later that day the bridge ran once more, with a second FFmpeg build: "The bridge with an FFmpeg build that stays available" below.

### Outcome

| Check | Requirements | Outcome |
|---|---|---|
| The Portal packages and deploys (W1, D1) | 9.5 | Passed: the package call that answered HTTP 409 `STREAM_CAMERAS_UNSUPPORTED_ARCH` before the deploy answers 201; both deployments `COMPLETED`; both workflows `registered` on the device with arch `arm64_nvidia` |
| Stream capabilities (C1) | 9.5 | Passed: `rtsp` and `rtmp` true, a hardware and a software decoder for H.264 and for H.265, no `probeError` |
| Sources and decoders (S1 to S6) | 9.5, 12.5 | Passed, device as it is: the connection test over RTSP and RTMP, from a synthetic stream with H.264 and with H.265 and from the webcam with H.264. Decoders `nvh264dec` and `nvh265dec`, no fallback |
| Continuous workflow over RTMP (W2) | 9.5 | **Failed with the device as it is** (2026-12-24): `failed` 0 to 15 in the 60 s window, and the backend crashed twice, after 210 and after 693 runs. Passed with the time service stopped (2026-12-25, 01:15): `completed` +120, `failed` +0. Passed again with the time service switched off (2026-12-25, 14:47): `completed` +120, `failed` +0 |
| Scene analytics (W3, W4, W5) | 9.5 | Passed, time service stopped: the device's counter and association metadata equal a recomputation in 6 sampled runs, and the event gate equals a replay over 18 consecutive runs, with `activated` and `cleared` transitions among the notable runs |
| Pause and resume (W6) | 9.5 | Passed, time service stopped |
| Outage and recovery of the RTMP stream (W7, W8) | 9.5 | Passed, time service stopped: `waiting_for_stream` 1 s after the bridge's stop, `running` 33 s after its start |
| Twenty minutes and retention (W9) | 9.5 | Passed, time service stopped: 2,400 runs completed, none failed, no restart, run folders within their bounds. Passed again with the time service switched off (2026-12-25, 14:48 to 15:08): 2,401 runs completed, none failed, no restart, no clock step |
| Triggered workflow with the webcam over RTSP (D2, D3) | 9.5 | Passed, time service stopped: three runs completed on webcam frames, each with the model's result and an output image |
| The webcam's bridge stopped and started (D4, D5) | 9.5 | D4 recorded: the stream reads `reconnecting` and a triggered run fails on the camera node. D5 passed: `streaming` 17 s after the bridge's start |
| End state (D6) | 9.5 | Three of four parts: no bridge process, port 8554 closed, the model `READY` on the GPU. The backend container's `RestartCount` is 2, not 0: the two crashes of 2026-12-24 |
| The bridge from the repository's files (2026-12-25, 15:13) | 9.5 | Passed, time service switched off: `start-webcam-bridge.cmd` and `mediamtx.yml` of `assets/dda-webcam-bridge` started the bridge, the webcam's stream read `streaming`, and a triggered run of the demo workflow completed on a webcam frame |
| The bridge with the FFmpeg build of 2026-11-30 (2026-12-25, 23:01) | 9.5 | Passed, time service switched off: with the `ffmpeg.exe` of FFmpeg-Builds' last build of November 2026 in place of the daily build's, the bridge started from the repository's files, the webcam's stream read `streaming`, and a triggered run of the demo workflow completed on a webcam frame |

Component version validated: `aws.edgeml.dda.LocalServer.arm64Nvidia` 1.0.0, the build of task 16, as installed on the device (image `sha256:af9e8c2a...`; in it Triton 2.63.0, GStreamer 1.24.2, FFmpeg 8.1.1, PyAV 17.1.0), with the model component `model-resnet18-cam-detector-arm64-cuda` 1.0.0 of 16.4. Nothing was built for this task.

The floor entry `arm64_nvidia: 1.0.0` stays, with the limit recorded here. That is the owner's decision of 2026-12-25. Asked after the run whether the entry stays or is taken out, the owner asked for a recommendation. The recommendation was to keep the entry, to track the crash separately and, as an option, to repeat the continuous check once in the device's current state. The owner answered: "agree go with recommendation". `owner-decision-floor-2026-12-25.md` in the evidence folder has the question, the recommendation and the answer in full. Before that, at the pause of 2026-12-25 00:50, after the failed check, the owner had been asked to choose: keep the entry and record the limit, take the entry out, or have the checks repeated with the time service stopped. The owner chose the repeat, which said nothing about the entry, and the run ended with the entry kept because the repeated checks passed (`pause-3-message.txt`, `verification-log.md`, "Paused again", and `owner-actions-2026-12-25.md` in the evidence folder). What followed from the decision is under "The owner's decision and the repeat of the continuous check" below.

### The Portal

- Before the deploy the test portal ran `bbb107ba` and the floor had four entries. On 2026-12-24 at 17:04 `POST /workflows/<id>/package` with `{"architectures": ["arm64_nvidia"]}` for a workflow with an RTSP source answered HTTP 409 `STREAM_CAMERAS_UNSUPPORTED_ARCH`.
- After the deploy from `b71f447e` the packaging handler and the deployments handler both carry `WORKFLOW_STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS` with `"arm64_nvidia":"1.0.0"` beside the four older entries. The same package call answered **HTTP 201** at 19:48:22: component version 1.0.0, `architectures ["arm64_nvidia"]`.
- The deploy updated the compute stack with its nested API stacks, the MCP stack and the assistant stack. All 20 stacks were in a COMPLETE state before and after.

### The limit: a step of the wall clock during a model call restarts the backend

- **What happened with the device as it is** (2026-12-24). The continuous workflow of "The deployed workflows" ran 2 runs a second.
  - First time: 210 runs completed in 1 minute 58 seconds, none failed. At 21:57:10.03 the backend logged `Error in triton server: (TRITONSERVER_ERROR_NOT_FOUND) in ensemble 'model-resnet18-cam-detector-arm64-cuda', Stub process 'base_model-resnet18-cam-detector-arm64-cuda_0' is not healthy.` Every run from then on failed on node `source` (the pipeline's Triton element failed), 18 in all. At 21:57:18 two processes of the backend container crashed in the same second: the model's Triton Python backend stub with signal 6 (`terminate called after throwing an instance of 'std::length_error'`) and the backend's main process, which hosts Triton, with signal 11. The container exited with code 139, Docker started it again at 21:57:54, and it was `healthy` at 21:57:59. The workflow resumed by itself: `waiting_for_model` first, `running` at 22:00:06.
  - Second time, with only reads in between: 693 more runs completed in 6 minutes, none failed. The same sequence began at 22:06:04: `is not healthy` at 22:06:05.89, six failed runs, both processes crashed at 22:06:08, the container started again at 22:06:27.
  - `RestartCount` went from 0 to 2. The bridge was then stopped so that no further continuous run started.
- **The stream was not the part that failed.** Both times the stream health read `streaming` with `reconnects 0` up to the crash, and the bridge's log has no warning and no error. The kernel log has no out-of-memory line; during the second failure the container used 2.037 GiB of 25.14 GiB.
- **Where the processes died.** WSL wrote a crash dump of each process. They were read on the device with the `gdb` 15.1 of the backend image, call stacks only. Both crashes have the same two stacks. The stub: `std::length_error` in `triton::backend::python::CorrelationId::LoadFromSharedMemory`, under `InferRequest::LoadFromSharedMemory` and `Stub::ProcessRequests`. The backend process, in a Triton backend thread: `boost::interprocess::rbtree_best_fit` allocation under `triton::backend::python::PbTensor::SaveToSharedMemory` (`libtriton_python.so`). So the stub read a request out of the shared memory pool that held garbage, and the backend died allocating room for the next request in the same pool. This is the shared memory channel between Triton and a model's stub process, not the stream ingest and not the scene analytics.
- **With its time service active, the device's wall clock is stepped forward about every 33 s.** A probe over 200 s, with a reading every 5 ms, saw six steps of 1261 to 1506 ms, 32.2 s apart; the wall clock gained 8.475 s on the monotonic clock, all of it in the steps. Two things set the clock. `systemd-timesyncd`, the distribution's only time service, steps it to NTP time at each poll (interval 32 s). Something else, which is not a process of the distribution and which changes the kernel's tick and frequency several times a minute, steers it to a time that is 0.76 s behind NTP time and equals the Windows clock within the measurement (the Windows time service is stopped). Between two steps the clock runs 3 to 6 % slow. The journal has a `systemd-resolved` line "Clock change detected" for each step. It was read on 2026-12-25 at 00:37:56 for the 72 hours before: the lines begin in the hour from 03:00 on 2026-12-22, each of the last three boots has them (117, 4616 and 309 lines), and each of the 45 full hours of the last two boots has 103 to 107. Docker was installed at 20:50 on 2026-12-22, so the steps do not come from DDA, and they were there during task 16.
- **Both crashes began at a step.**

  | Event | Its time (backend log) | The nearest step (journal) |
  |---|---|---|
  | First crash: `Stub process ... is not healthy` | 21:57:10.030 | 21:57:10.028 |
  | Second crash: the same error | 22:06:05.893 | 22:06:05.893 |

  In the two runs that were in flight, the log's time stamps (wall clock) put 1415 and 1232 ms between the request to Triton and the error. The node durations of the same runs (monotonic clock) are 181 and 37 ms. While the workflow ran, the clock was stepped 4 times before the first crash and 11 times before the second; the fourth and the eleventh step hit.
- **Triggered runs without a stream.** 600 triggered runs of task 16's static image workflow, one every 0.5 s, with the bridge stopped: 600 completed, none failed, no restart. Nine steps fell into the test, two of them inside a run but outside the model call, seven between runs. So the test did not show the crash and could not rule it out. A triggered run makes the same model call. Its exposure is the time Triton waits for the stub, about 40 ms per run with the test picture, against one step every 32 s: roughly one run in 800. That figure is an estimate from these numbers, not a measurement.
- **With the time service stopped the clock is steady and the workflow runs.** `systemctl stop systemd-timesyncd` at 2026-12-25 01:12:25, with the owner's permission; the unit stayed enabled, and it was started again at 01:48:40 (36 minutes 15 seconds). A monitor on the device recorded the clock throughout: no step while the service was stopped; the kernel's tick at 10000 from 01:13:14 on; the monotonic clock within 26 ppm of the raw clock from 01:13:24 on; the offset from NTP time +0.760 to +0.761 s in all 36 readings. In that time the same workflow completed 2,784 runs between 01:15:46 and 01:41:56, with the planned outage in between, with no failed run and no restart. After the service's start the steps came back within about two minutes: 779 to 984 ms, 33 s apart (once 65 s), in the six minutes recorded.
- **What is interpretation.** That Triton's Python backend waits for a stub's answer against a wall clock deadline, and that the two sides then fall out of step in the shared memory pool, is the reading that fits the logs, the stacks and the timing. It was not read in Triton's source. `libtriton_python.so` holds the message `is not healthy` and no message about restarting an unhealthy stub. How large a step has to be was not measured; the two crashes happened with steps of about 1.4 s.
- **Scope.** The fault is not specific to stream cameras or scene analytics: every workflow with a model makes the same call. A continuous workflow makes it most often. On a device whose clock is not stepped during a run the fault stays hidden.
- **Not fixed.** A fix is a change of the LocalServer image (Triton's Python backend), which needs a build, or a lasting change of the device's time keeping, which is the owner's. Neither is in this change. At the end of the run the time service ran again on the device, and the steps were back. After the run the owner had the service switched off on the device: "After the run" has what that shows and what it does not. The fault is tracked in `.kiro/specs/triton-python-stub-clock-step-crash/bugfix.md`. [2026-12-27: fixed for this target in builds that hold `src/edgemlsdk/patches/edgeml-triton-python-backend-r25.11.diff`; `.kiro/specs/triton-python-stub-clock-step-crash/verification-notes.md` has the check.]

### The bridge and the synthetic source

- **Why a bridge.** The device's cameras belong to Windows; the WSL distribution has no `/dev/video*`. A folder in the owner's Windows profile holds MediaMTX v1.23.0 (x64, runs emulated) and FFmpeg n9.1 (Windows arm64), with one configuration file and one start script. MediaMTX serves `rtsp://127.0.0.1:8554/webcam` and starts ffmpeg, and with it the webcam ("ASUS FHD webcam" through DirectShow, 1920x1080, 15 frames a second, H.264 with a key frame every second), only while a reader is connected. With `networkingMode=mirrored` the distribution reaches it at `127.0.0.1`. The two files are in `assets/dda-webcam-bridge` with a readme, the user guide has the steps (section 26), and README 7.7 has what was measured.
- **For the checks** the same MediaMTX ran with a second, temporary configuration: the installed one plus an RTMP listener on `127.0.0.1:1935` and three more on-demand paths, `live/webcam` (the webcam, to read it over RTMP), `live/cat` and `live/cat265` (the synthetic stream in H.264 and H.265). Read at two of its starts, the process had the sockets `127.0.0.1:8554` and `127.0.0.1:1935`, TCP, and no other. The configuration and the clips were deleted after the checks; the folder holds its installed files again.
- **The synthetic stream.** The device's only model is the test detector of 16.4, whose 16 classes are animals, so a room gives it nothing to count. The stream is a 60 s clip at 1280x720 and 15 frames a second, looped: the test image of 16.4 (`chelsea.png`) for 40 s, then gray for 20 s, a key frame every second, no B-frames. It was made in the bridge folder with its ffmpeg, once with `libx264` (H.264 High) and once with `libx265` (HEVC Main, tag `hvc1`).
- Every bridge start had a time limit and was stopped when its step ended. The webcam was on for 149 s in all.

### Sources and decoders

Device as it is, 2026-12-24: the capabilities were read at 21:48, and the sources ran from 21:52 to 21:53. `GET /streams/capabilities` (C1): `rtsp true`, `rtmp true`; H.264 hardware `nvh264dec`, software `avdec_h264`; H.265 hardware `nvh265dec`, software `avdec_h265`; no `probeError`.

Each source was created through the LocalServer API with `streamSettings {"decoder": "auto"}`, tested with `POST /image-sources/<id>/test-connection`, and deleted. S5 is the exception: it is the existing source of the webcam, the registry camera that the demo workflow uses.

| Row | Source | Connection test | Stream health |
|---|---|---|---|
| S1 | synthetic H.264, `rtsp://127.0.0.1:8554/live/cat` | `ok: true`, "Connected: the camera is streaming", 1.9 s | `streaming`, `h264`, 1280x720, `decoder hardware`, `nvh264dec`, `decoderFallback false`, `reconnects 0` |
| S2 | synthetic H.264, `rtmp://127.0.0.1:1935/live/cat` | `ok: true`, 6.6 s | `streaming`, `h264`, 1280x720, `nvh264dec`, no fallback |
| S3 | synthetic H.265, `rtsp://127.0.0.1:8554/live/cat265` | `ok: true`, 1.0 s | `streaming`, `h265`, 1280x720, `nvh265dec`, no fallback |
| S4 | synthetic H.265, `rtmp://127.0.0.1:1935/live/cat265` (Enhanced RTMP) | `ok: true`, 6.2 s | `streaming`, `h265`, 1280x720, `nvh265dec`, no fallback |
| S5 | the webcam, `rtsp://127.0.0.1:8554/webcam` | `ok: true`, 2.2 s | `streaming`, `h264`, 1920x1080, `nvh264dec`, no fallback |
| S6 | the webcam, `rtmp://127.0.0.1:1935/live/webcam` | `ok: true`, 7.9 s | `streaming`, `h264`, 1920x1080, `nvh264dec`, no fallback |

The previews of the four synthetic sources answered HTTP 200 with a 1280x720 image. The checks did not call the preview route on a webcam source. The preview frames the LocalServer cached for these sources, two of them webcam frames, were removed again through its API.

### The deployed workflows

- **Continuous, over RTMP.** `arm64nv-stream-verify`, version 1: `rtmp_stream_source` (`rtmp://127.0.0.1:1935/live/cat`, `processing_mode continuous`, `frames_per_second` 2.0, `max_frame_age_ms` 2000, `keep_recent_runs` 20, `keep_notable_runs` 200), `model_inference` (the detector of 16.4), `detection_counter`, `object_association`, `event_gate`, `capture`. Validated without a finding and packaged for `arm64_nvidia` (201). Deployed with a manual URL for the source node: `camera_bindings_delivered true`, requested at 21:54:36, `COMPLETED` at 21:55:37. On the device the registration is `registered` with arch `arm64_nvidia` (W1).
  - **Device as it is (W2, failed).** 60 s window from 21:56:17: `running` at every sample, `effectiveFps` 1.88 to 2.0, `completed` 117 to 210, stream `streaming` with `nvh264dec` and `reconnects 0`; `failed` 0 until the last sample, where it is 15. The check's pause request was never answered: the backend had crashed. See "The limit".
  - **Time service stopped (W2, passed).** 60 s window from 2026-12-25 01:15:46, right after the workflow had started again: `running` at all seven samples, `effectiveFps` 0.3 rising to 2.0, `completed` 824 to 944 (+120), `failed` unchanged; stream `streaming`, `h264`, 1280x720, `decoder hardware`, `nvh264dec`, no fallback, `leases 1`.
  - **Pause and resume (W6).** Paused: state `paused`, `started` 1017 and `completed` 1004 unchanged over 10 s. A manual trigger while paused completed in 1.1 s. Resumed: `running` at once, `completed` 1024 ten seconds later.
- **Triggered, with the webcam over RTSP.** `builtin-webcam-detect`, version 1, the workflow the Portal refused before the deploy: `rtsp_camera_source` (`processing_mode on_trigger`), `model_inference` (the same detector), `capture`. Deployed with the source node bound to the device's registry camera for `rtsp://127.0.0.1:8554/webcam` (type RTSP, transport `tcp`, `synced`): `camera_bindings_delivered true`, requested at 01:45:13, `COMPLETED` at 01:46:06; registration `registered`, arch `arm64_nvidia` (D1). Time service stopped.
  - **The stream under the workflow (D2).** `streaming`, `h264`, 1920x1080, `decoder hardware`, `nvh264dec`, no fallback, `leases 1`, `reconnects 0`, `sourceFps 15.0`. The bridge started the webcam's ffmpeg in the second the workflow was registered (01:45:40).
  - **Three triggered runs (D3).** All `completed`, in 0.6, 0.6 and 0.5 s. Each run's metadata has `stream.source` with `seq` (355, 371, 386), `acquiredAtMs` and the camera's id at 1920x1080, and the model's result: an empty detection list, `is_anomalous 0`, `confidence 0`. The detector's classes are animals and it found none in the room. Run log: `Stream frame 355 from cfg-fy5mgsar fed to node source (1920x1080, selected by binding)`, `Resolved workflow model 'resnet18-cam-detector' to deployed Triton model 'model-resnet18-cam-detector-arm64-cuda'`, `Triton inference result received: is_anomalous=0`. Nodes `source`, `model` and `capture`: `success`. `hasImageResults true`, one output image with an overlay.
- **Retiring the continuous workflow.** Removing a workflow component does not unregister the workflow (finding 3), so the verification workflow got a version 2 without a stream (`folder_source`, the detector, `capture`), packaged (201) and deployed (`COMPLETED` at 01:43:32). On the device version 2 is `registered` and version 1 `removed`; the device's RTMP connection closed at 01:43:55 and the bridge stopped the clip's ffmpeg at 01:44:05.

### Scene analytics

Time service stopped; the continuous workflow above, on the synthetic stream. Node parameters: `detection_counter` with `classes` `Egyptian cat, tabby, zebra`, `min_confidence` 0.25, a zone that is the upper half of the frame, `zone_rule` `center`; `object_association` with `subject_class` `Egyptian cat`, `required_classes` `tabby`, `min_overlap` 0.5; `event_gate` with `condition` `counter.count.counts.egyptian_cat > 0`, `activate_after` 3, `clear_after` 3, `emit` `on_change`.

The workflow was paused 3 s after a gate transition and the metadata of its newest runs was read from the device. On the build box, `verify_analytics.py` ran the shared implementation (`workflow_core/analytics/scene.py` at `b71f447e`) over each run's own detection list and frame size and compared: exit 0.

- **Detection counter (W3).** Six sampled runs; the device's `counter.count` equals the recomputed value in each. Three runs count inside the zone: totals 20, 20 and 21 (Egyptian cat 13 or 14, tabby 4 or 5, tiger cat 2, zebra 0) out of 36 to 39 detections in the frame. A label that is detected but not listed in `classes` is still counted, hence tiger cat, and a listed label is reported when unseen, hence zebra 0. Three runs, in the gray phase, have no detection and count none.
- **Object association (W4).** The device's `association.assoc` equals the recomputed value in each of the six runs. The three runs with the test picture have 23 or 24 subjects, 4 or 5 compliant, 18 or 19 violations.
- **Event gate (W5).** A replay of 18 consecutive runs (frames 903 to 989, 17 steps from the oldest run's state) equals the device's `event.gate` in every step: `active` with `consecutive_true` 73 to 80, then three runs without an Egyptian cat, `cleared` on the third (frame 953), then `inactive` with `consecutive_false` up to 10. The four newest notable runs are `cleared` (frame 953), `activated` (553), `cleared` (353), `activated` (13).
- The event gate was verified through its metadata and the notable runs. `capture` is an element of the pipeline and is not gated by it, and the workflow has no MQTT, S3 or digital output node.

### Outage, recovery and twenty minutes

Time service stopped.

- **RTMP stream, bridge stopped (W7).** One second after the stop: state `waiting_for_stream`, stream `reconnecting`, error category `network_error`; from 11 s on the category is `timeout`. In the 19 samples from 1 s to 91 s after the stop, `started`, `completed` and `failed` did not move.
- **RTMP stream, bridge started (W8).** `running` with the stream `streaming` 33 s after the start; `completed` +53 in the next 26 s; `failed` unchanged. At the bridge start of 01:15:05 the device's RTMP connection read the stream 26 s after the start.
- **Twenty minutes (W9).** 21 samples from 01:21:56 to 01:41:56, one a minute. `running` at every sample, `effectiveFps` 2.0 (1.75 at the first). `completed` 1208 to 3608: 2,400 runs, 119 to 121 in every minute. `failed` unchanged. `notable` 34 to 74, two gate transitions a minute. Stream `streaming` throughout, `reconnects` unchanged. Backend container: `RestartCount` unchanged, `healthy` at every sample, memory 2.03 GiB at the first sample and 2.064 GiB at the last, of 25.14 GiB; the stream worker's resident memory 220104 to 220180 KiB; the model's Triton stub 1818040 KiB at every sample.
- **Retention.** After the run the folder of the recent runs holds 20 entries (`keep_recent_runs` 20) and the folder of the notable runs 89 (`keep_notable_runs` 200).
- **The webcam, bridge stopped (D4, recorded).** One second after the stop the stream is `reconnecting` with category `network_error`; `leases 1` stays. A run triggered 25 s after the stop `failed` after 2.1 s on node `source`: "stream camera cfg-fy5mgsar delivered no frame newer than 2000 ms (state reconnecting: no frame within 20 s of connecting)", no image results. After it the category is `timeout`.
- **The webcam, bridge started (D5).** `streaming` with `nvh264dec` 17 s after the start. One triggered run `completed` in 0.6 s with an output image.

### State at the end

At 2026-12-25 01:59, when the run ended. The time service and the crash dumps changed afterwards: see "After the run".

- No bridge process, ports 8554 and 1935 closed, the webcam off. `aws.edgeml.dda.LocalServer.arm64Nvidia` 1.0.0 RUNNING, the backend container `healthy` with `RestartCount 2`, the model `READY` with `gpuActive True`. `systemd-timesyncd` active and enabled, as before the run.
- Registered on the device: the two workflows of task 16, the retired verification workflow (version 2) and `builtin-webcam-detect`, which stays deployed as the demo workflow. Its camera's stream health reads `reconnecting` with `leases 1` while the bridge is stopped.
- The demo workflow's four completed runs keep their frame and its overlay in their run folders on the device, as every run's results are kept: eight images of the webcam. The verification workflow left 101 run folders of the synthetic stream and the narrowing test 601 of the test picture.
- On Windows: the four crash dumps of the two crashes, 9.3 GB, in the Windows user's `AppData\Local\Temp\wsl-crashes`. They are copies of process memory. One is of the backend process that had handled the two webcam connection tests, so it may hold remnants of those frames.
- In the test portal: the two workflows, their component versions, and three deployments to the device, the last of which is the demo workflow's.

### After the run: the time service switched off, the crash dumps removed (2026-12-25)

After the run the owner asked for two changes on the device. They were made through Run Command, as root. No row of "Outcome" was run again between them and the repeat of 14:47, which is the next part. Evidence: `owner-actions-2026-12-25.md` and `logs/101` to `logs/103` in the evidence folder.

- **`systemd-timesyncd` switched off at 06:40:50.** `systemctl disable --now systemd-timesyncd`, exit 0. Before it the unit was `active` and `enabled`, no other time service ran, and the journal had 18 clock steps in the last 10 minutes. After it the unit is `inactive` and `disabled`: the command removed its start at boot and its D-Bus alias. Nothing else of the time keeping was changed. `systemctl enable --now systemd-timesyncd` undoes it.
- **The clock afterwards**, read from 06:42:07 to 06:45:15. The journal has no step between 5 s after the switch-off and 06:42:07; the last one is of 06:40:36. Then a reading every 20 ms over 180 s: no step of the wall clock larger than 3 ms, the wall clock and the monotonic clock within 1 ppm of the raw clock, the kernel's tick at 10000 in all 18 readings. The wall clock was 0.750 s behind NTP time at the start and at the end, and the Windows clock equals it within the measurement. No time service runs in the distribution. The run's 36 minutes with the service stopped had read alike: no step, the tick at 10000, 0.76 s behind NTP time ("The limit").
- **What this does not show.** No workflow ran while the clock was read; the backend container was `healthy` with `RestartCount 2`, started 2026-12-24 22:06:27, as at the end of the run. Until the repeat of 14:47 (the next part), that a continuous workflow runs with the service off rested on those 36 minutes of the run. The clock after the laptop sleeps, or after the distribution restarts, has not been observed with the service switched off. The model runtime is unchanged, so the fault is not fixed.
- **The four crash dumps removed at 06:41:01**, 9.3 GB, each matched by name and size before it was deleted. Two dumps of the Systems Manager agent's worker process, 10 MB each, stay in the folder; they are not DDA's. The call stacks read from the four dumps are in the evidence folder (`logs/gdb/`).

### The owner's decision and the repeat of the continuous check (2026-12-25)

The owner decided on 2026-12-25 that the floor entry stays ("Outcome" above has the words). Two things came with the decision.

- **The crash is tracked separately**, in `.kiro/specs/triton-python-stub-clock-step-crash/bugfix.md`: the defect, its evidence and what a fix has to hold. A fix needs a LocalServer build and is not in this change.
- **The continuous check was run once more** in the device's lasting state, with `systemd-timesyncd` `inactive` and `disabled` since 06:40:50. The repeat is rows W1, W2 and W9, with the run's sampling and pass conditions. W2 is the check that failed on 2026-12-24, and W9 keeps the workflow running for twenty minutes, longer than the 2 and the 6 minutes after which the backend crashed. The scene analytics recomputation, pause and resume, and the outage (W3 to W8) do not depend on the time service and were not repeated. Evidence: `logs/120` to `logs/151` in the evidence folder, with the scripts in `brief2/` there.

**The setup.** Nothing was built and the Portal was not deployed: it still runs `b71f447e`. Version 1 of `arm64nv-stream-verify`, the continuous workflow of "The deployed workflows", was deployed again as it was packaged on 2026-12-24 (component version 1.0.0), with the same manual URL for its source node: requested at 14:46:28, HTTP 201, `camera_bindings_delivered true`, `COMPLETED` at 14:47:06. The synthetic clip was made again in the bridge folder from the same picture with the same options, and it equals the clip of 2026-12-24 byte for byte. The bridge's MediaMTX ran from 14:45:42 to 15:10:45 with a temporary configuration that serves the clip only: RTMP on `127.0.0.1:1935` for DDA and RTSP on `127.0.0.1:8555` for the clip's publisher, the two sockets the process had. It has no webcam path and nothing listened on 8554. The demo workflow is deployed on the device and holds its camera open (finding 2), so with the webcam's path the webcam would have been on for the whole check. The webcam's stream read `reconnecting` at the start of W2, and port 8554 was closed at every read.

| Row | Result, time service switched off |
|---|---|
| W1 | Passed: registration `ca22aad1-6fd7-495f-b654-93052df0038f:1` `registered` again at 14:46:57, arch `arm64_nvidia`; version 2 `removed` |
| W2 | Passed. 60 s window from 14:47:14, 17 s after the registration: `running` at all seven samples, `effectiveFps` 1.24 rising to 2.0, `completed` 3799 to 3919 (+120), `failed` 22 at every sample (+0); stream `streaming`, `h264`, 1280x720, `decoder hardware`, `nvh264dec`, no fallback, `leases 1`, `reconnects 0` |
| W9 | Passed. 21 samples from 14:48:41 to 15:08:41, one a minute: `running` with `effectiveFps` 2.0 at every sample; `completed` 3970 to 6371, 2,401 runs, 119 to 121 in every minute; `failed` 22 at every sample; `notable` 89 to 129; stream `streaming` throughout, `reconnects 0`. Backend container `healthy` with `RestartCount 2` at every sample, started 2026-12-24 22:06:27 as before; memory 2.141 GiB at the first sample and 2.164 GiB at the last, of 25.14 GiB; the stream worker's resident memory 220692 to 220716 KiB; the model's Triton stub 1820272 KiB at every sample. Retention after the run: 19 folders of recent runs (`keep_recent_runs` 20) and 144 of notable runs (`keep_notable_runs` 200) |

- **The counters carry on from the run.** `failed` read 13 at the end of the run's twenty minutes and 22 at the start of this repeat. The nine runs between failed on 2026-12-25 from 01:43:20 to 01:43:24, when the run retired version 1: its files were removed under the running workflow ("Cannot load compiled_pipeline.json").
- **The clock.** A monitor on the device read the wall clock and the monotonic clock every 20 ms from 14:44:52 to 15:09:08: no step larger than 3 ms, the kernel's tick at 10000 in all 146 samples, `systemd-timesyncd` `inactive` in all of them, and the wall clock 0.727 to 0.729 s behind NTP time in all 25 readings. The journal has no `Clock change detected` line since the switch-off; the last one is of 06:40:36.
- **From the registration to the retirement** the workflow ran for 23 minutes, 14:46:57 to 15:09:55. Between the first sample of W2 and the last of W9 it completed 2,572 runs with no failed run and no restart of the backend.
- **Retired again.** Version 2, the form without a stream, was deployed again (`COMPLETED` at 15:10:16): version 2 `registered`, version 1 `removed`, the device's RTMP connection closed at 15:10:28, and the bridge stopped the clip's ffmpeg at 15:10:38. Five runs of version 1 failed from 15:09:55 to 15:09:57, as nine had at the first retirement, with the same message. The bridge was stopped at 15:10:45 and the clip, the picture and the temporary configuration were deleted; the folder held its seven files with their checksums of before the check. The bridge's log of this start has no warning and no error.
- **The demo workflow as it was.** `builtin-webcam-detect` stayed `registered` throughout. Its deployment was made again with the same camera binding (`COMPLETED` at 15:12:27), which took the verification workflow's binding out of the device's bindings shadow again. The shadow holds the one binding it held before the repeat, and the device's latest deployment is the demo workflow's, with the components of before.

**The bridge from the repository's files.** `assets/dda-webcam-bridge` holds `start-webcam-bridge.cmd` and `mediamtx.yml`. The settings file is the installed one byte for byte (sha256 `55a8c216...`). The start script has the installed script's text with LF line ends, where the installed copy had CR LF (sha256 `c6aa60a9...` and `f027b55c...`). Until this check the script itself had not been run on the device: the run had started MediaMTX with the command the script holds.

- At 15:13:41 both files were written into the bridge folder with the repository's bytes and checked by sha256. At 15:13:43 the bridge was started as a double-click starts it, with `cmd.exe /d /c C:\Users\<user>\dda-webcam-bridge\start-webcam-bridge.cmd`, through WSL interop and not from the desktop, with a limit of 240 s. The script printed its two lines and started `mediamtx.exe mediamtx.yml`. The process's only socket was `127.0.0.1:8554`, TCP.
- The webcam's stream read `streaming` at 15:14:24, 41 s after the start: `h264`, 1920x1080, `decoder hardware`, `nvh264dec`, no fallback, `leases 1`. The device's reconnect schedule set the time. The bridge's log has a first connection from the device at 15:13:51 that ended a second later, the second the device stamped with `no frame within 20 s of connecting`. The device's next connection, at 15:14:21, read the stream.
- One triggered run of the demo workflow `completed` in 0.6 s on frame 396 of `cfg-fy5mgsar` at 1920x1080, with the model's result (an empty detection list, `is_anomalous 0`) and an output picture with an overlay. Run log: `Stream frame 396 from cfg-fy5mgsar fed to node source (1920x1080, selected by binding)` and `Triton inference result received: is_anomalous=0`. It is the first run on a webcam frame with the time service switched off.
- The bridge was stopped at 15:15:09: no bridge process, no `mediamtx.exe` or `ffmpeg.exe` on Windows, port 8554 closed. The webcam was on for 59 s in all, from 15:13:51 to 15:14:02 and from 15:14:21 to 15:15:09. The bridge's log has no warning and no error.
- The bridge folder keeps the repository's two files.

**State after the repeat.** Read at 15:19:25 and 15:19:54: no bridge process, ports 8554, 8555 and 1935 closed, the webcam off (the device received its last webcam frame at 15:15:09). `aws.edgeml.dda.LocalServer.arm64Nvidia` 1.0.0 RUNNING, the backend container `healthy`, started 2026-12-24 22:06:27 with `RestartCount 2`, both as before the repeat; the model `READY` with `gpuActive True`. `systemd-timesyncd` `inactive` and `disabled`, no clock step in the journal since the switch-off, the wall clock 0.728 s behind NTP time. No new crash dump. Registered: the two workflows of task 16, the retired verification workflow (version 2) and `builtin-webcam-detect`, whose camera's stream reads `reconnecting` with `leases 1`. The repeat left 50 more run folders of the synthetic stream on the device (151 now) and one more of the demo workflow (6 now): its frame and overlay bring the webcam images in those folders to ten. In the test portal it left three more deployments to the device, the last of which is the demo workflow's. No workflow version and no component version was added.

### The bridge with an FFmpeg build that stays available (2026-12-25)

In every check above the bridge's `ffmpeg.exe` was that of a daily build of FFmpeg-Builds, `autobuild-2026-12-24-14-01` (`ffmpeg-n9.1-58-gdc3fa0e87b-winarm64-gpl-9.1.zip`, sha256 `27337db6...`). That project keeps its last 14 daily builds, and the last build of each month for two years, so the release with that archive goes away about 2027-01-07. On 2026-12-25 the owner agreed to one check with a build that stays: "2. yes", to a question that named the one more program file the check puts into the bridge folder. Evidence: `logs/180` to `logs/192` in the evidence folder, with the scripts in `brief3/` there; `BRIEF-3.md` there has the question and the answer.

- **The build.** `autobuild-2026-11-30-12-45`, the project's last build of November 2026. Of the 23 month-end releases it offered on 2026-12-25, this is the only one with an archive of the release line 9.1 for Windows on Arm; December's last build was not out. The archive is `ffmpeg-n9.1-7-gb19b76de55-winarm64-gpl-9.1.zip`, 145,251,611 bytes, sha256 `aacf1a4bb73a3da118361d0a7e02dc9a3ebbd805b9218994b1a1cfad2579b73f`.
- **The download, at 22:53.** The archive and the release's `checksums.sha256` were downloaded inside the distribution. Before anything was unpacked, the archive's sha256 equalled its line in that file, and the file was the release's asset (sha256 `12562bc1...`, as GitHub's API gives it). One member, `bin/ffmpeg.exe`, was copied straight into the bridge folder as `ffmpeg-n9.1-7-gb19b76de55.exe`: 100,279,296 bytes, sha256 `f526f256...`. Nothing else was unpacked. The program reports `ffmpeg version n9.1-7-gb19b76de55-20261130` and lists the `dshow` input, the `libx264` encoder and the RTSP output. The archive's license text equals the folder's `LICENSE-ffmpeg.txt` byte for byte.
- **The start, at 23:01:08.** `mediamtx.yml` names `./ffmpeg.exe`, so for the check the two programs changed names inside the folder, and they changed back after it; each was identified by its sha256. `start-webcam-bridge.cmd` and `mediamtx.yml` were the repository's files (sha256 `c6aa60a9...` and `55a8c216...`), and the bridge was started as at 15:13, with `cmd.exe` through WSL interop and a limit of 240 s. MediaMTX's only socket was `127.0.0.1:8554`, TCP.
- **The stream.** The device connected at 23:01:35 and MediaMTX started the folder's `ffmpeg.exe`, which was the month-end build's program at the read before the run and at the read after it. The webcam's stream read `streaming` at 23:01:39, 31 s after the start: `h264`, 1920x1080, `decoder hardware`, `nvh264dec`, no fallback, `leases 1`, `sourceFps 15.0`.
- **One triggered run** of the demo workflow `completed` in 0.6 s on frame 410 of `cfg-fy5mgsar` at 1920x1080, with the model's result (an empty detection list, `is_anomalous 0`) and an output picture with an overlay. Nodes `source`, `model` and `capture`: `success`. Run log: `Stream frame 410 from cfg-fy5mgsar fed to node source (1920x1080, selected by binding)` and `Triton inference result received: is_anomalous=0`. The backend did not restart.
- **Stopped at 23:01:50**, by ending the bridge's processes: no bridge process, no `mediamtx.exe` or `ffmpeg.exe` on Windows, port 8554 closed. The bridge ran for 42 s and the webcam was on for 15 s, from 23:01:35. The bridge's log has no warning, no error and no line from ffmpeg.
- **What this shows, and what it does not.** With this build the bridge opens the webcam through DirectShow with the options of `mediamtx.yml`, encodes with `libx264` and publishes to MediaMTX, and the device decodes the stream and completes a workflow run on a frame. That is one start and one run. The processor use, the connection tests, the synthetic clips, the stream over RTMP and every other run were made with the daily build.
- **The bridge folder afterwards** holds one more file, `ffmpeg-n9.1-7-gb19b76de55.exe`. Its `ffmpeg.exe` is the daily build's program again (sha256 `133492a1...`), so the device's bridge runs what the checks above ran. The seven files it held before have their checksums of before.

**State after the check.** Read at 23:06:29 and 23:07:01: no bridge process, ports 8554 and 1935 closed, the webcam off (the device received its last webcam frame at 23:01:49). The backend container `healthy`, started 2026-12-24 22:06:27 with `RestartCount 2`, both as before; the model `READY` with `gpuActive True`. `systemd-timesyncd` `inactive` and `disabled`, no clock step in the journal since the switch-off. `builtin-webcam-detect` is `registered` as before, its camera's stream reads `reconnecting` with `leases 1`, and the device's latest deployment is still the demo workflow's of 15:12. The check left one more run folder of the demo workflow on the device (7 now): its frame and overlay bring the webcam images in those folders to twelve. Nothing was built, nothing was deployed, and the test portal was not called.

### Findings

Not from this change, and not fixed in it:

1. **A step of the wall clock during a model call restarts the backend**, see "The limit". It concerns any workflow with a model on LocalServer 1.0.0. It was found here because the Reference_Device's clock was stepped about 106 times an hour while its time service ran. It is tracked in `.kiro/specs/triton-python-stub-clock-step-crash/bugfix.md`.
2. **A registered stream workflow holds its camera open**, triggered or continuous: the stream health shows `leases 1` from the registration on. With a source that publishes on demand, as the bridge does, the camera is on for as long as the source runs while such a workflow is deployed. While the source is down the session keeps trying to connect, the stream reads `reconnecting`, a continuous workflow waits in `waiting_for_stream`, and a triggered run fails on the camera node after about 2 s. README 7.7 and the bridge's own notes say so.
3. **Removing a workflow component does not unregister the workflow.** At the start of the run the two workflows of task 16 were still `registered` on the device. Only a newer version of the same workflow replaced a registration here (version 1 of the verification workflow became `removed` when version 2 arrived). A workflow with a stream source is therefore retired with a version that has none.
4. **Each backend crash under WSL writes two crash dumps** into the Windows user's `AppData\Local\Temp\wsl-crashes`: 9.3 GB for the two crashes. Writing them took 32 s the first time and 18 s the second, and the API did not answer during it.
5. **A device-local workflow cannot take a stream camera.** The LocalServer answers HTTP 400: "Stream cameras (RTSP and RTMP) are supported in deployed workflows, live preview, and image capture. They cannot be used by a classic workflow or a digital-input capture." (2026-12-24, before this run's deploy.)
6. **The device was offline for 3 hours 46 minutes before the run** (last ping 17:57:59, back at 21:44). The organization's patch association (`AWS-RunPatchBaseline`, Install) started on it at 17:58:59; its apt run at 18:01:17 upgraded `libexpat1` and `libexpat1-dev` and nothing of Docker, containerd or the NVIDIA Container Toolkit. The distribution's journal ends at 18:05:01 and the next boot begins at 21:44:24, when the owner woke the laptop. The cause of the stop is not shown by the evidence.
7. **The backend container was the installed image.** Another run had copied a changed `triton_edge_client.py` into the running container earlier on 2026-12-24. The distribution's restart recreated the container: created 21:44:32, `RestartCount 0`, the file with the image's checksum, no changed `.py` file in `docker diff`. So the checks ran on 1.0.0 as built, and no restart by this run was needed.
8. **The Windows Firewall rules for `mediamtx.exe` are Allow rules.** Windows added two inbound rules (TCP and UDP, Public profile) as Block rules on 2026-12-24, when a first test ran MediaMTX with its MoQ server still on. The firewall's event log shows them changed to Allow at 21:44:13 from the Windows desktop, when the owner woke the laptop; this run has no elevation and did not change them. They have no effect while MediaMTX listens on `127.0.0.1` only, which is what the listener reads and the bridge's logs of this run show.

### Not tested

- A continuous workflow, the scene analytics nodes, an outage and a 20-minute run with the device's time service active, as the run found the device: the one attempt failed (W2), and the rows W2 to W9 and D2 to D5 passed with the service stopped.
- With the service switched off as a lasting setting, which the device has since 2026-12-25 06:40:50: the scene analytics recomputation, pause and resume, and the outage and recovery (W3 to W8), which passed with the service stopped and were not repeated. The clock after the laptop sleeps or the distribution restarts ("After the run"). Any other change of the device's time keeping.
- A fix of the model runtime, and how large a clock step has to be to cause the crash.
- Sources with credentials through the Portal, TLS (`rtsps`, `rtmps`), the error categories for a wrong path or an unsupported codec, a run of hours, and OBS or a network camera as the source. Every source was on the device's loopback address and came from MediaMTX.
- The software decoders and the fallback to them: every source ran with `decoder auto`, which chose the hardware decoder.
- H.265 from the webcam, which the bridge publishes as H.264. RTMP from the webcam in a deployed workflow, continuous processing of the webcam, and the scene analytics nodes on the webcam: the webcam ran in connection tests over RTSP and RTMP and in triggered runs over RTSP; the continuous workflow and the analytics ran on the synthetic H.264 stream over RTMP.
- More than one stream session at a time. Image capture from a stream source.
- Outputs behind the event gate (MQTT, S3, digital output).
- The repository's on-hardware harness (`test/on-hardware/harness`, stage `test_35_stream_cameras.py`): it does not accept `arm64_nvidia` and needs pytest, which the device does not have. Its checks were made with scripts over Run Command.
- USB passthrough of the webcam into WSL (usbipd-win), WSL's default NAT networking, another camera, a bare-metal host. The start script by a double-click on the Windows desktop: it was run with `cmd.exe` through WSL interop. A stop of the bridge by closing its window or with Ctrl+C: every stop ended the bridge's processes with a script.
- An FFmpeg build other than the two that ran. With the build of 2026-11-30, anything beyond one start of the bridge and one triggered run on a webcam frame.
- RF-DETR-Seg and Layout Check on this device. Their floors have no `arm64_nvidia` entry.
