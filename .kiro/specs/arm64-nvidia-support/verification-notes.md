# Verification Notes: ARM64 NVIDIA Support

Results of the spike (task 1) and the device validation (task 16) on the Reference_Device.

## Reference_Device

ASUS ProArt P14 (NVIDIA RTX Spark), Ubuntu 24.04.5 LTS under WSL2, reached through AWS Systems Manager Run Command (hybrid node `mi-0cb267be35c55999b`, us-west-2). Commands run as root.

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
