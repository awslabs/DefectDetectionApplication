# Design Document: ARM64 NVIDIA Support

## Overview

`aws.edgeml.dda.LocalServer.arm64Nvidia` is the LocalServer variant for arm64 hosts with an NVIDIA GPU on stock Ubuntu 24.04 (architecture id `arm64_nvidia`, Build_Target `ARM64_NVIDIA`). It is the fourth combination of the existing grid: x86 CPU (`amd64`), x86 GPU (`amd64Nvidia`), arm64 CPU (`arm64`), and now arm64 GPU without Jetson Linux. The JetPack variants stay as they are.

The design combines two things that already exist:

- **The image of the JetPack 7 target.** Its Dockerfiles start from a generic CUDA 13.0 / Ubuntu 24.04 arm64 image and install cuDNN and TensorRT from NVIDIA's `ubuntu2404/sbsa` repository.
- **The device lifecycle of the x86 GPU target.** Its recipe starts the backend under the `generic_nvidia` compose profile, which gets the GPU through the NVIDIA Container Toolkit.

Everything else is identity: a component name, a recipe, a build target, an architecture id and two model publish targets, added wherever the Portal enumerates them.

### Key design decisions

- **D1. No new Dockerfile, but its own ONNX Runtime build (amended after the spike).** The target builds from `src/backend/Dockerfile.jp7` and `src/edgemlsdk/Dockerfile.jp7`. A copy would have to be kept in step with JP7's pinned CUDA, cuDNN, TensorRT, ONNX Runtime and vLLM versions by hand. The Derivation_Helper selects the JP7 inputs for the new component name. The spike showed that the JP7 image's ONNX Runtime CUDA provider contains GPU code for Thor (compute capability 11.0) only, so on a 12.1 GPU every model fails at its first inference. The target therefore passes a CUDA architecture list for 12.1 to the ONNX Runtime build that `Dockerfile.jp7` runs, and uses its own wheel. The JetPack 7 build keeps its architecture and its wheel. vLLM, which the image also compiles for Thor, is built for the target's capabilities the same way. The image build then checks the compiled GPU code of both libraries against the supported capabilities and stops when a library lacks it (component 1, "Gate"). Spike task 1.5 showed that vLLM needs the check as well: the Thor build loads a model on a 12.1 GPU and returns wrong text without reporting an error.
- **D2. Lifecycle from `recipe-amd64-nvidia.yaml`, configuration from `recipe-arm64-jp7.yaml`.** The x86 GPU recipe hard-codes `--profile generic_nvidia` and runs no Jetson service. The JP7 recipe's configuration matches the image. `TextGenerationGpus` is not carried over: it configures the llama.cpp GPU engine, which `Dockerfile.x86_64_nvidia` installs (`install_llamacpp_gpu.sh`) and `Dockerfile.jp7` does not.
- **D3. `src/docker-compose.yaml` is not changed.** `backend_generic_nvidia` has no `platform:` pin and no `build:` section; it runs the `flask-app` image the build produced. If the device spike shows that the JP7 image needs something the service lacks, the change must keep `amd64Nvidia` behavior (Requirement 3.7).
- **D4. Derivation precedence.** `arm64Nvidia` contains the token `Nvidia`, which today selects the x86 GPU target. The new case is tested before `*Nvidia*`.
- **D5. Detection by GPU probe and compute capability.** An arm64 host without L4T becomes `arm64_nvidia` when its NVIDIA GPUs report a compute capability the image supports (D9), as an x86 host with an NVIDIA GPU becomes `x86_64_nvidia`. Existing non-Jetson arm64 hosts with such a GPU are reclassified at their next quick setup (owner's decision). Hosts with other NVIDIA GPUs, for example a Graviton instance with a T4G (compute capability 7.5), stay `arm64_cpu`: the image's ONNX Runtime would fail every inference on them, as Thor's build did on the Reference_Device. The Portal lets a user set the recorded architecture.
- **D6. Model publish targets `arm64-cuda` and `onnx-arm64-cuda`.** They mirror `jetson-xavier-jp7` and `onnx-jetson-xavier-jp7` and follow the naming of `x86_64-cuda` and `arm64-cpu`. Each carries its own HARD dependency on `arm64Nvidia`, because a Greengrass component has one top-level dependency list.
- **D7. Feature floors wait for a device run; vLLM and PyTorch ship from the first version.** Feature floors get no `arm64_nvidia` entry until a build has run the feature on the Reference_Device, as the existing convention has it. vLLM is different by the owner's decision: the image keeps the PyTorch and vLLM layers, builds vLLM for the supported capabilities, and the Portal offers vLLM models for `arm64_nvidia` without a flag. The device validation (Requirement 12.8) comes before the merge.
- **D8. WSL2 is a host condition and a documented reference setup, not a separate target.** The target is "arm64, NVIDIA GPU of a supported capability, Ubuntu 24.04, no L4T". WSL2 adds prerequisites that Station_Setup checks (systemd, GPU access in containers) or prints (the idle timeout), and that the documentation lists. The documentation describes WSL2 as the setup that was validated, not as general support.
- **D9. One list of supported compute capabilities.** `ARM64_NVIDIA_COMPUTE_CAPS` (first version: `12.1`) is defined in the Derivation_Helper. Its function `arm64_nvidia_cuda_architectures` gives the list in the two forms the builds take: `ORT_CUDA_ARCHITECTURES` for ONNX Runtime (CMake's form, `121`) and `VLLM_CUDA_ARCHITECTURES` for vLLM (torch's form, `12.1`). The Build_Script passes both to the image build, together with the list itself as the build argument `ARM64_NVIDIA_COMPUTE_CAPS`, and the image build's gates check for each capability of the list. The Detection_Helper, which ships to devices, carries a copy, and a test fails when the two differ. Supporting another GPU generation means adding its capability to the list and rebuilding.

### What was verified on `main`

Read or run on `main` at `d35d7952` from an arm64 build host. Line numbers are of that commit.

| Fact | How |
|---|---|
| `src/backend/Dockerfile.jp7`, `src/edgemlsdk/Dockerfile.jp7` and `plugin-build-images/Dockerfile.arm64_jp7` start from `nvcr.io/nvidia/cuda:13.0.2-devel-ubuntu24.04@sha256:5dc1bca2…` | `FROM` lines |
| That digest and the `13.0.1-devel-ubuntu24.04` tag publish `linux/arm64` | `docker buildx imagetools inspect` |
| The two JP7 Dockerfiles have no Jetson-specific instruction | Keyword scan of their non-comment lines (jetson, thor, tegra, l4t, argus, csi, orin, nvgst, nvv4l2, deepstream) |
| `derive_build_target` maps any name containing `Nvidia` to the x86 GPU target | `scripts/build-target-derivation.sh` |
| `build-custom.sh` pins Ubuntu 22.04 for aarch64 names without a JetPack flag (line 99) and stages the ONNX Runtime wheel only for JetPack flags (line 229) | `build-custom.sh` |
| The ONNX Runtime wheel manifest has one row per JetPack line; row 7 is `onnxruntime_gpu-1.23.2-cp311-cp311-linux_aarch64.whl` | `src/backend/edge_ml1_p_camera_management/onnxruntime-wheels.manifest` |
| `backend_tegra_gpu_enabled` has, and `backend_generic_nvidia` lacks: `runtime: nvidia`, `platform: linux/arm64/v8`, the mounts `/usr/local/cuda`, `/usr/lib/aarch64-linux-gnu/tegra`, `/tmp/.X11-unix`, `/var/run/dbus` and `/dev`, and the variables `OS`, `ARGUS_HEADLESS` and `NVARGUS_ENABLE_HEADLESS`. The two also set different `LD_LIBRARY_PATH` values | `src/docker-compose.yaml` |
| `recipe-arm64-jp7.yaml` runs `install_nvidia_csi_service.sh` at Install and takes the profile from `$DOCKER_PROFILE`; `recipe-amd64-nvidia.yaml` does neither | Both recipes |
| `detect_target_architecture` prints `arm64_cpu` for an aarch64 host without L4T and probes for a GPU only on x86_64 | `station_install/quick_setup/detect_arch.sh` |
| `setup_station.sh` registers the NVIDIA runtime only on L4T hosts and installs Greengrass with `--setup-system-service true` | The block from line 886, and line 1050 |
| The Portal's build targets are `JP5`, `JP6`, `JP7`, `AMD64`, `AMD64_NVIDIA`; `JP7` alone requires Ubuntu 24.04 | `edge-cv-portal/backend/functions/build_domain.py` |
| `DDA_LOCAL_SERVER_COMPONENTS` in `shared_components.py` has no `arm64JP7` entry | `git grep` |

### Assumptions tested on the Reference_Device

Task 1 (the spike) tested these on 2026-12-22, and A7 on 2026-12-23. Task 16 added to A3 and A5 on 2026-12-24. The evidence is in `verification-notes.md`.

| Id | Assumption | Result |
|---|---|---|
| A1 | The GPU is visible in the WSL2 distribution (`nvidia-smi`) and its driver supports CUDA 13.0 | Holds: RTX Spark N1X, compute capability 12.1, driver 617.74 (CUDA 13.4) |
| A2 | Docker in the distribution can start a container with `--gpus all`, and `nvidia-smi` runs in it | Holds, with Docker CE 29.10.2 and NVIDIA Container Toolkit 1.20.3 |
| A3 | The JP7 backend image starts under `backend_generic_nvidia`: without the host's `/usr/local/cuda` mounted over the image's, and with that service's `LD_LIBRARY_PATH` and `PYTHONPATH` | Holds for the GPU libraries. The full application started under Greengrass in task 16.3, from the target's own image |
| A4 | The cuDNN, TensorRT and ONNX Runtime builds in the JP7 image run on this GPU | cuBLAS, cuDNN, TensorRT and PyTorch: hold. ONNX Runtime's CUDA provider: fails (`cudaErrorSymbolNotFound`), which amends D1 |
| A5 | Under WSL2, systemd can run Greengrass as a service, and privileged containers with host networking behave as on bare metal | Holds as far as tested: systemd services (the SSM agent, Docker) run and survive the laptop's sleep. In task 16 quick setup installed Greengrass as `greengrass.service`, and the component ran under it in a privileged container with host networking. Not tested: the service after a restart of the distribution. Once, WSL stopped the distribution while the laptop was idle (cause not known) |
| A6 | WSL2 exposes `nvidia-smi` at `/usr/lib/wsl/lib/nvidia-smi`, and the kernel release contains `microsoft` | Holds; that `nvidia-smi` is not on root's PATH |
| A7 | vLLM v0.11.2 built for compute capability 12.1 runs a model on this GPU (added with the decision to ship vLLM) | Holds: built with `CUDA_ARCHITECTURES=12.1`, it generates the tokens of a CPU reference. The image's Thor build does not: it returns wrong text without reporting an error |

Cameras under WSL2 (USB passthrough, GigE discovery) and reaching the LocalServer UI from the LAN are not assumptions of the design. They are observed and documented (Requirement 12.5).

### Out of scope

- A llama.cpp GPU engine for arm64, and any change to what the JP7 image contains. `Dockerfile.jp7` gains four build arguments (`ORT_CUDA_ARCHITECTURES`, `ORT_WHEEL_LINE`, `VLLM_CUDA_ARCHITECTURES`, `ARM64_NVIDIA_COMPUTE_CAPS`), whose empty defaults leave the JP7 image as it is, and two gate steps that a JP7 build skips; its baselines are re-captured by the existing protocol. The text of its ONNX Runtime and vLLM steps changes, so the next JP7 build runs its layers again from the ONNX Runtime step on, once.
- DDA's GPU-fallback visibility treats a session that lists the CUDA provider as running on the GPU. The spike found a case where such a session fails every inference instead (verification notes, finding 3). Reporting that case is a separate change.
- CSI cameras and other Jetson hardware interfaces.
- A SageMaker Neo compilation target (the JP7 target has none either).
- The missing `arm64JP7` entry in `shared_components.py`. It is reported to the owner as a separate finding.

## Architecture

### Build flow

```
Builds page: ARM64_NVIDIA
  -> build_domain.py: component arm64Nvidia, recipe-arm64-nvidia.yaml, arm64, Ubuntu 24.04
  -> build host (Ubuntu 24.04 arm64), scripts/portal-build-agent.sh: aarch64 nvidia
  -> portal-build.sh: COMPONENT_NAME=...arm64Nvidia, RECIPE_FILE=recipe-arm64-nvidia.yaml
  -> gdk component build -> build-custom.sh
       derive_build_target: IS_ARM64_NVIDIA=1, JETPACK_ARG=7, BACKEND_DOCKERFILE=Dockerfile.jp7,
                            ORT_CUDA_ARCHITECTURES=121, VLLM_CUDA_ARCHITECTURES=12.1, ORT_WHEEL_LINE=arm64nvidia
       src/edgemlsdk/build.sh -j 7        (Dockerfile.jp7)
       stage the wheel line               (its manifest, and its wheel when the component bucket holds it)
       docker-compose build               (flask-app from Dockerfile.jp7 with the four build arguments, react-webapp)
       package aws.edgeml.dda.LocalServer.arm64Nvidia-aarch64.zip
  -> gdk component publish
```

What differs from a JP7 build: the names, the recipe, the ONNX Runtime wheel line, and the CUDA architectures of the ONNX Runtime and vLLM builds with their two gates.

### Device runtime

| | Thor (`arm64JP7`) | ARM64_NVIDIA_Device (`arm64Nvidia`) |
|---|---|---|
| Image | Built from `Dockerfile.jp7` | The same |
| Compose service | `backend_tegra_gpu_enabled` (profile from `$DOCKER_PROFILE`) | `backend_generic_nvidia` (profile `generic_nvidia`, fixed in the recipe) |
| GPU access | `runtime: nvidia`, Jetson CSV injection, host `/usr/local/cuda` and Tegra driver directory mounted | `deploy.resources.reservations.devices` with `driver: nvidia`, through the NVIDIA Container Toolkit; the image's own CUDA 13.0 |
| Install step | Loads images, installs the CSI camera service | Loads images |
| Detection | L4T release R38, or R39 on Thor | No L4T signal, and every NVIDIA GPU that `nvidia-smi` lists reports a supported compute capability (D9) |

### Portal vocabulary

`arm64_nvidia` is added to the fixed architecture set. The Portal matches architectures by exact name, so the new id needs no change to the backend's matching logic: a component for one architecture is compatible only with devices recorded as that architecture. The deployment screen gets one rule of its own for the id: a LocalServer or model component for `arm64_nvidia` is incompatible with a device that has no recorded architecture (Requirement 7.4, component 8), where such a device is not judged for the components of the other architectures.

Deriving an architecture from a component name is a different matter. The name `arm64Nvidia` starts with `arm64`, the bare name of the CPU build, so each place that reads a name gets a test for `arm64Nvidia` before its test for `arm64`, as D4 does for the build: `local_server_component_arch` in `deployments.py`, `device_arch()` on the device, the platform key in `shared_components.py`, and the name inference of the deployment screen, which matches the name of the `arm64Nvidia` LocalServer whole, as it matches the names of the CPU build.

## Components and Interfaces

The file lists below were found by `git grep` on `main` at `d35d7952`. The implementer re-runs the greps, because `main` moves; the coverage test of Requirement 13.5 then guards the result.

Short paths are relative to `edge-cv-portal/backend/functions/` for the backend (`catalog/` and `scaffold.py` to `edge-cv-portal/backend/layers/workflow_core/python/workflow_core/`), to `edge-cv-portal/infrastructure/` for the infrastructure and to `edge-cv-portal/frontend/src/` for the frontend.

### 1. `scripts/build-target-derivation.sh`

Add `IS_ARM64_NVIDIA` (initialized to 0), the list `ARM64_NVIDIA_COMPUTE_CAPS` with the function `arm64_nvidia_cuda_architectures`, which gives the list in the form a build takes, and one case before `*Nvidia*`:

```bash
ARM64_NVIDIA_COMPUTE_CAPS="12.1"   # at file level: the one list (D9)

    *arm64Nvidia*)
      IS_ARM64_NVIDIA=1
      JETPACK_ARG="7"          # the CUDA 13 / Ubuntu 24.04 image line
      export BACKEND_DOCKERFILE="Dockerfile.jp7"
      ORT_CUDA_ARCHITECTURES="$(arm64_nvidia_cuda_architectures cmake)" || return 2    # "121"
      VLLM_CUDA_ARCHITECTURES="$(arm64_nvidia_cuda_architectures torch)" || return 2   # "12.1"
      ORT_WHEEL_LINE="arm64nvidia"
      ;;
```

`derive_build_target` empties `ORT_CUDA_ARCHITECTURES`, `VLLM_CUDA_ARCHITECTURES` and `ORT_WHEEL_LINE` before the case, so they are empty for every other target, whatever the caller's environment holds. `arm64_nvidia_cuda_architectures` returns 2 for a malformed entry and for an empty list, which stops the build of this target.

`JETPACK_ARG` selects the edgemlsdk Dockerfile (`build.sh -j 7`) and the ONNX Runtime version line, which is why it is "7" although the device has no JetPack. `resolve_onnxruntime_gpu` gives the new flag the GPU default it gives the JetPack flags. The header's derivation table gets the new row.

The ONNX Runtime build (amended D1). Nothing under `src/backend/edge_ml1_p_camera_management/` changes for it: an edit there reruns every install of every variant at its next build (`.kiro/steering/builds.md`), and the scripts of that directory already take the two inputs the target needs, `CUDA_ARCHITECTURES` and `ORT_MANIFEST_FILE`.

- **Architectures.** `Dockerfile.jp7` gets a build argument, `ORT_CUDA_ARCHITECTURES`, empty by default, which it passes to `install_onnxruntime_gpu.sh` as `CUDA_ARCHITECTURES` when it is not empty. With an empty value the step starts the script as it did before, without that variable, and the script takes its default for JetPack 7, `110`, so the JP7 build is unchanged. With `110` the JP7 build contains GPU code and no PTX, so a value of `121` is not expected to carry PTX either: the kernels then run on 12.1 GPUs only.
- **Wheel.** The line `arm64nvidia` has a manifest of its own, `scripts/onnxruntime-wheels-arm64nvidia.manifest`, in the format of `onnxruntime-wheels.manifest`. It holds one row: the ONNX Runtime version and release commit of line 7, and the sha256 of the wheel built for 12.1. The row's first column is 7, because the unchanged scripts find a row by the JetPack line they build with, and the target builds with `JETPACK_ARG` and `JETPACK_MAJOR` 7. The line's name selects the file and the bucket key, not a row. The unchanged reader `onnxruntime_wheel_manifest.sh` takes the manifest's path from `ORT_MANIFEST_FILE`. The Build_Script sets it for the target and copies the manifest into the staging directory `src/backend/edge_ml1_p_camera_management/onnxruntime-wheels/`, which is gitignored and which `Dockerfile.jp7` already copies with the rest of that directory. `Dockerfile.jp7` gets a build argument `ORT_WHEEL_LINE`, empty by default. When it is set, the ONNX Runtime step exports `ORT_MANIFEST_FILE` as the staged copy, and stops when the copy is missing.
- **Staging key.** The 12.1 wheel has the same file name as JP7's (`onnxruntime_gpu-1.23.2-cp311-cp311-linux_aarch64.whl`), so its key in the component bucket includes the line: `onnxruntime-wheels/arm64nvidia/<file>`. JP7's key does not change.
- **The row before a build of the target is published.** `install_onnxruntime_gpu.sh` takes the version and the release commit from the row and stops without one, so the row exists from the start. Its sha256 is that of the wheel the spike built with the unchanged script (`verification-notes.md`, "The amended D1, tried"), which an operator can stage. No published image has shipped that wheel. A build that finds no staged wheel compiles ONNX Runtime from source, which the JP7 notes put at 1 to 2 hours, and does not use the sha256. The row is replaced by the procedure of README "ONNX Runtime wheels for the Jetson images".
- **Gate.** `Dockerfile.jp7` gets a build argument `ARM64_NVIDIA_COMPUTE_CAPS`, empty by default, and two gate steps: one directly after the ONNX Runtime step and one directly after the vLLM step. One rule for both, from spike task 1.5: for each capability `M.m` of the list, the library's compiled GPU code (`cuobjdump --list-elf`) must name an architecture `sm_M<n>` with `n` from 0 to `m` and no letter suffix. For 12.1 that is `sm_120` or `sm_121`. Code of another major version, an architecture-specific variant (`sm_120a`) and PTX do not count. The first gate reads the CUDA provider library, which lists `sm_121` when it is built with `121`. A wheel built for Thor then fails the build instead of every inference on the device. With an empty list, as in a JetPack 7 build, both gates are skipped.
- **vLLM.** `Dockerfile.jp7` gets an argument `VLLM_CUDA_ARCHITECTURES`, empty by default, which it passes to `install_vllm_gpu.sh` as `CUDA_ARCHITECTURES` when it is not empty (the script defaults to `11.0`, Thor). Its form is the compute capability as torch writes it, `12.1` (spike task 1.5). The second gate reads `vllm/_C.abi3.so` and `vllm/_moe_C.abi3.so`, the two extensions that follow the requested architecture. A build for 12.1 yields `sm_120` in them and no `sm_121`, which is why the rule accepts an earlier minor version. The flash-attention extensions are built for a fixed architecture with PTX, run as they are, and are not checked. The image's assembler for Triton's JIT (`/opt/dda/cuda-bin/ptxas`, CUDA 13.0) accepts `sm_121a`, the name Triton asks for on a 12.1 GPU; checked in the JP7 image.

### 2. `build-custom.sh`

- Line 99: the Ubuntu 22.04 pin for aarch64 names tests the JetPack flags. Add `IS_ARM64_NVIDIA` to that test, so the new target keeps the build host's release.
- Line 229: the staged ONNX Runtime wheel is used for the JetPack flags. Add `IS_ARM64_NVIDIA`. For it the Build_Script sets `ORT_MANIFEST_FILE` to the line's manifest, copies the manifest into the staging directory, and looks for the wheel under the line's own key (component 1). The manifest is copied also when no wheel is staged: the image build takes the release of a source build from it.
- The aarch64 image build gets, for the target only, the build arguments `ORT_CUDA_ARCHITECTURES`, `VLLM_CUDA_ARCHITECTURES`, `ORT_WHEEL_LINE` and `ARM64_NVIDIA_COMPUTE_CAPS`. The command line of every other target is unchanged.
- Log `arm64 NVIDIA: $IS_ARM64_NVIDIA` with the other flags.
- `test/backend-test/build_save_pkgs/baselines/build_custom_save_masked.txt` is a baseline of this script. The edit moves it, so it is re-baselined by the existing protocol.

### 3. `portal-build.sh`, `scripts/portal-build-agent.sh`, interactive scripts

- `portal-build.sh`: accept the target `nvidia` (aliases `--nvidia`, `NVIDIA`) for `aarch64`, mapping to `recipe-arm64-nvidia.yaml` and `aws.edgeml.dda.LocalServer.arm64Nvidia`. `ARTIFACT_ARCH` stays `aarch64`. The x86 form `x86_64_nvidia` is unchanged. The target `nvidia` with any other architecture is an error that names `x86_64_nvidia`, so `x86_64 nvidia` cannot build the CPU component by mistake.
- `scripts/portal-build-agent.sh`: `ARM64_NVIDIA) BUILD_ARGS=(aarch64 nvidia) ;;`, the two messages that list the supported targets, and the preflight's architecture check, which holds `ARM64_NVIDIA` with the JetPack targets (an arm64 build host).
- `gdk-component-build-and-publish.sh`: the same target and aarch64 mapping. It has no x86 NVIDIA form, so its error for `nvidia` with another architecture says that the target is for aarch64. `publish-ecr-only.sh` takes the component name as its argument, so it has no mapping: its comments that list the aarch64 components name the new one. `run_jp_builds.sh` builds the JetPack targets only and is not changed.

### 4. `recipe-arm64-nvidia.yaml` (new)

- Header and `ComponentConfiguration` from `recipe-arm64-jp7.yaml`, with `arm64JP7` replaced by `arm64Nvidia` and `StationName: "DDA_Station_ARM64_NVIDIA"`.
- `Manifests` from `recipe-amd64-nvidia.yaml`, with `architecture: aarch64`, `amd64Nvidia` replaced by `arm64Nvidia`, and the artifact directory and zip suffix `-x86_64` replaced by `-aarch64`.

### 5. `station_install/quick_setup/detect_arch.sh`

In the aarch64 branch, a host without any L4T signal is classified by a GPU probe:

```bash
            if [ -z "$arch" ] && ! _detect_l4t_present; then
                if _detect_arm64_nvidia_supported; then
                    arch="arm64_nvidia"
                else
                    arch="arm64_cpu"
                fi
            fi
```

`_detect_arm64_nvidia_supported` reads `nvidia-smi --query-gpu=compute_cap --format=csv,noheader`, from PATH or from the copy WSL provides at the path of A6 (both overridable like the helper's other probes). It succeeds when at least one GPU is listed and every listed capability is in the helper's copy of `ARM64_NVIDIA_COMPUTE_CAPS` (D9). No `nvidia-smi`, no GPU or another capability gives `arm64_cpu`. It is used only in the aarch64 branch, so x86_64 classification does not change (Requirement 5.4). `DETECT_ARCH_WSL_NVIDIA_SMI` names the path of the copy WSL provides (default `/usr/lib/wsl/lib/nvidia-smi`). A capability is matched exactly, after the whitespace around it is removed. The helper assigns its copy of the list itself, so a variable of that name in the caller's environment does not change it.

`detect_arm64_nvidia_gpu_report` is a second public function, for the message of Requirement 6.6 in Station_Setup. It prints the compute capabilities read, separated by commas, when at least one of them is not supported; `unreadable` when `nvidia-smi -L` lists a GPU and the capability query gives nothing; and nothing when no NVIDIA GPU is detectable or every GPU reports a supported capability. Like `detect_target_architecture` it changes nothing and never returns a non-zero status.

### 6. `station_install/setup_station.sh`

One block, "Checking host prerequisites (systemd, GPU containers)", stands between the Jetson runtime block and "Installing Greengrass Core": after every step that installs and configures Docker, and before Greengrass is downloaded, installed and provisioned. No existing line of the script changes, and the block installs nothing. In its order:

- **WSL2** is recognized by a kernel release (`/proc/sys/kernel/osrelease`; `DDA_KERNEL_OSRELEASE_FILE` names another file) that contains `microsoft` (A6).
- **systemd check**, for every architecture: when `/run/systemd/system` (`DDA_SYSTEMD_RUNTIME_DIR` names another path) is not a directory, stop (`add_error`, `exit 1`) with a message that Greengrass is installed as a systemd service. Under WSL2 the message also names the `[boot] systemd=true` setting of `/etc/wsl.conf` and `wsl --shutdown`.
- **Architecture**: `DDA_PLATFORM_VARIANT` when it is set, which is how quick setup passes its detection, else `detect_target_architecture`. The block sources the Detection_Helper from the two places the platform variant block further down looks in: the script's own directory, then `quick_setup/` below it.
- **GPU container check**, for `arm64_nvidia` only: `docker run --rm --gpus all nvcr.io/nvidia/cuda:13.0.2-base-ubuntu24.04 nvidia-smi`, the image and command of the spike (`verification-notes.md`, "Task 1.1, continued"). The script's default names the image with its digest, `nvcr.io/nvidia/cuda:13.0.2-base-ubuntu24.04@sha256:2ab6381d970b211fb93853796dc6707eb8a72575a375c422b17cf4d8b2641701`: the manifest list of the tag (linux/arm64 and linux/amd64), which the Reference_Device pulled in task 16.2. The repository pins its other `nvcr.io` images by digest too. `DDA_GPU_CHECK_IMAGE` names another image. When the command fails, stop (`add_error`, `exit 1`) with the message of Requirement 6.3, which ends with the command's output. A missing `docker`, a daemon that is not running and an image that cannot be pulled fail the command too. Every other architecture makes no `docker` call in this block.
- **Unsupported GPU**, for `arm64_cpu` when `detect_arm64_nvidia_gpu_report` prints something: two plain lines, also written to the log, say that the GPU LocalServer does not support the GPU (the capabilities read, or that none could be read, and the supported list) and that the device is set up for the CPU LocalServer. The setup continues.
- **WSL2 settings**, under WSL2: plain lines, also written to the log, with the settings the documentation lists: `[general] instanceIdleTimeout=-1` in `%UserProfile%\.wslconfig`, no sleep on the Windows side, and `[boot] systemd=true` in `/etc/wsl.conf`. The script reads and changes nothing on the Windows side.

The last two are not warnings, so the summary of a host that is fine stays "Setup completed successfully". A stop leaves the script through its EXIT trap: the summary reads "Setup completed with ERRORS", which quick setup's `run.sh` looks for, and the exit status is 1. Under quick setup, `run.sh` writes the output of `setup_station.sh` to the installation log and prints that the step failed and where the log is, so the operator reads the message there, as for every other error of the script.

`infrastructure/scripts/build-quick-setup-bundle.sh` copies the whole `station_install/` tree into the bundle, so `quick_setup/detect_arch.sh` ships beside `setup_station.sh`. The Jetson block (from line 886) already requires an L4T signal and is not changed, so a host classified `arm64_nvidia`, which carries none, does not run it.

**The system Python's packages** (added after the device validation, task 16.2; Requirement 6.8). A model component's Startup and Shutdown run `/aws_dda/model_convertor.py` and `/aws_dda/convert_model_cleanup.py` on the host with the system `python3`, which needs protobuf 3.20 or later and requests for them. The script installed both with pip. On the Reference_Device (stock Ubuntu 24.04) pip refused, because the distribution manages the system Python's packages (PEP 668, `externally-managed-environment`): the setup ended with a warning, the system `python3` could not import `google.protobuf`, and a model component could not have started. Before the two pip installs, which are unchanged, the script now asks the system `python3` whether an `EXTERNALLY-MANAGED` marker stands beside its standard library. On such a host it installs `python3-protobuf` and `python3-requests` with `apt-get` when the import fails; on Ubuntu 24.04 `python3-protobuf` is 3.21. The two pip blocks then find the package, and when apt failed they try pip and warn as before. A host without the marker (Ubuntu 20.04 and 22.04) runs what it ran before. The block is not tied to an architecture: a JetPack 7 host, which runs Ubuntu 24.04 too, gets a missing package the same way. `station_install/quick_setup/tests/setup_station_system_python_section.bats` cuts the section out of the real script and runs it with a stand-in `python3`.

The block is tested by `station_install/quick_setup/tests/setup_station_host_prerequisites_section.bats`, which cuts it out of the real script and runs it with stand-ins for `docker`, `nvidia-smi` and `dpkg-query`. The insertion moves the two goldens of the script, which are re-captured by their protocol: `test/backend-test/security/baselines/dependency_baseline_setup_station.txt` (a copy of the script) and `test/backend-test/csi_nvargus_optional/goldens/setup_station_unfixed_prefix.txt` (the script up to the CSI opt-in banner, 1679 lines), with the count that two tests of `csi_nvargus_optional` record. Lines 663 and 687, which `dependency_baseline_unpinned_py36.json` pins, keep their numbers.

### 7. Portal build target

- `edge-cv-portal/backend/functions/build_domain.py`: `TARGET_ARM64_NVIDIA = 'ARM64_NVIDIA'` and its `BUILD_TARGETS` entry: component `aws.edgeml.dda.LocalServer.arm64Nvidia`, recipe `recipe-arm64-nvidia.yaml`, `required_arch` arm64, `required_os_release` 24.04.
- The Ubuntu 24.04 build host needs no other code. No site tests `TARGET_JP7`: the dedicated capability gate of `build_domain.validate_build_request` (rule `server_os_release_mismatch`), `build_planner.plan_runner` (the plan's `os_release`) and `build_dispatcher.resolve_ami` (the Ubuntu 24.04 arm64 image of an ephemeral runner) read the target's `required_os_release`, so the entry alone sends the new target down JP7's path. `build_fleet.py` launches a 24.04 server for arm64 only, whatever the target. The comments in those four files that named JP7 as the only 24.04 target name both.
- Tests in `test/backend-test/portal_builds/`: `test_arm64_nvidia_build_target.py` holds Property 3 for the new target, and the frozen target tables of `test_jp7_os_release_unit.py`, `test_preflight_target_matrix_properties.py`, `test_execution_failure_preservation.py` and `test_preflight_agent_contract.py` gain it.
- Frontend: `pages/builds/types.ts` (`BuildTarget`) and `pages/builds/BuildsPage.tsx`, which offers `ARM64_NVIDIA` with the description `arm64 with NVIDIA GPU, Ubuntu 24.04` after `JP7`, in the order of `BUILD_TARGETS`. In `components/BuildInfrastructureSettings.tsx` the two fields that name a Build_Target (per-target volume sizes, runtime budgets) are free text that the backend validates against its targets, so the change there is their constraint text, which names `ARM64_NVIDIA`. The dialog that launches a dedicated build server (`pages/admin/FleetPage.tsx`) names `ARM64_NVIDIA` beside JetPack 7 in its three texts on the Ubuntu 24.04 host, where the release is chosen.

### 8. Target_Architecture vocabulary

- Backend, the fixed sets: `TARGET_ARCHITECTURES` in `devices.py`, `quick_setup.py` and `mcp_portal/catalog.py`.
- Backend, the deployment gate: `deployments.py` `LOCAL_SERVER_ARCH_IDS` and `local_server_component_arch`, which returns `arm64_nvidia` for a component name that contains `arm64Nvidia`. The test stands after the JetPack tokens and before the bare `arm64` prefix, which gives `arm64_cpu`. `_device_local_server_arch` in `devices.py` calls that function and is not changed.
- Backend, the packager: `workflow_packaging.py` maps the architecture in `ARCH_TO_GG_PLATFORM` (`aarch64`) and `ARCH_TO_LOCAL_SERVER_COMPONENT`.
- The `workflow_core` catalog: `catalog/models.py` (`ARCH_ARM64_NVIDIA`, in `ARCHITECTURES` and `DEVICE_ARCHITECTURES`), `catalog/__init__.py`, `catalog/nodes.py` (the JetPack 7 element chain in the two node types that map each architecture by hand, and `VLLM_ARCHITECTURES`), `catalog/bundled_plugins.py` and `catalog/platforms.py` (a build platform with JetPack 7's values and the label `arm64 (NVIDIA GPU)`). Every node type that maps `arm64_jp7` maps `arm64_nvidia` to the same elements. The layer's catalog baseline and its two compilation goldens gain the architecture.
- The device: `src/backend/workflow_engine/vendor/workflow_core` is a copy of the catalog and is copied again with `re_vendor.sh`. `device_arch()` in `src/backend/workflow_engine/environment.py` returns `arm64_nvidia` when the component path contains `arm64Nvidia`. Before, that path gave `arm64_cpu`, and the engine refuses a workflow whose `targetArch` differs from that value: the device would have refused every workflow packaged for `arm64_nvidia`.
- Not changed, each for its reason. `components.py` and `deployment_preflight.py` take a manifest's or a device's `variant` as the architecture, by identity, and name the set in a docstring only; the hash of `components.py` is pinned by the IAM out-of-scope baseline. `plugin_components.py` takes each architecture's platform from the packager's map. `scaffold.py` takes the valid architectures from the catalog and has no note of its own for `arm64_jp7` either. `catalog/custom.py` names the DeepStream architectures, JetPack 5 and 6. `plugin_importer.py` changes in comments only.
- Infrastructure: `lib/context-helpers.ts` (`MIN_VERSIONS_FLOOR_ARCHES`), `lib/node-designer-stack.ts` (`PLUGIN_BUILD_ARCHITECTURES`), `lib/compute-stack.ts` (component 10).
- Frontend, the lists: `pages/DeviceDetail.tsx` (the option of the architecture editor, and `arm64Nvidia` to `arm64_nvidia` in the suggestion it derives from the installed LocalServer's name), `pages/workflows/types.ts` (`DEVICE_ARCHITECTURES`, the mirror of the catalog's), `pages/workflows/WorkflowToolbar.tsx` (the packaging architectures), `pages/node-designer/types.ts` (the list and the label) and `pages/node-designer/PluginDetail.tsx`. The fallback registry of `PluginDetail.tsx` is used only when the backend sends no list of buildable architectures. It leaves `arm64_nvidia` out as it leaves `arm64_jp7` out: such a backend has a build project for neither.
- Frontend, the deployment screen: `pages/deployments/archCompatibility.ts` and `pages/CreateDeployment.tsx`. No backend gate checks the architecture of a LocalServer or of an ordinary model component (Property 4), so Requirements 7.2 to 7.4 are met here for them. `inferComponentTargetArchs` gives `arm64_nvidia` for the name `aws.edgeml.dda.LocalServer.arm64Nvidia`, matched whole, and for a name that ends in `-arm64-cuda`, the suffix the publisher gives a component of the target `arm64-cuda`; a component of `onnx-arm64-cuda` ends in it too. `isInferredArchCompatibleWithAllDevices` is the rule for these name-inferred components. A device with a recorded architecture takes a component only when that architecture is the component's, by exact name. A device with no recorded architecture is not judged, as before this change, except by a component for `arm64_nvidia`, which is incompatible with it. The screen applies the rule where it hides components and where it flags a component that the deployment already holds. A hidden component is listed with its reason, and the warning about devices without a recorded architecture names the arm64 NVIDIA LocalServer and its model components. Before this change these names carried no token the screen read, and the components were offered to every arm64 device. A thing group as the target is not checked, for any architecture: the screen has no architecture for the members of a group, as before this change.
- The names of the x86 LocalServers (`amd64`, `amd64Nvidia`) carry no token the screen reads, before and after this change. For an arm64 device, one recorded as `arm64_nvidia` included, they are left to the screen's coarse filter, which hides a component whose recipe platform differs from the device's machine architecture.

### 9. Workflow and model packaging

- `workflow_packaging.py`: `ARCH_TO_PUBLISH_TARGET[arm64_nvidia] = 'arm64-cuda'` and `ARCH_TO_EXTRA_PUBLISH_TARGETS[arm64_nvidia] = ('onnx-arm64-cuda',)`. The architecture gates iterate the requested architectures and the floor maps and name no architecture, so their code is not changed.
- `greengrass_publish.py`: `TARGET_TO_LOCAL_SERVER` and `TARGET_TO_PLATFORM` for both ids, and the message that lists the supported targets.
- `packaging.py`: `ONNX_ARCH_TO_TARGET`, so a compiled ONNX export is packaged for four targets; `DETECTOR_CONVERSION_TARGETS`; and the two default target lists of `package_components`. A model that is packaged without naming targets therefore also gets the `arm64-cuda` entry, and publishing it creates that component, which depends on `arm64Nvidia`.
- `packaging.py` is pinned by `test/backend-test/security/baselines/iam_out_of_scope_baseline.json`. Its new hash is recorded there with a note, by that baseline's protocol; no IAM action, S3 key or AWS call changes.
- `compilation.py` is not changed (Requirement 8.4).

### 10. Floors and vLLM

- `compute-stack.ts`: `arm64_nvidia: '1.0.0'` in `WORKFLOW_MIN_LOCAL_SERVER_VERSIONS`. No entry in the RF-DETR-Seg floor literal; its coverage test (`test_rfdetr_seg_feature_floor_coverage.py`) lists `arm64_nvidia` as unverified, with the reason. The stream camera floor literal carries `arm64_nvidia: '1.0.0'`: task 17 entered it and took the architecture out of the unverified list of `test_stream_camera_feature_floor_coverage.py`.
- The Layout Check floor has no literal and no list of unverified architectures. It is per-deployment configuration (the context key `layoutCheckMinLocalServerVersions`), empty by default, and an empty map refuses every architecture. A deployment can also replace the RF-DETR-Seg literal with a configured map (`rfdetrSegMinLocalServerVersions`). `arm64_nvidia` is in `MIN_VERSIONS_FLOOR_ARCHES`, the keys such a map may hold (Requirement 9.1), so an operator who enters it there turns the feature on for that deployment. The committed configuration holds no such entry.
- The comment at the workflow floor map says the deployment gate reads the `x86_64` key for an x86 GPU device, and `LOCAL_SERVER_ARCH_IDS` has no `x86_64_nvidia`. `arm64_nvidia` does not follow that arrangement: it is its own key, classified from the component name `arm64Nvidia` (component 8), so the packager and the gate read the same key of every floor map.
- vLLM: `vllm_supported_architectures()` exists in three copies, in `packaging.py`, `greengrass_publish.py` and `model_import.py`, because each Lambda bundles its own module; all three include `arm64_nvidia`. `packaging.VLLM_ARCH_TO_TARGET`, `deployments.VLLM_TARGET_SUFFIX_TO_ARCH` and `greengrass_publish.VLLM_TARGET_TO_ARCH` map `arm64_nvidia` and `arm64-cuda`, and the catalog's `VLLM_ARCHITECTURES` holds the architecture, so a workflow with an LLM node is packaged for it. The frontend's `pages/deployments/vllmArchGate.ts` gets the same entry. There is no flag (D7).
- The memory tables of `vllm_fit_check.py` and of the device's `vllm_runtime/memory_budget.py` get no `arm64_nvidia` entry: no device of this target has been measured. An architecture without an entry gets no fit finding, so publishing a vLLM model for it is neither warned about nor blocked.

### 11. Plugins

- `edge-cv-portal/plugin-build-images/build-and-push.sh`: `arm64_nvidia` in `ALL_ARCHES`. The function `dockerfile_for` gives the Dockerfile an architecture is built from: `Dockerfile.arm64_jp7` for `arm64_nvidia`, `Dockerfile.<arch>` for every other one. `platform_for` gives `linux/arm64` for every `arm64_*` name, and the tag is the architecture's name. The image reads its architecture from the `TARGET_ARCH` variable of its CodeBuild project, so the JetPack 7 Dockerfile serves both architectures and no copy of it is added. `edge-cv-portal/tests/plugin_build_images.bats` runs the script with stand-ins for `aws` and `docker`; no image is built or pushed before task 16.
- `node-designer-stack.ts`: `PLUGIN_BUILD_ARCHITECTURES` gains `arm64_nvidia`. The next deploy of the stack creates the CodeBuild project `dda-plugin-build-arm64_nvidia` (ARM fleet, image tag `arm64_nvidia`) and its role; the project needs the image of the item above. `pages/node-designer/types.ts`: the architecture list.
- `catalog/bundled_plugins.py`: `arm64_nvidia` gets the JetPack 7 set. That set is the common set and holds no plugin that needs a Jetson hardware interface, so the exception of Requirement 10.4 has nothing to remove.
- `plugin_components.py` is not changed. It writes `variant: arm64_nvidia` on the architecture's manifest, as on every arm64 manifest, and a device set up as `arm64_nvidia` declares that variant to Greengrass: `setup_station.sh` writes the Nucleus platform override for every `arm64_*` value.

### 12. Sharing, telemetry, labels, documentation

- `shared_components.py`: an `arm64Nvidia` entry in `DDA_LOCAL_SERVER_COMPONENTS` with the platform `linux/arm64`, so the component is copied into a use case account once the portal account holds a version of it. `share_component_to_usecase` derives the platform key it records from the component name; it tests `arm64nvidia` before `arm64`, as it tests `amd64nvidia` before `amd64`. Without that test the component would be recorded under the key of the CPU build.
- `telemetry/health.py` (`variant_hint`) and `workflow_debug/views.py` (`variant_notice`) are not changed. Each returns one text, for devices recorded as `x86_64_nvidia`, about the `mqttproxy:2` statement of the `amd64Nvidia` recipe. `recipe-arm64-nvidia.yaml` carries that statement, so neither text applies to `arm64_nvidia`, and a test pins that both return nothing for it. `workflow_debug/__init__.py` names the notice in its docstring only. The frontend's `components/telemetry/HealthPanel.tsx`, `components/debug/DebugSessionsTable.tsx` and `pages/debug/DebugSessions.tsx` were read for a label or a variant map of their own and hold none: they show a recorded architecture as it is, and the one notice of `DebugSessionsTable.tsx` is for devices recorded as `x86_64_nvidia`. They are not changed, and a frontend test pins that the notice is not shown for `arm64_nvidia`.
- Labels: `arm64_nvidia (NVIDIA GPU, Ubuntu 24.04)` on the device page, `ARM64 · NVIDIA GPU` in the workflow toolbar, `arm64 (NVIDIA GPU)` in the Node Designer and in the deployment screen (the label of `catalog/platforms.py`), and `ARM64_NVIDIA` with `arm64 with NVIDIA GPU, Ubuntu 24.04` on the Builds page.
- Documentation. `README.md`: the target in 4.1, 4.2, 4.4, 4.5 and the feature table; the target's wheel line and the two gates in 4.6; the host prerequisites and what the setup checks in 7.1 and 7.3; and a new section 7.7, "ARM64 NVIDIA Devices", which holds every point of Requirement 12.5 and the statements of Requirement 5.6. The headings of 4.5 and 4.6 keep their names: other documents link to them, and the header of the target's wheel manifest names 4.6. `station_install/quick_setup/README.md`: the detection rule, the statements of Requirement 5.6 and the host prerequisite checks. The user guide pages that list targets or architectures: `docs/user-guide/07-models.md`, `08-workflows.md`, `10-node-designer.md`, `11-components.md`, `12-builds.md`, `13-deployments.md`, `15-devices.md`, `18-build-fleet.md` and `19-settings.md`. `edge-cv-portal/CHANGELOG.md`: an "Added" entry under `[Unreleased]`. `README_main.md`, the legacy manual guide, is not changed: a preservation baseline pins its prose.
- What the documentation leaves open. Before the validation it said that no build of the target had run on a device. Since task 16.8 it says what the validation observed: the build's time and disk use, the camera sources that were verified (static image, folder) and those not tried, and how Windows reaches the UI. It still marks as not tested: the scheduled task that starts the WSL distribution when the Windows account logs on, a Windows restart, a larger `[wsl2] memory` for vLLM's memory check, and access to the UI from another machine. It also names one restart that a new device needs before its first model loads, which holds for every LocalServer variant (`verification-notes.md`, "Findings").

## Data Models

### Derivation table (after change; first match wins)

| Token | Flag | `JETPACK_ARG` | `BACKEND_DOCKERFILE` | GPU ONNX Runtime default |
|---|---|---|---|---|
| `JP6` | `IS_JP6=1` | 6 | `Dockerfile.jp6` | 1 |
| `JP5` | `IS_JP5=1` | 5 | `Dockerfile.jp5` | 1 |
| `JP7` | `IS_JP7=1` | 7 | `Dockerfile.jp7` | 1 |
| `arm64Nvidia` | `IS_ARM64_NVIDIA=1` | 7 | `Dockerfile.jp7` | 1 |
| `Nvidia` | `IS_X86_NVIDIA=1` | (empty) | `Dockerfile.x86_64_nvidia` | 1 |
| (none) | all 0 | (empty) | `Dockerfile` | 0 |

### Portal build target matrix (new row)

| Build_Target | Component | Recipe | Build arch | Build-host release |
|---|---|---|---|---|
| `ARM64_NVIDIA` | `aws.edgeml.dda.LocalServer.arm64Nvidia` | `recipe-arm64-nvidia.yaml` | arm64 | 24.04 |

### Target_Architecture set (after change)

`x86_64`, `x86_64_nvidia`, `arm64_cpu`, `arm64_jp5`, `arm64_jp6`, `arm64_jp7`, `arm64_nvidia`

### Publish targets (new rows)

| Publish_Target | LocalServer | Platform | Mirrors |
|---|---|---|---|
| `arm64-cuda` | `aws.edgeml.dda.LocalServer.arm64Nvidia` | `aarch64` | `jetson-xavier-jp7` |
| `onnx-arm64-cuda` | `aws.edgeml.dda.LocalServer.arm64Nvidia` | `aarch64` | `onnx-jetson-xavier-jp7` |

## Correctness Properties

A property is a statement that holds for every valid input of a component. Each is implemented as a property-based or table-driven test.

### Property 1: Build-target derivation

For any component name, exactly one row of the derivation table applies, chosen by the first matching token in the order JP6, JP5, JP7, arm64Nvidia, Nvidia. A name containing `arm64Nvidia` and no JetPack token never sets `IS_X86_NVIDIA`, and a name containing `amd64Nvidia` and not `arm64Nvidia` never sets `IS_ARM64_NVIDIA`.

**Validates: Requirements 1.1, 1.2, 1.3**

### Property 2: Detection is a function of machine, L4T signal and GPU probe

For any combination of machine name, L4T release, `nvidia-l4t-core` version and GPU probe results, the Detection_Helper prints the same value as before this change, except for an aarch64 host with no L4T signal whose GPUs all report a supported compute capability, where it prints `arm64_nvidia`.

**Validates: Requirements 5.1, 5.2, 5.3, 5.4**

### Property 3: Target matrix exactness

A build request is accepted only when its target is in the matrix and its component identity equals that target's component. For `ARM64_NVIDIA` and `JP7`, and for no other target, the required build host is Ubuntu 24.04 arm64.

**Validates: Requirements 4.5, 4.6, 4.7**

### Property 4: Compatibility is exact-name matching

For any LocalServer variant and any recorded device architecture, the variant is compatible with the device only when the device's architecture is that variant's id. A device with no recorded architecture is incompatible with the `arm64Nvidia` variant.

The property is checked where a component is matched to a device. The backend does it in three places, tested in `edge-cv-portal/backend/tests/test_arm64_nvidia_compatibility.py`: the plugin gate and the vLLM gate of `deployments.py`, which pass on membership of the device's recorded architecture in the component's set and refuse a device with none recorded, and the preflight of `deployment_preflight.py`, which takes a device's `variant` from the recorded architecture unchanged. No backend gate checks the architecture of the LocalServer component or of an ordinary model component. The deployment screen infers it from the component name (`pages/deployments/archCompatibility.ts`, component 8), and that half of the property is tested with the frontend: `archCompatibility.property.test.ts` takes every LocalServer name with every recorded architecture and with none, and `CreateDeployment.archFilter.test.tsx` renders the screen for an `arm64_nvidia` device, for the other architectures and for a device with none recorded.

Two limits of the frontend half, both as before this change. For a device with no recorded architecture the screen does not judge the variants of the other architectures and keeps offering them, with a warning: Requirement 7.4 is about the ARM64_NVIDIA_Component, and the test pins that the verdict for every other architecture is the one of before. The names of the x86 variants carry no architecture the screen reads, so they are matched by the platform of their recipe (component 8) and not by this rule.

**Validates: Requirements 7.2, 7.3, 7.4**

### Property 5: Mirrored maps stay in step

Every map keyed by Target_Architecture that has an `arm64_jp7` key has an `arm64_nvidia` key, and every map keyed by Publish_Target that has `jetson-xavier-jp7` or `onnx-jetson-xavier-jp7` has the `arm64-cuda` counterpart, each resolving to `arm64Nvidia` and `aarch64`. Sites listed as JetPack-only, with a reason, are exempt.

`edge-cv-portal/backend/tests/test_arm64_nvidia_vocabulary_coverage.py` checks the property on the sources, without importing them. It reads the backend functions, the `workflow_core` layer, the first-party modules of the shared layer, `infrastructure/lib`, `frontend/src` without tests and fixtures, `plugin-build-images/build-and-push.sh` and the device's `environment.py`.

- **A site** is a line of code that names a JetPack 7 id: `ARCH_ARM64_JP7`, `arm64_jp7`, `arm64JP7`, `jetson-xavier-jp7`, `onnx-jetson-xavier-jp7`, `TARGET_JP7`, or a quoted `JP7`, which is the Build_Target or the token a reader looks for in a component name. Comments are not code, and neither are Python docstrings: a docstring that names both ids would hide the removal of `arm64_nvidia` from the code below it.
- **The rule.** Each id a site names needs its own counterpart in the same block (`arm64-cuda` does not stand in for `onnx-arm64-cuda`). A block is a run of lines that no blank line interrupts. A fixed number of lines does not serve: the two entries of `BUILD_PLATFORMS` stand almost as far apart as the stream camera floor, which had no `arm64_nvidia` entry until task 17, stood from the entry of the map before it.
- **JetPack-only sites** are listed in the test by file and line text, each with its reason: the two memory tables of `vllm_fit_check.py`. The stream camera floor of `compute-stack.ts` was listed too, and its entry left the list with task 17, which entered the floor. An entry that matches no site, or whose block has gained the counterpart, fails the test, so the entry of a feature floor is removed in the change that enters the floor (task 17).
- **The maps.** The test reads the publisher's `TARGET_TO_LOCAL_SERVER` and `TARGET_TO_PLATFORM` as literals and checks that `arm64-cuda` and `onnx-arm64-cuda` resolve to `arm64Nvidia` and `aarch64`, that for every architecture the packager's Publish_Targets resolve to the packager's own LocalServer and platform, and that the four vLLM maps between target and architecture (`packaging.py`, `greengrass_publish.py`, `deployments.py` and the frontend's `vllmArchGate.ts`) hold the same pairs.
- **What it does not see.** The scan follows the JetPack 7 ids: a set that never named `arm64_jp7` is not a site (the `arm64Nvidia` entry of `shared_components.py` is pinned by `test_arm64_nvidia_vocabulary.py`), and when two sets stand in one block the counterpart of one covers the other.

**Validates: Requirements 7.1, 8.2, 13.5**

### Property 6: Recipe lifecycle parity

The Install, Startup and Shutdown scripts of `recipe-arm64-nvidia.yaml` equal those of `recipe-amd64-nvidia.yaml` after replacing the component name and the architecture suffix.

**Validates: Requirements 3.2, 3.3, 3.4**

### Property 7: Unverified features are refused

For any workflow feature with no `arm64_nvidia` floor entry, packaging for `arm64_nvidia` is refused with that feature's unsupported-architecture finding.

**Validates: Requirements 9.2**

### Property 8: Detection accepts what the image is built for

The compute capabilities the Detection_Helper accepts are exactly those of `ARM64_NVIDIA_COMPUTE_CAPS` in the Derivation_Helper. For any list of capabilities that `nvidia-smi` reports, detection prints `arm64_nvidia` only when the list is not empty and every entry is accepted.

**Validates: Requirements 5.1, 5.7, 5.8**

## Error Handling

- **Build.** An unknown target or a missing recipe stops `portal-build.sh` as today. A build on a host that is not Ubuntu 24.04 arm64 is prevented by the Portal's capability gate, as for JP7.
- **Station setup.** No systemd, or no GPU in a container, stops the setup before Greengrass is provisioned, with the prerequisite named. Nothing is installed to work around it.
- **Deployment.** The backend refuses a plugin or vLLM component for a device of another architecture, or of none recorded, before a deployment is created, with the existing messages. A LocalServer or an ordinary model component of another architecture is not offered in the deployment screen, which lists it with the reason; for `arm64_nvidia` that includes a device with no recorded architecture (component 8).
- **On the device.** A backend that does not pass its healthcheck fails the deployment; the container logs keep the startup error.

## Testing Strategy

- **Offline suites.** Properties 1 to 8, plus example tests of the two script mappings (`portal-build.sh` arguments, Build_Agent target), the detection cases in `station_install/quick_setup/tests/detect_arch.bats`, the station setup block in `station_install/quick_setup/tests/setup_station_host_prerequisites_section.bats`, and the new recipe in the suites that enumerate recipes (`test/backend-test/deploy_reliability/`, `triton_cleanup_wedge/`, `workflow_engine/test_recipe_*`, `mqtt_authz/`, `csi_nvargus_optional/` with `goldens/recipe_sha256.json`).
- **Build scripts and image inputs.** Three files in `test/backend-test/build_save_pkgs/`, which the build gate workflow runs: `test_build_target_derivation.py` (Properties 1 and 8), `test_arm64_nvidia_onnxruntime.py` (the wheel line, the build arguments and the two gates) and `test_arm64_nvidia_entry_points.py` (the script mappings). They run the real code without a build: blocks cut out of `build-custom.sh` and of the Build_Agent, the `RUN` instructions of `Dockerfile.jp7` and the Detection_Helper, with stand-ins for `aws`, `docker-compose`, `cuobjdump` and `nvidia-smi`. Property 6 is in `deploy_reliability/test_amd64_nvidia_lifecycle_parity.py`, which that workflow runs by name. No image is built before task 16.
- **Existing suites that pin the vocabulary.** `test/backend-test/portal_builds/test_preflight_target_matrix_properties.py` and the other frozen target tables of that directory, `edge-cv-portal/backend/tests/test_quick_setup_arch_recording.py`, the feature-floor coverage tests, the catalog baseline and compilation goldens of the `workflow_core` layer, the ONNX, detection and vLLM packaging suites, and the infrastructure and frontend tests of the lists in section 8. Each pinned set is extended with the new value, with the same strictness.
- **Portal backend, the new behaviour.** `test/backend-test/portal_builds/test_arm64_nvidia_build_target.py` (Property 3), and in `edge-cv-portal/backend/tests/`: `test_arm64_nvidia_compatibility.py` (Property 4, the backend half), `test_arm64_nvidia_vocabulary.py` (the sets, maps and floors, and Property 7 at the gates) and `test_arm64_nvidia_packaging.py` (a workflow and its models packaged and published through the handlers, and Property 7 through the packaging handler). They run against moto and fakes of Greengrass; nothing is deployed.
- **Portal frontend, plugin build images and the coverage test.** In `edge-cv-portal/frontend/src` (vitest): `pages/deployments/archCompatibility.property.test.ts` and `pages/CreateDeployment.archFilter.test.tsx` (Property 4, the frontend half), `pages/deployments/vllmSuffixArch.property.test.ts`, whose own copy of the suffix vocabulary is compared with the module's, and the tests of the lists of components 7, 8 and 12. `edge-cv-portal/tests/plugin_build_images.bats` runs `build-and-push.sh` with stand-ins for `aws` and `docker`. `edge-cv-portal/backend/tests/test_arm64_nvidia_vocabulary_coverage.py` is Property 5.
- **On the Reference_Device.** The spike (task 1) and the validation (Requirement 12) are manual. Their results go to `verification-notes.md`.
- **Not tested here.** A bare-metal DGX Spark. The design covers it, and the validation does not.

## Decisions

The owner decided the design's open questions on 2026-12-23.

| Question | Decision |
|---|---|
| Reclassify existing non-Jetson arm64 hosts that have an NVIDIA GPU (D5) | Yes, for GPUs of a supported compute capability. Other GPUs stay `arm64_cpu`, which follows from the spike (D9) |
| vLLM and PyTorch on this target (D7) | Both are in the image from the first version, and the Portal offers vLLM models for `arm64_nvidia` |
| Publish target names (D6) | `arm64-cuda` and `onnx-arm64-cuda` |
| WSL2 support level (D8) | A documented reference setup with its prerequisites |
| `arm64JP7` missing from `shared_components.py` | Fixed separately from this work |
| ONNX Runtime wheels | Two: JetPack 7's stays as it is, and the target gets its own |

Still open:

- How the WSL distribution is started after Windows restarts. README 7.7 gives a scheduled task that starts it when the Windows account that owns it logs on, with the limits of that approach. Neither the task nor a Windows restart has been tested; task 16 did not test them.

## Requirements Traceability

| Requirement | Components | Properties |
|---|---|---|
| 1 | 1, 2 | 1 |
| 2 | 1, 2 | 1 |
| 3 | 4 | 6 |
| 4 | 3, 7 | 3 |
| 5 | 5 | 2, 8 |
| 6 | 6 | |
| 7 | 8 | 4, 5 |
| 8 | 9 | 5 |
| 9 | 10 | 7 |
| 10 | 11 | 5 |
| 11 | 12 | 5 |
| 12 | 6, 12 | |
| 13 | all | 1 to 8 |
