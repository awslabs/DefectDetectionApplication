# Implementation Plan: ARM64 NVIDIA Support

## Overview

Add the `aws.edgeml.dda.LocalServer.arm64Nvidia` target (architecture `arm64_nvidia`, Build_Target `ARM64_NVIDIA`). The plan starts with a spike on the Reference_Device, because the design rests on assumptions that only the device can confirm (design, "Assumptions to verify on the Reference_Device"). Then it follows a build from the inside out: derivation and build scripts, the recipe, station setup, the Portal build target, the architecture vocabulary, packaging, plugins, and finally a build and validation on the device.

Feature floors and the vLLM flag are changed after the validation, in a separate change (task 17).

## Tasks

- [ ] 1. Spike on the Reference_Device (go or no-go). 1.1, 1.2 and 1.4 done on 2026-12-22: go, with D1 amended (see `verification-notes.md`); 1.3 open
  - [ ] 1.1 Check the host under WSL2
    - Run `nvidia-smi`, `systemctl is-system-running`, `docker info` and `docker run --rm --gpus all nvcr.io/nvidia/cuda:13.0.2-devel-ubuntu24.04 nvidia-smi`
    - Record the Windows and WSL versions, the WSL settings in use, the NVIDIA driver version, where `nvidia-smi` lives, whether it is on root's PATH under `sudo`, and the kernel release string
    - _Requirements: 6.1, 6.2, 12.5. Assumptions: A1, A2, A6_
  - [ ] 1.2 Run the JetPack 7 backend image without Jetson mounts
    - Take `flask-app.tar` from a published `aws.edgeml.dda.LocalServer.arm64JP7` archive and `docker load` it
    - Start a container from it with all GPUs requested and the environment of the `backend_generic_nvidia` service, and check that `onnxruntime` lists the CUDA and TensorRT execution providers and runs a small ONNX model on the GPU
    - _Requirements: 3.6, 12.3. Assumptions: A3, A4_
  - [ ] 1.3 Run Greengrass as a system service under WSL2
    - Install the Greengrass nucleus with the options `setup_station.sh` passes (`--setup-system-service true`), and check that the service is active after the WSL distribution restarts
    - _Requirements: 6.1, 12.2. Assumptions: A5_
  - [ ] 1.4 Record the results and decide
    - Write the outcome of 1.1 to 1.3 to `.kiro/specs/arm64-nvidia-support/verification-notes.md`
    - If A3 or A4 fails, amend design decisions D1 and D3 before task 4; if A1 or A2 fails, stop and report
    - _Requirements: 12.7_

- [ ] 2. Build-target derivation and the Build_Script
  - [ ] 2.1 Add the ARM64 NVIDIA row to `scripts/build-target-derivation.sh`
    - `IS_ARM64_NVIDIA` initialized to 0; the case `*arm64Nvidia*` before `*Nvidia*`, setting `JETPACK_ARG="7"` and `BACKEND_DOCKERFILE="Dockerfile.jp7"`; the GPU ONNX Runtime default applies to the new flag; update the derivation table in the header
    - _Requirements: 1.1, 1.2, 1.3, 2.4_
  - [ ] 2.2 Write the derivation test
    - **Property 1: Build-target derivation**
    - Source the helper and check every row of the table, including names that contain `arm64Nvidia`, `amd64Nvidia`, and generated strings with and without each token
    - **Validates: Requirements 1.1, 1.2, 1.3, 13.2**
  - [ ] 2.3 Update `build-custom.sh`
    - The Ubuntu 22.04 pin for aarch64 names does not apply to the new flag; the staged ONNX Runtime wheel does, from the `arm64nvidia` key; pass `ORT_CUDA_ARCHITECTURES` to the backend build; log the new flag with the others
    - Re-baseline `test/backend-test/build_save_pkgs/baselines/build_custom_save_masked.txt` by the existing protocol if the edit moves it
    - _Requirements: 1.4, 2.1, 2.2, 2.3, 2.4, 2.5_
  - [ ] 2.4 Build ONNX Runtime for compute capability 12.1 (amended D1)
    - `Dockerfile.jp7`: the `ORT_CUDA_ARCHITECTURES` build argument, empty by default, passed to `install_onnxruntime_gpu.sh` as `CUDA_ARCHITECTURES`; a gate that fails the build when the target's CUDA provider lacks `sm_121` code
    - `install_onnxruntime_gpu.sh`, `onnxruntime_wheel_manifest.sh`, `onnxruntime-wheels.manifest`: the `arm64nvidia` line, selected by `ORT_WHEEL_LINE`, staged under `onnxruntime-wheels/arm64nvidia/`; its row is filled after the first source build
    - Re-capture the JP7 Dockerfile baselines by the existing protocol; the JP7 image's contents do not change
    - _Requirements: 2.4, 2.6, 2.7, 13.1_
  - [ ] 2.5 Write tests of the ONNX Runtime selection
    - The manifest row chosen for JetPack 7 and for `arm64nvidia`, the staging keys, and the default `CUDA_ARCHITECTURES` of JetPack 7 when `ORT_CUDA_ARCHITECTURES` is empty
    - _Requirements: 2.4, 2.7_

- [ ] 3. Build entry points
  - [ ] 3.1 Add the target to `portal-build.sh`
    - `aarch64 nvidia` selects `recipe-arm64-nvidia.yaml` and `aws.edgeml.dda.LocalServer.arm64Nvidia`; usage, header and error texts list it; the target `nvidia` with another architecture is an error that names `x86_64_nvidia`
    - _Requirements: 4.1, 4.2, 4.3_
  - [ ] 3.2 Add the target to `scripts/portal-build-agent.sh`
    - `ARM64_NVIDIA` maps to `aarch64 nvidia`; both messages that list the supported targets name it
    - _Requirements: 4.4_
  - [ ] 3.3 Add the target to the interactive scripts
    - `gdk-component-build-and-publish.sh` and `publish-ecr-only.sh`, where they enumerate aarch64 targets
    - _Requirements: 4.9_
  - [ ] 3.4 Write tests of the two script mappings
    - The argument mapping of `portal-build.sh` (including the two error cases) and the Build_Agent's target mapping, without running a build
    - _Requirements: 4.1, 4.2, 4.3, 4.4_

- [ ] 4. Greengrass recipe
  - [ ] 4.1 Create `recipe-arm64-nvidia.yaml`
    - Header and `ComponentConfiguration` from `recipe-arm64-jp7.yaml`, with the component name and `StationName: "DDA_Station_ARM64_NVIDIA"` substituted; `Manifests` from `recipe-amd64-nvidia.yaml`, with `architecture: aarch64`, the component name and the `-aarch64` suffix substituted
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5_
  - [ ] 4.2 Write the recipe parity test
    - **Property 6: Recipe lifecycle parity**
    - Extend `test/backend-test/deploy_reliability/test_amd64_nvidia_lifecycle_parity.py`, or add a sibling, comparing the lifecycle scripts after the name and suffix substitution
    - **Validates: Requirements 3.2, 3.3, 3.4**
  - [ ] 4.3 Add the recipe to the suites that enumerate recipes
    - `test/backend-test/deploy_reliability/test_f2325_recipes_declare_tes.py`, `triton_cleanup_wedge/test_recipes_soft_cli.py`, `workflow_engine/test_recipe_ipc_authorization.py`, `workflow_engine/test_recipe_override_keys.py`, and the goldens in `csi_nvargus_optional/goldens/recipe_sha256.json`
    - Check that the hashes of the existing recipes are unchanged
    - _Requirements: 13.1, 13.4_

- [ ] 5. Checkpoint: build scripts and recipe
  - Run the suites touched by tasks 2 to 4 and the build gate suites of `.github/workflows/build-gate-suites.yml`; ask the user if a baseline has to change

- [ ] 6. Station setup
  - [ ] 6.1 Classify arm64 GPU hosts in `station_install/quick_setup/detect_arch.sh`
    - An aarch64 host with no L4T signal and a detectable NVIDIA GPU prints `arm64_nvidia`; add `_detect_has_wsl_nvidia_gpu` with the path recorded in task 1.1, overridable for tests, used in the aarch64 branch only
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5_
  - [ ] 6.2 Extend `station_install/quick_setup/tests/detect_arch.bats`
    - **Property 2: Detection is a function of machine, L4T signal and GPU probe**
    - The four aarch64 cases (L4T supported, L4T unsupported, no L4T with GPU, no L4T without GPU), the WSL probe, and the unchanged x86_64 cases
    - **Validates: Requirements 5.1, 5.2, 5.3, 5.4, 5.5, 13.3**
  - [ ] 6.3 Add the systemd check to `station_install/setup_station.sh`
    - Stop before the Greengrass installer when `/run/systemd/system` is absent; under WSL2 the message names the `/etc/wsl.conf` setting
    - _Requirements: 6.1, 6.5_
  - [ ] 6.4 Add the GPU container check to `station_install/setup_station.sh`
    - On hosts classified `arm64_nvidia`, after Docker is configured and before Greengrass is provisioned; stop with the message of Requirement 6.3 on failure
    - Confirm in `edge-cv-portal/infrastructure/scripts/build-quick-setup-bundle.sh` that `quick_setup/detect_arch.sh` ships beside `setup_station.sh`
    - Re-baseline the `setup_station.sh` goldens (`test/backend-test/csi_nvargus_optional/goldens/`, `test/backend-test/security/baselines/`) by the existing protocol if the edit moves them
    - _Requirements: 6.2, 6.3, 6.4, 6.5_
  - [ ] 6.5 Write tests of the two checks
    - With stubbed `docker` and a fake systemd marker: no systemd stops, a failing GPU container stops with its error, other architectures skip the GPU check
    - _Requirements: 6.1, 6.2, 6.3, 6.5_

- [ ] 7. Portal build target
  - [ ] 7.1 Define `ARM64_NVIDIA` in `edge-cv-portal/backend/functions/build_domain.py`
    - Component name, recipe, `required_arch` arm64, `required_os_release` 24.04
    - _Requirements: 4.5, 4.7_
  - [ ] 7.2 Give `ARM64_NVIDIA` the Ubuntu 24.04 arm64 build host
    - Read the JP7 handling in `build_domain.py` (dedicated capability gate), `build_dispatcher.py`, `build_fleet.py` and `build_planner.py`; where a site tests `TARGET_JP7` directly, test the target's `required_os_release`
    - _Requirements: 4.6_
  - [ ] 7.3 Extend the target-matrix tests
    - **Property 3: Target matrix exactness**
    - `test/backend-test/portal_builds/test_preflight_target_matrix_properties.py` and a counterpart of `test_jp7_os_release_unit.py`
    - **Validates: Requirements 4.5, 4.6, 4.7**
  - [ ] 7.4 Offer the target in the frontend
    - `pages/builds/types.ts`, `pages/builds/BuildsPage.tsx`, `components/BuildInfrastructureSettings.tsx`, and their tests
    - _Requirements: 4.8_

- [ ] 8. Architecture vocabulary
  - [ ] 8.1 Add `arm64_nvidia` to the backend's fixed sets and mappings
    - `devices.py`, `quick_setup.py`, `deployments.py`, `workflow_packaging.py`, `components.py`, `deployment_preflight.py`, `plugin_components.py`, `plugin_importer.py`, and the `workflow_core` catalog; re-run the greps of design section 8 first
    - _Requirements: 7.1, 7.5, 7.6_
  - [ ] 8.2 Write the compatibility test
    - **Property 4: Compatibility is exact-name matching**
    - Every pair of LocalServer variant and recorded architecture, including no recorded architecture
    - **Validates: Requirements 7.2, 7.3, 7.4**
  - [ ] 8.3 Add `arm64_nvidia` to the infrastructure and frontend lists
    - `lib/context-helpers.ts`, `lib/node-designer-stack.ts`; `pages/DeviceDetail.tsx`, `pages/workflows/types.ts`, `pages/workflows/WorkflowToolbar.tsx`, `pages/node-designer/types.ts`, `pages/node-designer/PluginDetail.tsx`; labels as in design section 12
    - _Requirements: 7.1, 7.6, 8.6, 11.3_
  - [ ] 8.4 Extend `edge-cv-portal/backend/tests/test_quick_setup_arch_recording.py`
    - A reported `arm64_nvidia` is recorded; a value outside the set is not
    - _Requirements: 7.5, 13.3_

- [ ] 9. Workflow and model packaging
  - [ ] 9.1 Add the architecture to `workflow_packaging.py`
    - The platform, LocalServer and publish-target maps and the architecture gates
    - _Requirements: 8.1, 8.5_
  - [ ] 9.2 Add the Publish_Targets `arm64-cuda` and `onnx-arm64-cuda`
    - `greengrass_publish.py` (`TARGET_TO_LOCAL_SERVER`, `TARGET_TO_PLATFORM`, the supported-targets message) and `packaging.py` (`ONNX_ARCH_TO_TARGET`, `DETECTOR_CONVERSION_TARGETS`, the lists that name `jetson-xavier-jp7`); `compilation.py` is not changed
    - _Requirements: 8.2, 8.3, 8.4_
  - [ ] 9.3 Write packaging tests
    - A workflow packaged for `arm64_nvidia` alone and with another architecture; a model published for each new target depends on `arm64Nvidia`; a JetPack 7 model component is not accepted for an `arm64_nvidia` workflow
    - _Requirements: 8.1, 8.2, 8.3, 8.5_

- [ ] 10. Floors and the vLLM flag
  - [ ] 10.1 Add the workflow floor and leave the feature floors empty
    - `compute-stack.ts`: `arm64_nvidia: '1.0.0'` in `WORKFLOW_MIN_LOCAL_SERVER_VERSIONS`; list `arm64_nvidia` as unverified in the stream camera, RF-DETR-Seg and Layout Check coverage tests
    - _Requirements: 9.1, 9.2_
  - [ ] 10.2 Make the deployment gate read the `arm64_nvidia` key
    - Read the gate in `deployments.py` (`LOCAL_SERVER_ARCH_IDS`, `local_server_component_arch`) and the note at `WORKFLOW_MIN_LOCAL_SERVER_VERSIONS` first; `arm64_nvidia` is classified from the component name `arm64Nvidia` and is not folded into another architecture
    - _Requirements: 9.3_
  - [ ] 10.3 Add the vLLM flag, off by default
    - `ARM64_NVIDIA_VLLM_ENABLED`, defined like `JP5_VLLM_ENABLED`; with it on, the vLLM maps in `packaging.py`, `deployments.py`, `greengrass_publish.py` and `pages/deployments/vllmArchGate.ts` include `arm64_nvidia` and `arm64-cuda`
    - _Requirements: 9.4_
  - [ ] 10.4 Write the gating tests
    - **Property 7: Unverified features are refused**
    - **Validates: Requirements 9.2, 9.3, 9.4**

- [ ] 11. Plugins
  - [ ] 11.1 Publish the plugin build image
    - `edge-cv-portal/plugin-build-images/build-and-push.sh`: `arm64_nvidia` in `ALL_ARCHES`, platform `linux/arm64`, built from `Dockerfile.arm64_jp7`
    - _Requirements: 10.1_
  - [ ] 11.2 Add the architecture to the Node Designer
    - The plugin build and deployment paths, and the bundled plugin availability of `catalog/bundled_plugins.py` without plugins that need a Jetson interface
    - _Requirements: 10.2, 10.3, 10.4_

- [ ] 12. Sharing, telemetry and labels
  - `shared_components.py` (`arm64Nvidia`, platform `linux/arm64`), `telemetry/health.py`, `workflow_debug/views.py`, `workflow_debug/__init__.py`, `components/telemetry/HealthPanel.tsx`, `components/debug/DebugSessionsTable.tsx`, `pages/debug/DebugSessions.tsx`, and their tests
  - _Requirements: 11.1, 11.2, 11.3_

- [ ] 13. Vocabulary coverage test
  - **Property 5: Mirrored maps stay in step**
  - A test that scans the Portal's backend, infrastructure and frontend sources and fails when a fixed architecture set names `arm64_jp7` without `arm64_nvidia`, or a publish-target map names a JetPack 7 id without its `arm64-cuda` counterpart; JetPack-only sites are listed in the test with a reason
  - **Validates: Requirements 7.1, 8.2, 13.5**

- [ ] 14. Checkpoint: all suites
  - `npx jest` in `edge-cv-portal/infrastructure`, the backend and frontend suites, `edge-cv-portal/tests` and `station_install/quick_setup/tests` (bats), and the build gate suites; compare failures with `main` and ask the user about any that are new

- [ ] 15. Documentation
  - `README.md` (build targets, device prerequisites, quick setup, the reclassification note), `station_install/quick_setup/README.md`, `docs/user-guide/11-components.md`, `12-builds.md`, `15-devices.md`, `18-build-fleet.md`, `19-settings.md`, `edge-cv-portal/CHANGELOG.md`
  - _Requirements: 5.6, 12.5, 12.6, 13.6_

- [ ] 16. Build and validate on the Reference_Device
  - [ ] 16.1 Build the component from a non-production Portal
    - Deploy the Portal change, push the `arm64_nvidia` plugin build image, and build `ARM64_NVIDIA` from the Builds page
    - _Requirements: 4.5, 4.6, 2.5_
  - [ ] 16.2 Provision the device with quick setup
    - The setup completes and the Portal records `arm64_nvidia`
    - _Requirements: 12.1_
  - [ ] 16.3 Deploy the component
    - It reaches RUNNING with no step the documentation does not list
    - _Requirements: 3.6, 12.2_
  - [ ] 16.4 Deploy an ONNX model published for `arm64-cuda`
    - It loads with a GPU execution provider; the model status reports no CPU fallback
    - _Requirements: 12.3_
  - [ ] 16.5 Deploy a workflow packaged for `arm64_nvidia` with a static image source
    - _Requirements: 12.4_
  - [ ] 16.6 Record what was observed for cameras and for reaching the UI
    - Which camera sources work under WSL2 and which were not tried; how the UI is reached from the Windows host
    - _Requirements: 12.5_
  - [ ] 16.7 Complete `verification-notes.md` and the documentation of task 15
    - _Requirements: 12.6, 12.7_

- [ ] 17. After the validation: feature floors and the vLLM flag
  - For each feature verified in task 16, enter its `arm64_nvidia` floor and remove it from that coverage test's unverified set; turn on `ARM64_NVIDIA_VLLM_ENABLED` only after a vLLM model has run on the device; one change, naming the verification record
  - _Requirements: 9.5_

## Notes

- Tasks 2 to 15 need no device. Task 1 comes first because a failed assumption changes the design.
- The existing targets' recipes, Dockerfiles and derivations are not edited, apart from the shared scripts named above. Requirement 13.1 is checked at each checkpoint.
- `shared_components.py` has no `arm64JP7` entry on `main` at `d35d7952`. That is outside this plan (design, "Open Questions").
