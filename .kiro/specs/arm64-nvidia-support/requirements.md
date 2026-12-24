# Requirements Document

## Introduction

This feature adds a LocalServer target for arm64 devices that have an NVIDIA GPU and run stock Ubuntu 24.04, not Jetson Linux: `aws.edgeml.dda.LocalServer.arm64Nvidia`, recorded on a device as the architecture `arm64_nvidia`. The reference device is an NVIDIA "Spark"-class Windows on Arm machine that runs Ubuntu 24.04 under WSL2; a bare-metal DGX Spark is the same target. Today such a device is detected as `arm64_cpu` and receives the CPU-only `aws.edgeml.dda.LocalServer.arm64`.

The target reuses what the JetPack 7 (Thor) target already builds. `src/backend/Dockerfile.jp7` and `src/edgemlsdk/Dockerfile.jp7` start from `nvcr.io/nvidia/cuda:13.0.2-devel-ubuntu24.04` (CUDA 13.0, Ubuntu 24.04, arm64) and contain no Jetson-specific instruction, so no new Dockerfile is defined. What is new is everything that ties `arm64JP7` to Jetson hardware and to its own identity: the component name and recipe, the device lifecycle (GPU access through the NVIDIA Container Toolkit, no CSI camera service), device detection and station setup, the Portal build target, and the Portal's architecture vocabulary for workflows, models, plugins and deployment compatibility.

A spike on the Reference_Device (task 1, recorded in `verification-notes.md`) showed that containers can use the device's GPU under WSL2 and that the JP7 image's CUDA, cuDNN, TensorRT and PyTorch run on it. The image's ONNX Runtime does not: it carries GPU code for Thor only. The target therefore builds its own GPU code for the compute capabilities it supports. Requirement 12 records the validation that closes the work.

## Glossary

- **Build_System**: The scripts and configuration that produce Greengrass components from this repository: `build-custom.sh`, `scripts/build-target-derivation.sh`, `portal-build.sh`, `scripts/portal-build-agent.sh`, `gdk-config.json`, `src/edgemlsdk/build.sh` and the Dockerfiles under `src/backend/` and `src/edgemlsdk/`.
- **Build_Script**: `build-custom.sh`, invoked by `gdk component build`, which derives the build target from the component name and builds and packages the images.
- **Derivation_Helper**: `scripts/build-target-derivation.sh`, the single source of the component-name to build-target derivation.
- **Portal_Build_Script**: `portal-build.sh`, the non-interactive build and publish entry point.
- **Build_Agent**: `scripts/portal-build-agent.sh`, which maps a Portal Build_Target to Portal_Build_Script arguments on a build host.
- **JP7_Image_Inputs**: `src/backend/Dockerfile.jp7` and `src/edgemlsdk/Dockerfile.jp7`, with the build arguments the Build_Script passes for the JetPack 7 target.
- **ARM64_NVIDIA_Component**: The Greengrass component `aws.edgeml.dda.LocalServer.arm64Nvidia`.
- **ARM64_NVIDIA_Recipe**: The new recipe file `recipe-arm64-nvidia.yaml`.
- **Supported_Compute_Capability**: A CUDA compute capability that the ARM64_NVIDIA_Component's image carries GPU code for. The first version supports one: 12.1, the Reference_Device's.
- **ARM64_NVIDIA_Device**: An arm64 host with an NVIDIA GPU of a Supported_Compute_Capability that runs Ubuntu 24.04 without Jetson Linux (L4T), on bare metal or as a WSL2 distribution on Windows on Arm.
- **Reference_Device**: The Spark-class Windows on Arm machine running Ubuntu 24.04 under WSL2 on which this target is validated.
- **Target_Architecture**: The fixed set of device architecture ids the Portal records and matches by exact name. This feature adds `arm64_nvidia`.
- **Build_Target**: A Portal build target name (`JP5`, `JP6`, `JP7`, `AMD64`, `AMD64_NVIDIA`). This feature adds `ARM64_NVIDIA`.
- **Publish_Target**: A model packaging target id that carries a HARD dependency on one LocalServer variant. This feature adds `arm64-cuda` and `onnx-arm64-cuda`.
- **Generic_NVIDIA_Profile**: The docker-compose profile `generic_nvidia` (service `backend_generic_nvidia` in `src/docker-compose.yaml`), which requests GPUs through the NVIDIA Container Toolkit.
- **Detection_Helper**: `station_install/quick_setup/detect_arch.sh`.
- **Station_Setup**: `station_install/setup_station.sh` and the scripts under `station_install/quick_setup/`.
- **Portal**: The Edge CV Portal backend, infrastructure and frontend under `edge-cv-portal/`.
- **Feature_Floor**: A per-architecture minimum LocalServer version for a workflow feature (stream cameras, RF-DETR-Seg, Layout Check), held in the floor maps of `edge-cv-portal/infrastructure/lib/compute-stack.ts`.

## Requirements

### Requirement 1: Component Identity and Build-Target Derivation

**User Story:** As a build engineer, I want an ARM64 NVIDIA target derived from the component name, so that `gdk component build` produces the ARM64_NVIDIA_Component the way it produces the other variants.

#### Acceptance Criteria

1. WHEN the Derivation_Helper receives a component name containing `arm64Nvidia`, THE Derivation_Helper SHALL derive the ARM64 NVIDIA target: it SHALL set `IS_ARM64_NVIDIA=1`, SHALL leave `IS_JP5`, `IS_JP6`, `IS_JP7` and `IS_X86_NVIDIA` at 0, and SHALL select the backend Dockerfile and the JetPack-line argument of the JetPack 7 target (`Dockerfile.jp7` and "7").
2. WHEN the Derivation_Helper receives a component name containing `amd64Nvidia`, THE Derivation_Helper SHALL preserve the x86 NVIDIA derivation (`IS_X86_NVIDIA=1`, `Dockerfile.x86_64_nvidia`), and the x86 NVIDIA derivation SHALL NOT apply to a name containing `arm64Nvidia`.
3. WHEN the Derivation_Helper receives a component name containing "JP5", "JP6" or "JP7", or none of the target tokens, THE Derivation_Helper SHALL preserve its existing derivation for that name.
4. WHEN the Build_Script derives the ARM64 NVIDIA target, THE Build_Script SHALL log the derived target in the build output next to the flags it logs for the other targets.

### Requirement 2: Image Built From the JetPack 7 Image Inputs

**User Story:** As a build engineer, I want the ARM64_NVIDIA_Component to carry the image the JetPack 7 target builds, so that both targets stay on one set of pinned GPU libraries and one Dockerfile.

#### Acceptance Criteria

1. WHEN the Build_Script builds the ARM64_NVIDIA_Component, THE Build_Script SHALL build the edgemlsdk and backend images from the JP7_Image_Inputs, passing the build arguments it passes for the JetPack 7 target.
2. THE Build_System SHALL NOT add a copy of `src/backend/Dockerfile.jp7` or `src/edgemlsdk/Dockerfile.jp7` for this target.
3. WHEN the Build_Script builds the ARM64_NVIDIA_Component, THE Build_Script SHALL take the base-image Ubuntu release from the build host, as for the JetPack 7 target, and SHALL NOT apply the Ubuntu 22.04 pin it applies to arm64 component names without a JetPack token.
4. WHEN the Build_Script builds the ARM64_NVIDIA_Component, THE Build_Script SHALL enable the GPU ONNX Runtime build by default, SHALL honor the existing `ONNXRUNTIME_GPU=0` opt-out, SHALL build ONNX Runtime with GPU code for every Supported_Compute_Capability, and SHALL stage and verify a wheel that the target's own manifest, `scripts/onnxruntime-wheels-arm64nvidia.manifest`, lists, distinct from the JetPack 7 wheel.
5. WHEN the ARM64_NVIDIA_Component build completes, THE Build_Script SHALL produce the archive `aws.edgeml.dda.LocalServer.arm64Nvidia-aarch64.zip` containing the backend image tar, the frontend image tar, `docker-compose.yaml` and the staged host scripts, with the integrity verification it applies to the other targets.
6. IF a GPU library that the image build compiles (ONNX Runtime's CUDA provider, vLLM's extensions) contains no GPU code that runs on a Supported_Compute_Capability, THEN THE image build of the ARM64_NVIDIA_Component SHALL fail with a message naming the library and the capability.
7. WHEN the JetPack 7 target is built after this change, THE Build_System SHALL build its ONNX Runtime and its vLLM for the same CUDA architectures and stage the same ONNX Runtime wheel as before this change.
8. WHEN the Build_Script builds the ARM64_NVIDIA_Component, THE Build_Script SHALL keep the PyTorch and vLLM layers of the JP7_Image_Inputs enabled and SHALL build vLLM's GPU code for every Supported_Compute_Capability.

### Requirement 3: Greengrass Recipe and Device Lifecycle

**User Story:** As an operator, I want the ARM64_NVIDIA_Component to start through the NVIDIA Container Toolkit and without Jetson services, so that it runs on a device that has no Jetson Linux.

#### Acceptance Criteria

1. THE Build_System SHALL provide the ARM64_NVIDIA_Recipe declaring the component name `aws.edgeml.dda.LocalServer.arm64Nvidia`, the platform `os: linux` and `architecture: aarch64`, and an artifact URI ending in `aws.edgeml.dda.LocalServer.arm64Nvidia-aarch64.zip`.
2. THE ARM64_NVIDIA_Recipe SHALL declare the Install, Startup and Shutdown steps of `recipe-amd64-nvidia.yaml` with the component name and artifact directory substituted, including the health-gated `docker compose ... up -d --no-build --force-recreate --wait` Startup, the `compose_lifecycle.sh verify-fresh` check and the `compose_lifecycle.sh wait-empty` Shutdown.
3. THE ARM64_NVIDIA_Recipe SHALL start and stop the containers under the Generic_NVIDIA_Profile, and SHALL NOT take the compose profile from the `DOCKER_PROFILE` value that `get_nvidia_libs_versions.sh` writes.
4. THE ARM64_NVIDIA_Recipe SHALL NOT run `install_nvidia_csi_service.sh`.
5. THE ARM64_NVIDIA_Recipe SHALL carry the DefaultConfiguration keys of `recipe-arm64-jp7.yaml`, with `aws.edgeml.dda.LocalServer.arm64Nvidia` in every access-control resource name and a default station name of `DDA_Station_ARM64_NVIDIA`.
6. WHEN the ARM64_NVIDIA_Component is deployed to an ARM64_NVIDIA_Device, THE ARM64_NVIDIA_Component SHALL report RUNNING only after the backend container has passed its docker-compose healthcheck, and IF the backend does not become healthy within the existing start budget, THEN THE ARM64_NVIDIA_Component SHALL report the deployment as failed.
7. IF the `backend_generic_nvidia` service has to change for the ARM64_NVIDIA_Component, THEN THE Build_System SHALL keep the service's behavior for `aws.edgeml.dda.LocalServer.amd64Nvidia` unchanged.

### Requirement 4: Portal Build Scripts and Build Fleet Target

**User Story:** As a portal user, I want to build the ARM64_NVIDIA_Component from the Builds page, so that I do not need a hand-run build.

#### Acceptance Criteria

1. WHEN the Portal_Build_Script is invoked with the architecture `aarch64` and the target `nvidia`, THE Portal_Build_Script SHALL select the component name `aws.edgeml.dda.LocalServer.arm64Nvidia` and the ARM64_NVIDIA_Recipe, and its usage and error texts SHALL list `nvidia` among the aarch64 targets.
2. IF the Portal_Build_Script is invoked with the architecture `aarch64` and no target, THEN THE Portal_Build_Script SHALL stop with the existing error, as before this change.
3. IF the Portal_Build_Script is invoked with the target `nvidia` and an architecture other than `aarch64`, THEN THE Portal_Build_Script SHALL stop with an error that names `x86_64_nvidia` as the x86 form.
4. WHEN the Build_Agent receives the Build_Target `ARM64_NVIDIA`, THE Build_Agent SHALL invoke the Portal_Build_Script with `aarch64 nvidia`, and its unsupported-target message SHALL list `ARM64_NVIDIA`.
5. THE Portal SHALL define the Build_Target `ARM64_NVIDIA` with the component name `aws.edgeml.dda.LocalServer.arm64Nvidia`, the recipe `recipe-arm64-nvidia.yaml`, the required build architecture arm64 and the required build-host release Ubuntu 24.04.
6. THE Portal SHALL apply to `ARM64_NVIDIA` every rule that gives a `JP7` build an Ubuntu 24.04 arm64 build host: the ephemeral runner image, the dedicated-server capability gate and the build planner.
7. IF a build request names `ARM64_NVIDIA` with a component identity other than `aws.edgeml.dda.LocalServer.arm64Nvidia`, THEN THE Portal SHALL reject the request before any build work starts, as it does for the other Build_Targets.
8. THE Portal frontend SHALL offer `ARM64_NVIDIA` on the Builds page and SHALL accept it wherever Build Infrastructure settings name a Build_Target.
9. WHERE `gdk-component-build-and-publish.sh` and `publish-ecr-only.sh` enumerate the aarch64 targets, THE Build_System SHALL add the ARM64 NVIDIA target with the same mapping.

### Requirement 5: Device Architecture Detection

**User Story:** As an operator, I want quick setup to recognize an arm64 host with an NVIDIA GPU, so that the Portal records `arm64_nvidia` and offers the GPU LocalServer.

#### Acceptance Criteria

1. WHEN the Detection_Helper runs on an aarch64 host that carries no L4T signal and on which every NVIDIA GPU that `nvidia-smi` lists reports a Supported_Compute_Capability, THE Detection_Helper SHALL print `arm64_nvidia`.
2. WHEN the Detection_Helper runs on an aarch64 host that carries no L4T signal and on which no NVIDIA GPU is detectable, THE Detection_Helper SHALL print `arm64_cpu`, as before this change.
3. WHEN the Detection_Helper runs on an aarch64 host that carries any L4T signal, THE Detection_Helper SHALL print what it prints today for that host, whatever the GPU probes report.
4. WHEN the Detection_Helper runs on an x86_64 host, THE Detection_Helper SHALL print what it prints today for that host.
5. WHERE the host runs under WSL2, THE Detection_Helper SHALL also probe the `nvidia-smi` that WSL provides when `nvidia-smi` is not on the PATH of the invoking user.
6. THE Station_Setup documentation SHALL state that a non-Jetson arm64 host with an NVIDIA GPU of a Supported_Compute_Capability, recorded as `arm64_cpu` until now, is recorded as `arm64_nvidia` at its next quick setup, that hosts with other NVIDIA GPUs stay `arm64_cpu`, and that the recorded architecture can be changed on the device's page in the Portal.
7. WHEN the Detection_Helper runs on an aarch64 host that carries no L4T signal and on which an NVIDIA GPU is detectable whose compute capability is not a Supported_Compute_Capability or cannot be read, THE Detection_Helper SHALL print `arm64_cpu`.
8. THE compute capabilities that the Detection_Helper accepts SHALL be the ones that the Build_System builds the ARM64_NVIDIA_Component's GPU code for.

### Requirement 6: Station Setup Prerequisites for GPU Hosts and WSL2

**User Story:** As an operator, I want station setup to stop with a clear message when the host cannot run GPU containers or system services, so that I do not provision a device that cannot start the component.

#### Acceptance Criteria

1. IF the host is not running systemd, THEN THE Station_Setup SHALL stop before it installs Greengrass, with a message stating that Greengrass is installed as a systemd service and, WHERE the host runs under WSL2, naming the WSL setting that enables systemd.
2. WHEN the host is detected as `arm64_nvidia` and Docker is installed, THE Station_Setup SHALL verify that a container started with all GPUs requested can run `nvidia-smi`.
3. IF that verification fails, THEN THE Station_Setup SHALL stop before it provisions the Greengrass core device, with a message naming the NVIDIA driver, the NVIDIA Container Toolkit and Docker's GPU support as the prerequisites, and SHALL include the error of the failed container.
4. WHEN the host is detected as `arm64_nvidia`, THE Station_Setup SHALL NOT run the steps it reserves for L4T hosts.
5. WHEN the host is detected as any other Target_Architecture, THE Station_Setup SHALL perform the steps it performs today, apart from the systemd check of criterion 1, the messages of criteria 6 and 7, and the packages of criterion 8.
6. WHEN an aarch64 host without L4T has an NVIDIA GPU whose compute capability is not a Supported_Compute_Capability, THE Station_Setup SHALL state that the GPU LocalServer does not support that GPU and that the device is set up for the CPU LocalServer.
7. WHERE the host runs under WSL2, THE Station_Setup SHALL print the WSL settings that the documentation lists for a device, and SHALL NOT read or change files on the Windows side.
8. WHERE the distribution manages the packages of the host's system Python (PEP 668, as on Ubuntu 24.04), THE Station_Setup SHALL install the `protobuf` and `requests` packages that the host scripts of model components need from the distribution's packages before it tries pip, and SHALL warn as it does today when the system Python still lacks one of them.

### Requirement 7: Portal Architecture Vocabulary and Deployment Compatibility

**User Story:** As a portal user, I want the Portal to treat `arm64_nvidia` as its own architecture, so that the ARM64_NVIDIA_Component deploys only to devices that can run it.

#### Acceptance Criteria

1. THE Portal SHALL include `arm64_nvidia` in every fixed set of Target_Architecture values in its backend, infrastructure and frontend, mapped to the LocalServer component `aws.edgeml.dda.LocalServer.arm64Nvidia` and the Greengrass platform `aarch64`.
2. WHEN device compatibility is evaluated for the ARM64_NVIDIA_Component, THE Portal SHALL treat as compatible only devices recorded as `arm64_nvidia`, matched by exact name.
3. WHEN device compatibility is evaluated for any other LocalServer variant, THE Portal SHALL treat devices recorded as `arm64_nvidia` as incompatible with that variant.
4. IF a target device has no recorded Target_Architecture, THEN THE Portal SHALL treat it as incompatible with the ARM64_NVIDIA_Component and SHALL state that the device's architecture must be recorded first.
5. WHEN quick setup reports `arm64_nvidia` for a device, THE Portal SHALL record it, and THE Portal SHALL accept `arm64_nvidia` when a user sets a device's architecture.
6. WHEN a device runs the ARM64_NVIDIA_Component, THE Portal SHALL show the device's LocalServer variant as `arm64_nvidia` wherever it derives the variant from the deployed component name.

### Requirement 8: Workflows and Model Components for `arm64_nvidia`

**User Story:** As a data scientist, I want to package workflows and models for `arm64_nvidia`, so that they deploy to an ARM64_NVIDIA_Device with a dependency on the right LocalServer.

#### Acceptance Criteria

1. WHEN a workflow is packaged for `arm64_nvidia`, THE Portal SHALL produce a component whose platform is `aarch64` and whose LocalServer dependency follows the existing rules, naming `aws.edgeml.dda.LocalServer.arm64Nvidia`.
2. THE Portal SHALL define the Publish_Targets `arm64-cuda` and `onnx-arm64-cuda`, each mapped to `aws.edgeml.dda.LocalServer.arm64Nvidia` and the platform `aarch64`, in every map that defines `jetson-xavier-jp7` and `onnx-jetson-xavier-jp7`.
3. WHEN a model is packaged through a path that can produce a JetPack 7 Publish_Target, THE Portal SHALL be able to produce the corresponding `arm64_nvidia` Publish_Target from the same model.
4. THE Portal SHALL NOT add a SageMaker Neo compilation target for `arm64_nvidia`.
5. WHEN a workflow packaged for `arm64_nvidia` references a model, THE Portal SHALL resolve only that model's `arm64_nvidia` Publish_Target, and SHALL NOT accept a component published for another architecture.
6. THE Portal frontend SHALL offer `arm64_nvidia` wherever it offers `arm64_jp7` as a packaging architecture.

### Requirement 9: Feature Floors and Text-Generation Engines

**User Story:** As a release owner, I want workflow features that have not run on the Reference_Device to stay off for `arm64_nvidia`, and vLLM model components to be offered for it, so that the Portal offers what the device can run.

#### Acceptance Criteria

1. THE Portal SHALL carry an `arm64_nvidia` entry of `1.0.0` in the workflow minimum LocalServer version map and SHALL name `arm64_nvidia` among the architectures a floor map may name.
2. WHILE no ARM64_NVIDIA_Component build has been verified on the Reference_Device for a workflow feature, THE Portal SHALL carry no `arm64_nvidia` entry in that feature's Feature_Floor map, SHALL refuse such workflows for `arm64_nvidia` with the existing unsupported-architecture finding, and SHALL list `arm64_nvidia` as unverified in that feature's coverage test.
3. WHEN the deployment gate evaluates a floor for a device running the ARM64_NVIDIA_Component, THE Portal SHALL read the `arm64_nvidia` key and no other architecture's key.
4. THE Portal SHALL offer and package vLLM model components for `arm64_nvidia` wherever it does so for `arm64_jp7`, published for the Publish_Target `arm64-cuda`.
5. WHEN a workflow feature has been verified on the Reference_Device, its Feature_Floor entry SHALL be added in one change that names the verification record.

### Requirement 10: Custom Node Plugins

**User Story:** As a plugin author, I want to build custom plugins for `arm64_nvidia`, so that custom nodes run on an ARM64_NVIDIA_Device.

#### Acceptance Criteria

1. THE Build_System SHALL publish a plugin build image for `arm64_nvidia` built from `edge-cv-portal/plugin-build-images/Dockerfile.arm64_jp7`, and `build-and-push.sh` SHALL list `arm64_nvidia` with the platform `linux/arm64`.
2. THE Portal SHALL include `arm64_nvidia` in the device architectures the Node Designer builds and deploys plugins for.
3. WHEN a plugin component is deployed, THE Portal SHALL apply to `arm64_nvidia` the exact-name architecture gate it applies to the other architectures.
4. THE Portal SHALL treat `arm64_nvidia` like `arm64_jp7` for bundled plugin availability, except for plugins that need a Jetson hardware interface.

### Requirement 11: Sharing, Telemetry and Labels

**User Story:** As a portal administrator, I want the new variant shared, monitored and labeled like the others, so that it works in multi-account setups and is recognizable in the UI.

#### Acceptance Criteria

1. THE Portal SHALL include `aws.edgeml.dda.LocalServer.arm64Nvidia` in the LocalServer components it shares with use case accounts.
2. THE Portal SHALL recognize the ARM64_NVIDIA_Component and `arm64_nvidia` wherever telemetry health, workflow debug views and deployment views map a LocalServer component name or a Target_Architecture to a variant or a label.
3. THE Portal frontend SHALL label `arm64_nvidia` as an arm64 device with an NVIDIA GPU, distinct from the JetPack labels.

### Requirement 12: Reference Device Validation and Documentation

**User Story:** As an operator of the Reference_Device, I want the target validated on it and its prerequisites documented, so that I know what works under WSL2.

#### Acceptance Criteria

1. WHEN quick setup runs on the Reference_Device, THE Station_Setup SHALL complete, and THE Portal SHALL record the device as `arm64_nvidia`.
2. WHEN the ARM64_NVIDIA_Component is deployed to the Reference_Device, THE ARM64_NVIDIA_Component SHALL reach RUNNING without a manual step that the documentation does not list.
3. WHEN an ONNX model published for `arm64-cuda` is deployed to the Reference_Device, THE ARM64_NVIDIA_Component SHALL load it with a GPU execution provider, and the device's model status SHALL report no CPU fallback.
4. WHEN a workflow packaged for `arm64_nvidia` with a static image source is deployed to the Reference_Device, THE ARM64_NVIDIA_Component SHALL run it to a result.
5. THE documentation SHALL list, for an ARM64_NVIDIA_Device, the host prerequisites (NVIDIA driver, NVIDIA Container Toolkit, Docker, systemd), the WSL2 settings the Reference_Device needed (systemd, the idle timeout that keeps the distribution running without a terminal, no sleep on the Windows side), how the distribution is started after Windows restarts, which camera sources were verified on the Reference_Device and which were not, how the LocalServer UI is reached from the Windows host, and that CSI cameras are not supported.
6. IF the backend container fails to start on an ARM64_NVIDIA_Device because of a missing host library or driver interface, THEN the backend container logs SHALL retain the startup error and the documentation SHALL name the prerequisite.
7. THE Build_System SHALL record the validation results in `.kiro/specs/arm64-nvidia-support/verification-notes.md`, naming the component version, the device and each check's outcome.
8. WHEN a vLLM model component packaged for `arm64_nvidia` is deployed to the Reference_Device, THE ARM64_NVIDIA_Component SHALL load the model on the GPU and return generated text.

### Requirement 13: Preservation of Existing Targets and Test Coverage

**User Story:** As a build engineer, I want the existing targets unchanged and the new one covered by tests, so that adding it cannot break a deployed fleet.

#### Acceptance Criteria

1. WHEN this feature is merged, THE Build_System SHALL build, package and deploy the `arm64`, `arm64JP5`, `arm64JP6`, `arm64JP7`, `amd64` and `amd64Nvidia` components as before, and their recipes SHALL be byte-for-byte unchanged.
2. THE Build_System SHALL provide a test of the Derivation_Helper that covers every token of its derivation table, including a name containing `arm64Nvidia` and a name containing `amd64Nvidia`.
3. THE Build_System SHALL extend the Detection_Helper tests with the cases of Requirement 5, and the Portal target-matrix, quick-setup recording and floor-coverage tests with `ARM64_NVIDIA` and `arm64_nvidia`.
4. THE Build_System SHALL add the ARM64_NVIDIA_Recipe to every test suite that enumerates the LocalServer recipes.
5. THE Build_System SHALL provide a test that fails when a fixed architecture set in the Portal names `arm64_jp7` without `arm64_nvidia`, except at sites the test lists as JetPack-only with a reason.
6. THE documentation SHALL add the target to the README's target and device sections, the user guide pages that list targets and architectures, and the Portal CHANGELOG.
