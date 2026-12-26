# Implementation Plan: ARM64 NVIDIA Support

## Overview

Add the `aws.edgeml.dda.LocalServer.arm64Nvidia` target (architecture `arm64_nvidia`, Build_Target `ARM64_NVIDIA`). The plan starts with a spike on the Reference_Device, because the design rests on assumptions that only the device can confirm (design, "Assumptions tested on the Reference_Device"). Then it follows a build from the inside out: derivation and build scripts, the recipe, station setup, the Portal build target, the architecture vocabulary, packaging, plugins, and finally a build and validation on the device.

Feature floors are entered after the validation, in a separate change (task 17). The change is merged only after the validation of task 16 has passed, vLLM included.

## Tasks

- [ ] 1. Spike on the Reference_Device (go or no-go). 1.1, 1.2 and 1.4 done on 2026-12-22: go, with D1 amended (see `verification-notes.md`); 1.5 done on 2026-12-23: A7 holds; 1.3: the first half done in task 16.2 on 2026-12-23, the second half open
  - [x] 1.1 Check the host under WSL2
    - Run `nvidia-smi`, `systemctl is-system-running`, `docker info` and `docker run --rm --gpus all nvcr.io/nvidia/cuda:13.0.2-devel-ubuntu24.04 nvidia-smi`
    - Record the Windows and WSL versions, the WSL settings in use, the NVIDIA driver version, where `nvidia-smi` lives, whether it is on root's PATH under `sudo`, and the kernel release string
    - _Requirements: 6.1, 6.2, 12.5. Assumptions: A1, A2, A6_
  - [x] 1.2 Run the JetPack 7 backend image without Jetson mounts
    - Take `flask-app.tar` from a published `aws.edgeml.dda.LocalServer.arm64JP7` archive and `docker load` it
    - Start a container from it with all GPUs requested and the environment of the `backend_generic_nvidia` service, and check that `onnxruntime` lists the CUDA and TensorRT execution providers and runs a small ONNX model on the GPU
    - _Requirements: 3.6, 12.3. Assumptions: A3, A4_
  - [ ] 1.3 Run Greengrass as a system service under WSL2
    - Install the Greengrass nucleus with the options `setup_station.sh` passes (`--setup-system-service true`), and check that the service is active after the WSL distribution restarts
    - Done by quick setup in task 16.2: `greengrass.service` enabled and active, and the component ran under it. Not tested: the service after a restart of the distribution (the owner: no restart test for now)
    - _Requirements: 6.1, 12.2. Assumptions: A5_
  - [x] 1.4 Record the results and decide
    - Write the outcome of 1.1 to 1.3 to `.kiro/specs/arm64-nvidia-support/verification-notes.md`
    - If A3 or A4 fails, amend design decisions D1 and D3 before task 4; if A1 or A2 fails, stop and report
    - _Requirements: 12.7_
  - [x] 1.5 vLLM for the Reference_Device's GPU (added with the decision to ship vLLM)
    - Build vLLM v0.11.2 with `install_vllm_gpu.sh` in the JP7 image for compute capability 12.1, install it into the image on the device and generate text with a small model
    - Record the architecture value the build took, which of vLLM's compiled extensions carry code for 12.x, and the result
    - _Requirements: 2.8, 12.8. Assumptions: A7_

- [x] 2. Build-target derivation and the Build_Script
  - [x] 2.1 Add the ARM64 NVIDIA row to `scripts/build-target-derivation.sh`
    - `IS_ARM64_NVIDIA` initialized to 0; the case `*arm64Nvidia*` before `*Nvidia*`, setting `JETPACK_ARG="7"` and `BACKEND_DOCKERFILE="Dockerfile.jp7"`; the GPU ONNX Runtime default applies to the new flag; update the derivation table in the header
    - `ARM64_NVIDIA_COMPUTE_CAPS` (first version `12.1`) and `arm64_nvidia_cuda_architectures`, which gives the list in CMake's form and in torch's form; the row sets `ORT_CUDA_ARCHITECTURES`, `VLLM_CUDA_ARCHITECTURES` and `ORT_WHEEL_LINE`, which are empty for every other row
    - _Requirements: 1.1, 1.2, 1.3, 2.4, 2.8_
  - [x] 2.2 Write the derivation test
    - **Property 1: Build-target derivation**
    - Source the helper and check every row of the table, including names that contain `arm64Nvidia`, `amd64Nvidia`, and generated strings with and without each token
    - **Validates: Requirements 1.1, 1.2, 1.3, 13.2**
  - [x] 2.3 Update `build-custom.sh`
    - The Ubuntu 22.04 pin for aarch64 names does not apply to the new flag; the staged ONNX Runtime wheel does, from the `arm64nvidia` key, verified against the line's manifest, which the script names in `ORT_MANIFEST_FILE` and copies into the staging directory; log the new flag with the others
    - Pass `ORT_CUDA_ARCHITECTURES`, `VLLM_CUDA_ARCHITECTURES`, `ORT_WHEEL_LINE` and `ARM64_NVIDIA_COMPUTE_CAPS` to the backend build, for this target only
    - Re-baseline `test/backend-test/build_save_pkgs/baselines/build_custom_save_masked.txt` by the existing protocol: the edit moves it
    - _Requirements: 1.4, 2.1, 2.2, 2.3, 2.4, 2.5_
  - [x] 2.4 Build ONNX Runtime and vLLM for the supported compute capabilities (amended D1)
    - `Dockerfile.jp7`: the `ORT_CUDA_ARCHITECTURES` build argument, empty by default, passed to `install_onnxruntime_gpu.sh` as `CUDA_ARCHITECTURES` when it is not empty
    - The `arm64nvidia` line: its manifest `scripts/onnxruntime-wheels-arm64nvidia.manifest`, with one row for line 7 that holds the sha256 of the wheel the spike built, and its key `onnxruntime-wheels/arm64nvidia/`; `Dockerfile.jp7` gets the `ORT_WHEEL_LINE` build argument, empty by default, and names the staged manifest in `ORT_MANIFEST_FILE`. `install_onnxruntime_gpu.sh`, `onnxruntime_wheel_manifest.sh` and `onnxruntime-wheels.manifest` do not change: nothing under `src/backend/edge_ml1_p_camera_management/` does
    - `Dockerfile.jp7`: the `VLLM_CUDA_ARCHITECTURES` build argument, empty by default, passed to `install_vllm_gpu.sh` as `CUDA_ARCHITECTURES` when it is not empty, in torch's form (task 1.5)
    - `Dockerfile.jp7`: the `ARM64_NVIDIA_COMPUTE_CAPS` build argument, empty by default, and two gates with one rule (task 1.5), one directly after the ONNX Runtime step and one directly after the vLLM step: the build fails when a library's compiled GPU code names, for a capability `M.m` of the list, no architecture `sm_M<n>` with `n` from 0 to `m` and no letter suffix. The libraries are the CUDA provider of ONNX Runtime, and `vllm/_C.abi3.so` and `vllm/_moe_C.abi3.so`
    - Re-capture the JP7 Dockerfile baselines by the existing protocol; the JP7 image's contents do not change
    - _Requirements: 2.4, 2.6, 2.7, 2.8, 13.1_
  - [x] 2.5 Write tests of the ONNX Runtime selection and of the two gates
    - `test/backend-test/build_save_pkgs/test_arm64_nvidia_onnxruntime.py`: the manifest row chosen for JetPack 7 and for `arm64nvidia`, the staging keys, the build arguments, and the default `CUDA_ARCHITECTURES` of JetPack 7, for ONNX Runtime and for vLLM, when the arguments are empty
    - The two gates, run with a stand-in for `cuobjdump`: the rule, the Thor builds, and the cases in which a gate is skipped
    - _Requirements: 2.4, 2.6, 2.7, 2.8_

- [x] 3. Build entry points
  - [x] 3.1 Add the target to `portal-build.sh`
    - `aarch64 nvidia` selects `recipe-arm64-nvidia.yaml` and `aws.edgeml.dda.LocalServer.arm64Nvidia`; usage, header and error texts list it; the target `nvidia` with another architecture is an error that names `x86_64_nvidia`
    - _Requirements: 4.1, 4.2, 4.3_
  - [x] 3.2 Add the target to `scripts/portal-build-agent.sh`
    - `ARM64_NVIDIA` maps to `aarch64 nvidia`; both messages that list the supported targets name it; the preflight's architecture check holds it with the JetPack targets
    - _Requirements: 4.4_
  - [x] 3.3 Add the target to the interactive scripts
    - `gdk-component-build-and-publish.sh`: the target and its aarch64 mapping. `publish-ecr-only.sh` takes the component name as its argument: its comments that list the aarch64 components name the new one
    - _Requirements: 4.9_
  - [x] 3.4 Write tests of the two script mappings
    - The argument mapping of `portal-build.sh` (including the two error cases) and the Build_Agent's target mapping, without running a build
    - _Requirements: 4.1, 4.2, 4.3, 4.4_

- [x] 4. Greengrass recipe
  - [x] 4.1 Create `recipe-arm64-nvidia.yaml`
    - Header and `ComponentConfiguration` from `recipe-arm64-jp7.yaml`, with the component name and `StationName: "DDA_Station_ARM64_NVIDIA"` substituted; `Manifests` from `recipe-amd64-nvidia.yaml`, with `architecture: aarch64`, the component name and the `-aarch64` suffix substituted
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5_
  - [x] 4.2 Write the recipe parity test
    - **Property 6: Recipe lifecycle parity**
    - Extend `test/backend-test/deploy_reliability/test_amd64_nvidia_lifecycle_parity.py`, which the build gate workflow runs by name: the Install, Startup and Shutdown blocks after the name and suffix substitution, and the header and configuration against `recipe-arm64-jp7.yaml`
    - **Validates: Requirements 3.2, 3.3, 3.4**
  - [x] 4.3 Add the recipe to the suites that enumerate recipes
    - `test/backend-test/deploy_reliability/test_f2325_recipes_declare_tes.py`, `triton_cleanup_wedge/test_recipes_soft_cli.py`, `triton_cleanup_wedge/test_exploration_cli_dependency.py`, `mqtt_authz/test_publish_authorization_exploration.py`, `csi_nvargus_optional/test_exploration_csi_exposure.py` (the list of recipes without a Jetson step), `workflow_engine/test_recipe_ipc_authorization.py`, `workflow_engine/test_recipe_override_keys.py`, and the goldens in `csi_nvargus_optional/goldens/recipe_sha256.json`
    - `vllm_hf_cache/test_hf_cache_preservation.py` pins five files of one past fix and is not extended
    - Check that the hashes of the existing recipes are unchanged
    - _Requirements: 13.1, 13.4_

- [x] 5. Checkpoint: build scripts and recipe
  - Run the suites touched by tasks 2 to 4 and the build gate suites of `.github/workflows/build-gate-suites.yml`; ask the user if a baseline has to change
  - Run on 2026-12-23: the suites and the 18 steps of the build gate workflow pass. The baselines that the changes moved were re-captured by their protocols (`.kiro/steering/builds.md`), each in the commit that moved it

- [x] 6. Station setup
  - [x] 6.1 Classify arm64 GPU hosts in `station_install/quick_setup/detect_arch.sh`
    - An aarch64 host with no L4T signal whose GPUs all report a supported compute capability prints `arm64_nvidia`; any other GPU, or a capability that cannot be read, prints `arm64_cpu`
    - `_detect_arm64_nvidia_supported` reads `nvidia-smi --query-gpu=compute_cap` from PATH or from `/usr/lib/wsl/lib/nvidia-smi` (task 1.1), both overridable for tests, and is used in the aarch64 branch only
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.7_
  - [x] 6.2 Extend `station_install/quick_setup/tests/detect_arch.bats`
    - **Property 2: Detection is a function of machine, L4T signal and GPU probe**
    - The aarch64 cases (L4T supported, L4T unsupported, no L4T with a supported GPU, with an unsupported GPU, with an unreadable capability, without a GPU), the WSL probe, and the unchanged x86_64 cases
    - **Validates: Requirements 5.1, 5.2, 5.3, 5.4, 5.5, 5.7, 13.3**
  - [x] 6.3 Add the systemd check to `station_install/setup_station.sh`
    - In one block, "Checking host prerequisites (systemd, GPU containers)", inserted before "Installing Greengrass Core", which also holds 6.4 and 6.6: stop when `/run/systemd/system` is absent; under WSL2 the message names the `/etc/wsl.conf` setting
    - _Requirements: 6.1, 6.5_
  - [x] 6.4 Add the GPU container check to `station_install/setup_station.sh`
    - On hosts classified `arm64_nvidia` (`DDA_PLATFORM_VARIANT` from quick setup, else the Detection_Helper), in the block of 6.3, after Docker is configured and before Greengrass is downloaded: `docker run --rm --gpus all nvcr.io/nvidia/cuda:13.0.2-base-ubuntu24.04 nvidia-smi` (the default image pinned by digest; `DDA_GPU_CHECK_IMAGE` names another image); stop with the message of Requirement 6.3 on failure
    - Confirmed: `edge-cv-portal/infrastructure/scripts/build-quick-setup-bundle.sh` copies the whole `station_install/` tree, so `quick_setup/detect_arch.sh` ships beside `setup_station.sh`
    - The block of 6.3, 6.4 and 6.6 moves the two `setup_station.sh` goldens, re-captured by the existing protocol: `test/backend-test/security/baselines/dependency_baseline_setup_station.txt` and `test/backend-test/csi_nvargus_optional/goldens/setup_station_unfixed_prefix.txt` (1679 lines), with the count that `test_preservation_csi_surface.py` and `test_installer_idempotency_and_golden_discipline.py` record; lines 663 and 687 keep their numbers
    - _Requirements: 6.2, 6.3, 6.4, 6.5_
  - [x] 6.5 Write tests of the two checks and the two messages
    - `station_install/quick_setup/tests/setup_station_host_prerequisites_section.bats`: the block cut out of the real script, with stubbed `docker`, `nvidia-smi` and `dpkg-query`, a fake systemd directory and a fake kernel release: no systemd stops before any `docker` call, a failing GPU container stops with its error, other architectures make no `docker` call, an unsupported GPU and WSL2 print their lines without a warning, and a Windows profile is neither read nor written
    - _Requirements: 6.1, 6.2, 6.3, 6.5, 6.6, 6.7_
  - [x] 6.6 Add the unsupported-GPU message and the WSL2 reminder to `station_install/setup_station.sh`
    - The unsupported-GPU lines name the capabilities read, which `detect_arm64_nvidia_gpu_report` of the Detection_Helper gives, and the supported list
    - The reminder names `instanceIdleTimeout=-1`, the Windows sleep setting and `[boot] systemd=true`; the script reads and changes nothing on the Windows side
    - Both are plain lines in the block of 6.3, not warnings
    - _Requirements: 6.6, 6.7_
  - [x] 6.7 Write the capability parity test
    - **Property 8: Detection accepts what the image is built for**
    - In `test/backend-test/build_save_pkgs/test_build_target_derivation.py`: the list in `detect_arch.sh` equals `ARM64_NVIDIA_COMPUTE_CAPS` in `scripts/build-target-derivation.sh`, and for generated lists of capabilities that a stubbed `nvidia-smi` reports, detection prints `arm64_nvidia` exactly when the list is not empty and every entry is in the Derivation_Helper's list
    - **Validates: Requirements 5.1, 5.7, 5.8**
  - [x] 6.8 Install the system Python's packages from the distribution where pip may not (added after task 16.2)
    - `station_install/setup_station.sh`: before the two pip installs for the system `python3`, on a host whose distribution manages its packages (PEP 668), install `python3-protobuf` and `python3-requests` with apt when the import fails; the two pip blocks are unchanged
    - `station_install/quick_setup/tests/setup_station_system_python_section.bats`, and the script's baselines re-captured by their protocols
    - _Requirements: 6.8, 12.3_

- [x] 7. Portal build target
  - [x] 7.1 Define `ARM64_NVIDIA` in `edge-cv-portal/backend/functions/build_domain.py`
    - Component name, recipe, `required_arch` arm64, `required_os_release` 24.04
    - _Requirements: 4.5, 4.7_
  - [x] 7.2 Give `ARM64_NVIDIA` the Ubuntu 24.04 arm64 build host
    - The entry's `required_os_release` does it: the dedicated capability gate in `build_domain.py`, `build_planner.plan_runner` and `build_dispatcher.resolve_ami` read that value, and no site tests `TARGET_JP7`
    - The comments in those files and in `build_fleet.py` that name JP7 as the only 24.04 target name both
    - _Requirements: 4.6_
  - [x] 7.3 Extend the target-matrix tests
    - **Property 3: Target matrix exactness**
    - `test/backend-test/portal_builds/test_arm64_nvidia_build_target.py` (new), and the frozen target tables of `test_preflight_target_matrix_properties.py`, `test_jp7_os_release_unit.py`, `test_execution_failure_preservation.py` and `test_preflight_agent_contract.py`
    - **Validates: Requirements 4.5, 4.6, 4.7**
  - [x] 7.4 Offer the target in the frontend
    - `pages/builds/types.ts` and `pages/builds/BuildsPage.tsx` (the option after `JP7`), the two constraint texts of `components/BuildInfrastructureSettings.tsx`, whose target fields are free text that the backend validates, the three texts of the build server launch dialog in `pages/admin/FleetPage.tsx` that name the targets of the Ubuntu 24.04 host, and their tests
    - _Requirements: 4.8_

- [x] 8. Architecture vocabulary
  - [x] 8.1 Add `arm64_nvidia` to the backend's fixed sets and mappings
    - `devices.py`, `quick_setup.py`, `mcp_portal/catalog.py`, `deployments.py`, `workflow_packaging.py`, and the `workflow_core` catalog (`catalog/models.py`, `catalog/nodes.py`, `catalog/bundled_plugins.py`, `catalog/platforms.py`) with its baseline and goldens; re-run the greps of design section 8 first
    - The device: the copy of the catalog in `src/backend/workflow_engine/vendor/workflow_core` (`re_vendor.sh`), and `device_arch()` in `src/backend/workflow_engine/environment.py`, which gives `arm64_nvidia` for the component path of `arm64Nvidia`
    - `components.py`, `deployment_preflight.py`, `plugin_components.py` and `scaffold.py` are not changed (design section 8 gives the reason for each); `plugin_importer.py` changes in comments only
    - _Requirements: 7.1, 7.5, 7.6_
  - [x] 8.2 Write the compatibility test
    - **Property 4: Compatibility is exact-name matching**
    - Backend, `edge-cv-portal/backend/tests/test_arm64_nvidia_compatibility.py`: every pair of supported architecture set and recorded architecture, including no recorded architecture, for the plugin gate and the vLLM gate; the plugin gate on the deployment route; the preflight's `variant`
    - Frontend, `pages/deployments/archCompatibility.property.test.ts`: every pair of LocalServer name and recorded architecture, including no recorded architecture, through `inferComponentTargetArchs` and `isInferredArchCompatibleWithAllDevices` of `pages/deployments/archCompatibility.ts`, which is where a LocalServer or model component is matched to a device; and that the verdict for every architecture other than `arm64_nvidia` is the one of before. `pages/CreateDeployment.archFilter.test.tsx` renders the deployment screen for the same cases
    - **Validates: Requirements 7.2, 7.3, 7.4**
  - [x] 8.3 Add `arm64_nvidia` to the infrastructure and frontend lists, and to the deployment screen
    - `lib/context-helpers.ts`, `lib/node-designer-stack.ts`; `pages/DeviceDetail.tsx` (the option and the suggestion from the LocalServer's name), `pages/workflows/types.ts`, `pages/workflows/WorkflowToolbar.tsx`, `pages/node-designer/types.ts`, `pages/node-designer/PluginDetail.tsx` (its fallback registry leaves `arm64_nvidia` out, as it leaves `arm64_jp7` out); labels as in design section 12
    - The deployment screen: `pages/deployments/archCompatibility.ts` gives `arm64_nvidia` for the `arm64Nvidia` LocalServer and for names that end in `-arm64-cuda`, and holds the rule for name-inferred components; `pages/CreateDeployment.tsx` applies it and names the arm64 NVIDIA LocalServer and its models in the warning about devices without a recorded architecture
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.6, 8.6, 11.3_
  - [x] 8.4 Extend `edge-cv-portal/backend/tests/test_quick_setup_arch_recording.py`
    - A reported `arm64_nvidia` is recorded; a value outside the set is not
    - _Requirements: 7.5, 13.3_

- [x] 9. Workflow and model packaging
  - [x] 9.1 Add the architecture to `workflow_packaging.py`
    - The platform, LocalServer and publish-target maps. The architecture gates read these maps and the floor maps and name no architecture, so their code is not changed
    - _Requirements: 8.1, 8.5_
  - [x] 9.2 Add the Publish_Targets `arm64-cuda` and `onnx-arm64-cuda`
    - `greengrass_publish.py` (`TARGET_TO_LOCAL_SERVER`, `TARGET_TO_PLATFORM`, the supported-targets message) and `packaging.py` (`ONNX_ARCH_TO_TARGET`, `DETECTOR_CONVERSION_TARGETS`, the lists that name `jetson-xavier-jp7`); `compilation.py` is not changed
    - _Requirements: 8.2, 8.3, 8.4_
  - [x] 9.3 Write packaging tests
    - `edge-cv-portal/backend/tests/test_arm64_nvidia_packaging.py`, through the handlers: a workflow packaged for `arm64_nvidia` alone and with another architecture; a model published for each new target depends on `arm64Nvidia`; a JetPack 7 model component is not accepted for an `arm64_nvidia` workflow
    - _Requirements: 8.1, 8.2, 8.3, 8.5_

- [x] 10. Floors and vLLM
  - [x] 10.1 Add the workflow floor and leave the feature floors empty
    - `compute-stack.ts`: `arm64_nvidia: '1.0.0'` in `WORKFLOW_MIN_LOCAL_SERVER_VERSIONS`; `arm64_nvidia` in `MIN_VERSIONS_FLOOR_ARCHES` of `lib/context-helpers.ts`; list `arm64_nvidia` as unverified in the stream camera and RF-DETR-Seg coverage tests
    - The Layout Check floor has no literal and no list of unverified architectures: it is per-deployment configuration, empty by default, and an empty map refuses every architecture
    - _Requirements: 9.1, 9.2_
  - [x] 10.2 Make the deployment gate read the `arm64_nvidia` key
    - Read the gate in `deployments.py` (`LOCAL_SERVER_ARCH_IDS`, `local_server_component_arch`) and the note at `WORKFLOW_MIN_LOCAL_SERVER_VERSIONS` first; `arm64_nvidia` is classified from the component name `arm64Nvidia` and is not folded into another architecture
    - _Requirements: 9.3_
  - [x] 10.3 Offer vLLM models for `arm64_nvidia`
    - `packaging.vllm_supported_architectures()` and the vLLM maps in `packaging.py`, `deployments.py`, `greengrass_publish.py` and `pages/deployments/vllmArchGate.ts` include `arm64_nvidia` and `arm64-cuda`; no flag
    - _Requirements: 9.4_
  - [x] 10.4 Write the gating tests
    - **Property 7: Unverified features are refused**, and a test that a vLLM model packages for `arm64_nvidia` with the Publish_Target `arm64-cuda`: `edge-cv-portal/backend/tests/test_arm64_nvidia_vocabulary.py` (the floors and vLLM at the gates) and `test_arm64_nvidia_packaging.py` (Property 7 through the packaging handler)
    - **Validates: Requirements 9.2, 9.3, 9.4**

- [x] 11. Plugins
  - [x] 11.1 Publish the plugin build image
    - `edge-cv-portal/plugin-build-images/build-and-push.sh`: `arm64_nvidia` in `ALL_ARCHES`, platform `linux/arm64`, built from `Dockerfile.arm64_jp7` through the function `dockerfile_for`, tag `arm64_nvidia`
    - `edge-cv-portal/tests/plugin_build_images.bats`: the script with stand-ins for `aws` and `docker`; the image itself is built and pushed in task 16.1
    - _Requirements: 10.1_
  - [x] 11.2 Add the architecture to the Node Designer
    - The plugin build and deployment paths, and the bundled plugin availability of `catalog/bundled_plugins.py` without plugins that need a Jetson interface
    - _Requirements: 10.2, 10.3, 10.4_

- [x] 12. Sharing, telemetry and labels
  - `shared_components.py`: the `arm64Nvidia` entry (platform `linux/arm64`) and the platform key a shared component is recorded under
  - `telemetry/health.py`, `workflow_debug/views.py` and `workflow_debug/__init__.py` are not changed: their one notice is about the `amd64Nvidia` recipe, and a test pins that it is not shown for `arm64_nvidia`
  - `components/telemetry/HealthPanel.tsx`, `components/debug/DebugSessionsTable.tsx` and `pages/debug/DebugSessions.tsx` hold no label or variant map of their own and are not changed; a test of `DebugSessions` pins that the notice is not shown for `arm64_nvidia`. The labels of the frontend are in 8.3
  - _Requirements: 11.1, 11.2, 11.3_

- [x] 13. Vocabulary coverage test
  - **Property 5: Mirrored maps stay in step**
  - `edge-cv-portal/backend/tests/test_arm64_nvidia_vocabulary_coverage.py` reads the Portal's backend, layer, infrastructure and frontend sources, the plugin build image script and the device's `environment.py`, and fails when a line of code names a JetPack 7 id (an architecture, a LocalServer, a Publish_Target, a Build_Target) without its arm64 NVIDIA counterpart in the same block, a run of lines without a blank line; JetPack-only sites are listed in the test with a reason, and an entry that is not needed any more fails
  - The same test reads the publish-target maps and the maps that lead to them as literals: `arm64-cuda` and `onnx-arm64-cuda` resolve to `arm64Nvidia` and `aarch64`
  - **Validates: Requirements 7.1, 8.2, 13.5**

- [x] 14. Checkpoint: all suites
  - `npx jest` in `edge-cv-portal/infrastructure`, the backend and frontend suites, `edge-cv-portal/tests` and `station_install/quick_setup/tests` (bats), and the build gate suites; compare failures with `main` and ask the user about any that are new
  - Run on 2026-12-23: no test fails that passes on `main`. Three suites show the failures that `main` has too: `test/backend-test/portal_builds`, `edge-cv-portal/backend/tests` and `edge-cv-portal/tests`

- [x] 15. Documentation
  - `README.md` (build targets, the wheel line and the two gates, device prerequisites, quick setup, and the new section 7.7 for arm64 NVIDIA devices with the reclassification note), `station_install/quick_setup/README.md`, the user guide pages that list targets or architectures (`docs/user-guide/07-models.md`, `08-workflows.md`, `10-node-designer.md`, `11-components.md`, `12-builds.md`, `13-deployments.md`, `15-devices.md`, `18-build-fleet.md`, `19-settings.md`), `edge-cv-portal/CHANGELOG.md`
  - The documentation says that no build of the target has run on a device, and marks what is not tested or not verified until task 16: the scheduled task that starts the WSL distribution at logon, a Windows restart, a larger `[wsl2] memory`, the camera sources, and how the UI is reached from the Windows host. Task 16.8 completes it
  - _Requirements: 5.6, 12.5, 12.6, 13.6_

- [x] 16. Build and validate on the Reference_Device (2026-12-23 and 2026-12-24; `verification-notes.md`, "Task 16")
  - [x] 16.1 Build the component from a non-production Portal
    - Deploy the Portal change, push the `arm64_nvidia` plugin build image, and build `ARM64_NVIDIA` from the Builds page
    - _Requirements: 4.5, 4.6, 2.5_
  - [x] 16.2 Provision the device with quick setup
    - The setup completes and the Portal records `arm64_nvidia`
    - _Requirements: 12.1_
  - [x] 16.3 Deploy the component
    - It reaches RUNNING with no step the documentation does not list
    - _Requirements: 3.6, 12.2_
  - [x] 16.4 Deploy an ONNX model published for `arm64-cuda`
    - It loads with a GPU execution provider; the model status reports no CPU fallback
    - _Requirements: 12.3_
  - [x] 16.5 Deploy a workflow packaged for `arm64_nvidia` with a static image source
    - _Requirements: 12.4_
  - [x] 16.6 Deploy a vLLM model component packaged for `arm64_nvidia`
    - The model loads on the GPU and returns generated text
    - _Requirements: 12.8_
  - [x] 16.7 Record what was observed for cameras and for reaching the UI
    - Which camera sources work under WSL2 and which were not tried; how the UI is reached from the Windows host
    - _Requirements: 12.5_
  - [x] 16.8 Complete `verification-notes.md` and the documentation of task 15
    - _Requirements: 12.6, 12.7_

- [ ] 17. After the validation: feature floors. Stream cameras and scene analytics: the floor was entered on 2026-12-24 (`b71f447e`), and the feature ran on the Reference_Device on 2026-12-24 and 2026-12-25 with a test portal deployed from that commit (`verification-notes.md`, "Task 17"; the workflow checks passed with the device's time service stopped, see "The limit" there). The owner decided on 2026-12-25 that the entry stays with that limit (`owner-decision-floor-2026-12-25.md` in the evidence folder), the continuous check passed again that day with the time service switched off, and the crash is tracked in `.kiro/specs/triton-python-stub-clock-step-crash/bugfix.md`. The feature was not among those of task 16: 16.7 had recorded RTSP and RTMP as not tried. RF-DETR-Seg and Layout Check: open
  - For each feature verified in task 16, enter its `arm64_nvidia` floor and remove it from that coverage test's unverified set; one change, naming the verification record
  - _Requirements: 9.5_

## Notes

- Tasks 2 to 15 need no device. Task 1 comes first because a failed assumption changes the design.
- The existing targets' recipes, Dockerfiles and derivations are not edited, apart from the shared scripts and `Dockerfile.jp7` named above. Requirement 13.1 is checked at each checkpoint.
- `shared_components.py` has no `arm64JP7` entry on `main` at `d35d7952`. That is outside this plan (design, "Out of scope" and "Decisions").
