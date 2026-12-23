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

The amended D1 works on the Reference_Device. Whether the new wheel also runs on a Thor was not tested, so the design keeps the two wheels apart (Open Question 6).

## WSL lifecycle (2026-12-22)

- The device lost its SSM connection twice. First at 20:18 UTC: the journal shows that boot ending at 20:24 UTC and the next one starting at 20:50 UTC, when the owner woke the laptop. Second at 21:40 UTC: the same boot continued afterwards, so the distribution was suspended, not stopped, and the download resumed after it.
- The cause of the first stop is not known. The owner then set Windows not to sleep while plugged in.
- The owner observes that the distribution stops when no terminal window is open. Microsoft's `.wslconfig` reference (learn.microsoft.com/windows/wsl/wsl-config, read 2026-12-22) documents `[general] instanceIdleTimeout`: "The number of milliseconds that a distro is idle, before it is shut down. Set to -1 to disable auto shutdown", default 15000. It also documents `[wsl2] vmIdleTimeout` (default 60000, the VM) and `[wsl2] memory` (default 50% of Windows memory; the distribution sees 25 GB). Not yet tested with `instanceIdleTimeout=-1`.
- 22:35 UTC: the owner set `instanceIdleTimeout=-1` and restarted WSL. A logger on the device (`start-idle-log.sh`) records the attached terminals every 30 seconds. Up to 00:26 UTC one login session (`/bin/login -f` on `pts/1`, opened at the restart) stayed attached, so the distribution was never without a terminal and the test has not run yet.
- 00:33 UTC: the owner closed every terminal window on Windows (Ubuntu, PowerShell, Command Prompt), but the session stayed: `login` and an idle `-bash`, unused since 16:35:52 local, environment without `TERM`, no child processes. At 00:35:13 UTC I ended it with `loginctl terminate-session`. WSL's `/init` (PID 2) still held the terminal's master side afterwards.
- From 00:35 to 00:46 UTC, with no process on any terminal, the distribution kept running: the logger kept writing and the SSM agent kept checking in. Before the setting the owner saw the distribution stop when the windows closed.
- Not settled: because `/init` still held the old terminal, it is possible that Windows still counted a connection. A Windows restart after which the distribution starts without a terminal would settle it, and would also answer how a device starts the distribution after a restart.

## Task 1.5: vLLM for the device's GPU (2026-12-23, in progress)

The owner decided on 2026-12-23 to ship vLLM and PyTorch on this target.

- PyTorch 2.9.0+cu130 in the JP7 image runs on the device's GPU with its sm_120 code (task 1.2).
- Triton, the JIT compiler that torch and vLLM use, asks the assembler for `sm_121a` on a 12.1 GPU (`triton/backends/nvidia/compiler.py`, `sm_arch_from_capability`). The image's assembler at `/opt/dda/cuda-bin/ptxas`, copied from the base image's CUDA 13.0, accepts `sm_110a`, `sm_120`, `sm_120a`, `sm_121` and `sm_121a`. Checked in the JP7 image on the build host.
- vLLM v0.11.2 is being built with `install_vllm_gpu.sh` and `CUDA_ARCHITECTURES=12.1` in the JP7 image on the build host. It has not run on the device yet.
